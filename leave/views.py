import logging
from core.pagination import paginate_queryset
from decimal import Decimal
from datetime import datetime, date, time, timedelta
from django.db import models
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from core.utils import apply_filters, get_user_branch_id, get_user_branch_ids, has_user_branch_access, get_role_filter_q

from .models import LeavePolicy, LeaveBalance, LeaveApplication, LateEntryRecord, PublicHoliday, StudentLeaveApplication
from .serializers import (
    LeavePolicySerializer, LeavePolicyInputSerializer,
    LeaveBalanceSerializer, LeaveApplicationListSerializer,
    LeaveApplicationDetailSerializer, LeaveApplicationCreateSerializer,
    LateEntryRecordSerializer, LateEntryCreateSerializer,
    PublicHolidaySerializer, PublicHolidayCreateSerializer,
    StudentLeaveListSerializer, StudentLeaveDetailSerializer, StudentLeaveCreateSerializer,
)
from .utils import (
    calculate_leave_days,
    check_leave_overlap,
    check_late_entry_threshold,
    evaluate_sandwich_for_leaves,
    get_public_holiday_dates_in_range,
    is_sandwich_off_day,
    sync_user_sandwich_leaves,
    _deduct_leave_balance_for_app,
)

logger = logging.getLogger(__name__)

ADMIN_ROLES = ['super_admin', 'branch_manager', 'admin_senior_executive']
LEAVE_APPLY_EXCLUDE = ['super_admin', 'house_keeping', 'security']
LEAVE_APPROVE_ROLES = ['branch_manager', 'cmo', 'head_coordinator', 'super_admin']
POLICY_EDIT_ROLES = ['super_admin', 'branch_manager']
LATE_ENTRY_ADMIN = ['branch_manager', 'admin_senior_executive']
HOLIDAY_EDIT_ROLES = ['branch_manager', 'super_admin']
FRIDAY_CUTOFF_ROLES = {'faculty', 'exam_supervisor', 'paper_checker'}


def _user_role(user):
    from core.utils import get_user_role
    return get_user_role(user)


def _is_friday_cutoff_user(user):
    """
    Friday 12:00 PM weekly cutoff applies to any user who has
    faculty, exam_supervisor, or paper_checker as a primary or secondary (additional) role.
    """
    if hasattr(user, 'get_all_roles'):
        return bool(user.get_all_roles().intersection(FRIDAY_CUTOFF_ROLES))
    roles = set()
    primary_role = getattr(user, 'role', None)
    if primary_role:
        roles.add(primary_role)
    additional = getattr(user, 'additional_roles', None)
    if additional and isinstance(additional, (list, tuple, set)):
        roles.update(additional)
    return bool(roles.intersection(FRIDAY_CUTOFF_ROLES))


def _validate_leave_submission_window(user, leave_type, from_date, policy=None, now=None):
    """
    Enforce leave submission timing rules:
    - Sick leave: can be applied anytime (bypasses Friday cutoff and notice period).
    - Primary or secondary role in {faculty, exam_supervisor, paper_checker}:
      Casual/Paid leave for any week (Mon-Sun) must be applied before 12:00 PM
      on the Friday of the preceding week.
    - Other staff (excluding student/parents):
      Must apply at least `min_advance_days` (default 3) days in advance.
    """
    if leave_type == 'sick':
        return None

    now = timezone.localtime(now or timezone.now())
    today = now.date()
    primary_role = getattr(user, 'role', None)

    if _is_friday_cutoff_user(user):
        # Monday of the week in which the requested leave starts
        leave_monday = from_date - timedelta(days=from_date.weekday())
        prev_friday = leave_monday - timedelta(days=3)
        deadline = timezone.make_aware(
            datetime.combine(prev_friday, time(12, 0)),
            timezone.get_current_timezone(),
        )
        if now >= deadline:
            return (
                'Casual and paid leave applications must be submitted before '
                '12:00 PM on the Friday of the preceding week.'
            )
        return None

    if primary_role not in ['student', 'parents']:
        advance = (from_date - today).days
        min_advance_days = policy.min_advance_days if policy else 3
        if advance < min_advance_days:
            return f"Leave must be requested at least {min_advance_days} days in advance."

    return None


def notify(recipient_user_id, title, body, metadata=None, email_template=None, email_context=None, email_subject=None, action_required=None):
    from chat.notifications import send_system_notification
    if recipient_user_id:
        meta = dict(metadata or {})
        meta.setdefault('skip_whatsapp', True)
        send_system_notification(
            user_id=str(recipient_user_id),
            title=title,
            body=body,
            metadata=meta,
            email_template=email_template,
            email_context=email_context,
            email_subject=email_subject,
            action_required=action_required,
        )


def _is_parent_of(user, student):
    """Check if the user is a linked parent of the student (shared helper)."""
    try:
        from students.models import ParentLink
        return ParentLink.objects.filter(parent=user, student=student).exists()
    except Exception:
        return False
# ═══════════════════════════════════════════════════════════════════════════════
# 1. GET & POST  /api/v1/leave/
# ═══════════════════════════════════════════════════════════════════════════════

class LeaveListCreateView(APIView):
    # permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'applied_by']
    search_fields = ['applied_by__name', 'reason']
    ordering_fields = ['created_at', 'from_date', 'to_date', 'status', 'leave_type', 'total_days', 'is_sandwich']

    def get(self, request):
        role = _user_role(request.user)
        if role in set(ADMIN_ROLES + LEAVE_APPROVE_ROLES):
            qs = LeaveApplication.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            if role != 'super_admin':
                if role != 'cmo':
                    branch_ids = get_user_branch_ids(request.user)
                    if branch_ids:
                        qs = qs.filter(branch_id__in=branch_ids)
                
                from .utils import SALES_ROLES
                if role == 'cmo':
                    qs = qs.filter(applied_by__role__in=SALES_ROLES)
                elif role in ['head_coordinator', 'branch_manager', 'admin_senior_executive']:
                    qs = qs.exclude(applied_by__role__in=SALES_ROLES)
        else:
            qs = LeaveApplication.objects.filter(applied_by=request.user)

        for param, field in [('status', 'status'), ('applied_by', 'applied_by_id')]:
            val = request.GET.get(param)
            if val:
                qs = qs.filter(**{field: val})

        leave_type_param = request.GET.get('leave_type')
        if leave_type_param:
            if leave_type_param == 'sandwich':
                qs = qs.filter(models.Q(leave_type='sandwich') | models.Q(is_sandwich=True))
            else:
                qs = qs.filter(leave_type=leave_type_param)

        is_sandwich_param = request.GET.get('is_sandwich')
        if is_sandwich_param is not None and is_sandwich_param != '':
            is_sw_bool = str(is_sandwich_param).strip().lower() in ('true', '1', 'yes')
            qs = qs.filter(is_sandwich=is_sw_bool)

        from_date = request.GET.get('from_date')
        to_date = request.GET.get('to_date')
        if from_date:
            qs = qs.filter(from_date__gte=from_date)
        if to_date:
            qs = qs.filter(to_date__lte=to_date)

        qs = apply_filters(self, request, qs)

        return paginate_queryset(qs, request, LeaveApplicationListSerializer, serializer_context={'request': request})

    def post(self, request):
        # Delegate to Excel upload if an excel or csv file is present in request
        if request.FILES.get('file') or request.FILES.get('excel_file') or request.FILES.get('excel'):
            return PublicHolidayExcelUploadView().post(request)

        role = _user_role(request.user)
        if role in LEAVE_APPLY_EXCLUDE:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = LeaveApplicationCreateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        now = timezone.localtime(timezone.now())
        today = now.date()
        is_friday_cutoff_role = _is_friday_cutoff_user(request.user)

        # Peak months restriction (April, May, June) for paid leave, except for faculty
        if role != 'faculty' and d.get('leave_type') == 'paid':
            curr = d['from_date']
            has_restricted = False
            while curr <= d.get('to_date', d['from_date']):
                if curr.month in [4, 5, 6]:
                    has_restricted = True
                    break
                curr += timedelta(days=1)
                
            if has_restricted:
                return Response({
                    'success': False,
                    'message': 'Paid leave applications are blocked during April, May, and June for your role. You can only apply for Unpaid/Casual leave.'
                }, status=status.HTTP_400_BAD_REQUEST)

        # Past date check (except sick leave or students)
        if d['leave_type'] != 'sick' and d['from_date'] < today and role not in ['student', 'parents']:
            return Response({'success': False, 'message': 'Leave date cannot be in the past.'}, status=status.HTTP_400_BAD_REQUEST)

        # Friday noon deadline applies to users with faculty, exam_supervisor,
        # or paper_checker as a primary or secondary role (for casual and paid leave).
        if is_friday_cutoff_role:
            cutoff_error = _validate_leave_submission_window(
                request.user, d['leave_type'], d['from_date'], now=now
            )
            if cutoff_error:
                return Response({'success': False, 'message': cutoff_error}, status=status.HTTP_400_BAD_REQUEST)

        # Get branch and policy
        bid = request.data.get('branch_id') or get_user_branch_id(request.user)
        # Branch validation removed as per request
        
        # Holiday check
        from branch.models import Branch
        branch_obj = Branch.objects.filter(id=bid).first() if bid else None

        holiday_dates = get_public_holiday_dates_in_range(
            d['from_date'], d['to_date'], user=request.user, branch=branch_obj
        )
        # Allow spanning across an intervening public holiday (triggers sandwich leave),
        # while blocking leave requests that start or end directly on a public holiday.
        boundary_holidays = [dt for dt in (d['from_date'], d['to_date']) if dt in holiday_dates]
        if boundary_holidays:
            holidays_qs = PublicHoliday.objects.filter(date__in=boundary_holidays)
            unique_holidays = {}
            for h in holidays_qs:
                if h.date not in unique_holidays:
                    unique_holidays[h.date] = h.name
            holiday_names = ", ".join(
                [f"{unique_holidays.get(dt, 'Public Holiday')} ({dt})" for dt in sorted(set(boundary_holidays))]
            )
            return Response({
                'success': False,
                'message': f"Cannot apply for leave on public holidays: {holiday_names}."
            }, status=status.HTTP_400_BAD_REQUEST)

        policy = LeavePolicy.objects.filter(branch_id=bid, leave_type=d.get('leave_type'), is_active=True).first() if bid and d.get('leave_type') else None

        # Other staff need at least the configured notice period (3 days by default).
        if not is_friday_cutoff_role:
            notice_error = _validate_leave_submission_window(
                request.user, d['leave_type'], d['from_date'], policy=policy, now=now
            )
            if notice_error:
                return Response({'success': False, 'message': notice_error}, status=status.HTTP_400_BAD_REQUEST)

        # Calculate total days (sandwich rule is always active by default)
        sandwich = True
        total_days = calculate_leave_days(
            d['from_date'], d['to_date'], d.get('is_half_day', False), sandwich,
            branch=branch_obj, user_role=role, user=request.user
        )

        if total_days <= 0:
            return Response({
                'success': False,
                'message': "Total leave days calculated is 0. Please ensure you are not exclusively applying on Sundays or holidays."
            }, status=status.HTTP_400_BAD_REQUEST)

        # Preview whether this leave will trigger sandwich leave (either by spanning
        # or by bracketing a Sunday/public holiday with another existing active leave)
        from types import SimpleNamespace
        existing_active = list(
            LeaveApplication.objects.filter(
                applied_by=request.user,
                status__in=['approved', 'approval_pending'],
                is_auto_generated=False,
            )
        )
        prospective_leave = SimpleNamespace(
            id='__prospective__',
            from_date=d['from_date'],
            to_date=d['to_date'],
            is_half_day=d.get('is_half_day', False),
            leave_type=d['leave_type'],
            is_auto_generated=False,
        )
        preview_eval = evaluate_sandwich_for_leaves(
            existing_active + [prospective_leave],
            user=request.user,
            branch=branch_obj,
        )
        prospective_info = preview_eval['per_leave'].get('__prospective__', {})
        will_be_sandwich = bool(prospective_info.get('is_sandwich', False)) or d['leave_type'] == 'sandwich'
        working_days_requested = prospective_info.get('working_days', total_days)

        # Max 3 days limit (sick, unpaid, sandwich, and unconfigured casual leaves are exempt;
        # for sandwich leaves, cap checks working days requested so intervening holidays don't block submission)
        is_casual_unpaid = (d['leave_type'] == 'casual' and not policy)
        cap_days = working_days_requested if will_be_sandwich else total_days
        if d['leave_type'] not in ['sick', 'unpaid', 'sandwich'] and not is_casual_unpaid and cap_days > Decimal(3):
            return Response({
                'success': False,
                'message': "Maximum 3 days of leave allowed at once for this leave type."
            }, status=status.HTTP_400_BAD_REQUEST)

        # Require proof for all sick leave requests, regardless of duration.
        if d['leave_type'] == 'sick' and not d.get('supporting_document'):
            return Response({
                'success': False,
                'message': "Supporting proof is required for sick leave.",
            }, status=status.HTTP_400_BAD_REQUEST)

        # Club leave cap
        if d['leave_type'] == 'club' and policy:
            used_club = LeaveApplication.objects.filter(
                applied_by=request.user, leave_type='club', status='approved',
                from_date__year=today.year,
            ).aggregate(total=models.Sum('total_days'))['total'] or Decimal(0)
            if used_club + total_days > policy.max_club_days:
                return Response({'success': False, 'message': f"Club leave cap exceeded (max {policy.max_club_days} days/year)."}, status=status.HTTP_400_BAD_REQUEST)

        # Balance check
        # Paid and sick leaves (and casual leaves with a configured policy) require sufficient
        # LeaveBalance, including any extra sandwich off-days triggered with same-type leaves.
        if d['leave_type'] not in ('unpaid', 'sandwich') and not is_casual_unpaid:
            bal_year = d['from_date'].year
            balance = LeaveBalance.objects.filter(
                user=request.user, leave_type=d['leave_type'], year=bal_year,
            ).first()
            
            if not balance:
                # Auto-initialize and try again
                from .utils import initialize_leave_balances_for_year
                if branch_obj:
                    initialize_leave_balances_for_year(branch_obj, bal_year)
                    balance = LeaveBalance.objects.filter(
                        user=request.user, leave_type=d['leave_type'], year=bal_year,
                    ).first()

            same_type_year_leaves = [
                l for l in existing_active
                if l.leave_type == d['leave_type'] and l.from_date.year == bal_year
            ]
            required_delta = Decimal('0')
            for l in same_type_year_leaves + [prospective_leave]:
                lid = getattr(l, 'id', id(l))
                eff_days = preview_eval['per_leave'].get(lid, {}).get('effective_balance_days', Decimal('0'))
                already_ded = Decimal(str(getattr(l, 'balance_deducted_days', 0) or 0))
                required_delta += (eff_days - already_ded)
            if required_delta <= 0:
                required_delta = total_days

            if not balance or balance.remaining_days < required_delta:
                remaining = balance.remaining_days if balance else Decimal('0')
                if will_be_sandwich:
                    sw_extra = prospective_info.get('sandwich_days', Decimal('0'))
                    if sw_extra <= 0:
                        sw_extra = Decimal(len(prospective_info.get('sandwich_dates', [])))
                    return Response({
                        'success': False,
                        'message': (
                            f"Insufficient balance. Required: {required_delta} days "
                            f"(including {sw_extra} sandwich day{'s' if sw_extra != 1 else ''}), "
                            f"Remaining: {remaining} days."
                        ),
                    }, status=status.HTTP_400_BAD_REQUEST)
                return Response({'success': False, 'message': f"Insufficient balance. Remaining: {remaining} days."}, status=status.HTTP_400_BAD_REQUEST)

        # Overlap check
        has_overlap, conflict = check_leave_overlap(request.user, d['from_date'], d['to_date'])
        if has_overlap:
            return Response({'success': False, 'message': 'Overlapping leave exists.'}, status=status.HTTP_409_CONFLICT)

        app = LeaveApplication.objects.create(
            applied_by=request.user, branch_id=bid,
            leave_type=d['leave_type'], from_date=d['from_date'], to_date=d['to_date'],
            is_half_day=d['is_half_day'], half_day_session=d.get('half_day_session', ''),
            total_days=total_days, reason=d['reason'],
            supporting_document=d.get('supporting_document'),
            is_sandwich=will_be_sandwich,
            sandwich_days=prospective_info.get('sandwich_days', Decimal('0')),
            sandwich_dates=prospective_info.get('sandwich_dates', []),
        )
        sync_user_sandwich_leaves(request.user, branch=branch_obj)
        app.refresh_from_db()

        # ── Notify the correct approver(s) based on applicant role ──
        from django.contrib.auth import get_user_model
        User = get_user_model()
        org = getattr(request.user, 'organization', None)
        notif_body = f"{request.user.name} has applied for {d['leave_type']} leave from {d['from_date']} to {d['to_date']}"
        notif_ctx = {
            'applicant_name': request.user.name,
            'leave_type': d['leave_type'],
            'from_date': d['from_date'],
            'to_date': d['to_date'],
            'reason': d['reason'],
        }

        applicant_primary_role = getattr(request.user, 'role', '')
        from .utils import (
            get_initial_approver_roles,
            get_approvers_for_step,
            send_employee_leave_whatsapp_notification,
        )
        initial_roles = get_initial_approver_roles(applicant_primary_role)

        notified_user_ids = set()
        for init_role in initial_roles:
            approvers = get_approvers_for_step(app, init_role)
            for approver in approvers:
                if approver.id == request.user.id or approver.id in notified_user_ids:
                    continue
                notified_user_ids.add(approver.id)
                notify(
                    str(approver.id),
                    title="Leave request pending approval",
                    body=notif_body,
                    metadata={"leave_id": str(app.id), "approval_step": 1},
                    email_template='emails/leave_applied.html',
                    email_context=notif_ctx,
                    action_required=True,
                )
                try:
                    send_employee_leave_whatsapp_notification(app, approver, approval_step=1)
                except Exception as wa_err:
                    logger.error(f"[Leave Applied] WhatsApp to approver {approver.id} failed: {wa_err}")

        if app.is_sandwich:
            if app.leave_type in ('casual', 'unpaid', 'sandwich'):
                submit_msg = 'Leave application submitted (flagged as Sandwich Leave — intervening off days will be deducted from leave balance and salary).'
            else:
                submit_msg = 'Leave application submitted (flagged as Sandwich Leave — intervening off days will be deducted from leave balance).'
        else:
            submit_msg = 'Leave application submitted.'

        return Response({
            'success': True,
            'message': submit_msg,
            'data': LeaveApplicationDetailSerializer(app, context={'request': request}).data,
        }, status=status.HTTP_201_CREATED)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. GET, PATCH, DELETE  /api/v1/leave/{id}/
# ═══════════════════════════════════════════════════════════════════════════════

class LeaveDetailView(APIView):
    # permission_classes = [IsAuthenticated]

    def _get_leave(self, request, leave_id):
        try:
            qs = LeaveApplication.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            return qs.get(id=leave_id)
        except LeaveApplication.DoesNotExist:
            return None

    def get(self, request, leave_id):
        app = self._get_leave(request, leave_id)
        if app is None:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        role = _user_role(request.user)
        if role not in set(ADMIN_ROLES + LEAVE_APPROVE_ROLES) and app.applied_by != request.user:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'success': True, 'data': LeaveApplicationDetailSerializer(app, context={'request': request}).data})

    def patch(self, request, leave_id):
        app = self._get_leave(request, leave_id)
        if app is None:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if app.applied_by != request.user:
            return Response({'success': False, 'message': 'Only the applicant can edit.'}, status=status.HTTP_403_FORBIDDEN)
        if app.status != 'approval_pending':
            return Response({'success': False, 'message': 'Can only edit pending applications.'}, status=status.HTTP_400_BAD_REQUEST)

        allowed_fields = ['from_date', 'to_date', 'is_half_day', 'half_day_session', 'reason']
        updates = {}
        for key, val in request.data.items():
            if key in allowed_fields:
                if key in ('from_date', 'to_date'):
                    parsed = val if isinstance(val, date) and not isinstance(val, datetime) else parse_date(str(val))
                    if parsed is None:
                        return Response(
                            {'success': False, 'message': f'Invalid date format for {key}. Use YYYY-MM-DD.'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    updates[key] = parsed
                else:
                    updates[key] = val

        if 'from_date' in updates or 'to_date' in updates:
            new_from_date = updates.get('from_date', app.from_date)
            new_to_date = updates.get('to_date', app.to_date)
            if new_from_date > new_to_date:
                return Response(
                    {'success': False, 'message': 'to_date must be >= from_date.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            now = timezone.localtime(timezone.now())
            today = now.date()
            role = _user_role(request.user)
            if app.leave_type != 'sick' and new_from_date < today and role not in ['student', 'parents']:
                return Response(
                    {'success': False, 'message': 'Leave date cannot be in the past.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            policy = (
                LeavePolicy.objects.filter(
                    branch_id=app.branch_id, leave_type=app.leave_type, is_active=True
                ).first()
                if app.branch_id and app.leave_type
                else None
            )
            timing_error = _validate_leave_submission_window(
                request.user, app.leave_type, new_from_date, policy=policy, now=now
            )
            if timing_error:
                return Response({'success': False, 'message': timing_error}, status=status.HTTP_400_BAD_REQUEST)

            holiday_dates = get_public_holiday_dates_in_range(
                new_from_date, new_to_date, user=request.user, branch=app.branch
            )
            boundary_holidays = [dt for dt in (new_from_date, new_to_date) if dt in holiday_dates]
            if boundary_holidays:
                return Response({
                    'success': False,
                    'message': f"Cannot apply for leave on public holidays: {', '.join(str(dt) for dt in sorted(set(boundary_holidays)))}.",
                }, status=status.HTTP_400_BAD_REQUEST)

            new_is_half_day = updates.get('is_half_day', app.is_half_day)
            updates['total_days'] = calculate_leave_days(
                new_from_date, new_to_date, new_is_half_day, True,
                branch=app.branch, user_role=role, user=request.user
            )

        for key, val in updates.items():
            setattr(app, key, val)
        app.save()
        sync_user_sandwich_leaves(request.user, branch=app.branch)
        app.refresh_from_db()
        return Response({'success': True, 'message': 'Leave updated.', 'data': LeaveApplicationDetailSerializer(app, context={'request': request}).data})

    def delete(self, request, leave_id):
        app = self._get_leave(request, leave_id)
        if app is None:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if app.applied_by != request.user:
            return Response({'success': False, 'message': 'Only the applicant can cancel.'}, status=status.HTTP_403_FORBIDDEN)
        if app.status != 'approval_pending':
            return Response({'success': False, 'message': 'Can only cancel pending applications.'}, status=status.HTTP_400_BAD_REQUEST)

        app.status = 'cancelled'
        app.save(update_fields=['status'])
        sync_user_sandwich_leaves(app.applied_by, branch=app.branch)

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='leave',
                record_id=app.id,
                is_final=True,
                exclude_user=app.applied_by,
                action_status='cancelled',
            )
        except Exception as notif_e:
            logger.error(f"[Leave Cancel] mark_approval_notification_as_read error: {notif_e}")

        return Response({'success': True, 'message': 'Leave cancelled.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 3. POST  /api/v1/leave/{id}/approve/
# ═══════════════════════════════════════════════════════════════════════════════

class LeaveApproveView(APIView):
    # permission_classes = [IsAuthenticated]

    def _finalise_approval(self, app, approver, now):
        """Sync sandwich leaves & exact LeaveBalance deduction, update attendance, and notify applicant."""
        affected_months = sync_user_sandwich_leaves(app.applied_by, branch=app.branch)
        app.refresh_from_db()

        # Update or create EmployeeAttendanceRecord with approved leave type
        try:
            from datetime import timedelta
            from attendance.models import EmployeeAttendanceRecord
            from attendance.utils import get_leave_type_status
            leave_status = 'sandwich_leave' if app.is_sandwich else get_leave_type_status(app.leave_type)
            holiday_dates = get_public_holiday_dates_in_range(
                app.from_date, app.to_date, user=app.applied_by, branch=app.branch
            )
            curr_date = app.from_date
            while curr_date <= app.to_date:
                if is_sandwich_off_day(curr_date, holiday_dates, user=app.applied_by):
                    curr_date += timedelta(days=1)
                    continue
                existing_rec = EmployeeAttendanceRecord.objects.filter(
                    user=app.applied_by, date=curr_date
                ).first()
                if existing_rec:
                    if existing_rec.status in ['absent', 'on_leave', 'paid_leave', 'sick_leave', 'casual_leave']:
                        existing_rec.status = leave_status
                        existing_rec.save(update_fields=['status'])
                else:
                    EmployeeAttendanceRecord.objects.create(
                        user=app.applied_by,
                        branch=app.branch or getattr(app.applied_by, 'branch', None),
                        date=curr_date,
                        status=leave_status,
                    )
                curr_date += timedelta(days=1)
        except Exception as att_err:
            logger.error(f"[Leave Approved] Failed to update EmployeeAttendanceRecord: {att_err}")

        if affected_months:
            try:
                from payroll.utils import sync_payslips_for_attendance_change
                for y, m in affected_months:
                    sync_payslips_for_attendance_change(
                        user=app.applied_by,
                        target_date=date(y, m, 1),
                        branch=app.branch or getattr(app.applied_by, 'branch', None),
                    )
            except Exception as ps_err:
                logger.error(f"[Leave Approved] Failed syncing affected sandwich payslip months: {ps_err}")

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='leave',
                record_id=app.id,
                is_final=True,
                exclude_user=app.applied_by,
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error(f"[Leave Finalise] mark_approval_notification_as_read error: {notif_e}")

        if app.is_sandwich:
            if app.leave_type in ('casual', 'unpaid', 'sandwich'):
                sandwich_note = f" (Sandwich leave: {', '.join(app.sandwich_dates)} included — deducted from leave balance and salary)"
            else:
                sandwich_note = f" (Sandwich leave: {', '.join(app.sandwich_dates)} included — deducted from leave balance)"
        else:
            sandwich_note = ""
        notify(
            str(app.applied_by.id),
            title="Leave Approved",
            body=f"Your {app.leave_type} leave from {app.from_date} to {app.to_date} has been approved.{sandwich_note}",
            metadata={"leave_id": str(app.id), "status": "approved", "is_sandwich": app.is_sandwich},
            email_template='emails/leave_status_update.html',
            email_context={
                'applicant_name': app.applied_by.name,
                'leave_type': 'Sandwich Leave' if app.is_sandwich else app.leave_type,
                'status': 'Approved',
                'reviewer_name': approver.name,
            },
        )
        # WhatsApp: leave_status_update_ to applicant on approval
        try:
            if getattr(app.applied_by, 'phone', None):
                from chat.notifications import send_whatsapp_with_fallback
                send_whatsapp_with_fallback(
                    to=app.applied_by.phone,
                    template_name="leave_status_update_",
                    language_code="en",
                    components=[{
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": app.applied_by.name},
                            {"type": "text", "text": app.leave_type},
                            {"type": "text", "text": "approved"},
                            {"type": "text", "text": approver.name},
                            {"type": "text", "text": "-"},
                        ]
                    }],
                    fallback_body=f"Hello {app.applied_by.name}, your {app.leave_type} leave has been approved by {approver.name}.",
                    user_id=str(app.applied_by.id),
                )
        except Exception as wa_err:
            logger.error(f"[Leave Approved] WhatsApp to applicant {app.applied_by.id} failed: {wa_err}")

    def post(self, request, leave_id):
        role = _user_role(request.user)
        if role not in LEAVE_APPROVE_ROLES + ['super_admin', 'admin_senior_executive']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = LeaveApplication.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            app = qs.get(id=leave_id)
        except LeaveApplication.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if app.applied_by == request.user:
            return Response({'success': False, 'message': 'Cannot approve your own leave.'}, status=status.HTTP_403_FORBIDDEN)

        if app.status != 'approval_pending':
            return Response({'success': False, 'message': 'Only pending leaves can be approved.'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        applicant_role = getattr(app.applied_by, 'role', '')
        from .utils import SALES_ROLES
        is_sales = applicant_role in SALES_ROLES

        # ── 1. Super Admin: immediate full approval for any role at any point ──
        if role == 'super_admin':
            if not app.first_approver:
                app.first_approver = request.user
                app.first_approved_at = now
            app.second_approver = request.user
            app.second_approved_at = now
            app.status = 'approved'
            app.reviewed_by = request.user
            app.reviewed_at = now
            app.save()
            self._finalise_approval(app, request.user, now)
            return Response({'success': True, 'message': 'Leave approved (super_admin).'})

        # ── 2. Sales Employee: CMO -> Step 1 ──
        if is_sales:
            if role == 'cmo':
                if app.first_approver:
                    return Response({'success': False, 'message': 'First approval already done.'}, status=status.HTTP_400_BAD_REQUEST)
                app.first_approver = request.user
                app.first_approved_at = now
                app.save(update_fields=['first_approver', 'first_approved_at'])
                try:
                    from chat.notifications import mark_approval_notification_as_read
                    mark_approval_notification_as_read(
                        approval_type='leave',
                        record_id=app.id,
                        user=request.user,
                        step=1,
                        exclude_user=app.applied_by,
                        action_status='approved',
                    )
                except Exception as notif_e:
                    logger.error(f"[Leave CMO Step1] mark_approval_notification_as_read error: {notif_e}")
                return Response({'success': True, 'message': 'First approval done by CMO. Awaiting Super Admin final approval.'})
            else:
                return Response({'success': False, 'message': 'Only CMO or Super Admin can approve leave for sales staff.'}, status=status.HTTP_403_FORBIDDEN)

        # ── 3. Branch Manager Applicant (single step by super_admin) ──
        if applicant_role == 'branch_manager':
            return Response({'success': False, 'message': "Only super_admin can approve a branch manager's leave."}, status=status.HTTP_403_FORBIDDEN)

        # ── 4. Head Coordinator Applicant ──
        if applicant_role == 'head_coordinator':
            if role in ['branch_manager', 'admin_senior_executive']:
                if app.first_approver:
                    return Response({'success': False, 'message': 'First approval already done.'}, status=status.HTTP_400_BAD_REQUEST)
                app.first_approver = request.user
                app.first_approved_at = now
                app.save(update_fields=['first_approver', 'first_approved_at'])
                try:
                    from chat.notifications import mark_approval_notification_as_read
                    mark_approval_notification_as_read(
                        approval_type='leave',
                        record_id=app.id,
                        user=request.user,
                        step=1,
                        exclude_user=app.applied_by,
                        action_status='approved',
                    )
                except Exception as notif_e:
                    logger.error(f"[Leave HC Step1] mark_approval_notification_as_read error: {notif_e}")
                return Response({'success': True, 'message': 'First approval done. Awaiting Super Admin final approval.'})
            else:
                return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # ── 5. Other Staff (Faculty, Front Desk, Housekeeping, etc.) ──
        if role == 'head_coordinator':
            if app.first_approver:
                return Response({'success': False, 'message': 'First approval already done.'}, status=status.HTTP_400_BAD_REQUEST)
            app.first_approver = request.user
            app.first_approved_at = now
            app.save(update_fields=['first_approver', 'first_approved_at'])

            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='leave',
                    record_id=app.id,
                    user=request.user,
                    step=1,
                    exclude_user=app.applied_by,
                    action_status='approved',
                )
            except Exception as notif_e:
                logger.error(f"[Leave Staff Step1] mark_approval_notification_as_read error: {notif_e}")

            from .utils import get_approvers_for_step, send_employee_leave_whatsapp_notification
            bm_users = get_approvers_for_step(app, 'branch_manager')

            if not bm_users.exists():
                app.status = 'approved'
                app.reviewed_by = request.user
                app.reviewed_at = now
                app.save()
                self._finalise_approval(app, request.user, now)
                return Response({'success': True, 'message': 'Leave approved successfully (no branch_manager found).'})

            for bm in bm_users:
                notify(
                    str(bm.id),
                    title="Leave awaiting your approval",
                    body=f"{app.applied_by.name} leave approved by Head Coordinator. Your approval needed.",
                    metadata={"leave_id": str(app.id), "approval_step": 2, "skip_whatsapp": True},
                    email_template='emails/leave_applied.html',
                    email_context={
                        'applicant_name': app.applied_by.name,
                        'leave_type': app.leave_type,
                        'from_date': app.from_date,
                        'to_date': app.to_date,
                        'reason': app.reason,
                    },
                    action_required=True,
                )
                try:
                    send_employee_leave_whatsapp_notification(app, bm, approval_step=2)
                except Exception as wa_err:
                    logger.error(f"[Leave Step 2] WhatsApp to branch_manager {bm.id} failed: {wa_err}")

            return Response({'success': True, 'message': 'First approval done. Notification forwarded to Branch Manager.'})

        elif role in ['branch_manager', 'admin_senior_executive']:
            if not app.first_approver:
                return Response({'success': False, 'message': 'First approval by Head Coordinator is required.'}, status=status.HTTP_400_BAD_REQUEST)
            app.second_approver = request.user
            app.second_approved_at = now
            app.status = 'approved'
            app.reviewed_by = request.user
            app.reviewed_at = now
            app.save()
            self._finalise_approval(app, request.user, now)
            return Response({'success': True, 'message': 'Leave approved.'})

        return Response({'success': False, 'message': 'Invalid role for approval.'}, status=status.HTTP_403_FORBIDDEN)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. POST  /api/v1/leave/{id}/reject/
# ═══════════════════════════════════════════════════════════════════════════════

class LeaveRejectView(APIView):
    # permission_classes = [IsAuthenticated]

    def post(self, request, leave_id):
        role = _user_role(request.user)
        if role not in LEAVE_APPROVE_ROLES + ['super_admin', 'admin_senior_executive']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = LeaveApplication.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            app = qs.get(id=leave_id)
        except LeaveApplication.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if app.applied_by == request.user:
            return Response({'success': False, 'message': 'Cannot reject your own leave.'}, status=status.HTTP_403_FORBIDDEN)

        if app.status != 'approval_pending':
            return Response({'success': False, 'message': 'Only pending leaves can be rejected.'}, status=status.HTTP_400_BAD_REQUEST)

        applicant_role = getattr(app.applied_by, 'role', '')
        from .utils import SALES_ROLES
        is_sales = applicant_role in SALES_ROLES

        is_authorized = False
        if role == 'super_admin':
            is_authorized = True
        elif is_sales:
            is_authorized = (role == 'cmo')
        elif applicant_role == 'branch_manager':
            is_authorized = (role == 'super_admin')
        elif applicant_role == 'head_coordinator':
            is_authorized = (role in ['branch_manager', 'admin_senior_executive'])
        else:
            is_authorized = (role in ['head_coordinator', 'branch_manager', 'admin_senior_executive'])

        if not is_authorized:
            return Response({'success': False, 'message': 'Permission denied for this leave application.'}, status=status.HTTP_403_FORBIDDEN)

        reason = request.data.get('reason', '')
        app.status = 'rejected'
        app.rejection_reason = reason
        app.reviewed_by = request.user
        app.reviewed_at = timezone.now()
        app.save()
        sync_user_sandwich_leaves(app.applied_by, branch=app.branch)

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='leave',
                record_id=app.id,
                is_final=True,
                exclude_user=app.applied_by,
                action_status='rejected',
            )
        except Exception as notif_e:
            logger.error(f"[Leave Reject] mark_approval_notification_as_read error: {notif_e}")

        # Push notification to applicant WITH reason
        notify(
            str(app.applied_by.id),
            title="Leave Rejected",
            body=f"Your leave request was rejected. Reason: {reason}",
            metadata={
                "leave_id": str(app.id),
                "status": "rejected",
                "rejection_reason": reason,
            },
            email_template='emails/leave_status_update.html',
            email_context={
                'applicant_name': app.applied_by.name,
                'leave_type': app.leave_type,
                'status': 'Rejected',
                'reviewer_name': request.user.name,
                'reason': reason
            }
        )
        # WhatsApp: leave_status_update_ to applicant on rejection
        try:
            if getattr(app.applied_by, 'phone', None):
                from chat.notifications import send_whatsapp_with_fallback
                send_whatsapp_with_fallback(
                    to=app.applied_by.phone,
                    template_name="leave_status_update_",
                    language_code="en",
                    components=[{
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": app.applied_by.name},
                            {"type": "text", "text": app.leave_type},
                            {"type": "text", "text": "rejected"},
                            {"type": "text", "text": request.user.name},
                            {"type": "text", "text": reason or 'No reason provided'},
                        ]
                    }],
                    fallback_body=f"Hello {app.applied_by.name}, your {app.leave_type} leave has been rejected by {request.user.name}. Reason: {reason or 'No reason provided'}.",
                    user_id=str(app.applied_by.id),
                )
        except Exception as wa_err:
            logger.error(f"[Leave Rejected] WhatsApp to applicant {app.applied_by.id} failed: {wa_err}")

        return Response({'success': True, 'message': 'Leave rejected.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 5. GET & POST  /api/v1/leave/policy/
# ═══════════════════════════════════════════════════════════════════════════════

class LeavePolicyView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request):
        # Prioritize explicit branch_id requested by frontend
        bid = request.GET.get('branch_id') or request.GET.get('branch')
        
        # If no explicit branch is requested, default to the user's branch
        if not bid:
            bid = get_user_branch_id(request.user)
            
        qs = LeavePolicy.objects.filter(is_active=True)
        if getattr(request.user, 'organization', None):
            qs = qs.filter(branch__organization=request.user.organization)
        if bid:
            qs = qs.filter(branch_id=bid)
        return Response({'success': True, 'data': LeavePolicySerializer(qs, many=True).data})

    def post(self, request):
        role = _user_role(request.user)
        if role not in POLICY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = LeavePolicyInputSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        bid = get_user_branch_id(request.user) or request.data.get('branch_id') or request.data.get('branch')
        if not bid:
            return Response({'success': False, 'message': 'Branch required.'}, status=status.HTTP_400_BAD_REQUEST)

        from branch.models import Branch
        if not Branch.objects.filter(id=bid).exists():
            return Response({'success': False, 'message': 'Invalid branch_id. Branch does not exist.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            policy, created = LeavePolicy.objects.update_or_create(
                branch_id=bid, leave_type=ser.validated_data['leave_type'],
                defaults=ser.validated_data,
            )
            
            return Response({
                'success': True,
                'message': 'Policy created.' if created else 'Policy updated.',
                'data': LeavePolicySerializer(policy).data,
            }, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
        except Exception as e:
            return Response({'success': False, 'message': f'Database error: {str(e)}'}, status=status.HTTP_400_BAD_REQUEST)


class LeavePolicyDetailView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request, policy_id):
        try:
            qs = LeavePolicy.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            policy = qs.get(id=policy_id)
            return Response({'success': True, 'data': LeavePolicySerializer(policy).data})
        except LeavePolicy.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    def patch(self, request, policy_id):
        role = _user_role(request.user)
        if role not in POLICY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = LeavePolicy.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            policy = qs.get(id=policy_id)
        except LeavePolicy.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        allowed = ['annual_quota', 'max_club_days', 'min_advance_days', 'allow_half_day', 'sandwich_rule', 'carry_forward', 'max_carry_days']
        for k, v in request.data.items():
            if k in allowed:
                setattr(policy, k, v)
        policy.save()
        return Response({'success': True, 'message': 'Policy updated.', 'data': LeavePolicySerializer(policy).data})

    def delete(self, request, policy_id):
        """DELETE /api/v1/leave/policy/{id}/ — deactivate a leave policy."""
        role = _user_role(request.user)
        if role not in POLICY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            qs = LeavePolicy.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            policy = qs.get(id=policy_id)
        except LeavePolicy.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        policy.is_active = False
        policy.save(update_fields=['is_active'])
        return Response({'success': True, 'message': 'Leave policy deactivated.'})


# ═══════════════════════════════════════════════════════════════════════════════
# 6. GET  /api/v1/leave/balance/
# ═══════════════════════════════════════════════════════════════════════════════

class LeaveBalanceView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request):
        year = timezone.now().year
        balances = LeaveBalance.objects.filter(user=request.user, year=year, leave_type__in=['paid', 'sick', 'casual'])
        
        if not balances.exists():
            bid = get_user_branch_id(request.user)
            from branch.models import Branch
            if not bid and getattr(request.user, 'organization', None):
                # Fallback for super_admin who has no specific branch
                branch = Branch.objects.filter(organization=request.user.organization).first()
                if branch:
                    bid = branch.id
                    
            if bid:
                branch = Branch.objects.filter(id=bid).first()
                if branch:
                    from .utils import initialize_leave_balances_for_year
                    initialize_leave_balances_for_year(branch, year)
                    balances = LeaveBalance.objects.filter(user=request.user, year=year, leave_type__in=['paid', 'sick', 'casual'])

        return Response({'success': True, 'data': LeaveBalanceSerializer(balances, many=True).data})


class LeaveBalanceUserView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request, user_id):
        role = _user_role(request.user)
        if role not in ADMIN_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        
        try:
            year = int(request.GET.get('year', timezone.now().year))
        except ValueError:
            year = timezone.now().year
            
        qs = LeaveBalance.objects.filter(user_id=user_id, year=year, leave_type__in=['paid', 'sick', 'casual'])
        if getattr(request.user, 'organization', None):
            qs = qs.filter(user__organization=request.user.organization)
            
        if not qs.exists():
            from django.contrib.auth import get_user_model
            User = get_user_model()
            target_user = User.objects.filter(id=user_id).first()
            if target_user:
                bid = get_user_branch_id(target_user)
                from branch.models import Branch
                if not bid and getattr(target_user, 'organization', None):
                    branch = Branch.objects.filter(organization=target_user.organization).first()
                    if branch:
                        bid = branch.id
                if bid:
                    branch = Branch.objects.filter(id=bid).first()
                    if branch:
                        from .utils import initialize_leave_balances_for_year
                        initialize_leave_balances_for_year(branch, year)
                        qs = LeaveBalance.objects.filter(user_id=user_id, year=year, leave_type__in=['paid', 'sick', 'casual'])
                        if getattr(request.user, 'organization', None):
                            qs = qs.filter(user__organization=request.user.organization)

        return Response({'success': True, 'data': LeaveBalanceSerializer(qs, many=True).data})


# ═══════════════════════════════════════════════════════════════════════════════
# 7. GET & POST  /api/v1/leave/late-entries/
# ═══════════════════════════════════════════════════════════════════════════════

class LateEntryListCreateView(APIView):
    # permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['user', 'is_penalized', 'penalty_type']
    search_fields = ['user__name', 'notes']
    ordering_fields = '__all__'

    def get(self, request):
        role = _user_role(request.user)
        if role in LATE_ENTRY_ADMIN + ['super_admin']:
            qs = LateEntryRecord.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(branch__organization=request.user.organization)
            if role != 'super_admin':
                branch_ids = get_user_branch_ids(request.user)
                if branch_ids:
                    qs = qs.filter(branch_id__in=branch_ids)
        else:
            qs = LateEntryRecord.objects.filter(user=request.user)

        user_id = request.GET.get('user_id')
        if user_id and role in LATE_ENTRY_ADMIN + ['super_admin']:
            qs = qs.filter(user_id=user_id)

        is_penalized = request.GET.get('is_penalized')
        if is_penalized is not None:
            qs = qs.filter(is_penalized=is_penalized.lower() == 'true')

        # Date range filters
        from_date = request.GET.get('from_date')
        to_date = request.GET.get('to_date')
        if from_date:
            qs = qs.filter(date__gte=from_date)
        if to_date:
            qs = qs.filter(date__lte=to_date)

        qs = apply_filters(self, request, qs)

        return paginate_queryset(qs, request, LateEntryRecordSerializer)

    def post(self, request):
        role = _user_role(request.user)
        if role not in LATE_ENTRY_ADMIN + ['super_admin']:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = LateEntryCreateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data
        start_dt = datetime.combine(d['date'], d['actual_time'])
        expected_dt = datetime.combine(d['date'], d['expected_time'])
        late_min = max(0, int((start_dt - expected_dt).total_seconds() / 60))

        bid = get_user_branch_id(request.user) or request.data.get('branch_id')
        if not bid:
            from django.contrib.auth import get_user_model
            User = get_user_model()
            target_user = User.objects.filter(id=d['user_id']).first()
            if target_user:
                bid = get_user_branch_id(target_user)
        
        if not bid:
            return Response({'success': False, 'message': 'Branch ID could not be determined. Please provide branch_id.'}, status=status.HTTP_400_BAD_REQUEST)

        # Get grace from policy
        from payroll.models import LateEntryPolicy
        policy = LateEntryPolicy.objects.filter(branch_id=bid, is_active=True).first()
        grace = policy.grace_period_minutes if policy else 15

        record = LateEntryRecord.objects.create(
            user_id=d['user_id'], branch_id=bid, date=d['date'],
            expected_time=d['expected_time'], actual_time=d['actual_time'],
            late_minutes=late_min, grace_minutes=grace,
            is_penalized=late_min > grace,
            penalty_type=d.get('penalty_type', '') if late_min > grace else '',
            notes=d.get('notes', ''), recorded_by=request.user,
        )

        # Check late entry threshold
        from django.contrib.auth import get_user_model
        User = get_user_model()
        try:
            target_user = User.objects.get(id=d['user_id'])
            check_late_entry_threshold(target_user, d['date'].month, d['date'].year)
        except User.DoesNotExist:
            pass

        return Response({
            'success': True, 'message': 'Late entry recorded.',
            'data': LateEntryRecordSerializer(record).data,
        }, status=status.HTTP_201_CREATED)


class LateEntryDetailView(APIView):
    """GET, PATCH, DELETE /api/v1/leave/late-entries/{entry_id}/"""
    # permission_classes = [IsAuthenticated]

    def _get_entry(self, request, entry_id, is_read=False):
        qs = LateEntryRecord.objects.all()
        if getattr(request.user, 'organization', None):
            qs = qs.filter(branch__organization=request.user.organization)
            
        role = _user_role(request.user)
        if not is_read and role not in LATE_ENTRY_ADMIN + ['super_admin']:
            return None, Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        
        if is_read and role not in LATE_ENTRY_ADMIN + ['super_admin']:
            qs = qs.filter(user=request.user)
            
        try:
            return qs.get(id=entry_id), None
        except LateEntryRecord.DoesNotExist:
            return None, Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    def get(self, request, entry_id):
        record, err = self._get_entry(request, entry_id, is_read=True)
        if err:
            return err
        return Response({'success': True, 'data': LateEntryRecordSerializer(record).data})

    def patch(self, request, entry_id):
        record, err = self._get_entry(request, entry_id)
        if err:
            return err
        for field in ['is_penalized', 'penalty_type', 'notes']:
            if field in request.data:
                setattr(record, field, request.data[field])
        record.save()
        check_late_entry_threshold(record.user, record.date.month, record.date.year)
        return Response({'success': True, 'message': 'Late entry updated.', 'data': LateEntryRecordSerializer(record).data})

    def delete(self, request, entry_id):
        record, err = self._get_entry(request, entry_id)
        if err:
            return err
        target_user = record.user
        m = record.date.month
        y = record.date.year
        record.delete()
        check_late_entry_threshold(target_user, m, y)
        return Response({'success': True, 'message': 'Late entry deleted.'}, status=status.HTTP_200_OK)


# ═══════════════════════════════════════════════════════════════════════════════
# 8. GET, POST, DELETE  /api/v1/leave/public-holidays/
# ═══════════════════════════════════════════════════════════════════════════════

class PublicHolidayListCreateView(APIView):
    # permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['year']
    search_fields = ['name']
    ordering_fields = '__all__'

    def get(self, request):
        qs = PublicHoliday.objects.all()
        if getattr(request.user, 'organization', None):
            qs = qs.filter(organization=request.user.organization)

        year = request.GET.get('year')
        if year:
            qs = qs.filter(year=year)

        qs = apply_filters(self, request, qs)

        return Response({'success': True, 'data': PublicHolidaySerializer(qs, many=True).data})

    def post(self, request):
        role = _user_role(request.user)
        if role not in HOLIDAY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        ser = PublicHolidayCreateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        organization = getattr(request.user, 'organization', None)

        d = ser.validated_data
        from django.utils import timezone
        today = timezone.localtime(timezone.now()).date()
        current_year = today.year

        # If date is in the past, allow current year OR previous December during January rollover
        from attendance.utils import is_retroactive_holiday_date_allowed
        if d['date'] < today and not is_retroactive_holiday_date_allowed(d['date'], today=today):
            return Response({
                'success': False,
                'message': f"Cannot declare past holidays for previous years ({d['date'].year}). Past holidays are allowed for the current year ({current_year}) or previous December during January only."
            }, status=status.HTTP_400_BAD_REQUEST)

        if PublicHoliday.objects.filter(organization=organization, date=d['date']).exists():
            return Response({'success': False, 'message': 'Holiday already exists for this date.'}, status=status.HTTP_409_CONFLICT)

        try:
            holiday = PublicHoliday.objects.create(
                organization=organization,
                date=d['date'],
                name=d['name'],
                year=d['date'].year,
                created_by=request.user
            )
            # Attendance & non-disbursed payslip sync is handled automatically
            # by the post_save signal (fix_attendance_on_holiday_save).

            # Notify all active non-super_admin users in the organization
            from django.contrib.auth import get_user_model
            from chat.notifications import send_system_notification
            User = get_user_model()
            users_qs = User.objects.filter(is_active=True).exclude(
                get_role_filter_q(['super_admin'])
            ).exclude(is_superuser=True)
            if organization:
                users_qs = users_qs.filter(organization=organization)
            
            for uid in users_qs.values_list('id', flat=True):
                send_system_notification(
                    user_id=str(uid),
                    title="New Public Holiday",
                    body=f"A new public holiday '{holiday.name}' has been added on {holiday.date}.",
                    metadata={"type": "public_holiday", "holiday_id": str(holiday.id)}
                )

            return Response({
                'success': True,
                'message': 'Public holiday added successfully.',
                'data': PublicHolidaySerializer(holiday).data,
            }, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'success': False, 'message': f'Database error: {str(e)}'}, status=status.HTTP_400_BAD_REQUEST)




def parse_date_value(val):
    """Parses Excel serial dates, datetime/date objects, or common string date formats."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s.lower() == 'nan':
        return None
    # Excel serial number (float or int)
    try:
        fval = float(s)
        if 20000 < fval < 60000:
            import openpyxl.utils.datetime as op_dt
            parsed = op_dt.from_excel(fval)
            if isinstance(parsed, (datetime, date)):
                return parsed.date() if isinstance(parsed, datetime) else parsed
    except Exception:
        pass
    # String date parsing
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%m/%d/%Y', '%Y/%m/%d', '%d.%m.%Y', '%d %b %Y', '%d %B %Y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


class PublicHolidayExcelUploadView(APIView):
    """
    POST /api/leave/public-holidays/upload/
    Upload Excel (.xlsx, .xls) or CSV (.csv) containing public holidays.
    Expected columns:
      - Date (required): e.g. YYYY-MM-DD, DD-MM-YYYY, or Excel date
      - Name (required): Holiday name (e.g. Diwali, Independence Day)
      - Branch (optional): Branch ID or Name for branch-specific holidays
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        role = _user_role(request.user)
        if role not in HOLIDAY_EDIT_ROLES and not getattr(request.user, 'is_superuser', False):
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        file_obj = request.FILES.get('file') or request.FILES.get('excel_file') or request.FILES.get('excel')
        if not file_obj:
            return Response({
                'success': False,
                'message': 'No file uploaded. Please upload an Excel (.xlsx, .xls) or CSV (.csv) file with holidays.'
            }, status=status.HTTP_400_BAD_REQUEST)

        filename = file_obj.name.lower()
        rows = []
        try:
            if filename.endswith('.xlsx'):
                import openpyxl
                wb = openpyxl.load_workbook(file_obj, data_only=True)
                ws = wb.active
                for r in ws.iter_rows(values_only=True):
                    if any(cell is not None and str(cell).strip() != '' for cell in r):
                        rows.append(list(r))
            elif filename.endswith('.csv'):
                import csv, io
                content = file_obj.read()
                try:
                    text = content.decode('utf-8')
                except UnicodeDecodeError:
                    text = content.decode('latin-1')
                reader = csv.reader(io.StringIO(text))
                for r in reader:
                    if any(str(cell).strip() != '' for cell in r):
                        rows.append(r)
            elif filename.endswith('.xls'):
                import pandas as pd
                df = pd.read_excel(file_obj)
                headers = [str(c) for c in df.columns]
                rows.append(headers)
                for r in df.itertuples(index=False):
                    rows.append(list(r))
            else:
                return Response({
                    'success': False,
                    'message': 'Unsupported file format. Please upload an Excel (.xlsx, .xls) or CSV (.csv) file.'
                }, status=status.HTTP_400_BAD_REQUEST)
        except Exception as read_err:
            logger.error(f"Error reading holiday file: {read_err}")
            return Response({
                'success': False,
                'message': f"Failed to read file: {str(read_err)}"
            }, status=status.HTTP_400_BAD_REQUEST)

        if not rows:
            return Response({
                'success': False,
                'message': 'The uploaded file is empty or contains no readable rows.'
            }, status=status.HTTP_400_BAD_REQUEST)

        # Detect headers
        header_row = [str(c).strip().lower().replace('_', ' ').replace('-', ' ') for c in rows[0]]
        date_idx = None
        name_idx = None
        branch_idx = None

        date_aliases = ['date', 'holiday date', 'holidaydate', 'day']
        name_aliases = ['name', 'holiday name', 'holidayname', 'holiday', 'title', 'reason', 'description']
        branch_aliases = ['branch', 'branch name', 'branch id']

        for idx, h in enumerate(header_row):
            if date_idx is None and any(alias in h for alias in date_aliases):
                date_idx = idx
            elif name_idx is None and any(alias in h for alias in name_aliases):
                name_idx = idx
            elif branch_idx is None and any(alias in h for alias in branch_aliases):
                branch_idx = idx

        if date_idx is not None and name_idx is not None:
            start_index = 1
        else:
            p0 = parse_date_value(rows[0][0]) if len(rows[0]) > 0 else None
            if p0 is not None:
                date_idx = 0
                name_idx = 1
                start_index = 0
            else:
                date_idx = 0
                name_idx = 1
                start_index = 1

        today = timezone.localtime(timezone.now()).date()
        current_year = today.year
        organization = getattr(request.user, 'organization', None)

        created_holidays = []
        updated_holidays = []
        skipped_holidays = []
        row_errors = []

        data_rows = rows[start_index:]
        for row_num, row in enumerate(data_rows, start=start_index + 1):
            if len(row) <= max(date_idx, name_idx):
                continue
            raw_date = row[date_idx]
            raw_name = row[name_idx]

            if (raw_date is None or str(raw_date).strip() == '') and (raw_name is None or str(raw_name).strip() == ''):
                continue

            parsed_date = parse_date_value(raw_date)
            if not parsed_date:
                row_errors.append({
                    'row': row_num,
                    'date': str(raw_date),
                    'error': f"Invalid date: '{raw_date}'. Expected format YYYY-MM-DD or DD-MM-YYYY."
                })
                continue

            holiday_name = str(raw_name).strip() if raw_name is not None else ''
            if not holiday_name or holiday_name.lower() == 'nan':
                row_errors.append({
                    'row': row_num,
                    'date': str(parsed_date),
                    'error': "Holiday name is required."
                })
                continue

            # Allow current year or previous December during January rollover for past dates
            from attendance.utils import is_retroactive_holiday_date_allowed
            if parsed_date < today and not is_retroactive_holiday_date_allowed(parsed_date, today=today):
                row_errors.append({
                    'row': row_num,
                    'date': str(parsed_date),
                    'error': f"Cannot declare past holidays for previous years ({parsed_date.year}). Past holidays are allowed for current year ({current_year}) or previous December during January only."
                })
                continue

            # Branch resolution
            branch_obj = None
            if branch_idx is not None and len(row) > branch_idx and row[branch_idx]:
                raw_b = str(row[branch_idx]).strip()
                if raw_b and raw_b.lower() != 'nan':
                    from branch.models import Branch
                    try:
                        branch_obj = Branch.objects.filter(id=raw_b).first() or Branch.objects.filter(name__iexact=raw_b).first()
                    except Exception:
                        branch_obj = None

            # Check if holiday exists
            existing = PublicHoliday.objects.filter(organization=organization, date=parsed_date).first()
            if existing:
                needs_save = False
                update_fields = []
                if existing.name != holiday_name:
                    existing.name = holiday_name
                    needs_save = True
                    update_fields.append('name')
                if branch_obj and existing.branch != branch_obj:
                    existing.branch = branch_obj
                    needs_save = True
                    update_fields.append('branch')

                if needs_save:
                    existing.save(update_fields=update_fields)
                    updated_holidays.append({
                        'id': str(existing.id),
                        'date': str(existing.date),
                        'name': existing.name,
                        'status': 'updated'
                    })
                else:
                    skipped_holidays.append({
                        'id': str(existing.id),
                        'date': str(existing.date),
                        'name': existing.name,
                        'status': 'already_exists'
                    })
            else:
                new_holiday = PublicHoliday.objects.create(
                    organization=organization,
                    branch=branch_obj,
                    date=parsed_date,
                    name=holiday_name,
                    year=parsed_date.year,
                    created_by=request.user if request.user.is_authenticated else None
                )
                created_holidays.append({
                    'id': str(new_holiday.id),
                    'date': str(new_holiday.date),
                    'name': new_holiday.name,
                    'status': 'created'
                })

        # Send notifications if any holidays created
        if created_holidays:
            try:
                from django.contrib.auth import get_user_model
                from chat.notifications import send_system_notification
                User = get_user_model()
                users_qs = User.objects.filter(is_active=True).exclude(
                    get_role_filter_q(['super_admin'])
                ).exclude(is_superuser=True)
                if organization:
                    users_qs = users_qs.filter(organization=organization)
                
                holiday_count = len(created_holidays)
                body = (
                    f"A new public holiday '{created_holidays[0]['name']}' has been added on {created_holidays[0]['date']}."
                    if holiday_count == 1 else
                    f"{holiday_count} new public holidays have been uploaded and scheduled."
                )
                for uid in users_qs.values_list('id', flat=True):
                    send_system_notification(
                        user_id=str(uid),
                        title="New Public Holidays",
                        body=body,
                        metadata={"type": "public_holiday", "count": holiday_count}
                    )
            except Exception as notif_err:
                logger.error(f"Failed to send holiday notifications: {notif_err}")

        total_processed = len(created_holidays) + len(updated_holidays) + len(skipped_holidays)
        status_code = status.HTTP_201_CREATED if created_holidays else status.HTTP_200_OK

        return Response({
            'success': True,
            'message': (
                f"Holiday upload processed: {len(created_holidays)} created, "
                f"{len(updated_holidays)} updated, {len(skipped_holidays)} skipped"
                + (f", {len(row_errors)} errors." if row_errors else ".")
            ),
            'summary': {
                'total_rows': len(data_rows),
                'processed': total_processed,
                'created': len(created_holidays),
                'updated': len(updated_holidays),
                'skipped': len(skipped_holidays),
                'errors_count': len(row_errors),
            },
            'created_holidays': created_holidays,
            'updated_holidays': updated_holidays,
            'skipped_holidays': skipped_holidays,
            'errors': row_errors,
        }, status=status_code)


class PublicHolidayExcelTemplateView(APIView):
    """
    GET /api/leave/public-holidays/template/
    Download a sample Excel template for uploading public holidays.
    """
    def get(self, request):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from django.http import HttpResponse

        wb = Workbook()
        ws = wb.active
        ws.title = "Public Holidays"

        headers = ["Date", "Holiday Name", "Description (Optional)"]
        ws.append(headers)

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
        alignment = Alignment(horizontal="center", vertical="center")

        for col_num in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_num)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = alignment

        from django.utils import timezone
        year = timezone.localtime(timezone.now()).year
        sample_rows = [
            [f"{year}-01-26", "Republic Day", "National Holiday"],
            [f"{year}-08-15", "Independence Day", "National Holiday"],
            [f"{year}-10-02", "Gandhi Jayanti", "National Holiday"],
        ]
        for r in sample_rows:
            ws.append(r)

        ws.column_dimensions['A'].width = 18
        ws.column_dimensions['B'].width = 30
        ws.column_dimensions['C'].width = 30

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response['Content-Disposition'] = 'attachment; filename="public_holidays_template.xlsx"'
        wb.save(response)
        return response

class PublicHolidayDetailView(APIView):
    # permission_classes = [IsAuthenticated]

    def get(self, request, holiday_id):
        try:
            qs = PublicHoliday.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(organization=request.user.organization)
            holiday = qs.get(id=holiday_id)
            return Response({'success': True, 'data': PublicHolidaySerializer(holiday).data})
        except PublicHoliday.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    def patch(self, request, holiday_id):
        """PATCH /api/v1/leave/public-holidays/{id}/ — update a public holiday."""
        role = _user_role(request.user)
        if role not in HOLIDAY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = PublicHoliday.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(organization=request.user.organization)
            holiday = qs.get(id=holiday_id)
        except PublicHoliday.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        old_date = holiday.date
        if 'name' in request.data:
            holiday.name = request.data['name']
        if 'date' in request.data:
            from datetime import date as _date
            from django.utils import timezone
            new_date = request.data['date']
            if isinstance(new_date, str):
                new_date = _date.fromisoformat(new_date)

            today = timezone.localtime(timezone.now()).date()
            current_year = today.year

            # Allow current year or previous December during January rollover for past dates
            from attendance.utils import is_retroactive_holiday_date_allowed
            if new_date < today and not is_retroactive_holiday_date_allowed(new_date, today=today):
                return Response({
                    'success': False,
                    'message': f"Cannot update past holidays to previous years ({new_date.year}). Past holidays are allowed for the current year ({current_year}) or previous December during January only."
                }, status=status.HTTP_400_BAD_REQUEST)

            holiday.date = new_date
            holiday.year = new_date.year
        holiday.save()

        # If the holiday moved to a different month/year, also resync the old month's payslips
        if old_date != holiday.date and (old_date.month != holiday.date.month or old_date.year != holiday.date.year):
            try:
                from payroll.utils import sync_payslips_for_attendance_change
                sync_payslips_for_attendance_change(
                    target_date=old_date,
                    branch=getattr(holiday, 'branch', None),
                    organization=getattr(holiday, 'organization', None),
                    include_approved=True,
                )
            except Exception as sync_err:
                logger.error(f"Failed to resync old month payslips on holiday date change: {sync_err}")

        return Response({'success': True, 'message': 'Holiday updated.', 'data': PublicHolidaySerializer(holiday).data})

    def delete(self, request, holiday_id):
        role = _user_role(request.user)
        if role not in HOLIDAY_EDIT_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            qs = PublicHoliday.objects.all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(organization=request.user.organization)
            holiday = qs.get(id=holiday_id)
        except PublicHoliday.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        holiday.delete()
        return Response({'success': True, 'message': 'Public holiday deleted.'})


# ═══════════════════════════════════════════════════════════════════════════════
# Student Leave APIs
# Mirrors the faculty/staff leave flow but tied to Student profiles.
# POST   /api/v1/leave/student/           — apply (student) or create (admin)
# GET    /api/v1/leave/student/           — list (admin sees all; student sees own)
# GET    /api/v1/leave/student/<id>/      — detail
# PATCH  /api/v1/leave/student/<id>/      — edit (student, while pending)
# DELETE /api/v1/leave/student/<id>/      — cancel (student, while pending)
# POST   /api/v1/leave/student/<id>/approve/ — approve (parent or admin)
# POST   /api/v1/leave/student/<id>/reject/  — reject (parent or admin)
# ═══════════════════════════════════════════════════════════════════════════════

STUDENT_LEAVE_ADMIN_ROLES = ['super_admin', 'branch_manager', 'admin_senior_executive', 'admin_executive']


class StudentLeaveListCreateView(APIView):
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'leave_type', 'student']
    search_fields = ['student__first_name', 'student__surname', 'reason']
    ordering_fields = ['created_at', 'from_date', 'to_date', 'status', 'leave_type', 'reviewed_at']

    def get(self, request):
        role = _user_role(request.user)
        if role in STUDENT_LEAVE_ADMIN_ROLES:
            qs = StudentLeaveApplication.objects.select_related('student', 'reviewed_by', 'received_by').all()
            if getattr(request.user, 'organization', None):
                qs = qs.filter(student__branch__organization=request.user.organization)
            if role != 'super_admin':
                branch_ids = get_user_branch_ids(request.user)
                if branch_ids:
                    qs = qs.filter(student__branch_id__in=branch_ids)
        elif role == 'student':
            # Student sees only their own
            try:
                from students.models import Student
                student = Student.objects.filter(user=request.user).first()
                if not student:
                    return Response({'success': False, 'message': 'Student profile not found.'}, status=status.HTTP_404_NOT_FOUND)
                qs = StudentLeaveApplication.objects.filter(student=student).select_related('reviewed_by', 'received_by')
            except Exception:
                return Response({'success': False, 'message': 'Student profile not found.'}, status=status.HTTP_404_NOT_FOUND)
        elif role == 'parents':
            try:
                from students.models import Student
                students = Student.objects.filter(parent_links__parent=request.user)
                if not students.exists():
                    return Response({'success': False, 'message': 'No linked students found.'}, status=status.HTTP_404_NOT_FOUND)
                qs = StudentLeaveApplication.objects.filter(student__in=students).select_related('reviewed_by', 'received_by')
            except Exception:
                return Response({'success': False, 'message': 'Parent profile not found.'}, status=status.HTTP_404_NOT_FOUND)
        else:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # Optional filters
        for param, field in [('status', 'status'), ('leave_type', 'leave_type')]:
            val = request.GET.get(param)
            if val:
                qs = qs.filter(**{field: val})

        from_date = request.GET.get('from_date')
        to_date = request.GET.get('to_date')
        if from_date:
            qs = qs.filter(from_date__gte=from_date)
        if to_date:
            qs = qs.filter(to_date__lte=to_date)

        qs = apply_filters(self, request, qs)
        return paginate_queryset(qs, request, StudentLeaveListSerializer, serializer_context={'request': request})

    def post(self, request):
        role = _user_role(request.user)

        ser = StudentLeaveCreateSerializer(data=request.data)
        if not ser.is_valid():
            return Response({'success': False, 'message': 'Validation failed.', 'errors': ser.errors}, status=status.HTTP_400_BAD_REQUEST)

        d = ser.validated_data

        # Resolve which student this is for
        if role == 'student':
            try:
                from students.models import Student
                student = Student.objects.filter(user=request.user).first()
                if not student:
                    return Response({'success': False, 'message': 'Student profile not found.'}, status=status.HTTP_404_NOT_FOUND)
            except Exception:
                return Response({'success': False, 'message': 'Student profile not found.'}, status=status.HTTP_404_NOT_FOUND)
        elif role in STUDENT_LEAVE_ADMIN_ROLES:
            # Admin must pass student_id
            student_id = request.data.get('student_id') or request.data.get('student')
            if not student_id:
                return Response({'success': False, 'message': 'student_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                from students.models import Student
                student = Student.objects.get(id=student_id)
            except Exception:
                return Response({'success': False, 'message': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)
        elif role == 'parents':
            student_id = request.data.get('student_id')
            if not student_id:
                return Response({'success': False, 'message': 'student_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                from students.models import Student, ParentLink
                student = Student.objects.get(id=student_id)
                if not ParentLink.objects.filter(parent=request.user, student=student).exists():
                    return Response({'success': False, 'message': 'Student not found or access denied.'}, status=status.HTTP_404_NOT_FOUND)
            except Exception:
                return Response({'success': False, 'message': 'Student not found or access denied.'}, status=status.HTTP_404_NOT_FOUND)
        else:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # Holiday check
        from branch.models import Branch
        bid = student.branch_id if student else get_user_branch_id(request.user)
        branch_obj = Branch.objects.filter(id=bid).first() if bid else None
        
        holidays = PublicHoliday.objects.filter(
            date__gte=d['from_date'],
            date__lte=d['to_date']
        )
        if branch_obj and getattr(branch_obj, 'organization_id', None):
            holidays = holidays.filter(
                models.Q(organization_id=branch_obj.organization_id) | 
                models.Q(branch_id=bid)
            )
        elif bid:
            holidays = holidays.filter(branch_id=bid)
        else:
            holidays = holidays.none()
            
        if holidays.exists():
            unique_holidays = {}
            for h in holidays:
                if h.date not in unique_holidays:
                    unique_holidays[h.date] = h.name
            holiday_names = ", ".join([f"{name} ({date})" for date, name in unique_holidays.items()])
            return Response({
                'success': False,
                'message': f"Cannot apply for leave on public holidays: {holiday_names}."
            }, status=status.HTTP_400_BAD_REQUEST)

        # Role-based parent approval logic (per requirement):
        # - If applied by parent: set parent_consulted=True → only 1 approval (admin)
        # - If applied by student: set parent_consulted=False → first requires parent approval
        now = timezone.now()
        today = now.date()
        if role == 'parents':
            parent_consulted = True
            parent_signature_date = d.get('parent_signature_date') or today
            received_by = request.user
            create_message = 'Leave application submitted by parent (direct to admin approval).'
        elif role == 'student':
            parent_consulted = False
            parent_signature_date = None
            received_by = None
            create_message = 'Leave application submitted by student. Parent approval required first.'
        else:
            parent_consulted = d.get('parent_consulted', False)
            parent_signature_date = d.get('parent_signature_date')
            received_by = request.user
            create_message = 'Leave application submitted.'

        app = StudentLeaveApplication.objects.create(
            student=student,
            leave_type=d['leave_type'],
            from_date=d['from_date'],
            to_date=d['to_date'],
            from_time=d.get('from_time'),
            to_time=d.get('to_time'),
            reason=d['reason'],
            is_capable_of_proof=d.get('is_capable_of_proof', False),
            proof_document=d.get('proof_document'),
            parent_consulted=parent_consulted,
            parent_signature_date=parent_signature_date,
            received_by=received_by,
        )

        # Notifications based on who applied
        if role == 'student':
            # Notify all linked parents for approval
            try:
                from students.models import ParentLink
                parents = ParentLink.objects.filter(
                    student=student, parent__is_active=True
                ).select_related('parent')
                for pl in parents:
                    notify(
                        str(pl.parent.id),
                        title="Student Leave Request - Parent Approval Needed",
                        body=f"{student.full_name or student.first_name} applied for {d['leave_type']} leave ({d['from_date']} to {d['to_date']}). Please review and approve via the app.",
                        metadata={"student_leave_id": str(app.id), "step": "parent_approval"},
                        action_required=True,
                    )
            except:
                pass
        elif role == 'parents':
            # Notify admins
            try:
                admins = []
                org = getattr(request.user, 'organization', None)
                bid = get_user_branch_id(request.user)
                if org:
                    from django.contrib.auth import get_user_model
                    User = get_user_model()
                    admin_qs = User.objects.filter(
                        get_role_filter_q([r for r in STUDENT_LEAVE_ADMIN_ROLES if r != 'super_admin']),
                        is_active=True,
                        organization=org
                    ).exclude(get_role_filter_q(['super_admin'])).exclude(is_superuser=True)
                    if bid:
                        admin_qs = admin_qs.filter(
                            models.Q(branch_id=bid) | models.Q(branch_id__isnull=True)
                        )
                    admins = list(admin_qs)
                for admin_user in admins:
                    if admin_user.id != request.user.id:
                        notify(
                            str(admin_user.id),
                            title="New Student Leave Application by Parent",
                            body=f"Parent has submitted leave for student. Ready for your approval.",
                            metadata={"student_leave_id": str(app.id), "step": "admin_approval"},
                            action_required=True,
                        )
            except:
                pass

        return Response({
            'success': True,
            'message': create_message,
            'data': StudentLeaveDetailSerializer(app, context={'request': request}).data,
        }, status=status.HTTP_201_CREATED)


class StudentLeaveDetailView(APIView):
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def _get_leave(self, request, leave_id):
        try:
            qs = StudentLeaveApplication.objects.select_related('student', 'reviewed_by', 'received_by')
            if getattr(request.user, 'organization', None):
                qs = qs.filter(student__branch__organization=request.user.organization)
            return qs.get(id=leave_id)
        except StudentLeaveApplication.DoesNotExist:
            return None

    def _is_own(self, request, app):
        """Check if the requesting student or parent owns this leave."""
        role = _user_role(request.user)
        if role == 'student':
            try:
                from students.models import Student
                student = Student.objects.filter(user=request.user).first()
                return student and app.student_id == student.id
            except Exception:
                return False
        elif role == 'parents':
            # Use shared helper for parent link check
            return _is_parent_of(request.user, app.student if hasattr(app, 'student') else None)
        return False

    def get(self, request, leave_id):
        app = self._get_leave(request, leave_id)
        if app is None:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        role = _user_role(request.user)
        if role not in STUDENT_LEAVE_ADMIN_ROLES and not self._is_own(request, app):
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'success': True, 'data': StudentLeaveDetailSerializer(app, context={'request': request}).data})

    def patch(self, request, leave_id):
        app = self._get_leave(request, leave_id)
        if app is None:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not self._is_own(request, app):
            return Response({'success': False, 'message': 'Only the student can edit their own leave.'}, status=status.HTTP_403_FORBIDDEN)
        if app.status != 'pending':
            return Response({'success': False, 'message': 'Can only edit pending applications.'}, status=status.HTTP_400_BAD_REQUEST)

        allowed_fields = ['from_date', 'to_date', 'from_time', 'to_time', 'reason',
                          'is_capable_of_proof', 'parent_consulted', 'parent_signature_date']
        for key, val in request.data.items():
            if key in allowed_fields:
                setattr(app, key, val)
        app.save()
        return Response({
            'success': True,
            'message': 'Leave updated.',
            'data': StudentLeaveDetailSerializer(app, context={'request': request}).data,
        })

    def delete(self, request, leave_id):
        app = self._get_leave(request, leave_id)
        if app is None:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not self._is_own(request, app):
            return Response({'success': False, 'message': 'Only the student can cancel their own leave.'}, status=status.HTTP_403_FORBIDDEN)
        if app.status != 'pending':
            return Response({'success': False, 'message': 'Can only cancel pending applications.'}, status=status.HTTP_400_BAD_REQUEST)

        app.status = 'cancelled'
        app.save(update_fields=['status'])
        sync_user_sandwich_leaves(app.applied_by, branch=app.branch)

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='student_leave',
                record_id=app.id,
                is_final=True,
                exclude_user=getattr(app.student, 'user', None),
                action_status='cancelled',
            )
        except Exception as notif_e:
            logger.error(f"[Student Leave Cancel] mark_approval_notification_as_read error: {notif_e}")

        return Response({'success': True, 'message': 'Leave cancelled.'})


class StudentLeaveApproveView(APIView):

    def _notify_admins(self, app):
        """Notify relevant admins that parent approval is complete."""
        try:
            from django.contrib.auth import get_user_model
            User = get_user_model()
            org = getattr(getattr(app.student, 'branch', None), 'organization', None)
            bid = getattr(app.student, 'branch_id', None)
            admin_qs = User.objects.filter(
                get_role_filter_q([r for r in STUDENT_LEAVE_ADMIN_ROLES if r != 'super_admin']),
                is_active=True
            ).exclude(get_role_filter_q(['super_admin'])).exclude(is_superuser=True)
            if org:
                admin_qs = admin_qs.filter(organization=org)
            if bid:
                admin_qs = admin_qs.filter(
                    models.Q(branch_id=bid) | models.Q(branch_id__isnull=True)
                )
            for admin_user in admin_qs:
                notify(
                    str(admin_user.id),
                    title="Student Leave Ready for Admin Approval",
                    body=f"Parent approval completed for {app.student}'s {app.leave_type} leave. Please review.",
                    metadata={"student_leave_id": str(app.id), "step": "admin_approval"},
                    action_required=True,
                )
        except Exception:
            pass  # non-blocking

    def post(self, request, leave_id):
        role = _user_role(request.user)

        try:
            app = StudentLeaveApplication.objects.select_related('student', 'student__branch').get(id=leave_id)
        except StudentLeaveApplication.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if app.status != 'pending':
            return Response({'success': False, 'message': f'Cannot approve a leave with status "{app.status}".'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()

        # Core business logic per requirement:
        # - If applied by parent: parent_consulted=True at creation → direct admin approval (1 approval)
        # - If applied by student: parent_consulted=False → first parent must approve, then admin
        if not getattr(app, 'parent_consulted', False):
            # Student-applied leave: parent approval step
            if role == 'parents' and _is_parent_of(request.user, app.student):
                app.parent_consulted = True
                app.parent_signature_date = now.date()
                if not app.received_by:
                    app.received_by = request.user
                app.save(update_fields=['parent_consulted', 'parent_signature_date', 'received_by'])

                try:
                    from chat.notifications import mark_approval_notification_as_read
                    mark_approval_notification_as_read(
                        approval_type='student_leave',
                        record_id=app.id,
                        user=request.user,
                        step='parent_approval',
                        exclude_user=getattr(app.student, 'user', None),
                        action_status='approved',
                    )
                except Exception as notif_e:
                    logger.error(f"[Student Leave Parent Approve] mark_approval_notification_as_read error: {notif_e}")

                self._notify_admins(app)

                return Response({
                    'success': True,
                    'message': 'Parent approval recorded. Leave now pending final admin approval.',
                    'data': StudentLeaveDetailSerializer(app, context={'request': request}).data,
                })
            else:
                return Response({
                    'success': False,
                    'message': 'This leave (applied by student) requires parent approval first.',
                }, status=status.HTTP_403_FORBIDDEN)

        # Parent has consulted/approved (or was applied by parent): admin final approval (one approval total)
        if role not in STUDENT_LEAVE_ADMIN_ROLES:
            return Response({'success': False, 'message': 'Permission denied. Admin role required for final approval.'}, status=status.HTTP_403_FORBIDDEN)

        app.status = 'approved'
        app.reviewed_by = request.user
        app.reviewed_at = now
        if not app.received_by:
            app.received_by = request.user
        app.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'received_by'])

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='student_leave',
                record_id=app.id,
                is_final=True,
                exclude_user=getattr(app.student, 'user', None),
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error(f"[Student Leave Approve] mark_approval_notification_as_read error: {notif_e}")

        # Notify student and parents
        try:
            from students.models import ParentLink
            # Notify student if they have a user account
            if hasattr(app.student, 'user') and app.student.user and app.student.user.id:
                notify(
                    str(app.student.user.id),
                    title="Leave Application Approved",
                    body=f"Your {app.leave_type_display if hasattr(app, 'leave_type_display') else app.leave_type} leave has been approved.",
                    metadata={"student_leave_id": str(app.id), "status": "approved"},
                )
            # Notify parents
            for pl in ParentLink.objects.filter(student=app.student, parent__is_active=True):
                notify(
                    str(pl.parent.id),
                    title="Student Leave Approved",
                    body=f"Leave request for {app.student} ({app.leave_type}) from {app.from_date} to {app.to_date} has been approved.",
                    metadata={"student_leave_id": str(app.id), "status": "approved"},
                )
        except Exception:
            pass

        return Response({
            'success': True,
            'message': 'Student leave approved successfully.',
            'data': StudentLeaveDetailSerializer(app, context={'request': request}).data,
        })


class StudentLeaveRejectView(APIView):

    def post(self, request, leave_id):
        role = _user_role(request.user)

        try:
            app = StudentLeaveApplication.objects.select_related('student', 'student__branch').get(id=leave_id)
        except StudentLeaveApplication.DoesNotExist:
            return Response({'success': False, 'message': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if app.status != 'pending':
            return Response({'success': False, 'message': f'Cannot reject a leave with status "{app.status}".'}, status=status.HTTP_400_BAD_REQUEST)

        rejection_reason = request.data.get('rejection_reason', '')
        if not rejection_reason:
            return Response({'success': False, 'message': 'rejection_reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        is_parent_approver = role == 'parents' and _is_parent_of(request.user, app.student)

        # Allow parents to reject at parent-approval stage; admins anytime for pending
        if not is_parent_approver and role not in STUDENT_LEAVE_ADMIN_ROLES:
            return Response({'success': False, 'message': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # If parent rejecting a student-submitted leave (before consulting)
        if is_parent_approver and not getattr(app, 'parent_consulted', False):
            app.rejection_reason = rejection_reason
            app.reviewed_by = request.user
            app.reviewed_at = now
            app.status = 'rejected'
            app.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'rejection_reason'])

            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='student_leave',
                    record_id=app.id,
                    is_final=True,
                    exclude_user=getattr(app.student, 'user', None),
                    action_status='rejected',
                )
            except Exception as notif_e:
                logger.error(f"[Student Leave Parent Reject] mark_approval_notification_as_read error: {notif_e}")

            # Notify student
            try:
                if hasattr(app.student, 'user') and app.student.user:
                    notify(
                        str(app.student.user.id),
                        title="Student Leave Rejected by Parent",
                        body=f"Your {app.leave_type} leave request was rejected by parent. Reason: {rejection_reason}",
                        metadata={"student_leave_id": str(app.id), "status": "rejected"},
                    )
            except Exception:
                pass
            return Response({
                'success': True,
                'message': 'Leave rejected by parent.',
                'data': StudentLeaveDetailSerializer(app, context={'request': request}).data,
            })

        # Admin rejection (for any pending, including after parent approval)
        app.status = 'rejected'
        app.reviewed_by = request.user
        app.reviewed_at = now
        app.rejection_reason = rejection_reason
        app.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'rejection_reason'])

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='student_leave',
                record_id=app.id,
                is_final=True,
                exclude_user=getattr(app.student, 'user', None),
                action_status='rejected',
            )
        except Exception as notif_e:
            logger.error(f"[Student Leave Reject] mark_approval_notification_as_read error: {notif_e}")

        # Notify student and parents
        try:
            from students.models import ParentLink
            if hasattr(app.student, 'user') and app.student.user and app.student.user.id:
                notify(
                    str(app.student.user.id),
                    title="Leave Application Rejected",
                    body=f"Your {app.leave_type} leave has been rejected. Reason: {rejection_reason}",
                    metadata={"student_leave_id": str(app.id), "status": "rejected"},
                )
            for pl in ParentLink.objects.filter(student=app.student, parent__is_active=True):
                notify(
                    str(pl.parent.id),
                    title="Student Leave Rejected",
                    body=f"Leave request for {app.student} was rejected. Reason: {rejection_reason}",
                    metadata={"student_leave_id": str(app.id), "status": "rejected"},
                )
        except Exception:
            pass

        return Response({
            'success': True,
            'message': 'Student leave rejected.',
            'data': StudentLeaveDetailSerializer(app, context={'request': request}).data,
        })

