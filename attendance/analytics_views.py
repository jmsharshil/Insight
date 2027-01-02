import csv
import logging
from django.http import HttpResponse
from django.utils import timezone
from django.db.models import Count, Q, Avg, Exists, OuterRef
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated

from core.pagination import paginate_queryset
from .models import (
    AttendanceRecord, ViolationRecord, QRScanLog, EmployeeAttendanceRecord,
    EMPLOYEE_ATTENDANCE_STATUS_CHOICES
)
from .serializers import ViolationRecordSerializer, ViolationCreateSerializer, ViolationResolveSerializer
from .utils import get_batch_attendance_sheet, get_active_violations_count, should_block_qr

from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)


def _resolve_is_topper_filter(request, topper_only=False):
    if topper_only:
        return True
    raw = request.GET.get('is_topper')
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if val in ('true', '1', 'yes'):
        return True
    if val in ('false', '0', 'no'):
        return False
    return None


class SafeAPIView(APIView):
    def handle_exception(self, exc):
        response = None
        if isinstance(exc, ValidationError):
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages if hasattr(exc, 'messages') else str(exc))
            if isinstance(msg, list) and len(msg) == 1:
                msg = msg[0]
            response = Response({
                'success': False,
                'message': 'Validation error.',
                'errors': msg
            }, status=status.HTTP_400_BAD_REQUEST)
        elif isinstance(exc, ValueError):
            response = Response({
                'success': False,
                'message': 'Invalid parameter value.',
                'errors': str(exc)
            }, status=status.HTTP_400_BAD_REQUEST)
        else:
            response = super().handle_exception(exc)

        # Explicitly negotiate and assign renderer to prevent AssertionError
        if response and isinstance(response, Response):
            if not getattr(response, 'accepted_renderer', None):
                try:
                    renderers = self.get_renderers()
                    response.accepted_renderer = renderers[0]
                    response.accepted_media_type = renderers[0].media_type
                    response.renderer_context = self.get_renderer_context()
                except Exception:
                    pass

        return response


# ═══════════════════════════════════════════════════════════════════════════════
# 1. GET /api/attendance/dashboard/
# ═══════════════════════════════════════════════════════════════════════════════

class DashboardSummaryAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        # Filters
        date_str = request.GET.get('date')
        if date_str:
            try:
                target_date = timezone.datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return Response({'success': False, 'message': 'Invalid date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            target_date = timezone.now().date()

        branch_id = request.GET.get('branch')
        batch_id = request.GET.get('batch')
        faculty_id = request.GET.get('faculty')

        # Base querysets
        from students.models import Student
        from faculty.models import FacultyProfile, FacultyQRScanLog
        from branch.models import Branch

        student_qs = Student.objects.filter(is_active=True)
        record_qs = AttendanceRecord.objects.filter(date=target_date)
        violation_qs = ViolationRecord.objects.filter(is_resolved=False)

        # Scoping by organization
        if getattr(user, 'organization', None):
            student_qs = student_qs.filter(branch__organization=user.organization)
            record_qs = record_qs.filter(branch__organization=user.organization)
            violation_qs = violation_qs.filter(student__branch__organization=user.organization)

        # Scoping by role (Faculty is restricted to their assigned batches)
        if role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            student_qs = student_qs.filter(batch_id__in=batch_ids)
            record_qs = record_qs.filter(batch_id__in=batch_ids)
            violation_qs = violation_qs.filter(student__batch_id__in=batch_ids)

        # Branch filter
        if branch_id:
            student_qs = student_qs.filter(branch_id=branch_id)
            record_qs = record_qs.filter(branch_id=branch_id)
            violation_qs = violation_qs.filter(student__branch_id=branch_id)

        # Batch filter
        if batch_id:
            student_qs = student_qs.filter(batch_id=batch_id)
            record_qs = record_qs.filter(batch_id=batch_id)
            violation_qs = violation_qs.filter(student__batch_id=batch_id)

        # Faculty filter
        if faculty_id:
            faculty_batches = list(FacultyProfile.objects.filter(id=faculty_id).values_list('batch_assignments__batch_id', flat=True))
            student_qs = student_qs.filter(batch_id__in=faculty_batches)
            record_qs = record_qs.filter(batch_id__in=faculty_batches)
            violation_qs = violation_qs.filter(student__batch_id__in=faculty_batches)

        # Counts
        total_students = student_qs.count()
        present_today = record_qs.filter(status__in=['present', 'late', 'half_day']).count()
        absent_today = record_qs.filter(status='absent').count()
        late_today = record_qs.filter(status='late').count()
        active_violations = violation_qs.count()

        total_marked = present_today + absent_today
        attendance_percentage = round((present_today / total_marked) * 100, 2) if total_marked > 0 else 0.0

        # Faculty attendance summary
        faculty_qs = FacultyProfile.objects.all()
        if getattr(user, 'organization', None):
            faculty_qs = faculty_qs.filter(branch__organization=user.organization)
        if branch_id:
            faculty_qs = faculty_qs.filter(branch_id=branch_id)

        total_faculty = faculty_qs.count()
        faculty_present_ids = FacultyQRScanLog.objects.filter(
            scanned_at__date=target_date,
            scan_type='check_in'
        ).values_list('faculty_id', flat=True).distinct()
        
        faculty_present = faculty_qs.filter(id__in=faculty_present_ids).count()
        faculty_absent = total_faculty - faculty_present

        # Branch-wise attendance
        branch_wise = []
        branches = Branch.objects.all()
        if getattr(user, 'organization', None):
            branches = branches.filter(organization=user.organization)
        if branch_id:
            branches = branches.filter(id=branch_id)

        for b in branches:
            b_records = AttendanceRecord.objects.filter(date=target_date, branch=b)
            b_present = b_records.filter(status__in=['present', 'late', 'half_day']).count()
            b_total = b_records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).count()
            b_pct = round((b_present / b_total) * 100, 2) if b_total > 0 else 0.0
            branch_wise.append({
                'branch_id': str(b.id),
                'branch_name': b.name,
                'percentage': b_pct
            })

        return Response({
            'success': True,
            'data': {
                'total_students': total_students,
                'present_today': present_today,
                'absent_today': absent_today,
                'late_today': late_today,
                'attendance_percentage': attendance_percentage,
                'active_violations': active_violations,
                'faculty_attendance_summary': {
                    'total_faculty': total_faculty,
                    'present': faculty_present,
                    'absent': faculty_absent
                },
                'branch_wise_attendance': branch_wise
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 2. GET /api/attendance/students/
# ═══════════════════════════════════════════════════════════════════════════════

class StudentAttendanceListAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]
    topper_only = False

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        from students.models import Student
        student_qs = Student.objects.filter(is_active=True).select_related('user', 'branch', 'batch')

        is_topper_filter = _resolve_is_topper_filter(request, self.topper_only)
        if is_topper_filter is not None:
            student_qs = student_qs.filter(is_topper=is_topper_filter)

        if getattr(user, 'organization', None):
            student_qs = student_qs.filter(branch__organization=user.organization)

        # Scoping by role - prefer ParentLink as source of truth for parents
        if role == 'student':
            student_qs = student_qs.filter(user=user)
        elif role == 'parents':
            # Prefer ParentLink as source of truth for parents (per architecture decision)
            from students.models import ParentLink
            parent_links = list(ParentLink.objects.filter(parent=user).values_list('student_id', flat=True))
            if parent_links:
                student_qs = student_qs.filter(id__in=parent_links)
            else:
                student_qs = student_qs.none()
        elif role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            student_qs = student_qs.filter(batch_id__in=batch_ids)

        # Filters
        student_id = request.GET.get('student_id')
        enrollment_no = request.GET.get('enrollment_no')
        branch_id = request.GET.get('branch_id') or request.GET.get('branch')
        batch_id = request.GET.get('batch_id') or request.GET.get('batch')
        course_id = request.GET.get('course_id')
        status_filter = request.GET.get('status')
        search_query = request.GET.get('search')

        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')

        if student_id and role not in ['student', 'parents']:
            student_qs = student_qs.filter(id=student_id)
        if enrollment_no:
            student_qs = student_qs.filter(admission_number=enrollment_no)
        if branch_id:
            student_qs = student_qs.filter(branch_id=branch_id)
        if batch_id:
            student_qs = student_qs.filter(
                Q(batch_id=batch_id) | Q(batch_enrollments__batch_id=batch_id)
            ).distinct()
        if course_id:
            student_qs = student_qs.filter(batch__course_id=course_id)
        if status_filter:
            val = status_filter.lower() in ['true', 'active']
            student_qs = student_qs.filter(is_active=val)
        if search_query:
            student_qs = student_qs.filter(
                Q(first_name__icontains=search_query) |
                Q(surname__icontains=search_query) |
                Q(roll_number__icontains=search_query) |
                Q(admission_number__icontains=search_query)
            )

        date_from_parsed = None
        date_to_parsed = None
        if date_from:
            try:
                date_from_parsed = timezone.datetime.strptime(date_from, '%Y-%m-%d').date()
            except ValueError:
                pass
        if date_to:
            try:
                date_to_parsed = timezone.datetime.strptime(date_to, '%Y-%m-%d').date()
            except ValueError:
                pass

        students_list = []
        for s in student_qs:
            records = AttendanceRecord.objects.filter(student=s)
            if date_from_parsed:
                records = records.filter(date__gte=date_from_parsed)
            if date_to_parsed:
                records = records.filter(date__lte=date_to_parsed)

            total_days = records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).count()
            present_count = records.filter(status__in=['present', 'late', 'half_day']).count()
            absent_count = records.filter(status='absent').count()
            late_count = records.filter(status='late').count()
            pct = round((present_count / total_days) * 100, 2) if total_days > 0 else 0.0

            # Filter by percentage range
            pct_min = request.GET.get('attendance_percentage_min')
            pct_max = request.GET.get('attendance_percentage_max')
            if pct_min and pct < float(pct_min):
                continue
            if pct_max and pct > float(pct_max):
                continue

            # Filter by late entries
            filter_late = request.GET.get('late_entries')
            if filter_late == 'true' and late_count == 0:
                continue

            # Filter by active violations
            filter_violations = request.GET.get('active_violations')
            active_viol_count = ViolationRecord.objects.filter(student=s, is_resolved=False).count()
            if filter_violations == 'true' and active_viol_count == 0:
                continue

            last_rec = AttendanceRecord.objects.filter(student=s).order_by('-date').first()

            students_list.append({
                'id': str(s.id),
                'student_profile': {
                    'id': str(s.id),
                    'name': f"{s.first_name} {s.surname}",
                    'roll_number': s.roll_number,
                    'admission_number': s.admission_number,
                    'photo': s.photo.url if s.photo else None,
                    'branch_name': s.branch.name if s.branch else None,
                    'batch_name': s.batch.name if s.batch else None,
                    'branch_id': str(s.branch.id) if s.branch else None,
                    'batch_id': str(s.batch.id) if s.batch else None,
                    'is_topper': s.is_topper,
                },
                'attendance_percentage': pct,
                'present_count': present_count,
                'absent_count': absent_count,
                'late_count': late_count,
                'last_attendance_date': last_rec.date if last_rec else None,
            })

        # Manual pagination
        page = request.GET.get('page', 1)
        page_size = request.GET.get('page_size', 50)
        try:
            page = int(page)
            page_size = int(page_size)
        except ValueError:
            page = 1
            page_size = 50

        total_count = len(students_list)
        start = (page - 1) * page_size
        end = start + page_size
        paginated_data = students_list[start:end]

        return Response({
            'success': True,
            'count': total_count,
            'page_size': page_size,
            'data': paginated_data
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 3. GET /api/attendance/students/{student_id}/
# ═══════════════════════════════════════════════════════════════════════════════

class StudentAttendanceDetailAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, student_id):
        user = request.user
        role = getattr(user, 'role', None)

        from students.models import Student, ParentLink
        from batches.models import TimetableSlot

        try:
            s = Student.objects.get(id=student_id)
        except Student.DoesNotExist:
            s = Student.objects.filter(user__id=student_id).first()
            if not s:
                return Response({'success': False, 'message': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Scoping check - prefer ParentLink as source of truth for parents (per architecture decision)
        if role == 'student':
            student_profile = Student.objects.filter(user=user).first()
            if not student_profile or student_profile.id != s.id:
                return Response({'success': False, 'message': 'Access denied (Student role mismatch).'}, status=status.HTTP_403_FORBIDDEN)
        elif role == 'parents':
            has_access = ParentLink.objects.filter(parent=user, student=s).exists()
            if not has_access and getattr(user, 'linked_students', None) and user.linked_students.exists():
                has_access = Student.objects.filter(
                    user__in=user.linked_students.all(), id=s.id
                ).exists()
            if not has_access:
                return Response({'success': False, 'message': 'Access denied (Parent role mismatch).'}, status=status.HTTP_403_FORBIDDEN)
        elif role == 'faculty':
            batch_ids = list(
                user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)
            ) if hasattr(user, 'faculty_profile') and hasattr(user.faculty_profile, 'batch_assignments') else []
            if s.batch_id not in batch_ids:
                return Response({'success': False, 'message': 'Access denied (Faculty not assigned to batch).'}, status=status.HTTP_403_FORBIDDEN)

        user_org_id = getattr(user, 'organization_id', None)
        if user_org_id and s.branch and getattr(s.branch, 'organization_id', None) != user_org_id:
            return Response({'success': False, 'message': 'Access denied (Organization mismatch).'}, status=status.HTTP_403_FORBIDDEN)

        # Attendance data
        records = AttendanceRecord.objects.filter(student=s)

        # Exclude ghost absent records if active entry exists on same date
        has_active_student = AttendanceRecord.objects.filter(
            student_id=OuterRef('student_id'),
            date=OuterRef('date'),
            status__in=['present', 'late', 'half_day', 'checkout_pending']
        )
        records = records.exclude(Q(status='absent') & Exists(has_active_student))

        # Exclude duplicate absent records on the same date (keep only one absent record per date)
        has_duplicate_student_absent = AttendanceRecord.objects.filter(
            student_id=OuterRef('student_id'),
            date=OuterRef('date'),
            status='absent',
            id__gt=OuterRef('id'),
        )
        records = records.exclude(Q(status='absent') & Exists(has_duplicate_student_absent))
        
        start_date = request.GET.get('start_date')
        end_date = request.GET.get('end_date')
        date_filter = request.GET.get('date')
        status_filter = request.GET.get('status')
        
        if start_date:
            records = records.filter(date__gte=start_date)
        if end_date:
            records = records.filter(date__lte=end_date)
        if date_filter:
            records = records.filter(date=date_filter)
        if status_filter:
            records = records.filter(status=status_filter)

        total_days = records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).count()
        present_count = records.filter(status__in=['present', 'late', 'half_day']).count()
        absent_count = records.filter(status='absent').count()
        late_count = records.filter(status='late').count()
        pct = round((present_count / total_days) * 100, 2) if total_days > 0 else 0.0

        # Check-in and check-out logs
        check_in_history = []
        check_out_history = []
        day_wise_attendance = []

        for r in records.select_related('timetable_slot', 'timetable_slot__subject').order_by('-date', '-checked_in_at'):
            slot_info = None
            if r.timetable_slot:
                slot_info = {
                    'id': str(r.timetable_slot.id),
                    'start_time': str(r.timetable_slot.start_time) if r.timetable_slot.start_time else None,
                    'end_time': str(r.timetable_slot.end_time) if r.timetable_slot.end_time else None,
                    'subject_name': r.timetable_slot.subject.name if r.timetable_slot.subject else None,
                    'slot_code': r.timetable_slot.slot_code,
                }

            # Location is now stored directly on each AttendanceRecord (per-session)
            location_details = None
            if r.latitude is not None and r.longitude is not None:
                location_details = {
                    'latitude': float(r.latitude),
                    'longitude': float(r.longitude),
                    'location_verified': r.location_verified,
                }

            day_wise_attendance.append({
                'id': str(r.id),
                'date': r.date,
                'status': r.status,
                'checked_in_at': r.checked_in_at,
                'checked_out_at': r.checked_out_at,
                'timetable_slot': slot_info,
                'location_details': location_details,
            })
            if r.checked_in_at:
                check_in_history.append({
                    'id': str(r.id),
                    'date': r.date,
                    'time': r.checked_in_at,
                    'status': r.status,
                    'timetable_slot': slot_info,
                })
            if r.checked_out_at:
                check_out_history.append({
                    'id': str(r.id),
                    'date': r.date,
                    'time': r.checked_out_at,
                    'timetable_slot': slot_info,
                })

        # Violations
        violations = ViolationRecord.objects.filter(student=s).order_by('-date')
        if start_date:
            violations = violations.filter(date__gte=start_date)
        if end_date:
            violations = violations.filter(date__lte=end_date)
        if date_filter:
            violations = violations.filter(date=date_filter)
        violations_data = [{
            'id': str(v.id),
            'violation_type': v.violation_type,
            'date': v.date,
            'description': v.description,
            'is_resolved': v.is_resolved,
            'created_at': v.created_at,
            'resolution_details': {
                'resolved_by': v.resolved_by.name if v.resolved_by else None,
                'resolved_at': v.resolved_at
            } if v.is_resolved else None
        } for v in violations]

        # Recent absences
        recent_absences = []
        for r in records.filter(status='absent').order_by('-date')[:5]:
            recent_absences.append({
                'date': r.date,
                'formatted_date': r.date.strftime('%d %b %Y'),
                'status': 'Absent'
            })

        # Monthly trends
        monthly_trend = []
        today = timezone.now().date()
        creation_date = s.created_at.date()  # Assuming `created_at` is the field for creation date

        # Fetch the first attendance record date for the student
        first_attendance_record = AttendanceRecord.objects.filter(student=s).order_by('date').first()
        first_attendance_date = first_attendance_record.date if first_attendance_record else None

        for i in range(5, -1, -1):
            m = today.month - i
            y = today.year
            if m <= 0:
                m += 12
                y -= 1
            month_str = f"{y}-{m:02d}"

            # Only include months after the creation date or if it's the first attendance month
            if timezone.datetime(year=y, month=m, day=1).date() < creation_date and (first_attendance_date is None or first_attendance_date.month != m or first_attendance_date.year != y):
                continue

            m_records = AttendanceRecord.objects.filter(student=s, date__year=y, date__month=m).exclude(status__in=['on_leave', 'holiday', 'public_holiday'])
            m_total = m_records.count()
            m_present = m_records.filter(status__in=['present', 'late', 'half_day']).count()
            m_pct = round((m_present / m_total) * 100, 2) if m_total > 0 else 0.0

            import calendar
            monthly_trend.append({
                'month': month_str,
                'month_name': calendar.month_abbr[m],
                'percentage': m_pct
            })

        # Subject-wise & Session-wise attendance
        subject_stats = {}
        session_stats = {}
        
        if s.batch:
            slots = list(TimetableSlot.objects.filter(batch=s.batch).select_related('subject'))
            
            for r in records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']):
                day_slots = []
                for slot in slots:
                    if slot.day_of_week == r.date.weekday() or slot.session_date == r.date:
                        if (not slot.effective_from or slot.effective_from <= r.date) and \
                           (not slot.effective_to or slot.effective_to >= r.date):
                            day_slots.append(slot)
                            
                is_present = r.status in ['present', 'late', 'half_day']
                
                # If no scheduled slots are found for that day, we still want to count the day's record
                if not day_slots:
                    subj_id = "general"
                    subj_name = "General / Other"
                    if subj_id not in subject_stats:
                        subject_stats[subj_id] = {'subject_id': subj_id, 'subject_name': subj_name, 'total': 0, 'present': 0}
                    subject_stats[subj_id]['total'] += 1
                    if is_present:
                        subject_stats[subj_id]['present'] += 1
                        
                    sess = "General"
                    if sess not in session_stats:
                        session_stats[sess] = {'total': 0, 'present': 0}
                    session_stats[sess]['total'] += 1
                    if is_present:
                        session_stats[sess]['present'] += 1
                else:
                    for slot in day_slots:
                        subj = slot.subject
                        subj_id = str(subj.id) if subj else "general"
                        subj_name = subj.name if subj else "General / Other"
                        
                        if subj_id not in subject_stats:
                            subject_stats[subj_id] = {
                                'subject_id': subj_id,
                                'subject_name': subj_name,
                                'total': 0,
                                'present': 0
                            }
                        subject_stats[subj_id]['total'] += 1
                        if is_present:
                            subject_stats[subj_id]['present'] += 1
                            
                        sess = slot.slot_code or "General"
                        if sess not in session_stats:
                            session_stats[sess] = {
                                'total': 0,
                                'present': 0
                            }
                        session_stats[sess]['total'] += 1
                        if is_present:
                            session_stats[sess]['present'] += 1

        subject_wise = []
        for sid, stats in subject_stats.items():
            subject_wise.append({
                'subject_id': stats['subject_id'],
                'subject_name': stats['subject_name'],
                'percentage': round((stats['present'] / stats['total']) * 100, 2) if stats['total'] > 0 else 0.0
            })

        session_wise = []
        for sess, stats in session_stats.items():
            session_wise.append({
                'session': sess,
                'percentage': round((stats['present'] / stats['total']) * 100, 2) if stats['total'] > 0 else 0.0
            })

        page = request.GET.get('page', 1)
        page_size = request.GET.get('page_size', 50)
        try:
            page = int(page)
            page_size = int(page_size)
        except ValueError:
            page = 1
            page_size = 50

        start = (page - 1) * page_size
        end = start + page_size

        return Response({
            'success': True,
            'count': len(day_wise_attendance),
            'page_size': page_size,
            'data': {
                'student_profile': {
                    'id': str(s.id),
                    'name': f"{s.first_name} {s.surname}",
                    'roll_number': s.roll_number,
                    'admission_number': s.admission_number,
                    'branch_name': s.branch.name if s.branch else None,
                    'batch_name': s.batch.name if s.batch else None,
                },
                'attendance_percentage': pct,
                'summary': {
                    'total_classes': total_days,
                    'present_count': present_count,
                    'absent_count': absent_count,
                    'late_count': late_count,
                },
                'day_wise_attendance': day_wise_attendance[start:end],
                'recent_absences': recent_absences,
                'check_in_history': check_in_history[start:end],
                'check_out_history': check_out_history[start:end],
                'violations': violations_data[start:end],
                'monthly_trend': monthly_trend,
                'subject_wise_attendance': subject_wise,
                'session_wise_attendance': session_wise
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 4. GET /api/attendance/history/
# ═══════════════════════════════════════════════════════════════════════════════

class AttendanceHistoryAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]
    topper_only = False

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        from students.models import Student
        from batches.models import TimetableSlot

        qs = AttendanceRecord.objects.all().select_related('student', 'student__user', 'batch', 'branch')

        is_topper_filter = _resolve_is_topper_filter(request, self.topper_only)
        if is_topper_filter is not None:
            qs = qs.filter(student__is_topper=is_topper_filter)

        # Scoping by organization
        if getattr(user, 'organization', None):
            qs = qs.filter(branch__organization=user.organization)

        # Scoping by role - prefer ParentLink as source of truth for parents
        if role == 'student':
            qs = qs.filter(student__user=user)
        elif role == 'parents':
            from students.models import ParentLink
            linked_ids = list(ParentLink.objects.filter(parent=user).values_list('student_id', flat=True))
            if linked_ids:
                qs = qs.filter(student_id__in=linked_ids)
            else:
                qs = qs.none()
        elif role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            qs = qs.filter(batch_id__in=batch_ids)

        # Filters
        student_id = request.GET.get('student_id')
        branch_id = request.GET.get('branch_id')
        batch_id = request.GET.get('batch_id')
        faculty_id = request.GET.get('faculty_id')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')
        status_filter = request.GET.get('attendance_status')
        session_filter = request.GET.get('session')
        subject_filter = request.GET.get('subject')

        if student_id and role not in ['student', 'parents']:
            qs = qs.filter(student_id=student_id)
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        if batch_id:
            qs = qs.filter(batch_id=batch_id)
        if faculty_id:
            from faculty.models import FacultyProfile
            faculty_batches = list(FacultyProfile.objects.filter(id=faculty_id).values_list('batch_assignments__batch_id', flat=True))
            qs = qs.filter(batch_id__in=faculty_batches)
        if date_from:
            qs = qs.filter(date__gte=date_from)
        if date_to:
            qs = qs.filter(date__lte=date_to)
        if status_filter:
            qs = qs.filter(status=status_filter)

        # Order by date
        qs = qs.order_by('-date')

        # Map to response list
        history_list = []
        for r in qs:
            scan_log = QRScanLog.objects.filter(
                student=r.student,
                scan_type='check_in',
                scanned_at__date=r.date
            ).select_related('timetable_slot', 'timetable_slot__subject').first()

            subj_name = None
            sess_name = None
            device = "N/A"

            if scan_log:
                device = scan_log.device_id or "N/A"
                if scan_log.timetable_slot:
                    sess_name = scan_log.timetable_slot.slot_code
                    if scan_log.timetable_slot.subject:
                        subj_name = scan_log.timetable_slot.subject.name

            if not subj_name or not sess_name:
                day_slots = []
                if r.batch:
                    slots = TimetableSlot.objects.filter(batch=r.batch).select_related('subject')
                    for slot in slots:
                        if slot.day_of_week == r.date.weekday() or slot.session_date == r.date:
                            if (not slot.effective_from or slot.effective_from <= r.date) and \
                               (not slot.effective_to or slot.effective_to >= r.date):
                                day_slots.append(slot)

                if day_slots:
                    first_slot = day_slots[0]
                    subj_name = first_slot.subject.name if first_slot.subject else "General / Other"
                    sess_name = first_slot.slot_code or "General"
                else:
                    subj_name = "General / Other"
                    sess_name = "General"

            if session_filter and session_filter.lower() not in sess_name.lower():
                continue
            if subject_filter and subject_filter.lower() not in subj_name.lower():
                continue

            history_list.append({
                'student_id': str(r.student_id),
                'student_name': r.student.full_name if r.student else None,
                'admission_number': r.student.admission_number if r.student else None,
                'batch_id': str(r.batch_id) if r.batch_id else None,
                'batch_name': r.batch.name if r.batch else None,
                'is_topper': r.student.is_topper if r.student else False,
                'date': r.date,
                'check_in_time': r.checked_in_at,
                'check_out_time': r.checked_out_at,
                'status': r.status,
                'late_status': 'late' if r.status == 'late' else 'normal',
                'session': sess_name,
                'subject': subj_name,
                'scanner_device': device
            })

        # Manual pagination
        page = request.GET.get('page', 1)
        page_size = request.GET.get('page_size', 50)
        try:
            page = int(page)
            page_size = int(page_size)
        except ValueError:
            page = 1
            page_size = 50

        total_count = len(history_list)
        start = (page - 1) * page_size
        end = start + page_size
        paginated_data = history_list[start:end]

        return Response({
            'success': True,
            'count': total_count,
            'page_size': page_size,
            'data': paginated_data
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 5. GET /api/attendance/batches/{batch_id}/register/
# ═══════════════════════════════════════════════════════════════════════════════

class BatchAttendanceRegisterAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]
    topper_only = False

    def get(self, request, batch_id=None):
        # Filters
        month = request.GET.get('month')
        if not month:
            month = timezone.now().strftime('%Y-%m')

        query_batch_id = request.GET.get('batch_id') or request.GET.get('batch')
        branch_id = request.GET.get('branch_id') or request.GET.get('branch')
        is_topper_filter = _resolve_is_topper_filter(request, self.topper_only)

        active_batch_id = batch_id or query_batch_id

        sheet = get_batch_attendance_sheet(
            batch_id=active_batch_id,
            month=month,
            branch_id=branch_id,
            is_topper=is_topper_filter,
        )

        from .utils import get_all_dates_in_month
        dates = get_all_dates_in_month(month)

        students_matrix = []
        for sid, info in sheet.items():
            row = {
                'student_id': sid,
                'student_name': info['name'],
                'roll_number': info['roll_number'],
                'branch_name': info.get('branch_name', ''),
                'batch_name': info.get('batch_name', ''),
                'is_topper': info.get('is_topper', False),
                'attendance': {}
            }
            for d in dates:
                val = info['dates'].get(d, {'status': 'absent', 'checked_in_at': None, 'checked_out_at': None})
                row['attendance'][d] = val
            students_matrix.append(row)

        return Response({
            'success': True,
            'data': {
                'month': month,
                'dates': dates,
                'register': students_matrix
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 6. GET /api/attendance/faculty/
# ═══════════════════════════════════════════════════════════════════════════════

class FacultyAttendanceAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        from faculty.models import FacultyProfile, FacultyQRScanLog
        from leave.models import LeaveApplication

        faculty_qs = FacultyProfile.objects.all().select_related('user', 'branch')

        if getattr(user, 'organization', None):
            faculty_qs = faculty_qs.filter(branch__organization=user.organization)

        # Filters
        faculty_id = request.GET.get('faculty_id')
        branch_id = request.GET.get('branch_id')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')

        if faculty_id:
            faculty_qs = faculty_qs.filter(id=faculty_id)
        if branch_id:
            faculty_qs = faculty_qs.filter(branch_id=branch_id)

        date_from_parsed = None
        date_to_parsed = None
        if date_from:
            try:
                date_from_parsed = timezone.datetime.strptime(date_from, '%Y-%m-%d').date()
            except ValueError:
                pass
        if date_to:
            try:
                date_to_parsed = timezone.datetime.strptime(date_to, '%Y-%m-%d').date()
            except ValueError:
                pass

        if not date_from_parsed:
            date_from_parsed = timezone.now().date() - timezone.timedelta(days=30)
        if not date_to_parsed:
            date_to_parsed = timezone.now().date()

        faculty_list = []
        for f in faculty_qs:
            present_days = FacultyQRScanLog.objects.filter(
                faculty=f,
                scan_type='check_in',
                scanned_at__date__gte=date_from_parsed,
                scanned_at__date__lte=date_to_parsed
            ).values_list('scanned_at__date', flat=True).distinct().count()

            leave_days = LeaveApplication.objects.filter(
                applied_by=f.user,
                status='approved',
                from_date__lte=date_to_parsed,
                to_date__gte=date_from_parsed
            ).count()

            from batches.models import TimetableSlot
            assigned_slots = TimetableSlot.objects.filter(faculty=f)
            working_days_set = set()
            curr = date_from_parsed
            while curr <= date_to_parsed:
                weekday = curr.weekday()
                has_slot = False
                for slot in assigned_slots:
                    if slot.is_recurring:
                        if slot.day_of_week == weekday:
                            if (not slot.effective_from or slot.effective_from <= curr) and (not slot.effective_to or slot.effective_to >= curr):
                                has_slot = True
                                break
                    else:
                        if slot.session_date == curr:
                            has_slot = True
                            break
                if has_slot:
                    working_days_set.add(curr)
                curr += timezone.timedelta(days=1)

            total_working_days = len(working_days_set)
            if total_working_days == 0:
                curr = date_from_parsed
                while curr <= date_to_parsed:
                    if curr.weekday() < 5:
                        total_working_days += 1
                    curr += timezone.timedelta(days=1)

            absent_count = max(0, total_working_days - present_days - leave_days)
            attendance_pct = round((present_days / total_working_days) * 100, 2) if total_working_days > 0 else 0.0

            faculty_list.append({
                'id': str(f.id),
                'faculty_details': {
                    'id': str(f.id),
                    'name': f.user.name,
                    'employee_id': f.employee_id,
                    'email': f.user.email,
                    'branch_name': f.branch.name if f.branch else None,
                },
                'present_count': present_days,
                'absent_count': absent_count,
                'leave_count': leave_days,
                'attendance_percentage': attendance_pct
            })

        # Pagination
        page = request.GET.get('page', 1)
        page_size = request.GET.get('page_size', 50)
        try:
            page = int(page)
            page_size = int(page_size)
        except ValueError:
            page = 1
            page_size = 50

        total_count = len(faculty_list)
        start = (page - 1) * page_size
        end = start + page_size
        paginated_data = faculty_list[start:end]

        return Response({
            'success': True,
            'count': total_count,
            'page_size': page_size,
            'data': paginated_data
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 7. GET /api/attendance/faculty/{faculty_id}/
# ═══════════════════════════════════════════════════════════════════════════════

class FacultyAttendanceDetailAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, faculty_id):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        from faculty.models import FacultyProfile, FacultyQRScanLog
        from leave.models import LeaveApplication

        try:
            f = FacultyProfile.objects.get(id=faculty_id)
        except FacultyProfile.DoesNotExist:
            return Response({'success': False, 'message': 'Faculty not found.'}, status=status.HTTP_404_NOT_FOUND)

        if getattr(user, 'organization', None) and f.branch and f.branch.organization != user.organization:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        if role == 'faculty' and f.user != user:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        date_to = timezone.now().date()
        date_from = date_to - timezone.timedelta(days=30)

        scans = FacultyQRScanLog.objects.filter(faculty=f, scanned_at__date__gte=date_from, scanned_at__date__lte=date_to)

        present_days = scans.filter(scan_type='check_in').values_list('scanned_at__date', flat=True).distinct().count()
        leave_days = LeaveApplication.objects.filter(applied_by=f.user, status='approved', from_date__lte=date_to, to_date__gte=date_from).count()

        from batches.models import TimetableSlot
        assigned_slots = TimetableSlot.objects.filter(faculty=f)
        working_days_set = set()
        curr = date_from
        while curr <= date_to:
            weekday = curr.weekday()
            has_slot = False
            for slot in assigned_slots:
                if slot.is_recurring:
                    if slot.day_of_week == weekday:
                        if (not slot.effective_from or slot.effective_from <= curr) and (not slot.effective_to or slot.effective_to >= curr):
                            has_slot = True
                            break
                else:
                    if slot.session_date == curr:
                        has_slot = True
                        break
            if has_slot:
                working_days_set.add(curr)
            curr += timezone.timedelta(days=1)

        total_working_days = len(working_days_set)
        if total_working_days == 0:
            curr = date_from
            while curr <= date_to:
                if curr.weekday() < 5:
                    total_working_days += 1
                curr += timezone.timedelta(days=1)

        absent_count = max(0, total_working_days - present_days - leave_days)
        attendance_pct = round((present_days / total_working_days) * 100, 2) if total_working_days > 0 else 0.0

        # Detailed logs
        check_in_logs = []
        check_out_logs = []
        daily_history = []
        
        scans_by_date = {}
        for s in scans.order_by('-scanned_at'):
            d_str = s.scanned_at.strftime('%Y-%m-%d')
            if d_str not in scans_by_date:
                scans_by_date[d_str] = {'check_in': None, 'check_out': None}
            if s.scan_type == 'check_in':
                scans_by_date[d_str]['check_in'] = s
                check_in_logs.append({'date': d_str, 'timestamp': s.scanned_at, 'is_late': s.is_late})
            elif s.scan_type == 'check_out':
                scans_by_date[d_str]['check_out'] = s
                check_out_logs.append({'date': d_str, 'timestamp': s.scanned_at})

        for d_str, data in scans_by_date.items():
            ci = data['check_in']
            co = data['check_out']
            working_hours = 0
            if ci and co:
                working_hours = round((co.scanned_at - ci.scanned_at).total_seconds() / 3600, 2)
            
            daily_history.append({
                'date': d_str,
                'check_in': ci.scanned_at if ci else None,
                'check_out': co.scanned_at if co else None,
                'working_hours': working_hours,
                'status': 'present' if ci else 'absent'
            })

        avg_working_hours = 0
        total_hours = sum(d['working_hours'] for d in daily_history)
        if len(daily_history) > 0:
            avg_working_hours = round(total_hours / len(daily_history), 2)

        monthly_trend = []
        today = timezone.now().date()
        for i in range(5, -1, -1):
            m = today.month - i
            y = today.year
            if m <= 0:
                m += 12
                y -= 1
            month_str = f"{y}-{m:02d}"
            
            m_scans = FacultyQRScanLog.objects.filter(faculty=f, scanned_at__date__year=y, scanned_at__date__month=m, scan_type='check_in')
            m_present = m_scans.values_list('scanned_at__date', flat=True).distinct().count()
            
            m_working = 22 
            m_pct = round((m_present / m_working) * 100, 2)

            monthly_trend.append({
                'month': month_str,
                'percentage': m_pct
            })

        return Response({
            'success': True,
            'data': {
                'faculty': {
                    'id': str(f.id),
                    'name': f.user.name,
                    'employee_id': f.employee_id,
                    'email': f.user.email,
                },
                'summary': {
                    'present_count': present_days,
                    'absent_count': absent_count,
                    'leave_count': leave_days,
                    'attendance_percentage': attendance_pct,
                },
                'daily_attendance_history': daily_history,
                'check_in_logs': check_in_logs,
                'check_out_logs': check_out_logs,
                'working_hours': {
                    'total_hours': total_hours,
                    'average_hours_per_day': avg_working_hours
                },
                'monthly_analytics': monthly_trend
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 8. GET /api/attendance/analytics/
# ═══════════════════════════════════════════════════════════════════════════════

class AttendanceAnalyticsAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        branch_id = request.GET.get('branch')
        batch_id = request.GET.get('batch')
        course_id = request.GET.get('course')
        faculty_id = request.GET.get('faculty')
        student_id = request.GET.get('student')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')

        records = AttendanceRecord.objects.all()

        if getattr(user, 'organization', None):
            records = records.filter(branch__organization=user.organization)

        if role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            records = records.filter(batch_id__in=batch_ids)

        if branch_id:
            records = records.filter(branch_id=branch_id)
        if batch_id:
            records = records.filter(batch_id=batch_id)
        if course_id:
            records = records.filter(batch__course_id=course_id)
        if faculty_id:
            from faculty.models import FacultyProfile
            faculty_batches = list(FacultyProfile.objects.filter(id=faculty_id).values_list('batch_assignments__batch_id', flat=True))
            records = records.filter(batch_id__in=faculty_batches)
        if student_id:
            records = records.filter(student_id=student_id)
        if date_from:
            records = records.filter(date__gte=date_from)
        if date_to:
            records = records.filter(date__lte=date_to)

        total_days = records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).count()
        present_count = records.filter(status__in=['present', 'late', 'half_day']).count()
        avg_attendance = round((present_count / total_days) * 100, 2) if total_days > 0 else 0.0

        daily_trend = []
        daily_records = records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).values('date').annotate(
            present=Count('id', filter=Q(status__in=['present', 'late', 'half_day'])),
            total=Count('id')
        ).order_by('date')
        for r in daily_records:
            daily_trend.append({
                'date': r['date'].strftime('%Y-%m-%d'),
                'percentage': round((r['present'] / r['total']) * 100, 2)
            })

        weekly_stats = {}
        for r in daily_records:
            year, week, weekday = r['date'].isocalendar()
            monday = r['date'] - timezone.timedelta(days=weekday - 1)
            monday_str = monday.strftime('%Y-%m-%d')
            if monday_str not in weekly_stats:
                weekly_stats[monday_str] = {'present': 0, 'total': 0}
            weekly_stats[monday_str]['present'] += r['present']
            weekly_stats[monday_str]['total'] += r['total']

        weekly_trend = []
        for week_start, stats in sorted(weekly_stats.items()):
            weekly_trend.append({
                'week_start_date': week_start,
                'percentage': round((stats['present'] / stats['total']) * 100, 2)
            })

        monthly_stats = {}
        for r in daily_records:
            month_str = r['date'].strftime('%Y-%m')
            if month_str not in monthly_stats:
                monthly_stats[month_str] = {'present': 0, 'total': 0}
            monthly_stats[month_str]['present'] += r['present']
            monthly_stats[month_str]['total'] += r['total']

        monthly_trend = []
        for month_str, stats in sorted(monthly_stats.items()):
            monthly_trend.append({
                'month': month_str,
                'percentage': round((stats['present'] / stats['total']) * 100, 2)
            })

        branch_comparison = []
        branch_records = records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).values('branch__name').annotate(
            present=Count('id', filter=Q(status__in=['present', 'late', 'half_day'])),
            total=Count('id')
        )
        for r in branch_records:
            if r['branch__name']:
                branch_comparison.append({
                    'branch_name': r['branch__name'],
                    'percentage': round((r['present'] / r['total']) * 100, 2)
                })

        batch_comparison = []
        batch_records = records.exclude(status__in=['on_leave', 'holiday', 'public_holiday']).values('batch__name', 'batch__batch_code').annotate(
            present=Count('id', filter=Q(status__in=['present', 'late', 'half_day'])),
            total=Count('id')
        )
        for r in batch_records:
            if r['batch__name']:
                batch_comparison.append({
                    'batch_name': r['batch__name'],
                    'batch_code': r['batch__batch_code'],
                    'percentage': round((r['present'] / r['total']) * 100, 2)
                })

        faculty_comparison = []
        from faculty.models import FacultyProfile
        faculties = FacultyProfile.objects.all().select_related('user')
        for f in faculties:
            f_batches = list(f.batch_assignments.values_list('batch_id', flat=True))
            if len(f_batches) > 0:
                f_records = records.filter(batch_id__in=f_batches).exclude(status__in=['on_leave', 'holiday', 'public_holiday'])
                f_total = f_records.count()
                f_present = f_records.filter(status__in=['present', 'late', 'half_day']).count()
                if f_total > 0:
                    faculty_comparison.append({
                        'faculty_name': f.user.name,
                        'percentage': round((f_present / f_total) * 100, 2)
                    })

        return Response({
            'success': True,
            'data': {
                'average_attendance': avg_attendance,
                'attendance_trends': {
                    'daily_trend': daily_trend,
                    'weekly_trend': weekly_trend,
                    'monthly_trend': monthly_trend
                },
                'branch_comparison': branch_comparison,
                'batch_comparison': batch_comparison,
                'faculty_comparison': faculty_comparison
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 9. GET /api/attendance/defaulters/
# ═══════════════════════════════════════════════════════════════════════════════

class DefaulterStudentsAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        threshold = request.GET.get('attendance_threshold', 75.0)
        try:
            threshold = float(threshold)
        except ValueError:
            threshold = 75.0

        branch_id = request.GET.get('branch')
        batch_id = request.GET.get('batch')
        course_id = request.GET.get('course')

        from students.models import Student
        student_qs = Student.objects.filter(is_active=True).select_related('user', 'branch', 'batch')

        if getattr(user, 'organization', None):
            student_qs = student_qs.filter(branch__organization=user.organization)

        if role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            student_qs = student_qs.filter(batch_id__in=batch_ids)

        if branch_id:
            student_qs = student_qs.filter(branch_id=branch_id)
        if batch_id:
            student_qs = student_qs.filter(batch_id=batch_id)
        if course_id:
            student_qs = student_qs.filter(batch__course_id=course_id)

        defaulter_list = []
        for s in student_qs:
            records = AttendanceRecord.objects.filter(student=s).exclude(status__in=['on_leave', 'holiday', 'public_holiday'])
            total = records.count()
            present = records.filter(status__in=['present', 'late', 'half_day']).count()
            pct = round((present / total) * 100, 2) if total > 0 else 0.0

            if pct < threshold:
                active_violations = ViolationRecord.objects.filter(student=s, is_resolved=False).count()
                defaulter_list.append({
                    'id': str(s.id),
                    'student_profile': {
                        'id': str(s.id),
                        'name': f"{s.first_name} {s.surname}",
                        'roll_number': s.roll_number,
                        'admission_number': s.admission_number,
                        'branch_name': s.branch.name if s.branch else None,
                        'batch_name': s.batch.name if s.batch else None,
                    },
                    'attendance_percentage': pct,
                    'active_violations': active_violations
                })

        return Response({
            'success': True,
            'count': len(defaulter_list),
            'data': defaulter_list
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 10. GET & POST /api/attendance/violations/
# ═══════════════════════════════════════════════════════════════════════════════

class ViolationsAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        from students.models import Student

        # Exclude employee/sales violations from this student-centric API
        violation_qs = ViolationRecord.objects.filter(student__isnull=False).select_related('student', 'student__user', 'resolved_by', 'created_by')

        if getattr(user, 'organization', None):
            violation_qs = violation_qs.filter(student__branch__organization=user.organization)

        # Scoping by role - prefer ParentLink as source of truth for parents
        if role == 'student':
            violation_qs = violation_qs.filter(student__user=user)
        elif role == 'parents':
            from students.models import ParentLink
            linked_ids = list(ParentLink.objects.filter(parent=user).values_list('student_id', flat=True))
            if linked_ids:
                violation_qs = violation_qs.filter(student_id__in=linked_ids)
            elif user.linked_students.exists():
                violation_qs = violation_qs.filter(student__user__in=user.linked_students.all())
            else:
                violation_qs = violation_qs.none()
        elif role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            violation_qs = violation_qs.filter(student__batch_id__in=batch_ids)

        student_id = request.GET.get('student')
        branch_id = request.GET.get('branch')
        batch_id = request.GET.get('batch')
        violation_type = request.GET.get('violation_type')
        resolved = request.GET.get('resolved')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')
        search = request.GET.get('search')

        if student_id and role not in ['student', 'parents']:
            violation_qs = violation_qs.filter(student_id=student_id)
        if branch_id:
            violation_qs = violation_qs.filter(student__branch_id=branch_id)
        if batch_id:
            violation_qs = violation_qs.filter(student__batch_id=batch_id)
        if violation_type:
            violation_qs = violation_qs.filter(violation_type=violation_type)
        if resolved:
            violation_qs = violation_qs.filter(is_resolved=resolved.lower() == 'true')
        if date_from:
            violation_qs = violation_qs.filter(date__gte=date_from)
        if date_to:
            violation_qs = violation_qs.filter(date__lte=date_to)
            
        if search:
            from django.db.models import Q
            violation_qs = violation_qs.filter(
                Q(student__first_name__icontains=search) |
                Q(student__surname__icontains=search) |
                Q(student__roll_number__icontains=search) |
                Q(student__admission_number__icontains=search) |
                Q(student__user__name__icontains=search) |
                Q(student__user__username__icontains=search) |
                Q(student__user__email__icontains=search)
            )

        violation_qs = violation_qs.order_by('-date')

        return paginate_queryset(violation_qs, request, ViolationRecordSerializer)

    def post(self, request):
        """POST /api/v1/attendance/violations/ — admin manual violation (FRD §4.4.3)."""
        user = request.user
        role = getattr(user, 'role', None)

        VIOLATION_ROLES = ['super_admin', 'branch_manager', 'admin_senior_executive']
        if role not in VIOLATION_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = ViolationCreateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        v = ViolationRecord.objects.create(
            student_id=d['student_id'],
            violation_type=d['violation_type'],
            date=d['date'],
            description=d.get('description', ''),
            logged_by_admin=True,
            created_by=request.user,
        )

        from .models import AlertLog
        count = get_active_violations_count(d['student_id'])

        return Response({'success': True, 'message': 'Violation logged.', 'data': ViolationRecordSerializer(v).data}, status=status.HTTP_201_CREATED)


# ═══════════════════════════════════════════════════════════════════════════════
# 11. PATCH & DELETE /api/attendance/violations/{violation_id}/
# ═══════════════════════════════════════════════════════════════════════════════

class ViolationDetailAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def _get_violation(self, request, violation_id):
        user = request.user
        role = getattr(user, 'role', None)
        VIOLATION_ROLES = ['super_admin', 'branch_manager', 'admin_senior_executive']
        if role not in VIOLATION_ROLES:
            return None, Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
            
        entity_type = request.data.get('entity_type', request.GET.get('entity_type'))
        
        if entity_type == 'employee':
            try:
                v = EmployeeAttendanceRecord.objects.get(id=violation_id)
                v.is_employee_violation = True
                return v, None
            except EmployeeAttendanceRecord.DoesNotExist:
                return None, Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        elif entity_type == 'student':
            try:
                v = ViolationRecord.objects.get(id=violation_id)
                v.is_employee_violation = False
                return v, None
            except ViolationRecord.DoesNotExist:
                return None, Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        
        # Fallback if no entity_type provided
        try:
            v = ViolationRecord.objects.get(id=violation_id)
            v.is_employee_violation = False
            return v, None
        except ViolationRecord.DoesNotExist:
            try:
                v = EmployeeAttendanceRecord.objects.get(id=violation_id)
                v.is_employee_violation = True
                return v, None
            except EmployeeAttendanceRecord.DoesNotExist:
                return None, Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    def patch(self, request, violation_id):
        v, err = self._get_violation(request, violation_id)
        if err:
            return err

        ser = ViolationResolveSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        if getattr(v, 'is_employee_violation', False):
            if ser.validated_data['is_resolved']:
                v.status = 'present'
                v.shortfall_minutes = 0
                v.is_corrected = True
                v.corrected_by = request.user
                v.correction_note = request.data.get('resolution_note', 'Violation resolved manually.')
                v.save()
            return Response({'success': True, 'message': 'Employee violation resolved.'})

        v.is_resolved = ser.validated_data['is_resolved']
        v.resolved_by = request.user
        v.resolved_at = timezone.now()
        v.save()


        return Response({'success': True, 'message': 'Violation resolved.', 'data': ViolationRecordSerializer(v).data})

    def delete(self, request, violation_id):
        v, err = self._get_violation(request, violation_id)
        if err:
            return err
            
        if getattr(v, 'is_employee_violation', False):
            # Deleting an employee violation resets the penalty statuses without completely deleting the attendance record
            v.status = 'present'
            v.shortfall_minutes = 0
            v.is_corrected = True
            v.corrected_by = request.user
            v.correction_note = 'Violation deleted/dismissed by admin.'
            v.save()
            return Response({'success': True, 'message': 'Employee violation dismissed.'}, status=status.HTTP_200_OK)

        student_id = v.student_id
        v.delete()


        return Response({'success': True, 'message': 'Violation deleted.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 12. GET /api/attendance/export/
# ═══════════════════════════════════════════════════════════════════════════════

class AttendanceExportAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        branch_id = request.GET.get('branch')
        batch_id = request.GET.get('batch')
        student_id = request.GET.get('student')
        faculty_id = request.GET.get('faculty')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')

        records = AttendanceRecord.objects.all().select_related('student', 'student__user', 'batch', 'branch')

        if getattr(user, 'organization', None):
            records = records.filter(branch__organization=user.organization)

        if role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            records = records.filter(batch_id__in=batch_ids)

        if branch_id:
            records = records.filter(branch_id=branch_id)
        if batch_id:
            records = records.filter(batch_id=batch_id)
        if student_id:
            records = records.filter(student_id=student_id)
        if faculty_id:
            from faculty.models import FacultyProfile
            faculty_batches = list(FacultyProfile.objects.filter(id=faculty_id).values_list('batch_assignments__batch_id', flat=True))
            records = records.filter(batch_id__in=faculty_batches)
        if date_from:
            records = records.filter(date__gte=date_from)
        if date_to:
            records = records.filter(date__lte=date_to)

        # Optimize queries using pre-fetched maps
        student_ids = list(records.values_list('student_id', flat=True).distinct())
        scan_logs = QRScanLog.objects.filter(
            student_id__in=student_ids,
            scan_type='check_in'
        ).select_related('timetable_slot')
        
        scan_map = {}
        for s_log in scan_logs:
            scan_map[(s_log.student_id, s_log.scanned_at.date())] = s_log.timetable_slot.slot_code if s_log.timetable_slot else None

        batch_ids = list(records.values_list('batch_id', flat=True).distinct())
        from batches.models import TimetableSlot
        slots = TimetableSlot.objects.filter(batch_id__in=batch_ids)
        batch_slots = {}
        for slot in slots:
            batch_slots.setdefault(slot.batch_id, []).append(slot)

        def get_record_session(r):
            sess_code = scan_map.get((r.student_id, r.date))
            if sess_code:
                return sess_code
            if r.batch_id and r.batch_id in batch_slots:
                for slot in batch_slots[r.batch_id]:
                    if slot.is_recurring:
                        if slot.day_of_week == r.date.weekday():
                            if (not slot.effective_from or slot.effective_from <= r.date) and \
                               (not slot.effective_to or slot.effective_to >= r.date):
                                return slot.slot_code or "General"
                    else:
                        if slot.session_date == r.date:
                            return slot.slot_code or "General"
            return "General"

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="attendance_report.csv"'

        writer = csv.writer(response)
        writer.writerow(['Student Name', 'Roll Number', 'Branch', 'Batch', 'Date', 'Session', 'Status', 'Checked In At', 'Checked Out At'])

        for r in records.order_by('-date'):
            writer.writerow([
                f"{r.student.first_name} {r.student.surname}",
                r.student.roll_number,
                r.branch.name if r.branch else 'N/A',
                r.batch.name if r.batch else 'N/A',
                r.date.strftime('%Y-%m-%d'),
                get_record_session(r),
                r.status,
                r.checked_in_at.strftime('%Y-%m-%d %H:%M') if r.checked_in_at else '',
                r.checked_out_at.strftime('%Y-%m-%d %H:%M') if r.checked_out_at else ''
            ])

        return response


# ═══════════════════════════════════════════════════════════════════════════════
# 13. GET /api/attendance/audit-logs/
# ═══════════════════════════════════════════════════════════════════════════════

class AttendanceAuditAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        records = AttendanceRecord.objects.filter(is_corrected=True).select_related('student', 'student__user', 'corrected_by', 'batch')

        if getattr(user, 'organization', None):
            records = records.filter(branch__organization=user.organization)

        if role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            records = records.filter(batch_id__in=batch_ids)

        # Optimize queries using pre-fetched maps
        student_ids = list(records.values_list('student_id', flat=True).distinct())
        scan_logs = QRScanLog.objects.filter(
            student_id__in=student_ids,
            scan_type='check_in'
        ).select_related('timetable_slot')
        
        scan_map = {}
        for s_log in scan_logs:
            scan_map[(s_log.student_id, s_log.scanned_at.date())] = s_log.timetable_slot.slot_code if s_log.timetable_slot else None

        batch_ids = list(records.values_list('batch_id', flat=True).distinct())
        from batches.models import TimetableSlot
        slots = TimetableSlot.objects.filter(batch_id__in=batch_ids)
        batch_slots = {}
        for slot in slots:
            batch_slots.setdefault(slot.batch_id, []).append(slot)

        def get_record_session(r):
            sess_code = scan_map.get((r.student_id, r.date))
            if sess_code:
                return sess_code
            if r.batch_id and r.batch_id in batch_slots:
                for slot in batch_slots[r.batch_id]:
                    if slot.is_recurring:
                        if slot.day_of_week == r.date.weekday():
                            if (not slot.effective_from or slot.effective_from <= r.date) and \
                               (not slot.effective_to or slot.effective_to >= r.date):
                                return slot.slot_code or "General"
                    else:
                        if slot.session_date == r.date:
                            return slot.slot_code or "General"
            return "General"

        audit_logs = []
        for r in records.order_by('-marked_at'):
            audit_logs.append({
                'attendance_record': {
                    'id': str(r.id),
                    'date': r.date,
                    'student_name': f"{r.student.first_name} {r.student.surname}",
                    'roll_number': r.student.roll_number,
                    'session': get_record_session(r)
                },
                'old_value': 'absent', 
                'new_value': r.status,
                'updated_by': r.corrected_by.name if r.corrected_by else 'Unknown',
                'updated_date': r.marked_at,
                'correction_reason': r.correction_note
            })

        return Response({
            'success': True,
            'count': len(audit_logs),
            'data': audit_logs
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 14. GET /api/attendance/batch-wise/
# ═══════════════════════════════════════════════════════════════════════════════

class BatchWiseAttendanceAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]
    topper_only = False

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        if role in ['student', 'parents']:
            return Response({'success': False, 'message': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        # Filters
        date = request.GET.get('date')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')
        branch_id = request.GET.get('branch_id') or request.GET.get('branch')
        batch_id = request.GET.get('batch_id') or request.GET.get('batch')
        faculty_id = request.GET.get('faculty')
        is_topper_filter = _resolve_is_topper_filter(request, self.topper_only)
        include_empty = request.GET.get('include_empty', '').lower() == 'true'

        from batches.models import Batch
        from students.models import Student
        from faculty.models import FacultyProfile

        batches = Batch.objects.all()

        if getattr(user, 'organization', None):
            batches = batches.filter(
                Q(organization=user.organization) | Q(branch__organization=user.organization)
            ).distinct()

        if role == 'faculty':
            batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            batches = batches.filter(id__in=batch_ids)

        if branch_id:
            batches = batches.filter(branch_id=branch_id)
        if batch_id:
            batches = batches.filter(id=batch_id)
        
        if faculty_id:
            faculty_batches = list(FacultyProfile.objects.filter(id=faculty_id).values_list('batch_assignments__batch_id', flat=True))
            batches = batches.filter(id__in=faculty_batches)

        records_qs = AttendanceRecord.objects.all()
        if is_topper_filter is not None:
            records_qs = records_qs.filter(student__is_topper=is_topper_filter)
        if getattr(user, 'organization', None):
            records_qs = records_qs.filter(branch__organization=user.organization)
        if branch_id:
            records_qs = records_qs.filter(branch_id=branch_id)
        if batch_id:
            records_qs = records_qs.filter(batch_id=batch_id)
        if role == 'faculty':
            faculty_batch_ids = list(user.faculty_profile.batch_assignments.values_list('batch_id', flat=True)) if hasattr(user, 'faculty_profile') else []
            records_qs = records_qs.filter(batch_id__in=faculty_batch_ids)

        if date:
            try:
                date_parsed = timezone.datetime.strptime(date, '%Y-%m-%d').date()
                records_qs = records_qs.filter(date=date_parsed)
                date_from_parsed = date_parsed
                date_to_parsed = date_parsed
            except ValueError:
                date_from_parsed = None
                date_to_parsed = None
        else:
            if date_from:
                try:
                    date_from_parsed = timezone.datetime.strptime(date_from, '%Y-%m-%d').date()
                    records_qs = records_qs.filter(date__gte=date_from_parsed)
                except ValueError:
                    date_from_parsed = None
            else:
                date_from_parsed = None

            if date_to:
                try:
                    date_to_parsed = timezone.datetime.strptime(date_to, '%Y-%m-%d').date()
                    records_qs = records_qs.filter(date__lte=date_to_parsed)
                except ValueError:
                    date_to_parsed = None
            else:
                date_to_parsed = None

            # If no date filter is provided, default to today
            if not date_from and not date_to:
                target_date = timezone.now().date()
                records_qs = records_qs.filter(date=target_date)
                date_from_parsed = target_date
                date_to_parsed = target_date

        batch_wise_data = []
        for b in batches:
            b_records = records_qs.filter(batch=b).exclude(status__in=['on_leave', 'holiday', 'public_holiday'])
            total = b_records.count()
            present = b_records.filter(status__in=['present', 'late', 'half_day']).count()
            absent = b_records.filter(status='absent').count()
            pct = round((present / total) * 100, 2) if total > 0 else 0.0

            student_count_qs = Student.objects.filter(
                Q(batch=b) | Q(batch_enrollments__batch=b),
                is_active=True,
            ).distinct()
            if is_topper_filter is not None:
                student_count_qs = student_count_qs.filter(is_topper=is_topper_filter)
            total_students = student_count_qs.count()

            if self.topper_only and not include_empty and total_students == 0 and total == 0:
                continue

            daily_attendance = []
            daily_records = b_records.values('date').annotate(
                total_count=Count('id'),
                present_count=Count('id', filter=Q(status__in=['present', 'late', 'half_day'])),
                absent_count=Count('id', filter=Q(status='absent'))
            ).order_by('date')

            for dr in daily_records:
                day_total = dr['total_count']
                day_present = dr['present_count']
                day_absent = dr['absent_count']
                day_pct = round((day_present / day_total) * 100, 2) if day_total > 0 else 0.0
                daily_attendance.append({
                    'date': dr['date'].strftime('%Y-%m-%d'),
                    'present_count': day_present,
                    'absent_count': day_absent,
                    'attendance_percentage': day_pct,
                    'total_count': day_total,
                })

            batch_wise_data.append({
                'batch_id': str(b.id),
                'batch_name': b.name,
                'batch_code': getattr(b, 'batch_code', None),
                'total_students': total_students,
                'present_count': present,
                'absent_count': absent,
                'attendance_percentage': pct,
                'daily_attendance': daily_attendance
            })

        response_data = {
            'success': True,
            'count': len(batch_wise_data),
            'data': batch_wise_data
        }

        if date_from_parsed and date_to_parsed:
            if date_from_parsed == date_to_parsed:
                response_data['date'] = date_from_parsed.strftime('%Y-%m-%d')
            else:
                response_data['date_from'] = date_from_parsed.strftime('%Y-%m-%d')
                response_data['date_to'] = date_to_parsed.strftime('%Y-%m-%d')
        elif date_from_parsed:
            response_data['date_from'] = date_from_parsed.strftime('%Y-%m-%d')
        elif date_to_parsed:
            response_data['date_to'] = date_to_parsed.strftime('%Y-%m-%d')

        return Response(response_data)


# ═══════════════════════════════════════════════════════════════════════════════
# 15. GET /api/attendance/employee/{user_id}/
# ═══════════════════════════════════════════════════════════════════════════════

class EmployeeAttendanceDetailAPIView(SafeAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, user_id):
        user = request.user
        role = getattr(user, 'role', None)

        from django.contrib.auth import get_user_model
        User = get_user_model()
        
        try:
            employee = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({'success': False, 'message': 'Employee not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Scoping check
        if role not in ['super_admin', 'branch_manager', 'admin_senior_executive', 'admin_executive']:
            # Non-admins can only view their own attendance detail
            if str(employee.id) != str(user.id):
                return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
                
        user_org_id = getattr(user, 'organization_id', None)
        if user_org_id and getattr(employee, 'organization_id', None) and getattr(employee, 'organization_id', None) != user_org_id:
            return Response({'success': False, 'message': 'Access denied (Organization mismatch).'}, status=status.HTTP_403_FORBIDDEN)

        # Attendance data
        from attendance.models import EmployeeAttendanceRecord
        records = EmployeeAttendanceRecord.objects.filter(user=employee)
        
        # Deduplicate: exclude ghost 'absent' or unattended placeholder records if an active attendance record exists for the same user and date
        has_active = EmployeeAttendanceRecord.objects.filter(
            user=OuterRef('user'),
            date=OuterRef('date'),
            status__in=['present', 'late', 'half_day', 'checkout_pending']
        )
        records = records.exclude(Q(status__in=['absent', 'week_off', 'week_of', 'holiday'], checked_in_at__isnull=True) & Exists(has_active))

        # Exclude duplicate absent records on the same date (keep only one absent record per date)
        has_duplicate_absent = EmployeeAttendanceRecord.objects.filter(
            user=OuterRef('user'),
            date=OuterRef('date'),
            status='absent',
            id__gt=OuterRef('id'),
        )
        records = records.exclude(Q(status='absent') & Exists(has_duplicate_absent))
        
        from attendance.utils import (
            determine_employee_day_status, LEAVE_STATUS_CHOICES,
            OFF_DAY_STATUS_CHOICES, NON_WORKING_STATUS_CHOICES,
            build_attendance_location_details,
            resolve_attendance_checkin_location,
            resolve_attendance_checkout_location,
        )

        from_date = request.GET.get('from_date') or request.GET.get('date_from') or request.GET.get('start_date')
        to_date = request.GET.get('to_date') or request.GET.get('date_to') or request.GET.get('end_date')
        date_filter = request.GET.get('date')
        month = request.GET.get('month')
        year = request.GET.get('year')
        status_filter = request.GET.get('status')
        
        if date_filter:
            records = records.filter(date=date_filter)
        if from_date:
            records = records.filter(date__gte=from_date)
        if to_date:
            records = records.filter(date__lte=to_date)
        if year:
            try:
                records = records.filter(date__year=int(year))
            except (ValueError, TypeError):
                pass
        if month:
            if '-' in str(month):
                try:
                    y, m = str(month).split('-')[:2]
                    records = records.filter(date__year=int(y), date__month=int(m))
                except (ValueError, TypeError):
                    pass
            else:
                try:
                    records = records.filter(date__month=int(month))
                except (ValueError, TypeError):
                    pass

        # Synchronize/correct any stale absent records for this employee (e.g. Sunday, week off, holiday, leave)
        for rec in records.filter(status='absent'):
            correct_status = determine_employee_day_status(employee, rec.date)
            if correct_status != 'absent':
                rec.status = correct_status
                rec.save(update_fields=['status'])

        # If an existing Sunday record was marked 'holiday' (and not an official public holiday), migrate to 'week_off'
        for rec in records.filter(status='holiday'):
            if rec.date.weekday() == 6 and determine_employee_day_status(employee, rec.date) == 'week_off':
                rec.status = 'week_off'
                rec.save(update_fields=['status'])

        if status_filter:
            if status_filter in ['week_off', 'week_of']:
                records = records.filter(status__in=['week_off', 'week_of'])
            elif status_filter == 'on_leave':
                records = records.filter(status__in=LEAVE_STATUS_CHOICES)
            elif status_filter == 'holiday':
                records = records.filter(status__in=['holiday', 'public_holiday'])
            else:
                records = records.filter(status=status_filter)

        total_days = records.count()
        working_days = records.exclude(status__in=NON_WORKING_STATUS_CHOICES).count()
        present_count = records.filter(status__in=['present', 'late', 'half_day']).count()
        absent_count = records.filter(status='absent').count()
        late_count = records.filter(status='late').count()
        holiday_count = records.filter(status__in=['holiday', 'public_holiday']).count()
        week_off_count = records.filter(status__in=['week_off', 'week_of']).count()
        leave_count = records.filter(status__in=LEAVE_STATUS_CHOICES).count()
        pct = round((present_count / working_days) * 100, 2) if working_days > 0 else 0.0

        # Check-in and check-out logs
        check_in_history = []
        check_out_history = []
        day_wise_attendance = []
        for r in records.select_related('timetable_slot', 'timetable_slot__subject').order_by('-date', '-checked_in_at'):
            slot_info = None
            if r.timetable_slot:
                slot_info = {
                    'id': str(r.timetable_slot.id),
                    'start_time': str(r.timetable_slot.start_time) if r.timetable_slot.start_time else None,
                    'end_time': str(r.timetable_slot.end_time) if r.timetable_slot.end_time else None,
                    'subject_name': r.timetable_slot.subject.name if r.timetable_slot.subject else None,
                    'slot_code': r.timetable_slot.slot_code,
                }

            location_details = build_attendance_location_details(r)
            checkin_lat, checkin_lng, checkin_loc_verified = resolve_attendance_checkin_location(r)
            checkout_lat, checkout_lng, checkout_loc_verified = resolve_attendance_checkout_location(r)

            leave_type = None
            if r.status in ['sick_leave', 'sick']:
                leave_type = 'sick_leave'
            elif r.status in ['paid_leave', 'paid']:
                leave_type = 'paid_leave'
            elif r.status in ['casual_leave', 'casual']:
                leave_type = 'casual_leave'
            elif r.status == 'on_leave':
                leave_type = 'on_leave'

            day_wise_attendance.append({
                'id': str(r.id),
                'date': r.date,
                'status': r.status,
                'status_display': r.get_status_display(),
                'leave_type': leave_type,
                'is_leave': r.status in LEAVE_STATUS_CHOICES,
                'is_holiday': r.status in ['holiday', 'public_holiday'],
                'is_week_off': r.status in ['week_off', 'week_of'],
                'checked_in_at': r.checked_in_at,
                'checked_out_at': r.checked_out_at,
                'check_in_method': r.check_in_method,
                'check_in_method_display': r.get_check_in_method_display() if r.check_in_method else None,
                'check_out_method': r.check_out_method,
                'check_out_method_display': r.get_check_out_method_display() if r.check_out_method else None,
                'timetable_slot': slot_info,
                'location_details': location_details,
            })
            if r.checked_in_at:
                check_in_history.append({
                    'id': str(r.id),
                    'date': r.date,
                    'time': r.checked_in_at,
                    'status': r.status,
                    'check_in_method': r.check_in_method,
                    'check_in_method_display': r.get_check_in_method_display() if r.check_in_method else None,
                    'latitude': float(checkin_lat) if checkin_lat is not None else None,
                    'longitude': float(checkin_lng) if checkin_lng is not None else None,
                    'location_verified': checkin_loc_verified,
                    'timetable_slot': slot_info,
                })
            if r.checked_out_at:
                check_out_history.append({
                    'id': str(r.id),
                    'date': r.date,
                    'time': r.checked_out_at,
                    'check_out_method': r.check_out_method,
                    'check_out_method_display': r.get_check_out_method_display() if r.check_out_method else None,
                    'latitude': float(checkout_lat) if checkout_lat is not None else None,
                    'longitude': float(checkout_lng) if checkout_lng is not None else None,
                    'location_verified': checkout_loc_verified,
                    'timetable_slot': slot_info,
                })

        # Recent absences (genuine absences only)
        recent_absences = []
        for r in records.filter(status='absent').order_by('-date')[:5]:
            recent_absences.append({
                'date': r.date,
                'formatted_date': r.date.strftime('%d %b %Y'),
                'status': 'Absent'
            })

        # Monthly trends
        monthly_trend = []
        today = timezone.now().date()
        creation_date = employee.date_joined.date() if hasattr(employee, 'date_joined') and employee.date_joined else timezone.datetime(2000, 1, 1).date()

        first_attendance_record = EmployeeAttendanceRecord.objects.filter(user=employee).order_by('date').first()
        first_attendance_date = first_attendance_record.date if first_attendance_record else None

        for i in range(5, -1, -1):
            m = today.month - i
            y = today.year
            if m <= 0:
                m += 12
                y -= 1
            month_str = f"{y}-{m:02d}"

            if timezone.datetime(year=y, month=m, day=1).date() < creation_date and (first_attendance_date is None or first_attendance_date.month != m or first_attendance_date.year != y):
                continue

            m_records = EmployeeAttendanceRecord.objects.filter(user=employee, date__year=y, date__month=m)
            m_working = m_records.exclude(status__in=NON_WORKING_STATUS_CHOICES).count()
            m_present = m_records.filter(status__in=['present', 'late', 'half_day']).count()
            m_pct = round((m_present / m_working) * 100, 2) if m_working > 0 else 0.0

            import calendar
            monthly_trend.append({
                'month': month_str,
                'month_name': calendar.month_abbr[m],
                'percentage': m_pct
            })

        page = request.GET.get('page', 1)
        page_size = request.GET.get('page_size', 50)
        try:
            page = int(page)
            page_size = int(page_size)
        except ValueError:
            page = 1
            page_size = 50

        start = (page - 1) * page_size
        end = start + page_size

        branch_name = None
        if hasattr(employee, 'branch') and employee.branch:
            branch_name = employee.branch.name
        elif hasattr(employee, 'profile') and hasattr(employee.profile, 'branch') and employee.profile.branch:
            branch_name = employee.profile.branch.name

        return Response({
            'success': True,
            'count': len(day_wise_attendance),
            'page_size': page_size,
            'data': {
                'employee_profile': {
                    'id': str(employee.id),
                    'name': employee.name if hasattr(employee, 'name') else f"{employee.first_name} {employee.last_name}",
                    'email': employee.email,
                    'role': getattr(employee, 'role', 'Employee'),
                    'branch_name': branch_name,
                    "employee_id": employee.employee_id or "",
                },
                'attendance_percentage': pct,
                'summary': {
                    'total_days': total_days,
                    'working_days': working_days,
                    'present_count': present_count,
                    'absent_count': absent_count,
                    'late_count': late_count,
                    'holiday_count': holiday_count,
                    'week_off_count': week_off_count,
                    'leave_count': leave_count,
                },
                'day_wise_attendance': day_wise_attendance[start:end],
                'recent_absences': recent_absences,
                'check_in_history': check_in_history[start:end],
                'check_out_history': check_out_history[start:end],
                'monthly_trend': monthly_trend,
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 16. GET /api/attendance/employee/violations/ — Employee's own violations
# ═══════════════════════════════════════════════════════════════════════════════

class EmployeeViolationsAPIView(SafeAPIView):
    """
    Separate API for employees to view their own attendance violations.
    - Employees (non-admin) see only their own late/absent/missing-checkout records.
    - Admins can filter by user_id, branch, etc.
    Violations are derived from EmployeeAttendanceRecord where status indicates a problem.
    This fulfills the missing endpoint mentioned in the query.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)

        from django.db.models import Q

        from django.utils import timezone
        today = timezone.localtime(timezone.now()).date()

        # Base queryset for violation-like records
        # Only consider missing checkouts (or checkout_pending) as violations if the date is in the past.
        qs = EmployeeAttendanceRecord.objects.filter(
            Q(status__in=['late', 'absent']) |
            (Q(status='checkout_pending') & Q(date__lt=today)) |
            (Q(checked_out_at__isnull=True, checked_in_at__isnull=False) & Q(date__lt=today))
        ).select_related('user', 'branch', 'timetable_slot', 'marked_by').order_by('-date', '-checked_in_at')

        # Scoping
        if role not in ['super_admin', 'branch_manager', 'admin_senior_executive', 'admin_executive']:
            # Regular employees see ONLY their own violations
            qs = qs.filter(user=user)
        else:
            # Admins can view any employee's violations
            user_id = request.GET.get('user_id')
            if user_id:
                qs = qs.filter(user_id=user_id)
            if getattr(user, 'organization', None):
                qs = qs.filter(branch__organization=user.organization)
            branch_id = request.GET.get('branch_id') or request.GET.get('branch')
            if branch_id:
                qs = qs.filter(branch_id=branch_id)
            date_from = request.GET.get('date_from')
            date_to = request.GET.get('date_to')
            search = request.GET.get('search')
            if date_from:
                qs = qs.filter(date__gte=date_from)
            if date_to:
                qs = qs.filter(date__lte=date_to)
            if search:
                qs = qs.filter(
                    Q(user__name__icontains=search) |
                    Q(user__username__icontains=search) |
                    Q(user__email__icontains=search) |
                    Q(user__employee_id__icontains=search)
                )

        from attendance.utils import determine_employee_day_status, NON_WORKING_STATUS_CHOICES
        # Normalize any stale absent records that fall on Sunday, week off, holiday, or leave
        for rec in qs.filter(status='absent')[:200]:
            correct_status = determine_employee_day_status(rec.user, rec.date)
            if correct_status != 'absent':
                rec.status = correct_status
                rec.save(update_fields=['status'])
        qs = qs.exclude(status__in=NON_WORKING_STATUS_CHOICES)

        # Convert to violation-style response (consistent with student violations)
        from datetime import timedelta
        from attendance.notifications import (
            notify_employee_attendance_violation,
            notify_sales_activity_violations,
        )
        recent_notif_cutoff = today - timedelta(days=2)

        violation_list = []
        for rec in qs:
            if rec.date and rec.date >= recent_notif_cutoff:
                try:
                    notify_employee_attendance_violation(rec, today=today)
                except Exception as ne:
                    logger.warning(f"Employee violation notification failed for record {rec.id}: {ne}")

            v_type = 'late_entry' if rec.status == 'late' else \
                     'no_show' if rec.status == 'absent' else \
                     'missing_checkout'
            description = rec.correction_note or f"{rec.get_status_display()} on this date."
            if not rec.checked_out_at and rec.checked_in_at:
                description += " (Missing check-out scan)"

            violation_list.append({
                'id': str(rec.id),
                'violation_type': v_type,
                'violation_type_display': dict(EMPLOYEE_ATTENDANCE_STATUS_CHOICES).get(rec.status, rec.status).title(),
                'date': rec.date.isoformat() if rec.date else None,
                'description': description,
                'status': rec.status,
                'checked_in_at': rec.checked_in_at.isoformat() if rec.checked_in_at else None,
                'checked_out_at': rec.checked_out_at.isoformat() if rec.checked_out_at else None,
                'user': {
                    'id': str(rec.user.id),
                    'name': getattr(rec.user, 'name', str(rec.user)),
                    'role': getattr(rec.user, 'role', 'employee'),
                },
                'branch_name': rec.branch.name if rec.branch else None,
                'timetable_slot': rec.timetable_slot.slot_code if rec.timetable_slot else None,
                'is_resolved': rec.status != 'checkout_pending',  # pending checkout is "active"
                'created_at': rec.marked_at.isoformat() if hasattr(rec, 'marked_at') and rec.marked_at else None,
            })

        # ── Append Sales Module Violations ──
        if role in ['super_admin', 'branch_manager', 'admin_senior_executive', 'admin_executive', 'sales'] or getattr(user, 'department', '') == 'sales':
            from leads.models import SalesDailyActivity
            from leads.serializers import SalesDailyActivitySerializer
            
            sales_qs = SalesDailyActivity.objects.select_related('user', 'plan').prefetch_related('photos', 'timings')
            
            if role not in ['super_admin', 'branch_manager', 'admin_senior_executive', 'admin_executive']:
                sales_qs = sales_qs.filter(user=user)
            else:
                user_id = request.GET.get('user_id')
                if user_id:
                    sales_qs = sales_qs.filter(user_id=user_id)
                date_from = request.GET.get('date_from')
                date_to = request.GET.get('date_to')
                search = request.GET.get('search')
                if date_from:
                    sales_qs = sales_qs.filter(activity_date__gte=date_from)
                if date_to:
                    sales_qs = sales_qs.filter(activity_date__lte=date_to)
                if search:
                    sales_qs = sales_qs.filter(
                        Q(user__name__icontains=search) |
                        Q(user__username__icontains=search) |
                        Q(user__email__icontains=search)
                    )

            # Fast evaluation without full serialization overhead
            sales_serializer = SalesDailyActivitySerializer(context={'request': request})
            for act in sales_qs:
                act_violations = sales_serializer.get_violations(act)
                act_end_date = act.to_date or act.activity_date
                if act_violations and act_end_date and act_end_date >= recent_notif_cutoff:
                    try:
                        notify_sales_activity_violations(act, violations=act_violations)
                    except Exception as se:
                        logger.warning(f"Sales violation notification failed for activity {act.id}: {se}")
                for i, v in enumerate(act_violations):
                    violation_list.append({
                        'id': f"sales_viol_{act.id}_{i}",
                        'violation_type': v['type'],
                        'violation_type_display': v['type'].replace('_', ' ').title(),
                        'date': act.activity_date.isoformat() if act.activity_date else None,
                        'description': f"[{act.name}] {v['description']}",
                        'status': 'sales_violation',
                        'checked_in_at': None,
                        'checked_out_at': None,
                        'user': {
                            'id': str(act.user.id),
                            'name': getattr(act.user, 'name', str(act.user)),
                            'role': getattr(act.user, 'role', 'employee'),
                        },
                        'branch_name': None,
                        'timetable_slot': None,
                        'is_resolved': False,
                        'created_at': act.created_at.isoformat() if act.created_at else None,
                    })

        # Sort combined list by date (descending)
        violation_list.sort(key=lambda x: x['date'] or '', reverse=True)

        # Use existing pagination helper if available, else return all (or paginate manually)
        page = request.GET.get('page', 1)
        page_size = request.GET.get('page_size', 20)
        try:
            page = int(page)
            page_size = int(page_size)
        except ValueError:
            page = 1
            page_size = 20

        total = len(violation_list)
        start = (page - 1) * page_size
        end = start + page_size
        paginated = violation_list[start:end]

        return Response({
            'success': True,
            'count': total,
            'page': page,
            'page_size': page_size,
            'data': paginated,
            'message': 'Employee violations retrieved successfully.'
        })


# ═══════════════════════════════════════════════════════════════════════════════
# Topper-Scoped Attendance Views (mirror existing attendance APIs for toppers)
# ═══════════════════════════════════════════════════════════════════════════════

class TopperStudentAttendanceListAPIView(StudentAttendanceListAPIView):
    """GET /api/v1/attendance/toppers/students/ — student-wise attendance summary for toppers."""
    topper_only = True


class TopperAttendanceHistoryAPIView(AttendanceHistoryAPIView):
    """GET /api/v1/attendance/toppers/history/ — attendance history for toppers."""
    topper_only = True


class TopperBatchAttendanceRegisterAPIView(BatchAttendanceRegisterAPIView):
    """GET /api/v1/attendance/toppers/batches/[<batch_id>/]register/ — batch attendance register for toppers."""
    topper_only = True


class TopperBatchWiseAttendanceAPIView(BatchWiseAttendanceAPIView):
    """GET /api/v1/attendance/toppers/batch-wise/ — batch-wise attendance summary for toppers."""
    topper_only = True
