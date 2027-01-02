import logging
import uuid
import datetime
from datetime import timedelta
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from core.utils import apply_filters, get_user_branch_ids
from core.pagination import paginate_queryset
from django.db.models import Avg, Count, F, Q, ExpressionWrapper, FloatField, Max, Min
from django.db.models.functions import Coalesce
import csv
from io import BytesIO
from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.styles import PatternFill

from .models import MarkSheet, PublishedResult, RecheckRequest, CheckerQuery
from .serializers import (
    MarkSheetSerializer, PublishedResultSerializer, TopperStudentResultSerializer,
    RecheckRequestSerializer, RecheckRequestCreateSerializer,
    RecheckRequestActionSerializer, CheckerQuerySerializer,
    CheckerQueryCreateSerializer,
)
from exams.models import Exam, CheckerToken
from exams.utils import calculate_ranks, generate_checker_token, notify
from exams.emails import send_checker_assignment_email, send_recheck_request_notification

logger = logging.getLogger(__name__)

# ── Role constants ────────────────────────────────────────────────────────────
PAPER_VIEW_ROLES = ['super_admin', 'paper_checker', 'admin_senior_executive', 'branch_manager']
PAPER_MARK_ROLES = ['super_admin', 'paper_checker']
RECHECK_ROLES = ['super_admin', 'paper_checker', 'admin_senior_executive']
CHECKER_STATUS_ROLES = ['super_admin', 'admin_senior_executive', 'branch_manager']
PUBLISH_ROLES = ['super_admin', 'admin_senior_executive', 'branch_manager']
RECHECK_REQUEST_REVIEW_ROLES = ['super_admin', 'admin_senior_executive', 'branch_manager']
QUERY_ROLES = ['super_admin', 'paper_checker', 'admin_senior_executive']


def _user_role(user):
    from core.utils import get_user_role
    return get_user_role(user)


def _is_valid_uuid(val):
    if not val:
        return False
    try:
        uuid.UUID(str(val).strip())
        return True
    except (ValueError, AttributeError):
        return False


def _percentage_comparison_summary(queryset):
    """Build percentage-only result comparisons for students, faculty and dashboards."""
    percentages = [
        round(float(value), 2)
        for value in queryset.exclude(percentage__isnull=True).values_list('percentage', flat=True)
    ]
    if not percentages:
        return {
            'present_percentage': 0,
            'highest_marks_percentage': 0,
            'lowest_marks_percentage': 0,
            'average_marks_percentage': 0,
            'pass_40_plus_percentage': 0,
            'aggregate_50_plus_percentage': 0,
            'exempt_60_plus_percentage': 0,
        }

    total = len(percentages)
    return {
        'present_percentage': 100.0,
        'highest_marks_percentage': round(max(percentages), 2),
        'lowest_marks_percentage': round(min(percentages), 2),
        'average_marks_percentage': round(sum(percentages) / total, 2),
        'pass_40_plus_percentage': round(sum(40 <= value < 50 for value in percentages) * 100.0 / total, 2),
        'aggregate_50_plus_percentage': round(sum(50 <= value < 60 for value in percentages) * 100.0 / total, 2),
        'exempt_60_plus_percentage': round(sum(value >= 60 for value in percentages) * 100.0 / total, 2),
    }


def _parse_filter_date(val):
    if not val:
        return None, None
    if isinstance(val, (datetime.date, datetime.datetime)):
        return (val.date() if isinstance(val, datetime.datetime) else val), None
    clean = str(val).strip()
    if not clean:
        return None, None
    clean = clean.split('T')[0].split(' ')[0]
    try:
        return datetime.date.fromisoformat(clean), None
    except (ValueError, TypeError):
        return None, f"Invalid date format: '{val}'. Expected YYYY-MM-DD."


def _resolve_is_topper_filter(request, topper_only=False):
    if topper_only:
        return True
    raw = request.query_params.get('is_topper')
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if val in ('true', '1', 'yes'):
        return True
    if val in ('false', '0', 'no'):
        return False
    return None


def apply_exam_filters_to_results(qs, request, topper_only=False, ignore_type_param=False):
    """
    Applies branch wise, batch wise, subject wise, mode wise, type wise,
    status wise, and date filters across PublishedResult (via exam__ relation),
    mirroring the filters on /api/v1/exams/.
    """
    org = getattr(request.user, 'organization', None)
    if org:
        qs = qs.filter(exam__branch__organization=org)

    role = _user_role(request.user)
    if role != 'super_admin' and getattr(request.user, 'is_authenticated', False):
        branch_ids = get_user_branch_ids(request.user)
        if branch_ids is not None:
            qs = qs.filter(exam__branch_id__in=branch_ids)

    # 1. Branch filter (branch_id / branch)
    branch_val = (request.query_params.get('branch_id') or request.query_params.get('branch') or '').strip()
    if branch_val:
        if _is_valid_uuid(branch_val):
            qs = qs.filter(exam__branch_id=branch_val)
        else:
            qs = qs.filter(exam__branch__name__iexact=branch_val)

    # 2. Batch filter (batch_id / batch)
    batch_val = (request.query_params.get('batch_id') or request.query_params.get('batch') or '').strip()
    if batch_val:
        if _is_valid_uuid(batch_val):
            qs = qs.filter(exam__batch_id=batch_val)
        else:
            qs = qs.filter(exam__batch__name__iexact=batch_val)

    # 3. Subject filter (subject_id / subject)
    subject_val = (request.query_params.get('subject_id') or request.query_params.get('subject') or '').strip()
    if subject_val:
        if _is_valid_uuid(subject_val):
            qs = qs.filter(exam__subject_id=subject_val)
        else:
            qs = qs.filter(exam__subject__name__iexact=subject_val)

    # 4. Faculty filter (faculty_id / faculty)
    faculty_val = (request.query_params.get('faculty_id') or request.query_params.get('faculty') or '').strip()
    if faculty_val:
        if _is_valid_uuid(faculty_val):
            qs = qs.filter(exam__faculty_id=faculty_val)
        else:
            qs = qs.filter(exam__faculty__user__name__icontains=faculty_val)

    # 5. Mode filter (exam_mode / mode)
    mode_val = (request.query_params.get('exam_mode') or request.query_params.get('mode') or '').strip()
    if mode_val:
        qs = qs.filter(exam__exam_mode__iexact=mode_val)

    # 6. Type filter (exam_type / type)
    type_raw = request.query_params.get('exam_type')
    if not type_raw and not ignore_type_param:
        type_raw = request.query_params.get('type')
    type_val = (type_raw or '').strip()
    if type_val:
        qs = qs.filter(exam__exam_type__iexact=type_val)

    # 7. Status filter (status / exam_status)
    status_val = (request.query_params.get('status') or request.query_params.get('exam_status') or '').strip()
    if status_val:
        qs = qs.filter(exam__status__iexact=status_val)

    # 8. Date filter (exact scheduled_date / date)
    date_val = (request.query_params.get('scheduled_date') or request.query_params.get('date') or '').strip()
    if date_val:
        d_obj, err = _parse_filter_date(date_val)
        if err:
            return qs, err
        qs = qs.filter(exam__scheduled_date=d_obj)

    # Date range - from (date_from / from_date / start_date / scheduled_date__gte)
    date_from = (request.query_params.get('date_from') or request.query_params.get('from_date') or request.query_params.get('start_date') or request.query_params.get('scheduled_date__gte') or '').strip()
    if date_from:
        d_obj, err = _parse_filter_date(date_from)
        if err:
            return qs, err
        qs = qs.filter(exam__scheduled_date__gte=d_obj)

    # Date range - to (date_to / to_date / end_date / scheduled_date__lte)
    date_to = (request.query_params.get('date_to') or request.query_params.get('to_date') or request.query_params.get('end_date') or request.query_params.get('scheduled_date__lte') or '').strip()
    if date_to:
        d_obj, err = _parse_filter_date(date_to)
        if err:
            return qs, err
        qs = qs.filter(exam__scheduled_date__lte=d_obj)

    # 9. Exam filter (exam_id / exam)
    exam_val = (request.query_params.get('exam_id') or request.query_params.get('exam') or '').strip()
    if exam_val:
        if _is_valid_uuid(exam_val):
            qs = qs.filter(exam_id=exam_val)
        else:
            qs = qs.filter(exam__title__icontains=exam_val)

    # 10. Student & Topper filters
    student_val = (request.query_params.get('student_id') or '').strip()
    if student_val and _is_valid_uuid(student_val):
        qs = qs.filter(student_id=student_val)

    is_topper_filter = _resolve_is_topper_filter(request, topper_only=topper_only)
    if is_topper_filter is not None:
        qs = qs.filter(student__is_topper=is_topper_filter)

    # 11. Search filter (exam title, subject name, student name, admission number)
    search_val = (request.query_params.get('search') or '').strip()
    if search_val:
        qs = qs.filter(
            Q(exam__title__icontains=search_val)
            | Q(exam__subject__name__icontains=search_val)
            | Q(student__first_name__icontains=search_val)
            | Q(student__surname__icontains=search_val)
            | Q(student__admission_number__icontains=search_val)
        )

    return qs, None


def apply_exam_filters_to_exams(qs, request):
    """
    Applies branch wise, batch wise, subject wise, mode wise, type wise,
    status wise, and date filters directly on Exam queryset,
    mirroring the filters on /api/v1/exams/.
    """
    org = getattr(request.user, 'organization', None)
    if org:
        qs = qs.filter(branch__organization=org)

    role = _user_role(request.user)
    if role != 'super_admin' and getattr(request.user, 'is_authenticated', False):
        branch_ids = get_user_branch_ids(request.user)
        if branch_ids is not None:
            qs = qs.filter(branch_id__in=branch_ids)

    # 1. Branch filter (branch_id / branch)
    branch_val = (request.query_params.get('branch_id') or request.query_params.get('branch') or '').strip()
    if branch_val:
        if _is_valid_uuid(branch_val):
            qs = qs.filter(branch_id=branch_val)
        else:
            qs = qs.filter(branch__name__iexact=branch_val)

    # 2. Batch filter (batch_id / batch)
    batch_val = (request.query_params.get('batch_id') or request.query_params.get('batch') or '').strip()
    if batch_val:
        if _is_valid_uuid(batch_val):
            qs = qs.filter(batch_id=batch_val)
        else:
            qs = qs.filter(batch__name__iexact=batch_val)

    # 3. Subject filter (subject_id / subject)
    subject_val = (request.query_params.get('subject_id') or request.query_params.get('subject') or '').strip()
    if subject_val:
        if _is_valid_uuid(subject_val):
            qs = qs.filter(subject_id=subject_val)
        else:
            qs = qs.filter(subject__name__iexact=subject_val)

    # 4. Faculty filter (faculty_id / faculty)
    faculty_val = (request.query_params.get('faculty_id') or request.query_params.get('faculty') or '').strip()
    if faculty_val:
        if _is_valid_uuid(faculty_val):
            qs = qs.filter(faculty_id=faculty_val)
        else:
            qs = qs.filter(faculty__user__name__icontains=faculty_val)

    # 5. Mode filter (exam_mode / mode)
    mode_val = (request.query_params.get('exam_mode') or request.query_params.get('mode') or '').strip()
    if mode_val:
        qs = qs.filter(exam_mode__iexact=mode_val)

    # 6. Type filter (exam_type / type)
    type_val = (request.query_params.get('exam_type') or request.query_params.get('type') or '').strip()
    if type_val:
        qs = qs.filter(exam_type__iexact=type_val)

    # 7. Status filter (status / exam_status)
    status_val = (request.query_params.get('status') or request.query_params.get('exam_status') or '').strip()
    if status_val:
        qs = qs.filter(status__iexact=status_val)

    # 8. Date filter (exact scheduled_date / date)
    date_val = (request.query_params.get('scheduled_date') or request.query_params.get('date') or '').strip()
    if date_val:
        d_obj, err = _parse_filter_date(date_val)
        if err:
            return qs, err
        qs = qs.filter(scheduled_date=d_obj)

    # Date range - from (date_from / from_date / start_date / scheduled_date__gte)
    date_from = (request.query_params.get('date_from') or request.query_params.get('from_date') or request.query_params.get('start_date') or request.query_params.get('scheduled_date__gte') or '').strip()
    if date_from:
        d_obj, err = _parse_filter_date(date_from)
        if err:
            return qs, err
        qs = qs.filter(scheduled_date__gte=d_obj)

    # Date range - to (date_to / to_date / end_date / scheduled_date__lte)
    date_to = (request.query_params.get('date_to') or request.query_params.get('to_date') or request.query_params.get('end_date') or request.query_params.get('scheduled_date__lte') or '').strip()
    if date_to:
        d_obj, err = _parse_filter_date(date_to)
        if err:
            return qs, err
        qs = qs.filter(scheduled_date__lte=d_obj)

    # 9. Exam filter (exam_id / exam)
    exam_val = (request.query_params.get('exam_id') or request.query_params.get('exam') or '').strip()
    if exam_val:
        if _is_valid_uuid(exam_val):
            qs = qs.filter(id=exam_val)
        else:
            qs = qs.filter(title__icontains=exam_val)

    # 10. Search filter (exam title or subject name)
    search_val = (request.query_params.get('search') or '').strip()
    if search_val:
        qs = qs.filter(Q(title__icontains=search_val) | Q(subject__name__icontains=search_val))

    return qs, None


def build_exam_export_workbook(rows):
    """Build Excel workbook for exam results. Ensures all datetimes are timezone-naive
    as Excel/openpyxl does not support tzinfo (raises TypeError)."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Results'
    headers = [
        'Student Name', 'Roll Number', 'Marks Obtained', 'Total Marks',
        'Percentage', 'Rank', 'Is Pass', 'Published At', 'Exam Title'
    ]
    sheet.append(headers)

    red_fill = PatternFill(fill_type='solid', fgColor='FFC7CE')
    green_fill = PatternFill(fill_type='solid', fgColor='C6EFCE')

    highest_percentage = None
    for row in rows:
        percentage_value = row[4]
        try:
            numeric_percentage = float(percentage_value) if percentage_value is not None else None
        except (TypeError, ValueError):
            numeric_percentage = None
        if numeric_percentage is not None and (highest_percentage is None or numeric_percentage > highest_percentage):
            highest_percentage = numeric_percentage

    for row_index, row in enumerate(rows, start=2):
        # Ensure any datetime in row is naive (remove tzinfo) for Excel compatibility
        clean_row = []
        for cell in row:
            if hasattr(cell, 'tzinfo') and cell.tzinfo is not None and hasattr(cell, 'replace'):
                clean_row.append(cell.replace(tzinfo=None))
            else:
                clean_row.append(cell)
        sheet.append(clean_row)

        marks_obtained = row[2]
        percentage_value = row[4]
        is_absent = row[9] if len(row) > 9 else False
        try:
            numeric_percentage = float(percentage_value) if percentage_value is not None else None
        except (TypeError, ValueError):
            numeric_percentage = None

        if is_absent:
            sheet.cell(row=row_index, column=3).value = 'AB'
            sheet.cell(row=row_index, column=3).fill = red_fill
        else:
            sheet.cell(row=row_index, column=3).value = marks_obtained
            if numeric_percentage is not None:
                if numeric_percentage < 40:
                    sheet.cell(row=row_index, column=3).fill = red_fill
                elif highest_percentage is not None and numeric_percentage == highest_percentage:
                    sheet.cell(row=row_index, column=3).fill = green_fill

    for column in sheet.columns:
        non_empty_values = [cell.value for cell in column if cell.value is not None]
        if non_empty_values:
            max_length = max(len(str(value)) for value in non_empty_values)
            sheet.column_dimensions[column[0].column_letter].width = min(max_length + 2, 40)

    return workbook


# ═══════════════════════════════════════════════════════════════════════════════
# 1. GET  /api/v1/exams/{id}/papers/
# ═══════════════════════════════════════════════════════════════════════════════

class PaperView(APIView):
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_submitted', 'is_pass', 'is_rechecked']
    search_fields = ['student__user__name', 'paper_checker__name']
    ordering_fields = '__all__'

    def get(self, request, exam_id):
        role = _user_role(request.user)
        if role not in PAPER_VIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = MarkSheet.objects.filter(
            exam_id=exam_id, exam__is_deleted=False
        ).select_related('student__user', 'paper_checker', 'exam__batch', 'exam__subject').prefetch_related('queries')
        if getattr(request.user, 'organization', None):
            qs = qs.filter(exam__branch__organization=request.user.organization)
        if role == 'paper_checker':
            qs = qs.filter(paper_checker=request.user)

        qs = apply_filters(self, request, qs)

        # Compute exam attendance percentage
        exam_att_pct = None
        try:
            from exams.models import Exam as ExamModel
            from students.models import Student
            exam_obj = ExamModel.objects.filter(is_deleted=False).get(id=exam_id)
            if exam_obj.batch_id and exam_obj.status not in ('draft', 'scheduled'):
                total_enrolled = Student.objects.filter(
                    batch_id=exam_obj.batch_id, status='active'
                ).count()
                if total_enrolled > 0:
                    total_attended = MarkSheet.objects.filter(
                        exam_id=exam_id, exam__is_deleted=False, is_absent=False
                    ).count()
                    exam_att_pct = round(total_attended / total_enrolled * 100, 2)
        except Exception:
            pass

        return Response({
            'success': True, 'count': qs.count(),
            'exam_attendance_percentage': exam_att_pct,
            'data': MarkSheetSerializer(qs, many=True).data,
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 2. POST  /api/v1/exams/{id}/papers/{marksheet_id}/marks/
# ═══════════════════════════════════════════════════════════════════════════════

class PaperMarksView(APIView):
    # permission_classes = [IsAuthenticated]

    def _get_marksheet(self, request, exam_id, marksheet_id):
        role = _user_role(request.user)
        if role not in PAPER_MARK_ROLES:
            return None, Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = MarkSheet.objects.filter(exam__is_deleted=False).prefetch_related('queries')
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            ms = qs.get(id=marksheet_id, exam_id=exam_id)
        except MarkSheet.DoesNotExist:
            return None, Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if ms.paper_checker != request.user and role != 'super_admin':
            return None, Response({'success': False, 'message': 'Not assigned to you.'}, status=status.HTTP_403_FORBIDDEN)
        # Respect open checker queries for permissions (prevents modification while payroll-excluded)
        if any(q.status == 'open' for q in ms.queries.all()) and role not in ['super_admin', 'admin_senior_executive']:
            return None, Response({
                'success': False,
                'message': 'This marksheet has an open query. Please resolve the query first.',
                'has_open_query': True
            }, status=status.HTTP_403_FORBIDDEN)
        return ms, None

    def get(self, request, exam_id, marksheet_id):
        """GET — return the marksheet with exam questions list so the paper checker
        can see each question's max marks and fill obtained marks.
        Response includes:
          - marksheet data (existing marks, remarks, question_marks saved so far)
          - exam_questions: [{question_no, question_text (if online), max_marks}]
          - no_of_questions: from selected paper or question count
        """
        ms, err = self._get_marksheet(request, exam_id, marksheet_id)
        if err:
            return err
        return Response({
            'success': True,
            'data': MarkSheetSerializer(ms, context={'request': request}).data
        })

    def post(self, request, exam_id, marksheet_id):
        """POST — submit or update marks on a marksheet. Delegates to PUT for unified logic."""
        return self.put(request, exam_id, marksheet_id)

    def put(self, request, exam_id, marksheet_id):
        """PUT — re-submit / update marks on a marksheet (e.g. after recheck).
        Accepts either:
          - `marks_obtained` directly (total marks as a number), OR
          - `question_marks`: list of {question_no, max_marks, obtained_marks}
            in which case marks_obtained is auto-computed as sum of obtained_marks.
        Also accepts optional `remarks` / `notes`.
        If part of recheck flow, updates RecheckRequest to 'completed', saves checker_notes,
        ensuring the paper is added back to the (new) checker's payroll count.
        """
        ms, err = self._get_marksheet(request, exam_id, marksheet_id)
        if err:
            return err

        question_marks = request.data.get('question_marks')
        marks = request.data.get('marks_obtained')

        # If per-question marks are provided, compute total from them
        if question_marks is not None:
            if not isinstance(question_marks, list):
                return Response(
                    {'success': False, 'message': '`question_marks` must be a list of {question_no, obtained_marks}.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            try:
                marks = sum(float(q.get('obtained_marks', 0) or 0) for q in question_marks)
            except (TypeError, ValueError):
                return Response(
                    {'success': False, 'message': 'Each item in `question_marks` must have a numeric `obtained_marks`.'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            ms.question_marks = question_marks

        if marks is None or float(marks) < 0 or float(marks) > ms.exam.total_marks:
            return Response({'success': False, 'message': 'Invalid marks.'}, status=status.HTTP_400_BAD_REQUEST)

        ms.marks_obtained = marks
        ms.remarks = request.data.get('remarks', '')
        ms.checked_at = timezone.now()
        ms.is_submitted = True
        ms.is_pass = float(marks) >= ms.exam.pass_marks
        ms.save()

        # Handle recheck flow: mark as completed, save notes (fulfills "checker updates ... add notes and resubmits")
        rechecks = RecheckRequest.objects.filter(
            marksheet=ms,
            status__in=['approval_pending', 'approved']
        )
        if rechecks.exists():
            rr = rechecks.latest('created_at')
            rr.status = 'completed'
            rr.checker_notes = request.data.get('notes') or request.data.get('remarks', '')
            rr.save()
            ms.is_rechecked = True
            ms.save(update_fields=['is_rechecked'])

        # Update published result if exists
        try:
            pr = PublishedResult.objects.filter(exam__is_deleted=False).get(
                exam_id=exam_id, student=ms.student
            )
            pr.marks_obtained = marks
            pr.percentage = round((float(marks) / ms.exam.total_marks) * 100, 2) if ms.exam.total_marks else 0
            pr.is_pass = ms.is_pass
            pr.save(update_fields=['marks_obtained', 'percentage', 'is_pass'])
        except PublishedResult.DoesNotExist:
            pass

        return Response({
            'success': True, 
            'message': 'Marks updated. Recheck completed if applicable.',
            'data': MarkSheetSerializer(ms, context={'request': request}).data
        })

    def delete(self, request, exam_id, marksheet_id):
        """DELETE — remove a marksheet."""
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = MarkSheet.objects.filter(exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            ms = qs.get(id=marksheet_id, exam_id=exam_id)
        except MarkSheet.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        ms.delete()
        return Response({'success': True, 'message': 'Marksheet deleted.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. POST  /api/v1/exams/{id}/papers/{marksheet_id}/recheck/
# ═══════════════════════════════════════════════════════════════════════════════

class PaperRecheckView(APIView):
    # permission_classes = [IsAuthenticated]

    def post(self, request, exam_id, marksheet_id):
        role = _user_role(request.user)
        if role not in RECHECK_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = MarkSheet.objects.filter(exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            ms = qs.get(id=marksheet_id, exam_id=exam_id)
        except MarkSheet.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        new_cid = request.data.get('new_checker_id')
        if not new_cid:
            return Response({'success': False, 'message': 'new_checker_id required.'}, status=status.HTTP_400_BAD_REQUEST)

        ms.is_rechecked = True
        ms.recheck_request_at = timezone.now()
        ms.paper_checker_id = new_cid
        ms.is_submitted = False
        ms.save()

        generate_checker_token(ms)
        send_checker_assignment_email(ms)

        return Response({'success': True, 'message': 'Recheck requested and reassigned.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 4. GET  /api/v1/exams/{id}/checker-status/
# ═══════════════════════════════════════════════════════════════════════════════

class CheckerStatusView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request, exam_id):
        role = _user_role(request.user)
        if role not in CHECKER_STATUS_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        sheets = MarkSheet.objects.filter(
            exam_id=exam_id, exam__is_deleted=False
        ).select_related('paper_checker')
        if getattr(request.user, 'organization', None):
            sheets = sheets.filter(exam__branch__organization=request.user.organization)
        total = sheets.count()
        submitted = sheets.filter(is_submitted=True).count()
        unassigned = sheets.filter(paper_checker__isnull=True).count()

        checkers = sheets.values('paper_checker__id', 'paper_checker__name').annotate(
            assigned_count=Count('id'),
            submitted_count=Count('id', filter=Q(is_submitted=True)),
            pending_count=Count('id', filter=Q(is_submitted=False)),
            last_activity=Max('checked_at'),
        )

        res_checkers = [{
            'checker_id': c['paper_checker__id'],
            'checker_name': c['paper_checker__name'],
            'assigned_count': c['assigned_count'],
            'submitted_count': c['submitted_count'],
            'pending_count': c['pending_count'],
            'last_activity': c['last_activity'],
        } for c in checkers if c['paper_checker__id']]

        return Response({
            'success': True,
            'data': {
                'total_papers': total, 'submitted': submitted,
                'approval_pending': total - submitted, 'overdue': 0,
                'unassigned': unassigned,
                'checkers': res_checkers,
            },
        })


class CheckerCollectPapersView(APIView):
    """
    POST /api/v1/exams/{exam_id}/checker-collect/
    Allows the paper checker to mark that they have collected the physical papers for the exam.
    This sets is_collected=True on all their assigned marksheets for the exam, stopping the collection reminders.
    """
    # permission_classes = [IsAuthenticated]

    def post(self, request, exam_id):
        from .models import MarkSheet, SubmissionReminderLog
        marksheets = MarkSheet.objects.filter(exam_id=exam_id, paper_checker=request.user)
        if not marksheets.exists():
            return Response({'detail': 'No papers assigned to you for this exam.'}, status=status.HTTP_404_NOT_FOUND)

        # Mark all as collected
        marksheets.update(is_collected=True)

        # Reset reminder counts so they get a fresh 7 days for the submission reminder!
        SubmissionReminderLog.objects.filter(marksheet__in=marksheets).update(reminder_count=0)

        return Response({'detail': 'Papers marked as collected successfully.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 5. POST  /api/v1/checker-portal/submit/  (EXEMPT from auth)
# ═══════════════════════════════════════════════════════════════════════════════

class CheckerPortalSubmitView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        token_str = request.query_params.get('token')
        if not token_str:
            return Response({'success': False, 'message': 'Token required.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            token = CheckerToken.objects.filter(
                token=token_str, marksheet__exam__is_deleted=False
            ).select_related('marksheet__exam').get()
        except CheckerToken.DoesNotExist:
            return Response({'success': False, 'message': 'Invalid token.'}, status=status.HTTP_403_FORBIDDEN)

        if token.is_used or timezone.now() > token.expires_at:
            return Response({'success': False, 'message': 'Token expired or used.'}, status=status.HTTP_403_FORBIDDEN)

        ms = token.marksheet
        marks = request.data.get('marks_obtained')
        if marks is None or float(marks) < 0 or float(marks) > ms.exam.total_marks:
            return Response({'success': False, 'message': 'Invalid marks.'}, status=status.HTTP_400_BAD_REQUEST)

        ms.marks_obtained = marks
        ms.remarks = request.data.get('remarks', '')
        ms.checked_at = timezone.now()
        ms.is_submitted = True
        ms.is_pass = float(marks) >= ms.exam.pass_marks
        ms.save()

        token.is_used = True
        token.save()

        return Response({'success': True, 'message': 'Marks submitted successfully.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 6. POST  /api/v1/exams/{id}/results/publish/
# ═══════════════════════════════════════════════════════════════════════════════

class PublishResultView(APIView):
    # permission_classes = [IsAuthenticated]

    def post(self, request, exam_id):
        role = _user_role(request.user)
        if role not in PUBLISH_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = Exam.objects.filter(is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            exam = qs.get(id=exam_id)
        except Exam.DoesNotExist:
            return Response({'success': False, 'message': 'Exam not found.'}, status=status.HTTP_404_NOT_FOUND)

        if exam.status == 'results_published':
            return Response({'success': False, 'message': 'Already published.'}, status=status.HTTP_400_BAD_REQUEST)

        if MarkSheet.objects.filter(exam=exam, exam__is_deleted=False, is_submitted=False).exists():
            return Response({'success': False, 'message': 'Not all marksheets submitted.'}, status=status.HTTP_400_BAD_REQUEST)

        sheets = MarkSheet.objects.filter(exam=exam, exam__is_deleted=False)
        pubs = []
        for ms in sheets:
            if not PublishedResult.objects.filter(exam=exam, student=ms.student).exists():
                pct = round((float(ms.marks_obtained) / exam.total_marks) * 100, 2) if exam.total_marks else 0
                pubs.append(PublishedResult(
                    exam=exam, student=ms.student, marks_obtained=ms.marks_obtained,
                    total_marks=exam.total_marks, percentage=pct, is_pass=ms.is_pass,
                    published_by=request.user,
                ))
        if pubs:
            created_pubs = PublishedResult.objects.bulk_create(pubs)
            from results.utils import notify_students_and_parents_of_exam_result
            notify_students_and_parents_of_exam_result(created_pubs)

        calculate_ranks(exam_id)

        exam.status = 'results_published'
        exam.save()

        top = PublishedResult.objects.filter(exam=exam, rank=1).first()
        top_name = ''
        if top:
            try:
                top_name = top.student.user.name
            except Exception:
                pass

        return Response({
            'success': True, 'message': 'Results published.',
            'data': {'student_count': sheets.count(), 'top_scorer': top_name},
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 7. GET  /api/v1/exams/{id}/results/
# ═══════════════════════════════════════════════════════════════════════════════

class ResultView(APIView):
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_pass']
    search_fields = ['student__user__name']
    ordering_fields = '__all__'
    topper_only = False

    def get(self, request, exam_id):
        role = _user_role(request.user)
        qs = PublishedResult.objects.filter(
            exam_id=exam_id, exam__is_deleted=False
        ).select_related('student__user')
        if getattr(request.user, 'organization', None):
            qs = qs.filter(exam__branch__organization=request.user.organization)

        if role == 'student':
            qs = qs.filter(student__user=request.user)
        elif role == 'parents':
            # Use ParentLink as source of truth (consistent with dashboard, attendance, fees)
            from students.models import ParentLink
            linked_student_ids = ParentLink.objects.filter(
                parent=request.user
            ).values_list('student_id', flat=True)
            qs = qs.filter(student_id__in=linked_student_ids)

        is_topper_filter = _resolve_is_topper_filter(request, topper_only=self.topper_only)
        if is_topper_filter is not None:
            qs = qs.filter(student__is_topper=is_topper_filter)

        qs = apply_filters(self, request, qs)

        # Compute exam attendance percentage
        exam_att_pct = None
        try:
            exam_obj = Exam.objects.filter(is_deleted=False).get(id=exam_id)
            if exam_obj.batch_id and exam_obj.status not in ('draft', 'scheduled'):
                from students.models import Student
                enrolled_qs = Student.objects.filter(
                    batch_id=exam_obj.batch_id, status='active'
                )
                attended_qs = MarkSheet.objects.filter(
                    exam_id=exam_id, exam__is_deleted=False, is_absent=False
                )
                if is_topper_filter is not None:
                    enrolled_qs = enrolled_qs.filter(is_topper=is_topper_filter)
                    attended_qs = attended_qs.filter(student__is_topper=is_topper_filter)
                total_enrolled = enrolled_qs.count()
                if total_enrolled > 0:
                    total_attended = attended_qs.count()
                    exam_att_pct = round(total_attended / total_enrolled * 100, 2)
        except Exception:
            pass

        return Response({
            'success': True, 'count': qs.count(),
            'exam_attendance_percentage': exam_att_pct,
            'percentage_comparison': _percentage_comparison_summary(
                qs
            ),
            'data': PublishedResultSerializer(qs, many=True).data,
        })


class ResultDeleteView(APIView):
    """DELETE /api/v1/exams/{exam_id}/results/{result_id}/ — unpublish a result."""
    # permission_classes = [IsAuthenticated]

    def delete(self, request, exam_id, result_id):
        role = _user_role(request.user)
        if role not in PUBLISH_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = PublishedResult.objects.filter(exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            pr = qs.get(id=result_id, exam_id=exam_id)
        except PublishedResult.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        pr.delete()
        return Response({'success': True, 'message': 'Result deleted.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 8. POST  /api/v1/exams/{id}/results/recheck-request/   (v2 NEW — FRD §4.6.2)
#    GET   /api/v1/exams/{id}/recheck-requests/
#    PATCH /api/v1/exams/{id}/recheck-requests/{request_id}/
# ═══════════════════════════════════════════════════════════════════════════════

class StudentRecheckRequestView(APIView):
    """Student raises a recheck request with reason + optional marksheet upload (per user query).
    Requires Exam.answer_key to be uploaded first. Supports bulk via separate endpoint.
    """
    # permission_classes = [IsAuthenticated]

    def get(self, request, exam_id):
        if _user_role(request.user) != 'student':
            return Response({'success': False, 'message': 'Only students can view their recheck requests.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            from students.models import Student
            student = Student.objects.filter(user=request.user).order_by('-created_at').first()
            if not student:
                raise Student.DoesNotExist
        except Exception:
            return Response({'success': False, 'message': 'Student profile not found.'}, status=status.HTTP_404_NOT_FOUND)

        rechecks = RecheckRequest.objects.filter(
            marksheet__exam_id=exam_id,
            marksheet__exam__is_deleted=False,
            requested_by=student
        ).select_related('marksheet')
        
        data = RecheckRequestSerializer(rechecks, many=True).data
        # Do not show paper checker info to the student
        for item in data:
            item.pop('new_checker', None)
            item.pop('new_checker_name', None)
            
        return Response({
            'success': True,
            'count': len(data),
            'data': data
        })

    def post(self, request, exam_id):
        if _user_role(request.user) != 'student':
            return Response({'success': False, 'message': 'Only students can request recheck.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            from students.models import Student
            student = Student.objects.filter(user=request.user).order_by('-created_at').first()
            if not student:
                raise Student.DoesNotExist
        except Exception:
            return Response({'success': False, 'message': 'Student profile not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Must have PublishedResult
        pr_qs = PublishedResult.objects.filter(
            exam_id=exam_id, exam__is_deleted=False, student=student
        )
        if getattr(request.user, 'organization', None):
            pr_qs = pr_qs.filter(exam__branch__organization=request.user.organization)
        if not pr_qs.exists():
            return Response({'success': False, 'message': 'Results not published yet. Cannot request recheck.'}, status=status.HTTP_400_BAD_REQUEST)

        # NEW: Answer key must be uploaded or distributed
        try:
            exam = Exam.objects.filter(is_deleted=False).get(id=exam_id)
            has_answer_key = bool(exam.answer_key) or exam.answer_key_logs.exists()
            if not has_answer_key:
                return Response({'success': False, 'message': 'Answer key has not been uploaded or distributed yet. Recheck not allowed.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exam.DoesNotExist:
            return Response({'success': False, 'message': 'Exam not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Get marksheet
        try:
            qs = MarkSheet.objects.filter(exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            ms = qs.get(exam_id=exam_id, student=student)
        except MarkSheet.DoesNotExist:
            return Response({'success': False, 'message': 'MarkSheet not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Check no pending/approved recheck already exists
        if RecheckRequest.objects.filter(marksheet=ms, status__in=['approval_pending', 'approved']).exists():
            return Response({'success': False, 'message': 'A recheck request is already pending or approved.'}, status=status.HTTP_409_CONFLICT)

        # Support file upload (multipart/form-data)
        serializer_data = request.data.copy()
        uploaded_file = request.FILES.get('uploaded_marksheet')
        if uploaded_file:
            serializer_data['uploaded_marksheet'] = uploaded_file

        ser = RecheckRequestCreateSerializer(data=serializer_data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        rr = RecheckRequest.objects.create(
            marksheet=ms,
            requested_by=student,
            reason=ser.validated_data.get('reason', ''),
            uploaded_marksheet=ser.validated_data.get('uploaded_marksheet'),
            status='approval_pending',
        )

        # Notify ASE
        send_recheck_request_notification(rr)

        return Response({
            'recheck_requested': True, 'status': 'approval_pending',
            'message': 'Your recheck request has been submitted for review.',
            'upload_provided': bool(rr.uploaded_marksheet),
        }, status=status.HTTP_201_CREATED)


        # ser = RecheckRequestActionSerializer(data=request.data)
        # if not ser.is_valid():
        #     return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        # action = ser.validated_data['action']
        # ms = rr.marksheet

        # if action == 'approve':
        #     new_checker_id = ser.validated_data['new_checker_id']
        #     rr.status = 'approved'
        #     rr.reviewed_by = request.user
        #     rr.reviewed_at = timezone.now()
        #     rr.new_checker_id = new_checker_id
        #     rr.save()

        #     ms.is_rechecked = True
        #     ms.recheck_request_at = timezone.now()
        #     ms.paper_checker_id = new_checker_id
        #     ms.is_submitted = False
        #     ms.save()

        #     generate_checker_token(ms)
        #     send_checker_assignment_email(ms)

        #     return Response({'success': True, 'message': 'Recheck approved and reassigned to new checker.'})

        # else:  # reject
        #     rr.status = 'rejected'
        #     rr.reviewed_by = request.user
        #     rr.reviewed_at = timezone.now()
        #     rr.save()

        #     # Stub: notify student of rejection
        #     ms = qs.get(id=marksheet_id, exam_id=exam_id)
        # except MarkSheet.DoesNotExist:
        #     return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        # if ms.is_submitted:
        #     return Response({'success': False, 'message': 'Marks already submitted; cannot mark as absent.'}, status=status.HTTP_400_BAD_REQUEST)

        # ms.is_absent = True
        # ms.marks_obtained = 0
        # ms.is_pass = False
        # ms.is_submitted = True
        # ms.remarks = 'Absent'
        # ms.checked_at = timezone.now()
        # ms.save()

        # return Response({'success': True, 'message': 'Student marked as absent.'}, status=status.HTTP_200_OK)


class MarkAllAbsentView(APIView):
    """
    Automatically marks all students who have NO ExamSession record for an exam as absent.
    Should be called after the exam ends.
    """
    # permission_classes = [IsAuthenticated]
    ALLOWED_ROLES = ['super_admin', 'admin_senior_executive', 'branch_manager']

    def post(self, request, exam_id):
        role = _user_role(request.user)
        if role not in self.ALLOWED_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = Exam.objects.filter(is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            exam = qs.get(id=exam_id)
        except Exam.DoesNotExist:
            return Response({'success': False, 'message': 'Exam not found.'}, status=status.HTTP_404_NOT_FOUND)

        from exams.models import ExamSession

        # Get all students who started an exam session
        attended_student_ids = set(
            ExamSession.objects.filter(exam=exam, is_submitted=True)
            .values_list('student_id', flat=True)
        )

        # Mark absent all marksheets for students without a completed session
        marksheets = MarkSheet.objects.filter(exam=exam, exam__is_deleted=False, is_submitted=False)
        absent_count = 0
        for ms in marksheets:
            if ms.student_id not in attended_student_ids:
                ms.is_absent = True
                ms.marks_obtained = 0
                ms.is_pass = False
                ms.is_submitted = True
                ms.remarks = 'Absent'
                ms.checked_at = timezone.now()
                ms.save()
                absent_count += 1

        return Response({
            'success': True,
            'message': f'{absent_count} students marked as absent.',
            'absent_count': absent_count,
        }, status=status.HTTP_200_OK)


class BulkRecheckRequestView(APIView):
    """
    NEW: Bulk recheck option for a batch (per user query).
    Creates recheck requests for all students in the exam's batch (if results published).
    Requires answer_key to be uploaded on the Exam first.
    Only ASE/super_admin.
    """
    # permission_classes = [IsAuthenticated]

    def post(self, request, exam_id):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            exam = Exam.objects.filter(is_deleted=False).get(id=exam_id)
            has_answer_key = bool(getattr(exam, 'answer_key', None)) or exam.answer_key_logs.exists()
            if not has_answer_key:
                return Response({'success': False, 'message': 'Answer key must be uploaded or distributed first for rechecks.'}, status=status.HTTP_400_BAD_REQUEST)
            if not exam.batch:
                return Response({'success': False, 'message': 'Exam has no associated batch for bulk operation.'}, status=status.HTTP_400_BAD_REQUEST)
        except Exam.DoesNotExist:
            return Response({'success': False, 'message': 'Exam not found.'}, status=status.HTTP_404_NOT_FOUND)

        reason = request.data.get('reason', 'Bulk recheck requested for entire batch.')
        from students.models import Student
        # Assume Batch has related students; adjust if Student has batch FK
        students = Student.objects.filter(
            batch=exam.batch,
            user__organization=exam.branch.organization if hasattr(exam.branch, 'organization') else None
        ) if hasattr(Student, 'batch') else []

        created_count = 0
        for student in students:
            try:
                ms = MarkSheet.objects.filter(exam__is_deleted=False).get(exam=exam, student=student)
                if not RecheckRequest.objects.filter(
                    marksheet=ms, marksheet__exam__is_deleted=False, status__in=['approval_pending', 'approved']
                ).exists() and PublishedResult.objects.filter(exam=exam, exam__is_deleted=False, student=student).exists():
                    RecheckRequest.objects.create(
                        marksheet=ms,
                        requested_by=student,
                        reason=reason,
                        status='approval_pending',
                    )
                    created_count += 1
            except (MarkSheet.DoesNotExist, AttributeError):
                continue

        # Notify ASE about bulk
        logger.info(f'Bulk recheck created {created_count} requests for exam {exam_id}')

        return Response({
            'success': True,
            'message': f'Bulk recheck initiated for batch. {created_count} requests created.',
            'count': created_count,
        }, status=status.HTTP_201_CREATED)


# ═══════════════════════════════════════════════════════════════════════════════
# 11. Paper Checker Query Option (NEW FRD)
# POST  /api/v1/exams/{exam_id}/papers/{marksheet_id}/query/   — raise query (paper_checker)
# PATCH /api/v1/exams/{exam_id}/queries/{query_id}/resolve/     — resolve query (admin/ASE)
# If query raised after recheck (ms.is_rechecked=True), payroll excludes the paper
# from count until query.status == 'resolved'. See CheckerQuery model + updated
# compute_payslip_for_user().
# ═══════════════════════════════════════════════════════════════════════════════

class PaperCheckerQueryView(APIView):
    """Handles raising and resolving paper checker queries.
    Queries prevent payroll payment until completed/resolved.
    """
    # permission_classes = [IsAuthenticated]

    def post(self, request, exam_id, marksheet_id=None):
        """Paper checker raises a query on a marksheet (e.g. answer key missing).
        URL: /exams/{exam_id}/papers/{marksheet_id}/query/
        """
        role = _user_role(request.user)
        if role not in QUERY_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        marksheet_id = marksheet_id or request.data.get('marksheet_id')
        try:
            qs = MarkSheet.objects.filter(exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            ms = qs.get(id=marksheet_id, exam_id=exam_id)
        except MarkSheet.DoesNotExist:
            return Response({'success': False, 'message': 'MarkSheet not found.'}, status=status.HTTP_404_NOT_FOUND)

        if ms.paper_checker != request.user and role != 'super_admin':
            return Response({'success': False, 'message': 'Not assigned to you.'}, status=status.HTTP_403_FORBIDDEN)

        # Enforce after recheck start per requirement
        # if not getattr(ms, 'is_rechecked', False) and role == 'paper_checker':
        #     return Response({
        #         'success': False,
        #         'message': 'Queries typically raised after recheck starts. Use marks submission instead.'
        #     }, status=status.HTTP_400_BAD_REQUEST)

        ser = CheckerQueryCreateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        query = CheckerQuery.objects.create(
            marksheet=ms,
            raised_by=request.user,
            query_type=ser.validated_data['query_type'],
            description=ser.validated_data.get('description', ''),
            evidence=ser.validated_data.get('evidence'),
            status='open',
        )

        # Mark as not submitted until resolved (affects payroll immediately)
        if not ms.is_submitted:
            ms.is_submitted = False
            ms.save(update_fields=['is_submitted'])

        logger.info(f"Checker query raised by {request.user} on marksheet {marksheet_id}: {query.query_type}")

        return Response({
            'success': True,
            'message': 'Query raised. This paper will not count toward payment until resolved.',
            'data': CheckerQuerySerializer(query).data
        }, status=status.HTTP_201_CREATED)

    def patch(self, request, exam_id, query_id=None):
        """Admin/ASE resolves a query. 
        URL: /exams/{exam_id}/queries/{query_id}/resolve/
        Sets status=resolved; payment cut only lifted when completed.
        """
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive']:
            return Response({'success': False, 'message': 'Only admins can resolve queries.'}, status=status.HTTP_403_FORBIDDEN)

        query_id = query_id or request.data.get('query_id')
        try:
            q_qs = CheckerQuery.objects.select_related('marksheet').filter(marksheet__exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                q_qs = q_qs.filter(marksheet__exam__branch__organization=request.user.organization)
            query_obj = q_qs.get(id=query_id, marksheet__exam_id=exam_id)
        except (CheckerQuery.DoesNotExist, ValueError):
            return Response({'success': False, 'message': 'Query not found.'}, status=status.HTTP_404_NOT_FOUND)

        if query_obj.status != 'open':
            return Response({'success': False, 'message': 'Query already resolved.'}, status=status.HTTP_400_BAD_REQUEST)

        query_obj.status = 'resolved'
        query_obj.resolved_by = request.user
        query_obj.resolved_at = timezone.now()
        query_obj.save()

        # Optionally allow marks update on resolve (triggers submission for payroll)
        ms = query_obj.marksheet
        if 'marks_obtained' in request.data:
            marks = request.data.get('marks_obtained')
            if marks is not None:
                ms.marks_obtained = marks
                ms.remarks = request.data.get('remarks', ms.remarks or 'Query resolved with marks')
                ms.checked_at = timezone.now()
                ms.is_submitted = True
                ms.is_pass = float(marks) >= (ms.exam.pass_marks or 0)
                ms.save()

        logger.info(f"Query {query_obj.id} resolved by {request.user}")

        return Response({
            'success': True,
            'message': 'Query resolved. Paper now eligible for payment on next payroll run (if submitted).',
            'data': CheckerQuerySerializer(query_obj).data
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 9. Mark Absent, Recheck List & Action Views (to satisfy urls.py imports + FRD recheck workflow)
# ═══════════════════════════════════════════════════════════════════════════════

class MarkAbsentView(APIView):
    """POST /api/v1/exams/{exam_id}/papers/{marksheet_id}/mark-absent/ — mark individual student as absent."""

    def post(self, request, exam_id, marksheet_id):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = MarkSheet.objects.filter(exam__is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(exam__branch__organization=request.user.organization)
            ms = qs.get(id=marksheet_id, exam_id=exam_id)
        except MarkSheet.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if ms.is_submitted:
            return Response({'success': False, 'message': 'Marks already submitted; cannot mark as absent.'}, status=status.HTTP_400_BAD_REQUEST)

        ms.is_absent = True
        ms.marks_obtained = 0
        ms.is_pass = False
        ms.is_submitted = True
        ms.remarks = 'Absent'
        ms.checked_at = timezone.now()
        ms.save()

        return Response({'success': True, 'message': 'Student marked as absent.'}, status=status.HTTP_200_OK)


class RecheckRequestListView(APIView):
    """GET /api/v1/exams/{exam_id}/recheck-requests/ — list all recheck requests for an exam."""

    def get(self, request, exam_id):
        role = _user_role(request.user)
        if role not in RECHECK_REQUEST_REVIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = Exam.objects.filter(is_deleted=False)
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            qs.get(id=exam_id)  # validate exists
        except Exam.DoesNotExist:
            return Response({'success': False, 'message': 'Exam not found.'}, status=status.HTTP_404_NOT_FOUND)

        rechecks = RecheckRequest.objects.filter(
            marksheet__exam_id=exam_id, marksheet__exam__is_deleted=False
        ).select_related(
            'marksheet__student__user', 'requested_by', 'reviewed_by', 'new_checker'
        )

        return Response({
            'success': True,
            'count': rechecks.count(),
            'data': RecheckRequestSerializer(rechecks, many=True).data
        })


class RecheckRequestActionView(APIView):
    """PATCH /api/v1/exams/{exam_id}/recheck-requests/{request_id}/ — approve or reject a recheck request by ASE."""

    def patch(self, request, exam_id, request_id):
        role = _user_role(request.user)
        if role not in RECHECK_REQUEST_REVIEW_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = RecheckRequest.objects.select_related('marksheet', 'marksheet__exam', 'requested_by').filter(
                marksheet__exam__is_deleted=False
            )
            if getattr(request.user, 'organization', None):
                qs = qs.filter(marksheet__exam__branch__organization=request.user.organization)
            rr = qs.get(id=request_id, marksheet__exam_id=exam_id)
        except RecheckRequest.DoesNotExist:
            return Response({'success': False, 'message': 'Recheck request not found.'}, status=status.HTTP_404_NOT_FOUND)

        if rr.status != 'approval_pending':
            return Response({'success': False, 'message': f'Can only act on approval_pending requests (current: {rr.status}).'}, status=status.HTTP_400_BAD_REQUEST)

        ser = RecheckRequestActionSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        action = ser.validated_data['action']
        if action == 'approve':
            new_checker_id = ser.validated_data.get('new_checker_id')
            if not new_checker_id:
                return Response({'success': False, 'message': 'new_checker_id is required when approving.'}, status=status.HTTP_400_BAD_REQUEST)

            rr.status = 'approved'
            rr.reviewed_by = request.user
            rr.reviewed_at = timezone.now()
            rr.new_checker_id = new_checker_id
            rr.save()

            try:
                from chat.notifications import mark_approval_notification_as_read
                req_uid = (
                    getattr(rr.requested_by.user, 'id', None)
                    if hasattr(rr.requested_by, 'user') and hasattr(rr.requested_by.user, 'id')
                    else getattr(rr.requested_by, 'id', None)
                )
                mark_approval_notification_as_read(
                    approval_type='recheck',
                    record_id=rr.id,
                    is_final=True,
                    exclude_user=req_uid,
                    action_status='approved',
                )
            except Exception as notif_e:
                logger.error(f"[Recheck Approve] mark_approval_notification_as_read error: {notif_e}")

            ms = rr.marksheet
            ms.is_rechecked = True
            ms.recheck_request_at = timezone.now()
            ms.paper_checker_id = new_checker_id
            ms.is_submitted = False
            ms.save()

            generate_checker_token(ms)
            send_checker_assignment_email(ms)

            # Notify using the helper from exams.utils
            try:
                notify(
                    new_checker_id,
                    title='Paper Recheck Assigned',
                    body=f"You have been assigned a recheck paper for exam: {ms.exam.title}",
                    metadata={"exam_id": str(exam_id), "marksheet_id": str(ms.id), "is_recheck": True},
                )
            except Exception:
                logger.warning('Could not send notification for recheck assignment')

            return Response({'success': True, 'message': 'Recheck approved and reassigned to new checker.'})

        else:  # reject
            rr.status = 'rejected'
            rr.reviewed_by = request.user
            rr.reviewed_at = timezone.now()
            rr.save()

            try:
                from chat.notifications import mark_approval_notification_as_read
                req_uid = (
                    getattr(rr.requested_by.user, 'id', None)
                    if hasattr(rr.requested_by, 'user') and hasattr(rr.requested_by.user, 'id')
                    else getattr(rr.requested_by, 'id', None)
                )
                mark_approval_notification_as_read(
                    approval_type='recheck',
                    record_id=rr.id,
                    is_final=True,
                    exclude_user=req_uid,
                    action_status='rejected',
                )
            except Exception as notif_e:
                logger.error(f"[Recheck Reject] mark_approval_notification_as_read error: {notif_e}")

            # Notify student
            try:
                student_id = (getattr(rr.requested_by.user, 'id', None) 
                             if hasattr(rr.requested_by, 'user') and hasattr(rr.requested_by.user, 'id')
                             else getattr(rr.requested_by, 'id', None))
                if student_id:
                    notify(
                        student_id,
                        title='Recheck Request Rejected',
                        body='Your request for recheck has been reviewed and rejected.',
                        metadata={"exam_id": str(exam_id), "recheck_id": str(rr.id)},
                        email_template='emails/recheck_rejected.html',
                        email_context={'exam_title': ms.exam.title, 'reason': getattr(rr, 'reason', '')}
                    )
            except Exception:
                logger.warning('Could not send rejection notification')

            return Response({'success': True, 'message': 'Recheck request has been rejected.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 12. Subject-wise / Faculty-wise / Batch / Summary APIs (using PublishedResult + annotations)
# Anchored to Exam.subject, Exam.faculty, Exam.batch relations. No extra models.
# Supports query params: subject_id, faculty_id, batch_id, exam_id
# ═══════════════════════════════════════════════════════════════════════════════

class SubjectWiseResultView(APIView):
    """GET /results/subject-wise/?subject_id=...&batch_id=...&branch_id=...&exam_mode=...&exam_type=...&status=...&scheduled_date=...
    Aggregates results by subject (via Exam.subject). Groups ONLY by subject
    to eliminate duplication (overall across exams/batches unless filtered).
    Supports filters: branch wise, batch wise, subject wise, mode wise, type wise, status wise, date filter.
    """
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['exam_mode', 'exam_type', 'status', 'batch_id', 'scheduled_date', 'branch_id', 'subject_id']
    search_fields = ['exam__title', 'exam__subject__name']
    topper_only = False

    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager', 'head_coordinator', 'cmo', 'faculty', 'student', 'parents']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = PublishedResult.objects.select_related(
            'exam__subject', 'exam__batch', 'exam__branch', 'student__user'
        ).filter(
            exam__subject__isnull=False,
            exam__is_deleted=False,
        )
        if role == 'faculty':
            qs = qs.filter(exam__faculty__user=request.user)
        elif role == 'student':
            qs = qs.filter(student__user=request.user)
        elif role == 'parents':
            # Use ParentLink as source of truth (consistent with ResultView, ResultAnalyticsView, attendance)
            from students.models import ParentLink
            linked_student_ids = ParentLink.objects.filter(
                parent=request.user
            ).values_list('student_id', flat=True)
            qs = qs.filter(student_id__in=linked_student_ids)

        qs, err = apply_exam_filters_to_results(qs, request, topper_only=self.topper_only)
        if err:
            return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

        # Pre-annotate for grouping by subject only (no dupes)
        qs = qs.annotate(
            subject_id=F('exam__subject_id'),
            subject_name=F('exam__subject__name'),
        )

        # Aggregate by subject (overall for all exams/subjects in scope)
        annotated = qs.values(
            'subject_id', 'subject_name'
        ).annotate(
            total_students=Count('id'),
            appeared_students=Count('id'),
            passed_students=Count('id', filter=Q(is_pass=True)),
            pass_percentage=ExpressionWrapper(
                F('passed_students') * 100.0 / Coalesce(F('total_students'), 1.0),
                output_field=FloatField()
            ),
            average_marks=Avg('marks_obtained'),
            highest_marks=Max('marks_obtained'),
            lowest_marks=Min('marks_obtained'),
        ).order_by('-pass_percentage', '-average_marks')

        data = []
        for row in annotated:
            row['percentage_comparison'] = _percentage_comparison_summary(
                qs.filter(exam__subject_id=row['subject_id'])
            )
            data.append(row)
        return Response({
            'success': True,
            'count': len(data),
            'data': data
        })


class FacultyWiseResultView(APIView):
    """GET /results/faculty-wise/?faculty_id=...&subject_id=...&batch_id=...&branch_id=...&exam_mode=...&exam_type=...&status=...&scheduled_date=...
    Aggregates by faculty ONLY (via Exam.faculty) — one record per faculty
    with overall results across all subjects/batches/exams (unless filtered).
    Supports filters: branch wise, batch wise, subject wise, mode wise, type wise, status wise, date filter.
    """
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['exam_mode', 'exam_type', 'status', 'batch_id', 'scheduled_date', 'branch_id', 'subject_id']
    search_fields = ['exam__title', 'exam__faculty__user__name', 'exam__subject__name']

    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager', 'faculty']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = PublishedResult.objects.select_related(
            'exam__faculty__user', 'exam__subject', 'exam__batch', 'exam__branch'
        ).filter(
            exam__faculty__isnull=False,
            exam__is_deleted=False,
        )
        if role == 'faculty':
            qs = qs.filter(exam__faculty__user=request.user)

        qs, err = apply_exam_filters_to_results(qs, request)
        if err:
            return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

        # Pre-annotate for grouping by faculty only (one record per faculty)
        qs = qs.annotate(
            faculty_id=F('exam__faculty_id'),
            faculty_name=F('exam__faculty__user__name'),
        )

        annotated = qs.values(
            'faculty_id', 'faculty_name'
        ).annotate(
            total_students=Count('id'),
            appeared_students=Count('id'),
            passed_students=Count('id', filter=Q(is_pass=True)),
            pass_percentage=ExpressionWrapper(
                F('passed_students') * 100.0 / Coalesce(F('total_students'), 1.0),
                output_field=FloatField()
            ),
            average_marks=Avg('marks_obtained'),
            highest_marks=Max('marks_obtained'),
            lowest_marks=Min('marks_obtained'),
        ).order_by('-pass_percentage', '-average_marks')

        data = []
        for row in annotated:
            row['percentage_comparison'] = _percentage_comparison_summary(
                qs.filter(exam__faculty_id=row['faculty_id'])
            )
            data.append(row)
        return Response({
            'success': True,
            'count': len(data),
            'data': data
        })


class BatchWiseResultView(APIView):
    """GET /results/batch-wise/?batch_id=...&subject_id=...&branch_id=...&exam_mode=...&exam_type=...&status=...&scheduled_date=...
    Aggregates overall results by batch (via Exam.batch) across ALL exams and subjects.
    Supports filters: branch wise, batch wise, subject wise, mode wise, type wise, status wise, date filter.
    """
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['exam_mode', 'exam_type', 'status', 'batch_id', 'scheduled_date', 'branch_id', 'subject_id']
    search_fields = ['exam__title', 'exam__batch__name', 'exam__subject__name']
    topper_only = False

    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager', 'head_coordinator', 'cmo', 'faculty', 'student', 'parents']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = PublishedResult.objects.select_related(
            'exam__batch', 'exam__subject', 'exam__branch', 'student__user'
        ).filter(
            exam__batch__isnull=False,
            exam__is_deleted=False,
        )
        if role == 'faculty':
            qs = qs.filter(exam__faculty__user=request.user)
        elif role == 'student':
            qs = qs.filter(student__user=request.user)
        elif role == 'parents':
            # Use ParentLink as source of truth (consistent with ResultView, ResultAnalyticsView, attendance)
            from students.models import ParentLink
            linked_student_ids = ParentLink.objects.filter(
                parent=request.user
            ).values_list('student_id', flat=True)
            qs = qs.filter(student_id__in=linked_student_ids)

        qs, err = apply_exam_filters_to_results(qs, request, topper_only=self.topper_only)
        if err:
            return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

        # Pre-annotate for grouping by batch only (overall across subjects/exams)
        qs = qs.annotate(
            batch_id=F('exam__batch_id'),
            batch_name=F('exam__batch__name'),
        )

        # Aggregate by batch (overall for all exams and subjects)
        annotated = qs.values(
            'batch_id', 'batch_name'
        ).annotate(
            total_students=Count('id'),
            appeared_students=Count('id'),
            passed_students=Count('id', filter=Q(is_pass=True)),
            pass_percentage=ExpressionWrapper(
                F('passed_students') * 100.0 / Coalesce(F('total_students'), 1.0),
                output_field=FloatField()
            ),
            average_marks=Avg('marks_obtained'),
            highest_marks=Max('marks_obtained'),
            lowest_marks=Min('marks_obtained'),
        ).order_by('-pass_percentage', '-average_marks')

        data = []
        for row in annotated:
            row['percentage_comparison'] = _percentage_comparison_summary(
                qs.filter(exam__batch_id=row['batch_id'])
            )
            data.append(row)
        return Response({
            'success': True,
            'count': len(data),
            'data': data
        })


class ResultAnalyticsView(APIView):
    """GET /results/analytics/ or /results/summary/ — Overall summary + top performers by category.
    Uses default PublishedResult model with annotations (no extra models).
    Supports filters: branch wise, batch wise, subject wise, mode wise, type wise, status wise, date filter.
    """
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['exam_mode', 'exam_type', 'status', 'batch_id', 'scheduled_date', 'branch_id', 'subject_id']
    search_fields = ['exam__title', 'exam__subject__name']
    topper_only = False

    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager', 'head_coordinator', 'cmo', 'faculty', 'student', 'parents']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        base_qs = PublishedResult.objects.select_related('exam__subject', 'exam__batch', 'exam__faculty', 'exam__branch', 'student__user').filter(
            exam__is_deleted=False
        )
        if role == 'faculty':
            base_qs = base_qs.filter(exam__faculty__user=request.user)
        elif role == 'student':
            base_qs = base_qs.filter(student__user=request.user)
        elif role == 'parents':
            # Use ParentLink as source of truth (consistent with dashboard, attendance, fees, ResultView)
            from students.models import ParentLink
            linked_student_ids = ParentLink.objects.filter(
                parent=request.user
            ).values_list('student_id', flat=True)
            base_qs = base_qs.filter(student_id__in=linked_student_ids)
        base_qs, err = apply_exam_filters_to_results(base_qs, request, topper_only=self.topper_only)
        if err:
            return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

        # Overall summary
        total_results = base_qs.count()
        overall = base_qs.aggregate(
            total_students=Count('id'),
            passed=Count('id', filter=Q(is_pass=True)),
            avg_percentage=Avg('percentage'),
            avg_marks=Avg('marks_obtained'),
        )
        overall_pass_pct = round((overall['passed'] / overall['total_students'] * 100), 2) if overall.get('total_students', 0) > 0 else 0

        # Top 5 subjects by pass %
        subject_summary = base_qs.values(
            'exam__subject__id', 'exam__subject__name'
        ).annotate(
            total=Count('id'),
            passed=Count('id', filter=Q(is_pass=True)),
            pass_pct=ExpressionWrapper(
                F('passed') * 100.0 / Coalesce(F('total'), 1.0), output_field=FloatField()
            ),
            avg_marks=Avg('marks_obtained'),
        ).order_by('-pass_pct')[:5]

        # Top 5 faculty
        faculty_summary = base_qs.values(
            'exam__faculty__id', 'exam__faculty__user__name'
        ).annotate(
            total=Count('id'),
            passed=Count('id', filter=Q(is_pass=True)),
            pass_pct=ExpressionWrapper(
                F('passed') * 100.0 / Coalesce(F('total'), 1.0), output_field=FloatField()
            ),
            avg_marks=Avg('marks_obtained'),
        ).order_by('-pass_pct')[:5]

        # Batch summary
        batch_summary = base_qs.values(
            'exam__batch__id', 'exam__batch__name'
        ).annotate(
            total=Count('id'),
            passed=Count('id', filter=Q(is_pass=True)),
            pass_pct=ExpressionWrapper(
                F('passed') * 100.0 / Coalesce(F('total'), 1.0), output_field=FloatField()
            ),
        ).order_by('-pass_pct')[:5]

        from dashboard.services import _get_result_delay_stats
        bq = Q(branch__organization=request.user.organization) if getattr(request.user, 'organization', None) else Q()
        delay_stats = _get_result_delay_stats(bq)

        return Response({
            'success': True,
            'data': {
                'delay_stats': delay_stats,
                'overall': {
                    'total_students': overall['total_students'],
                    'passed_students': overall['passed'],
                    'pass_percentage': overall_pass_pct,
                    'average_percentage': round(overall['avg_percentage'] or 0, 2),
                    'average_marks': round(overall['avg_marks'] or 0, 2),
                    'percentage_comparison': _percentage_comparison_summary(base_qs),
                },
                'top_subjects': list(subject_summary),
                'top_faculty': list(faculty_summary),
                'top_batches': list(batch_summary),
                'total_published_results': total_results,
            }
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 13. Result Export API (CSV download for results or aggregates)
# Supports ?type=exam&exam_id=... or type=subject-wise etc. for analytics integration.
# ═══════════════════════════════════════════════════════════════════════════════

class ResultExportView(APIView):
    """GET /results/export/ — Export results or aggregates as CSV / Excel.
    Examples:
      - ?type=exam&exam_id=xxx → per-exam student results Excel (.xlsx)
      - ?type=students → detailed student-wise published exam results CSV
      - ?type=subject-wise&subject_id=... → subject-wise aggregates CSV
      - ?type=faculty-wise → faculty-wise aggregates CSV
      - ?type=batch-wise → batch-wise aggregates CSV
      - ?type=analytics (or summary) → overall summary + top lists CSV
    Supports ?is_topper=true|false (or topper_only=True on TopperResultExportView).
    Uses same role checks and scoping as analytics views. No new models.
    """
    topper_only = False

    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager', 'head_coordinator', 'cmo']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        exam_id = request.query_params.get('exam_id')
        default_type = ('exam' if exam_id else 'students') if self.topper_only else 'exam'
        export_type = request.query_params.get('type', default_type)
        is_topper_filter = _resolve_is_topper_filter(request, topper_only=self.topper_only)
        filename_prefix = 'topper_results' if self.topper_only else 'results'

        org_filter = getattr(request.user, 'organization', None)

        if export_type == 'exam' and exam_id:
            # Export detailed student results for specific exam (ties to ResultView)
            qs = PublishedResult.objects.filter(
                exam_id=exam_id, exam__is_deleted=False
            ).select_related(
                'student__user', 'exam'
            )
            if org_filter:
                qs = qs.filter(exam__branch__organization=org_filter)
            if is_topper_filter is not None:
                qs = qs.filter(student__is_topper=is_topper_filter)
            rows = []
            for pr in qs.order_by('rank'):
                student_name = pr.student.user.name if hasattr(pr.student, 'user') and pr.student.user else 'N/A'
                roll_number = getattr(pr.student, 'roll_number', 'N/A') if pr.student else 'N/A'
                marks_value = pr.marks_obtained
                try:
                    marks_value = float(marks_value) if marks_value is not None else None
                except (TypeError, ValueError):
                    marks_value = None
                # Convert timezone-aware datetime to naive for Excel compatibility
                # (Excel/openpyxl does not support tzinfo in datetime objects)
                published_at = pr.published_at.replace(tzinfo=None) if pr.published_at else None
                rows.append([
                    student_name,
                    roll_number,
                    marks_value,
                    pr.total_marks,
                    pr.percentage,
                    getattr(pr, 'rank', 'N/A'),
                    pr.is_pass,
                    published_at,
                    pr.exam.title if pr.exam else ''
                ])

            workbook = build_exam_export_workbook(rows)
            output = BytesIO()
            workbook.save(output)
            response = HttpResponse(output.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            response['Content-Disposition'] = f'attachment; filename="{filename_prefix}_{export_type}_{timezone.now().strftime("%Y%m%d")}.xlsx"'
            return response

        else:
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="{filename_prefix}_{export_type}_{timezone.now().strftime("%Y%m%d")}.csv"'
            writer = csv.writer(response)

        if export_type == 'students':
            qs = PublishedResult.objects.select_related(
                'student__user', 'exam__subject', 'exam__batch', 'exam__branch'
            ).filter(
                exam__is_deleted=False,
            )
            qs, err = apply_exam_filters_to_results(qs, request, topper_only=self.topper_only, ignore_type_param=True)
            if err:
                return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

            is_pass_param = request.query_params.get('is_pass')
            if is_pass_param is not None:
                val = str(is_pass_param).strip().lower()
                if val in ('true', '1', 'yes'):
                    qs = qs.filter(is_pass=True)
                elif val in ('false', '0', 'no'):
                    qs = qs.filter(is_pass=False)

            writer.writerow([
                'Student Name', 'Admission Number', 'Roll Number', 'Is Topper',
                'Batch Name', 'Branch Name', 'Subject Name', 'Exam Title',
                'Scheduled Date', 'Marks Obtained', 'Total Marks', 'Percentage',
                'Rank', 'Is Pass', 'Published At'
            ])
            for pr in qs.order_by('-exam__scheduled_date', '-published_at', 'rank'):
                student_name = pr.student.full_name if pr.student else 'N/A'
                admission_no = getattr(pr.student, 'admission_number', '') if pr.student else ''
                roll_number = getattr(pr.student, 'roll_number', '') if pr.student else ''
                batch_name = pr.exam.batch.name if pr.exam and pr.exam.batch else ''
                branch_name = pr.exam.branch.name if pr.exam and pr.exam.branch else ''
                subject_name = pr.exam.subject.name if pr.exam and pr.exam.subject else ''
                exam_title = pr.exam.title if pr.exam else ''
                sched_date = pr.exam.scheduled_date.isoformat() if pr.exam and pr.exam.scheduled_date else ''
                pub_at = pr.published_at.isoformat() if pr.published_at else ''
                writer.writerow([
                    student_name, admission_no, roll_number,
                    bool(pr.student.is_topper) if pr.student else False,
                    batch_name, branch_name, subject_name, exam_title,
                    sched_date, pr.marks_obtained, pr.total_marks, pr.percentage,
                    pr.rank if pr.rank is not None else '', pr.is_pass, pub_at
                ])
            return response

        if export_type == 'subject-wise':
            # Reuse updated aggregation logic from SubjectWiseResultView (no duplication by subject)
            qs = PublishedResult.objects.select_related(
                'exam__subject', 'exam__batch', 'exam__branch'
            ).filter(
                exam__subject__isnull=False,
                exam__is_deleted=False,
            )
            qs, err = apply_exam_filters_to_results(qs, request, topper_only=self.topper_only, ignore_type_param=True)
            if err:
                return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

            qs = qs.annotate(
                subject_id=F('exam__subject_id'),
                subject_name=F('exam__subject__name'),
            )
            annotated = qs.values(
                'subject_id', 'subject_name'
            ).annotate(
                total_students=Count('id'),
                passed_students=Count('id', filter=Q(is_pass=True)),
                pass_percentage=ExpressionWrapper(
                    F('passed_students') * 100.0 / Coalesce(F('total_students'), 1.0),
                    output_field=FloatField()
                ),
                average_marks=Avg('marks_obtained'),
                highest_marks=Max('marks_obtained'),
                lowest_marks=Min('marks_obtained'),
            ).order_by('-pass_percentage')

            writer.writerow([
                'Subject ID', 'Subject Name', 'Total Students',
                'Passed Students', 'Pass Percentage', 'Average Marks',
                'Highest Marks', 'Lowest Marks'
            ])
            for row in annotated:
                writer.writerow([
                    row['subject_id'], row['subject_name'],
                    row['total_students'], row['passed_students'],
                    round(row['pass_percentage'], 2), round(row.get('average_marks') or 0, 2),
                    row.get('highest_marks'), row.get('lowest_marks')
                ])
            return response

        elif export_type == 'faculty-wise':
            # Updated to match FacultyWiseResultView: one record per faculty (overall across subjects)
            writer.writerow(['Faculty ID', 'Faculty Name', 'Total Students', 'Passed Students', 'Pass Percentage', 'Average Marks', 'Highest Marks', 'Lowest Marks'])
            qs = PublishedResult.objects.select_related('exam__faculty__user', 'exam__subject', 'exam__batch', 'exam__branch').filter(
                exam__faculty__isnull=False,
                exam__is_deleted=False,
            )
            if role == 'faculty':
                qs = qs.filter(exam__faculty__user=request.user)
            qs, err = apply_exam_filters_to_results(qs, request, topper_only=self.topper_only, ignore_type_param=True)
            if err:
                return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

            qs = qs.annotate(
                faculty_id=F('exam__faculty_id'),
                faculty_name=F('exam__faculty__user__name'),
            )
            annotated = qs.values(
                'faculty_id', 'faculty_name'
            ).annotate(
                total_students=Count('id'),
                passed_students=Count('id', filter=Q(is_pass=True)),
                pass_percentage=ExpressionWrapper(
                    F('passed_students') * 100.0 / Coalesce(F('total_students'), 1.0),
                    output_field=FloatField()
                ),
                average_marks=Avg('marks_obtained'),
                highest_marks=Max('marks_obtained'),
                lowest_marks=Min('marks_obtained'),
            ).order_by('-pass_percentage')

            for row in annotated:
                writer.writerow([
                    row['faculty_id'], row['faculty_name'],
                    row['total_students'], row['passed_students'],
                    round(row['pass_percentage'], 2), round(row.get('average_marks') or 0, 2),
                    row.get('highest_marks'), row.get('lowest_marks')
                ])
            return response

        elif export_type == 'batch-wise':
            writer.writerow(['Batch ID', 'Batch Name', 'Total Students', 'Passed Students', 'Pass Percentage', 'Average Marks', 'Highest Marks', 'Lowest Marks'])
            qs = PublishedResult.objects.select_related('exam__batch', 'exam__branch').filter(
                exam__batch__isnull=False,
                exam__is_deleted=False,
            )
            qs, err = apply_exam_filters_to_results(qs, request, topper_only=self.topper_only, ignore_type_param=True)
            if err:
                return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

            qs = qs.annotate(
                batch_id=F('exam__batch_id'),
                batch_name=F('exam__batch__name'),
            )
            annotated = qs.values(
                'batch_id', 'batch_name'
            ).annotate(
                total_students=Count('id'),
                passed_students=Count('id', filter=Q(is_pass=True)),
                pass_percentage=ExpressionWrapper(
                    F('passed_students') * 100.0 / Coalesce(F('total_students'), 1.0),
                    output_field=FloatField()
                ),
                average_marks=Avg('marks_obtained'),
                highest_marks=Max('marks_obtained'),
                lowest_marks=Min('marks_obtained'),
            ).order_by('-pass_percentage')

            for row in annotated:
                writer.writerow([
                    row['batch_id'], row['batch_name'],
                    row['total_students'], row['passed_students'],
                    round(row['pass_percentage'], 2), round(row.get('average_marks') or 0, 2),
                    row.get('highest_marks'), row.get('lowest_marks')
                ])
            return response

        elif export_type in ('summary', 'analytics'):
            # Export overall + top lists (flattened with sections)
            base_qs = PublishedResult.objects.select_related('exam__subject', 'exam__batch', 'exam__faculty', 'exam__branch').filter(
                exam__is_deleted=False
            )
            base_qs, err = apply_exam_filters_to_results(base_qs, request, topper_only=self.topper_only, ignore_type_param=True)
            if err:
                return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

            overall = base_qs.aggregate(
                total_students=Count('id'),
                passed=Count('id', filter=Q(is_pass=True)),
                avg_percentage=Avg('percentage'),
                avg_marks=Avg('marks_obtained'),
            )
            pass_pct = round((overall['passed'] / overall['total_students'] * 100), 2) if overall.get('total_students', 0) > 0 else 0

            writer.writerow(['Overall Summary'])
            writer.writerow(['Total Students', 'Passed Students', 'Pass Percentage', 'Avg Percentage', 'Avg Marks'])
            writer.writerow([
                overall['total_students'], overall['passed'], pass_pct,
                round(overall['avg_percentage'] or 0, 2), round(overall['avg_marks'] or 0, 2)
            ])
            writer.writerow([])  # separator
            writer.writerow(['Top Subjects'])
            writer.writerow(['Subject Name', 'Total', 'Passed', 'Pass %', 'Avg Marks'])
            subject_summary = base_qs.values('exam__subject__name').annotate(
                total=Count('id'), passed=Count('id', filter=Q(is_pass=True)),
                pass_pct=ExpressionWrapper(F('passed')*100.0/Coalesce(F('total'),1.0), output_field=FloatField()),
                avg_marks=Avg('marks_obtained')
            ).order_by('-pass_pct')[:5]
            for s in subject_summary:
                writer.writerow([s['exam__subject__name'], s['total'], s['passed'], round(s['pass_pct'],2), round(s['avg_marks'] or 0,2)])

            # Add similar rows for top_faculty, top_batches if desired
            writer.writerow([])
            writer.writerow(['Note: Full top-faculty/top-batches included in JSON API. CSV focuses on key metrics.'])
            return response

        return Response({
            'success': False,
            'message': 'Invalid export type. Use: exam, students, subject-wise, faculty-wise, batch-wise, summary, analytics.'
        }, status=status.HTTP_400_BAD_REQUEST)


class ResultDelayFlowView(APIView):
    """
    API endpoint for the "Result Delay Flow" report to track the exam results pipeline delays.
    Matches the spreadsheet layout and calculates "X DAYS LATE" or "ON TIME".
    Supports filters: branch wise, batch wise, subject wise, mode wise, type wise, status wise, date filter.
    """
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['exam_mode', 'exam_type', 'status', 'batch_id', 'scheduled_date', 'branch_id', 'subject_id']
    search_fields = ['title', 'subject__name']
    
    def _calc_delay_status(self, expected_date, actual_date):
        if not expected_date:
            return "PENDING"
        if not actual_date:
            return "PENDING"
        
        expected = expected_date.date() if isinstance(expected_date, datetime.datetime) else expected_date
        actual = actual_date.date() if isinstance(actual_date, datetime.datetime) else actual_date
        
        delay_days = (actual - expected).days
        if delay_days > 0:
            return f"{delay_days} DAYS LATE"
        return "ON TIME"

    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # ── Query-parameter filters ──────────────────────────────────────────────
        delay_status = request.query_params.get('delay_status', '').strip().upper()
        # delay_status accepted values: ON_TIME, LATE, PENDING
        # ────────────────────────────────────────────────────────────────────────

        qs = Exam.objects.filter(is_deleted=False).exclude(status='draft')

        qs, err = apply_exam_filters_to_exams(qs, request)
        if err:
            return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

        qs = qs.select_related('batch', 'subject', 'branch').prefetch_related(
            'paper_checkers', 'marksheets__paper_checker', 'answer_key_logs', 'published_results'
        ).order_by('-scheduled_date')

        data = []
        for exam in qs:
            cs_level_batch = exam.batch.name if exam.batch else ""
            subject_name = exam.subject.name if exam.subject else ""
            exam_name = exam.title
            exam_date = exam.scheduled_date

            checkers = set(exam.paper_checkers.values_list('name', flat=True))
            for ms in exam.marksheets.all():
                if ms.paper_checker:
                    checkers.add(ms.paper_checker.name)
            name_of_paper_checker = ", ".join(checkers)

            # 1. Answer Key Readiness
            expected_answerkey_date = exam_date
            actual_answerkey_date = None
            if exam.answer_key:
                log = exam.answer_key_logs.first()
                if log:
                    actual_answerkey_date = log.sent_at.date()
                else:
                    actual_answerkey_date = exam.created_at.date()  # Fallback

            status_answerkey = self._calc_delay_status(expected_answerkey_date, actual_answerkey_date)

            # 2. Submission to Paper Checker
            expected_submission_date = exam_date + timedelta(days=1)
            actual_submission_date = None
            if exam.marksheets.filter(exam__is_deleted=False, paper_checker__isnull=False).exists():
                token = CheckerToken.objects.filter(marksheet__exam=exam, marksheet__exam__is_deleted=False).order_by('created_at').first()
                if token:
                    actual_submission_date = token.created_at.date()
                else:
                    actual_submission_date = expected_submission_date

            status_submission = self._calc_delay_status(expected_submission_date, actual_submission_date)

            # 3. Delivery by Paper Checker (checking done)
            if actual_submission_date:
                expected_delivery_by_checker = actual_submission_date + timedelta(days=5)
            else:
                expected_delivery_by_checker = expected_submission_date + timedelta(days=5)

            actual_delivery_by_checker = None
            unsubmitted = exam.marksheets.filter(exam__is_deleted=False, is_submitted=False).count()
            if unsubmitted == 0 and exam.marksheets.filter(exam__is_deleted=False).exists():
                max_checked_at = exam.marksheets.filter(exam__is_deleted=False).aggregate(Max('checked_at'))['checked_at__max']
                if max_checked_at:
                    actual_delivery_by_checker = max_checked_at.date()

            status_delivery_by_checker = self._calc_delay_status(expected_delivery_by_checker, actual_delivery_by_checker)

            # 4. Delivery of Checked Answer Keys to Students
            if actual_delivery_by_checker:
                expected_delivery_keys_to_students = actual_delivery_by_checker + timedelta(days=1)
            else:
                expected_delivery_keys_to_students = expected_delivery_by_checker + timedelta(days=1)

            actual_delivery_keys_to_students = None
            if exam.status == 'results_published':
                first_pub = exam.published_results.filter(exam__is_deleted=False).aggregate(Min('published_at'))['published_at__min']
                if first_pub:
                    actual_delivery_keys_to_students = first_pub.date()

            status_delivery_keys = self._calc_delay_status(expected_delivery_keys_to_students, actual_delivery_keys_to_students)

            # 5. Sending Marks in a Group
            if actual_delivery_keys_to_students:
                expected_marks_sharing = actual_delivery_keys_to_students + timedelta(days=2)
            else:
                expected_marks_sharing = expected_delivery_keys_to_students + timedelta(days=2)

            actual_marks_sharing = actual_delivery_keys_to_students  # Both tied to results_published for now
            status_marks_sharing = self._calc_delay_status(expected_marks_sharing, actual_marks_sharing)

            # 6. Overall Completion
            expected_completion = exam_date + timedelta(days=7)
            status_completion = "ON TIME"
            if exam.status != 'results_published':
                status_completion = "PENDING"
            else:
                if actual_marks_sharing and actual_marks_sharing > expected_completion:
                    status_completion = f"{(actual_marks_sharing - expected_completion).days} DAYS LATE"

            # ── delay_status post-filter ─────────────────────────────────────────
            # Matches against the overall completion status field.
            # ON_TIME  → status_completion == "ON TIME"
            # PENDING  → status_completion == "PENDING"
            # LATE     → status_completion contains "DAYS LATE"
            if delay_status:
                if delay_status == 'ON_TIME' and status_completion != 'ON TIME':
                    continue
                elif delay_status == 'PENDING' and status_completion != 'PENDING':
                    continue
                elif delay_status == 'LATE' and 'DAYS LATE' not in status_completion:
                    continue
            # ────────────────────────────────────────────────────────────────────

            data.append({
                'exam_id': str(exam.id),
                'cs_level_batch': cs_level_batch,
                'subject': subject_name,
                'exam_name': exam_name,
                'name_of_paper_checker': name_of_paper_checker,
                'date_of_examination': exam_date.isoformat() if exam_date else None,

                'date_of_readiness_of_answerkey': actual_answerkey_date.isoformat() if actual_answerkey_date else None,
                'status_of_readiness_of_answer_keys': status_answerkey,

                'expected_date_of_submission_to_paper_checker': expected_submission_date.isoformat() if expected_submission_date else None,
                'date_of_submission_of_papers_to_paper_checker': actual_submission_date.isoformat() if actual_submission_date else None,
                'status_of_submission_of_papers_to_paper_checker': status_submission,

                'expected_date_of_delivery_of_papers_by_paper_checker': expected_delivery_by_checker.isoformat() if expected_delivery_by_checker else None,
                'date_of_delivery_of_papers_by_paper_checker': actual_delivery_by_checker.isoformat() if actual_delivery_by_checker else None,
                'status_of_delivery_of_papers_by_paper_checker': status_delivery_by_checker,

                'expected_date_of_delivery_of_checked_answer_keys_to_students': expected_delivery_keys_to_students.isoformat() if expected_delivery_keys_to_students else None,
                'date_of_delivery_of_checked_answer_keys_to_students': actual_delivery_keys_to_students.isoformat() if actual_delivery_keys_to_students else None,
                'status_of_delivery_of_checked_answer_keys_to_students': status_delivery_keys,

                'expected_date_of_sending_marks_in_a_group': expected_marks_sharing.isoformat() if expected_marks_sharing else None,
                'date_of_sending_marks_in_a_group': actual_marks_sharing.isoformat() if actual_marks_sharing else None,
                'status_of_sending_marks_in_a_group': status_marks_sharing,

                'expected_date_completion': expected_completion.isoformat() if expected_completion else None,
                'status_of_completion_of_process': status_completion,
            })

        return Response({
            'success': True,
            'count': len(data),
            'filters_applied': {
                'branch_id': request.query_params.get('branch_id') or request.query_params.get('branch') or None,
                'batch_id': request.query_params.get('batch_id') or request.query_params.get('batch') or None,
                'subject_id': request.query_params.get('subject_id') or request.query_params.get('subject') or None,
                'faculty_id': request.query_params.get('faculty_id') or request.query_params.get('faculty') or None,
                'exam_mode': request.query_params.get('exam_mode') or request.query_params.get('mode') or None,
                'exam_type': request.query_params.get('exam_type') or request.query_params.get('type') or None,
                'status': request.query_params.get('status') or request.query_params.get('exam_status') or None,
                'scheduled_date': request.query_params.get('scheduled_date') or request.query_params.get('date') or None,
                'date_from': request.query_params.get('date_from') or request.query_params.get('from_date') or request.query_params.get('start_date') or request.query_params.get('scheduled_date__gte') or None,
                'date_to': request.query_params.get('date_to') or request.query_params.get('to_date') or request.query_params.get('end_date') or request.query_params.get('scheduled_date__lte') or None,
                'search': request.query_params.get('search', '').strip() or None,
                'delay_status': delay_status or None,
            },
            'data': data,
        })


# ═══════════════════════════════════════════════════════════════════════════════
# 15. Topper-Scoped Results APIs (mirror existing results views for is_topper=True)
# ═══════════════════════════════════════════════════════════════════════════════

class TopperExamResultView(ResultView):
    """GET /api/v1/exams/<exam_id>/results/toppers/ — topper results for a specific exam."""
    topper_only = True


class TopperSubjectWiseResultView(SubjectWiseResultView):
    """GET /api/v1/results/toppers/subject-wise/ — subject-wise results for toppers."""
    topper_only = True


class TopperBatchWiseResultView(BatchWiseResultView):
    """GET /api/v1/results/toppers/batch-wise/ — batch-wise results for toppers."""
    topper_only = True


class TopperResultAnalyticsView(ResultAnalyticsView):
    """GET /api/v1/results/toppers/summary/ and /analytics/ — summary & analytics for toppers."""
    topper_only = True


class TopperResultExportView(ResultExportView):
    """GET /api/v1/results/toppers/export/ — export topper results (CSV or Excel for exam)."""
    topper_only = True


class TopperStudentResultsListView(APIView):
    """
    GET /api/v1/results/toppers/students/
    Paginated list of published exam results for topper students.
    Supports filters: branch_id, batch_id, subject_id, faculty_id, exam_id,
    exam_mode, exam_type, status, scheduled_date, date_from, date_to,
    student_id, is_pass, search.
    """
    def get(self, request):
        role = _user_role(request.user)
        if role not in ['super_admin', 'admin_senior_executive', 'branch_manager', 'head_coordinator', 'cmo', 'faculty', 'student', 'parents']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        qs = PublishedResult.objects.select_related(
            'exam__subject', 'exam__batch', 'exam__branch', 'exam__faculty', 'student__user'
        ).filter(
            exam__is_deleted=False,
            student__is_topper=True,
        )

        if role == 'faculty':
            qs = qs.filter(exam__faculty__user=request.user)
        elif role == 'student':
            qs = qs.filter(student__user=request.user)
        elif role == 'parents':
            from students.models import ParentLink
            linked_student_ids = ParentLink.objects.filter(
                parent=request.user
            ).values_list('student_id', flat=True)
            qs = qs.filter(student_id__in=linked_student_ids)

        qs, err = apply_exam_filters_to_results(qs, request, topper_only=True)
        if err:
            return Response({'success': False, 'message': err}, status=status.HTTP_400_BAD_REQUEST)

        is_pass_param = request.query_params.get('is_pass')
        if is_pass_param is not None:
            val = str(is_pass_param).strip().lower()
            if val in ('true', '1', 'yes'):
                qs = qs.filter(is_pass=True)
            elif val in ('false', '0', 'no'):
                qs = qs.filter(is_pass=False)

        qs = qs.order_by('-exam__scheduled_date', '-published_at', 'rank')
        comparison = _percentage_comparison_summary(qs)
        response = paginate_queryset(
            qs,
            request,
            TopperStudentResultSerializer,
            serializer_context={'request': request},
        )
        response.data['percentage_comparison'] = comparison
        return response
