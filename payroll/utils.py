import logging
import calendar
import re
from decimal import Decimal
from datetime import date, datetime, timedelta
from collections import defaultdict
from django.utils import timezone
from django.utils import timezone as dj_timezone

logger = logging.getLogger(__name__)


def _user_role(user):
    """Consistent with exams/views.py to support additional_roles via RoleChecker."""
    from core.utils import get_user_role
    return get_user_role(user)


def _joining_anniversary(joining_date, target_year=None, target_date=None):
    """Return the joining anniversary date, clamping leap-day to last day of month.
    Supports explicit 12-month completion detection for refund on the 13th payroll month.
    """
    if not joining_date:
        return None
    if target_date:
        # Explicit 12-month anniversary from joining
        ann_year = target_date.year
        ann_month = joining_date.month
        ann_day = min(joining_date.day, calendar.monthrange(ann_year, ann_month)[1])
        candidate = date(ann_year, ann_month, ann_day)
        # If the candidate is before the target (i.e. anniversary already passed this year),
        # roll forward to next year
        if candidate < target_date.replace(day=1):
            candidate = date(ann_year + 1, ann_month, ann_day)
        return candidate
    # Legacy per-year
    if target_year is None:
        target_year = joining_date.year
    last_day = calendar.monthrange(target_year, joining_date.month)[1]
    return date(target_year, joining_date.month, min(joining_date.day, last_day))


def get_retention_refund_amount(user, faculty_profile, month, year):
    """Return cumulative retention deductions for the completed 12-month service period.
    Refund triggers on the 13th payroll month (after full 12 months completed).
    Uses explicit 12-month anniversary detection.
    """
    joining_date = getattr(user, 'joining_date', None)
    if not joining_date and faculty_profile is not None:
        joining_date = getattr(faculty_profile, 'joining_date', None)
    if not joining_date:
        return Decimal('0')

    # Use current payroll date for anniversary calculation
    current_pay_date = date(year, month, 15)  # mid-month for comparison
    anniversary = _joining_anniversary(joining_date, target_date=current_pay_date)
    if not anniversary or (anniversary.year != year or anniversary.month != month):
        return Decimal('0')

    # Previous anniversary marks start of the 12-month window
    previous_anniversary = _joining_anniversary(joining_date, target_date=anniversary.replace(year=anniversary.year - 1))
    period_start = date(previous_anniversary.year, previous_anniversary.month, 1)
    period_end = date(anniversary.year, anniversary.month, 1)

    from django.db.models import Q, Sum
    from payroll.models import PaySlip

    month_query = Q(pk__isnull=True)
    month = period_start.month
    year_value = period_start.year
    while (year_value, month) < (period_end.year, period_end.month):
        month_query |= Q(payroll_run__year=year_value, payroll_run__month=month)
        month += 1
        if month == 13:
            month = 1
            year_value += 1

    total = PaySlip.objects.filter(user=user).filter(month_query).aggregate(
        total=Sum('retention_deduction')
    )['total']
    return Decimal(total or 0).quantize(Decimal('0.01'))


def get_retention_deduction_history(user, faculty_profile, month, year):
    """Return list of monthly retention deductions during the 12-month service period
    (shown in payslip PDF on the refund month to provide full audit trail of deductions).
    """
    joining_date = getattr(user, 'joining_date', None)
    if not joining_date and faculty_profile is not None:
        joining_date = getattr(faculty_profile, 'joining_date', None)
    if not joining_date or not user:
        return []

    current_pay_date = date(year, month, 15)
    anniversary = _joining_anniversary(joining_date, target_date=current_pay_date)
    if not anniversary or (anniversary.year != year or anniversary.month != month):
        return []  # History shown only on the exact refund/anniversary payroll month

    previous_anniversary = _joining_anniversary(
        joining_date, target_date=anniversary.replace(year=anniversary.year - 1)
    )
    period_start = date(previous_anniversary.year, previous_anniversary.month, 1)
    period_end = date(anniversary.year, anniversary.month, 1)

    from django.db.models import Q
    from payroll.models import PaySlip

    month_query = Q(pk__isnull=True)
    m = period_start.month
    y = period_start.year
    while (y, m) < (period_end.year, period_end.month):
        month_query |= Q(payroll_run__year=y, payroll_run__month=m)
        m += 1
        if m == 13:
            m = 1
            y += 1

    payslips = PaySlip.objects.filter(
        user=user
    ).filter(month_query).order_by('payroll_run__year', 'payroll_run__month')

    history = []
    for ps in payslips:
        if ps.retention_deduction and ps.retention_deduction > 0:
            month_name = calendar.month_name[ps.payroll_run.month][:3]
            history.append({
                'month': f"{month_name} {ps.payroll_run.year}",
                'amount': float(ps.retention_deduction.quantize(Decimal('0.01'))),
            })
    return history


def normalize_extra_minutes(extra_minutes):
    """Round monthly extra time down to complete hours; fewer than 5 hours are unpaid."""
    minutes = max(int(extra_minutes or 0), 0)
    whole_hours = minutes // 60
    if whole_hours < 5:
        return 0
    return whole_hours * 60


def get_faculty_shift_hours(faculty_profile, session_date=None):
    user = getattr(faculty_profile, 'user', None)
    if user and hasattr(user, 'get_working_hours_for_date') and session_date:
        try:
            hours = Decimal(str(user.get_working_hours_for_date(session_date)))
            if hours > 0:
                return hours
        except Exception:
            pass
    hours = Decimal(str(getattr(user, 'working_hours', 0) or 0))
    return hours if hours > 0 else Decimal('8')


def payable_extra_minutes(extra_minutes, faculty_profile, session_date=None):
    """
    Convert approved whole hours to 0.5/1/1.5-day units.
    Payment minutes use the shift length, so only half/full-day units are paid.
    """
    normalized = normalize_extra_minutes(extra_minutes)
    if not normalized:
        return 0

    shift_hours = get_faculty_shift_hours(faculty_profile, session_date)
    shift_minutes = shift_hours * 60
    whole_hours = Decimal(normalized) / Decimal(60)
    half_threshold = Decimal('5')
    full_shift_threshold = max(half_threshold, shift_hours)

    if whole_hours < half_threshold:
        return 0

    units = Decimal('0.5')
    if whole_hours >= full_shift_threshold:
        units = (whole_hours / full_shift_threshold * 2).to_integral_value(rounding='ROUND_FLOOR') * Decimal('0.5')

    return int((units * shift_minutes).to_integral_value(rounding='ROUND_HALF_UP'))


def build_daily_extra_details(sessions, faculty_profile, chapter, allocated_minutes, previous_minutes=0):
    """Build extra-time details in chronological session order."""
    carried = Decimal(previous_minutes)
    remaining_allocation = max(Decimal(allocated_minutes) - carried, Decimal(0))
    daily = defaultdict(int)

    for session in sorted(sessions, key=lambda item: (item.session_date, str(item.id))):
        if chapter not in list(session.chapters.all()):
            continue
        chapter_count = session.chapters.count()
        if chapter_count <= 0:
            continue
        actual = min(Decimal(session.duration_minutes), Decimal(720))
        chapter_minutes = actual / chapter_count
        allocated_here = min(chapter_minutes, remaining_allocation)
        remaining_allocation -= allocated_here
        extra_here = max(chapter_minutes - allocated_here, Decimal(0))
        if extra_here:
            daily[str(session.session_date)] += int(extra_here.to_integral_value(rounding='ROUND_HALF_UP'))

    return [
        {
            'date': date_value,
            'extra_minutes': minutes,
            'extra_hours': round(minutes / 60, 2),
            'payable_extra_minutes': payable_extra_minutes(minutes, faculty_profile),
        }
        for date_value, minutes in sorted(daily.items())
    ]


def _fmt_currency(value):
    return format(value.quantize(Decimal('0.01')), '.2f')


def get_duration_category(hours):
    try:
        h = float(hours)
        if abs(h - 1.5) <= 0.25:
            return '1.5'
        elif abs(h - 2.0) <= 0.25:
            return '2.0'
        elif abs(h - 2.5) <= 0.25:
            return '2.5'
        elif abs(h - 3.0) <= 0.25:
            return '3.0'
        return str(round(h, 1))
    except Exception:
        return '1.5'


def get_exam_supervisor_pay(user, hours, fallback_rate=Decimal(0)):
    """
    Get supervisor pay for an exam based on duration:
    Checks user.exam_pay_1_5_hours, exam_pay_2_hours, exam_pay_2_5_hours, exam_pay_3_hours.
    Falls back to hours * fallback_rate.
    """
    if user and hours is not None:
        try:
            cat = get_duration_category(hours)
            if cat == '1.5' and getattr(user, 'exam_pay_1_5_hours', 0) and Decimal(str(user.exam_pay_1_5_hours)) > 0:
                return Decimal(str(user.exam_pay_1_5_hours))
            elif cat == '2.0' and getattr(user, 'exam_pay_2_hours', 0) and Decimal(str(user.exam_pay_2_hours)) > 0:
                return Decimal(str(user.exam_pay_2_hours))
            elif cat == '2.5' and getattr(user, 'exam_pay_2_5_hours', 0) and Decimal(str(user.exam_pay_2_5_hours)) > 0:
                return Decimal(str(user.exam_pay_2_5_hours))
            elif cat == '3.0' and getattr(user, 'exam_pay_3_hours', 0) and Decimal(str(user.exam_pay_3_hours)) > 0:
                return Decimal(str(user.exam_pay_3_hours))
        except Exception:
            pass
    return Decimal(str(hours or 0)) * fallback_rate


def build_exam_supervisor_summary(user, month, year, fallback_rate=Decimal(0)):
    """
    Build exam-wise breakdown and statistics for an exam supervisor:
    - Duration categories: 1.5, 2.0, 2.5, 3.0 hours
    - Attendance: present / absent
    - Punctuality: on_time / late
    - Amounts & deductions calculated according to new hour-wise pay fields (exam_pay_*_hours)
    """
    if not user:
        return None

    from exams.models import Exam, SupervisorDutyLog
    from datetime import datetime, timedelta

    # 1. Fetch duty logs for this supervisor and month
    duty_logs = list(SupervisorDutyLog.objects.filter(
        supervisor=user,
        exam__scheduled_date__year=year,
        exam__scheduled_date__month=month,
    ).select_related('exam', 'exam__batch', 'exam__subject'))

    logged_exam_ids = {log.exam_id for log in duty_logs}

    # 2. Fetch assigned exams that don't have duty logs
    unlogged_assigned = list(Exam.objects.filter(
        supervisors=user,
        scheduled_date__year=year,
        scheduled_date__month=month,
        is_deleted=False
    ).exclude(id__in=logged_exam_ids).select_related('batch', 'subject'))

    # Check if user has exam_supervisor role
    roles = []
    if getattr(user, 'role', None):
        roles.append(user.role)
    if getattr(user, 'additional_roles', None):
        roles.extend(user.additional_roles)
    is_supervisor = ('exam_supervisor' in roles)

    total_assigned = len(duty_logs) + len(unlogged_assigned)
    if total_assigned == 0 and not is_supervisor:
        return None

    exams_list = []
    duration_stats = {
        '1.5': {'count': 0, 'rate': Decimal(str(getattr(user, 'exam_pay_1_5_hours', 0) or 0)), 'gross_pay': Decimal(0), 'deductions': Decimal(0), 'net_pay': Decimal(0)},
        '2.0': {'count': 0, 'rate': Decimal(str(getattr(user, 'exam_pay_2_hours', 0) or 0)), 'gross_pay': Decimal(0), 'deductions': Decimal(0), 'net_pay': Decimal(0)},
        '2.5': {'count': 0, 'rate': Decimal(str(getattr(user, 'exam_pay_2_5_hours', 0) or 0)), 'gross_pay': Decimal(0), 'deductions': Decimal(0), 'net_pay': Decimal(0)},
        '3.0': {'count': 0, 'rate': Decimal(str(getattr(user, 'exam_pay_3_hours', 0) or 0)), 'gross_pay': Decimal(0), 'deductions': Decimal(0), 'net_pay': Decimal(0)},
    }

    total_present = 0
    total_absent = 0
    total_on_time = 0
    total_late = 0
    total_gross = Decimal(0)
    total_deductions = Decimal(0)
    total_hours = Decimal(0)

    # Process duty logs
    for log in duty_logs:
        exam = log.exam
        raw_hours = log.payable_hours
        if not raw_hours or raw_hours <= 0:
            if exam and exam.duration_minutes:
                raw_hours = Decimal(str(round(exam.duration_minutes / 60.0, 1)))
            else:
                raw_hours = Decimal('1.5')

        cat = get_duration_category(raw_hours)
        if cat not in duration_stats:
            duration_stats[cat] = {'count': 0, 'rate': Decimal(0), 'gross_pay': Decimal(0), 'deductions': Decimal(0), 'net_pay': Decimal(0)}

        rate = get_exam_supervisor_pay(user, cat, fallback_rate=fallback_rate)
        duration_stats[cat]['rate'] = rate

        is_present = bool(log.start_submitted_at)
        late_mins = log.late_minutes or 0

        exp_reporting_str = None
        if exam and exam.start_time and exam.scheduled_date:
            exp_time = (datetime.combine(exam.scheduled_date, exam.start_time) - timedelta(minutes=15)).time()
            exp_reporting_str = exp_time.strftime('%H:%M:%S')

            if is_present and log.start_submitted_at:
                try:
                    exp_dt = timezone.make_aware(
                        datetime.combine(exam.scheduled_date, exam.start_time) - timedelta(minutes=15),
                        timezone.get_current_timezone()
                    )
                    if log.start_submitted_at > exp_dt:
                        diff = int((log.start_submitted_at - exp_dt).total_seconds() // 60)
                        if diff > late_mins:
                            late_mins = diff
                except Exception:
                    pass

        if is_present:
            total_present += 1
            punctuality = 'late' if late_mins > 0 else 'on_time'
            if punctuality == 'late':
                total_late += 1
            else:
                total_on_time += 1

            gross = rate
            dur_mins = int(Decimal(cat) * Decimal(60)) if cat in ('1.5', '2.0', '2.5', '3.0') else int(float(raw_hours) * 60)
            if dur_mins <= 0 and exam:
                dur_mins = exam.duration_minutes or 90
            per_min = (gross / Decimal(dur_mins)) if dur_mins > 0 else Decimal(0)
            deduction = min(gross, round(Decimal(late_mins) * per_min, 2)) if late_mins > 0 else Decimal(0)
            net = max(Decimal(0), gross - deduction)

            total_hours += Decimal(cat)
            total_gross += gross
            total_deductions += deduction

            duration_stats[cat]['count'] += 1
            duration_stats[cat]['gross_pay'] += gross
            duration_stats[cat]['deductions'] += deduction
            duration_stats[cat]['net_pay'] += net
        else:
            total_absent += 1
            punctuality = 'absent'
            gross = Decimal(0)
            deduction = Decimal(0)
            net = Decimal(0)

        exams_list.append({
            'duty_log_id': str(log.id),
            'exam_id': str(exam.id) if exam else None,
            'exam_title': exam.title if exam else 'Exam',
            'scheduled_date': exam.scheduled_date.strftime('%Y-%m-%d') if exam and exam.scheduled_date else None,
            'start_time': exam.start_time.strftime('%H:%M:%S') if exam and exam.start_time else None,
            'end_time': exam.end_time.strftime('%H:%M:%S') if exam and exam.end_time else None,
            'duration_minutes': (exam.duration_minutes if exam else None) or int(float(raw_hours) * 60),
            'duration_hours': str(raw_hours),
            'duration_category': cat,
            'batch_id': str(exam.batch_id) if exam and exam.batch_id else None,
            'batch_name': exam.batch.name if exam and exam.batch else '',
            'subject_id': str(exam.subject_id) if exam and exam.subject_id else None,
            'subject_name': exam.subject.name if exam and exam.subject else '',
            'status': 'present' if is_present else 'absent',
            'punctuality': punctuality,
            'actual_start_time': timezone.localtime(log.start_submitted_at).strftime('%H:%M:%S') if log.start_submitted_at else None,
            'expected_reporting_time': exp_reporting_str,
            'late_minutes': late_mins,
            'rate': str(rate.quantize(Decimal('0.01'))),
            'gross_amount': str(gross.quantize(Decimal('0.01'))),
            'deduction': str(deduction.quantize(Decimal('0.01'))),
            'net_amount': str(net.quantize(Decimal('0.01'))),
        })

    # Process unlogged assigned exams (absent)
    for exam in unlogged_assigned:
        total_absent += 1
        raw_hours = Decimal(str(round((exam.duration_minutes or 90) / 60.0, 1)))
        cat = get_duration_category(raw_hours)
        rate = get_exam_supervisor_pay(user, cat, fallback_rate=fallback_rate)

        exp_reporting_str = None
        if exam.start_time and exam.scheduled_date:
            exp_time = (datetime.combine(exam.scheduled_date, exam.start_time) - timedelta(minutes=15)).time()
            exp_reporting_str = exp_time.strftime('%H:%M:%S')

        exams_list.append({
            'duty_log_id': None,
            'exam_id': str(exam.id),
            'exam_title': exam.title,
            'scheduled_date': exam.scheduled_date.strftime('%Y-%m-%d') if exam.scheduled_date else None,
            'start_time': exam.start_time.strftime('%H:%M:%S') if exam.start_time else None,
            'end_time': exam.end_time.strftime('%H:%M:%S') if exam.end_time else None,
            'duration_minutes': exam.duration_minutes or 90,
            'duration_hours': str(raw_hours),
            'duration_category': cat,
            'batch_id': str(exam.batch_id) if exam.batch_id else None,
            'batch_name': exam.batch.name if exam.batch else '',
            'subject_id': str(exam.subject_id) if exam.subject_id else None,
            'subject_name': exam.subject.name if exam.subject else '',
            'status': 'absent',
            'punctuality': 'absent',
            'actual_start_time': None,
            'expected_reporting_time': exp_reporting_str,
            'late_minutes': 0,
            'rate': str(rate.quantize(Decimal('0.01'))),
            'gross_amount': '0.00',
            'deduction': '0.00',
            'net_amount': '0.00',
        })

    formatted_duration_stats = {}
    for k, v in duration_stats.items():
        formatted_duration_stats[k] = {
            'count': v['count'],
            'rate': str(v['rate'].quantize(Decimal('0.01'))),
            'gross_pay': str(v['gross_pay'].quantize(Decimal('0.01'))),
            'deductions': str(v['deductions'].quantize(Decimal('0.01'))),
            'net_pay': str(v['net_pay'].quantize(Decimal('0.01'))),
        }

    return {
        'total_exams_assigned': total_assigned,
        'total_exams_present': total_present,
        'total_exams_absent': total_absent,
        'total_exams_on_time': total_on_time,
        'total_exams_late': total_late,
        'total_hours': str(total_hours.quantize(Decimal('0.01'))),
        'total_gross_pay': str(total_gross.quantize(Decimal('0.01'))),
        'total_late_deduction': str(total_deductions.quantize(Decimal('0.01'))),
        'total_net_pay': str((total_gross - total_deductions).quantize(Decimal('0.01'))),
        'duration_breakdown': formatted_duration_stats,
        'exams': exams_list
    }


def get_public_holiday_dates_for_month(user, month, year, branch=None):
    """
    Return the set of PublicHoliday dates in (year, month) that apply to the
    given user / branch / organization.
    - Matches branch-specific holidays for the resolved branch,
      org-wide holidays (branch is NULL) for the resolved organization,
      or global holidays (branch is NULL and organization is NULL).
    - Returns an empty set if no matching PublicHoliday exists (zero impact on
      months without declared holidays).
    """
    try:
        from django.db.models import Q
        from leave.models import PublicHoliday

        resolved_branch = branch or getattr(user, 'branch', None)
        resolved_org = (
            getattr(resolved_branch, 'organization', None)
            or getattr(user, 'organization', None)
        )

        scope_q = Q(branch__isnull=True, organization__isnull=True)
        if resolved_branch is not None:
            scope_q |= Q(branch=resolved_branch)
        if resolved_org is not None:
            scope_q |= Q(branch__isnull=True, organization=resolved_org)

        return set(
            PublicHoliday.objects.filter(
                date__year=year,
                date__month=month,
            )
            .filter(scope_q)
            .values_list('date', flat=True)
        )
    except Exception as e:
        logger.error(f"Error fetching public holidays for {month}/{year}: {e}")
        return set()


def compute_monthly_leave_summary(user, month, year, branch=None, public_holiday_dates=None):
    """
    Compute monthly approved-leave metrics for `user` in `(year, month)`,
    applying the Sandwich Leave policy (always enabled by default):
    - Works for both single spanning leaves (e.g. Sat–Mon) and separate leaves
      of the SAME leave_type bracketing one or more Sundays / weekly offs / PublicHolidays.
      Mixed leave types (e.g. Paid + Casual) are NOT treated as sandwich leave.
    - Paid Leave ('paid') & Sick Leave ('sick'): NO salary deduction (even when
      sandwiched — those extra days are deducted from LeaveBalance instead).
    - Unpaid / Casual / Sandwich Leave ('casual', 'unpaid', 'sandwich'):
      Salary IS deducted for working leave days AND any intervening sandwiched
      off days falling inside this calendar month.
    - Looks across a ±15-day window around the month so cross-month sandwiches
      (e.g. Jan 31 + Feb 1 Sun + Feb 2) are detected without double-counting.
    """
    from leave.models import LeaveApplication
    from leave.utils import (
        evaluate_sandwich_for_leaves,
        get_public_holiday_dates_in_range,
        is_sandwich_off_day,
    )

    month_start = date(year, month, 1)
    last_day_of_month = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day_of_month)

    window_start = month_start - timedelta(days=15)
    window_end = month_end + timedelta(days=15)

    window_approved_leaves = list(
        LeaveApplication.objects.filter(
            applied_by=user,
            status='approved',
            from_date__lte=window_end,
            to_date__gte=window_start,
        ).order_by('from_date', 'created_at')
    )
    month_approved_leaves = [
        l for l in window_approved_leaves
        if l.from_date <= month_end and l.to_date >= month_start
    ]

    window_holiday_dates = get_public_holiday_dates_in_range(
        window_start, window_end, user=user, branch=branch
    )
    if public_holiday_dates:
        window_holiday_dates |= set(public_holiday_dates)

    def _is_off(target_dt):
        return is_sandwich_off_day(target_dt, window_holiday_dates, user=user)

    sandwich_eval = evaluate_sandwich_for_leaves(
        window_approved_leaves,
        user=user,
        branch=branch,
        public_holiday_dates=window_holiday_dates,
    )
    sandwich_leave_ids = sandwich_eval['sandwich_leave_ids']
    all_sandwiched_off_dates_in_month = sorted(
        d for d in sandwich_eval['sandwiched_off_dates']
        if month_start <= d <= month_end
    )
    unpaid_sandwiched_off_dates_in_month = sorted(
        d for d in sandwich_eval.get('unpaid_sandwiched_off_dates', set())
        if month_start <= d <= month_end
    )

    UNPAID_TYPES = ('unpaid', 'casual', 'sandwich')

    leave_dates_in_month = set()
    half_day_leave_dates = set()
    unpaid_sandwich_working_weights = {}
    regular_unpaid_weights = {}
    auto_unpaid_days = Decimal(0)
    leave_dates = []
    total_half_days = 0

    for l in month_approved_leaves:
        overlap_start = max(l.from_date, month_start)
        overlap_end = min(l.to_date, month_end)
        is_auto = bool(getattr(l, 'is_auto_generated', False))
        is_sw = (not is_auto) and ((l.id in sandwich_leave_ids) or (l.leave_type == 'sandwich'))
        is_unpaid_type = l.leave_type in UNPAID_TYPES

        if l.is_half_day:
            total_half_days += 1

        curr = overlap_start
        while curr <= overlap_end:
            is_off_day = _is_off(curr)
            if is_auto:
                if l.is_half_day:
                    half_day_leave_dates.add(curr)
                    auto_unpaid_days += Decimal('0.5')
                else:
                    leave_dates_in_month.add(curr)
                    auto_unpaid_days += Decimal(1)
            elif not is_off_day:
                weight = Decimal('0.5') if l.is_half_day else Decimal(1)
                if l.is_half_day:
                    half_day_leave_dates.add(curr)
                else:
                    leave_dates_in_month.add(curr)

                # Only unpaid / casual / sandwich leave types incur salary deduction
                if is_unpaid_type:
                    if is_sw:
                        unpaid_sandwich_working_weights[curr] = max(
                            unpaid_sandwich_working_weights.get(curr, Decimal(0)), weight
                        )
                    else:
                        regular_unpaid_weights[curr] = max(
                            regular_unpaid_weights.get(curr, Decimal(0)), weight
                        )
            curr += timedelta(days=1)

        leave_dates.append(f"{overlap_start.strftime('%Y-%m-%d')} to {overlap_end.strftime('%Y-%m-%d')}")

    sandwich_working_days = sum(unpaid_sandwich_working_weights.values(), Decimal(0))
    unpaid_sandwich_off_days = Decimal(len(unpaid_sandwiched_off_dates_in_month))
    sandwich_leave_days = sandwich_working_days + unpaid_sandwich_off_days

    regular_unpaid_days = auto_unpaid_days + sum(
        w for dt, w in regular_unpaid_weights.items()
        if dt not in unpaid_sandwich_working_weights
    )
    unpaid_leave_days = sandwich_leave_days + regular_unpaid_days

    # leaves_taken includes working leave days + all sandwiched off-days (paid, sick, or unpaid)
    leave_days = (
        Decimal(len(leave_dates_in_month))
        + (Decimal(total_half_days) * Decimal('0.5'))
        + Decimal(len(all_sandwiched_off_dates_in_month))
    )

    sandwich_deducted_dates = sorted(
        d.strftime('%Y-%m-%d')
        for d in (set(unpaid_sandwich_working_weights.keys()) | set(unpaid_sandwiched_off_dates_in_month))
    )

    return {
        'approved_leaves': month_approved_leaves,
        'leave_dates_in_month': leave_dates_in_month,
        'half_day_leave_dates': half_day_leave_dates,
        'unpaid_leave_days': unpaid_leave_days,
        'sandwich_leave_days': sandwich_leave_days,
        'sandwich_deducted_dates': sandwich_deducted_dates,
        'sandwiched_off_dates': all_sandwiched_off_dates_in_month,
        'unpaid_sandwiched_off_dates': unpaid_sandwiched_off_dates_in_month,
        'sandwich_leave_ids': sandwich_leave_ids,
        'leave_days': leave_days,
        'leave_dates': leave_dates,
    }


def _get_reimbursements_for_user(user, payroll_run):
    """
    Look up approved reimbursements for a user to be credited in this payroll run:
    either unpaid & unlinked, or already linked to this exact payroll_run
    (so regenerating a run preserves its linked reimbursements).
    Returns (reimbursements_qs, total_amount).
    """
    if not user:
        return None, Decimal('0')
    try:
        from reimbursements.models import Reimbursement
        from django.db.models import Q
        reimbs = Reimbursement.objects.filter(
            user=user,
            status='approved',
            expense_date__year=payroll_run.year,
            expense_date__month=payroll_run.month,
        ).filter(
            Q(is_paid=False, payslip__isnull=True) | Q(payroll_run=payroll_run)
        )
        total = sum((r.amount for r in reimbs), Decimal('0'))
        return reimbs, total
    except Exception as e:
        logger.error(f"Error fetching reimbursements for user {getattr(user, 'id', 'N/A')}: {e}")
        return None, Decimal('0')


def _get_odometer_expenses_for_user(user, payroll_run):
    """
    Look up approved odometer travel expenses for a user to be credited in this payroll run:
    either unpaid & unlinked, or already linked to this exact payroll_run
    (so regenerating a run preserves its linked odometer expenses).
    Returns (odometer_qs, total_amount).
    """
    if not user:
        return None, Decimal('0')
    try:
        from leads.models import OdometerReading
        from django.db.models import Q
        readings = OdometerReading.objects.filter(
            user=user,
            status='approved',
            activity__activity_date__year=payroll_run.year,
            activity__activity_date__month=payroll_run.month,
        ).filter(
            Q(is_paid=False, payslip__isnull=True) | Q(payroll_run=payroll_run)
        )
        total = sum((r.total_expense for r in readings), Decimal('0'))
        return readings, total
    except Exception as e:
        logger.error(f"Error fetching odometer travel expenses for user {getattr(user, 'id', 'N/A')}: {e}")
        return None, Decimal('0')


def _get_incentives_for_user(user, payroll_run):
    """
    Auto-release any approved annual incentives whose 13th-month payout month/year
    has arrived for this payroll run, then return payable/linked incentive entries
    for the user.
    Returns (incentive_entries_qs, total_amount).
    """
    if not user:
        return None, Decimal('0')
    try:
        from incentives.models import IncentiveEntry
        from incentives.services import release_due_incentives
        from django.db.models import Q

        # Transition due 'approved' entries to 'payable' for this payroll month/year
        release_due_incentives(
            year=payroll_run.year,
            month=payroll_run.month,
            user=user,
            send_notifications=False,
        )

        due_unlinked = (
            Q(status='payable', is_paid=False, payslip__isnull=True)
            & (
                Q(payout_year__lt=payroll_run.year)
                | Q(payout_year=payroll_run.year, payout_month__lte=payroll_run.month)
            )
        )
        entries = IncentiveEntry.objects.filter(
            recipient_user=user,
        ).exclude(role_type__in=('school', 'agent')).filter(
            due_unlinked | Q(payroll_run=payroll_run)
        )
        total = sum((e.amount for e in entries), Decimal('0'))
        return entries, total
    except Exception as e:
        logger.error(f"Error fetching incentives for user {getattr(user, 'id', 'N/A')}: {e}")
        return None, Decimal('0')


def get_pending_odometer_readings_for_payroll(payroll_run):
    """
    Return odometer readings that have not been approved or rejected for the
    payroll branch and activity month.
    """
    from leads.models import OdometerReading

    return OdometerReading.objects.filter(
        user__branch=payroll_run.branch,
        status='pending',
        activity__activity_date__year=payroll_run.year,
        activity__activity_date__month=payroll_run.month,
    ).select_related('user', 'activity')


def build_deduction_note(
    late_penalty,
    late_penalty_minutes=0,
    late_penalty_rate=Decimal('0'),
    late_dates=None,
    absence_deductions=Decimal('0'),
    absent_dates=None,
    applied_leave_deductions=Decimal('0'),
    leave_dates=None,
    sandwich_deductions=Decimal('0'),
    sandwich_days=Decimal('0'),
    sandwich_dates=None,
    retention_deduction=Decimal('0'),
    retention_percentage=Decimal('0'),
    sunday_deduction=Decimal('0'),
    attendance_bonus=Decimal('0'),
    attendance_bonus_label=None,
):
    """Build a concise deduction note with accurate per-minute late-checkin details."""
    notes = []
    late_dates = late_dates or []
    absent_dates = absent_dates or []
    leave_dates = leave_dates or []
    sandwich_dates = sandwich_dates or []

    if attendance_bonus > 0:
        lbl = attendance_bonus_label or "Extra Shift Allowance"
        notes.append(f"{lbl}: +{_fmt_currency(attendance_bonus)}")

    if late_penalty > 0:
        date_suffix = f" on {', '.join(late_dates)}" if late_dates else ""
        penalty_suffix = f" ({late_penalty_minutes} min @ {late_penalty_rate:.2f}/min)" if late_penalty_minutes > 0 and late_penalty_rate > 0 else ""
        notes.append(f"Late check-in/out{date_suffix}{penalty_suffix}: -{_fmt_currency(late_penalty)}")

    if absence_deductions > 0:
        absent_count = len(absent_dates)
        if absent_count > 0:
            date_suffix = f" on {', '.join(absent_dates)}"
            notes.append(f"Absent ({absent_count} day{'s' if absent_count != 1 else ''}){date_suffix}: -{_fmt_currency(absence_deductions)}")
        else:
            notes.append(f"Absent: -{_fmt_currency(absence_deductions)}")

    if applied_leave_deductions > 0:
        if sandwich_deductions > 0:
            sw_days_dec = Decimal(str(sandwich_days or 0))
            sw_days_label = str(int(sw_days_dec)) if sw_days_dec == int(sw_days_dec) else str(sw_days_dec)
            sw_date_suffix = f" on {', '.join(sandwich_dates)}" if sandwich_dates else ""
            notes.append(
                f"Sandwich leave ({sw_days_label} day{'s' if sw_days_dec != 1 else ''}{sw_date_suffix}): -{_fmt_currency(sandwich_deductions)}"
            )
            regular_leave_ded = max(Decimal('0'), applied_leave_deductions - sandwich_deductions)
            if regular_leave_ded > 0:
                notes.append(f"Unpaid leave: -{_fmt_currency(regular_leave_ded)}")
        else:
            leave_count = len(leave_dates)
            if leave_count > 0:
                notes.append(f"Unpaid leave ({leave_count} day{'s' if leave_count != 1 else ''}): -{_fmt_currency(applied_leave_deductions)}")
            else:
                notes.append(f"Unpaid leave: -{_fmt_currency(applied_leave_deductions)}")

    if retention_deduction > 0:
        notes.append(f"Retention ({retention_percentage}%): -{_fmt_currency(retention_deduction)}")

    if sunday_deduction > 0:
        notes.append(f"Sunday Shortfall: -{_fmt_currency(sunday_deduction)}")

    return ", ".join(notes)[:300]


def update_bonus_note(note, bonus_amount, label=None):
    """Keep the manually-set bonus / extra shift allowance amount in the payslip deduction note."""
    has_legacy_bonus = bool(re.search(r'(?:^|, )Bonus: \+', note or ''))
    if label is None:
        label = "Bonus" if has_legacy_bonus else "Extra Shift Allowance"
    pattern = r'(?:^|, )(?:Bonus|Extra Shift Allowance): \+\d+(?:\.\d{2})?'
    cleaned = re.sub(pattern, '', note or '').strip(', ')
    if bonus_amount <= 0:
        return cleaned[:300]

    allowance_note = f"{label}: +{_fmt_currency(Decimal(bonus_amount))}"
    if not cleaned:
        return allowance_note
    available_note_length = max(0, 300 - len(allowance_note) - 2)
    return f"{cleaned[:available_note_length]}, {allowance_note}"


def get_subject_hourly_rate(faculty_profile, subject, month, year):
    """
    NEW (FRD §4.8.4): returns the effective hourly rate for a given faculty+subject.
    -> Query SubjectHourlyRate for (faculty, subject) where
       effective_from <= last day of payroll month
    -> Return latest record's hourly_rate
    -> If no record: return faculty_profile.hourly_rate (default fallback)
    """
    from faculty.models import SubjectHourlyRate

    last_day = calendar.monthrange(year, month)[1]
    from datetime import date
    month_end = date(year, month, last_day)

    rate_record = SubjectHourlyRate.objects.filter(
        faculty=faculty_profile,
        subject=subject,
        effective_from__lte=month_end,
    ).order_by('-effective_from').first()

    if rate_record:
        return rate_record.hourly_rate
    if faculty_profile.hourly_rate > 0:
        return faculty_profile.hourly_rate
    return faculty_profile.user.hourly_rate


def compute_payslip_for_faculty(faculty_profile, month, year, payroll_run):
    fac_hourly_rate = faculty_profile.hourly_rate if faculty_profile.hourly_rate > 0 else faculty_profile.user.hourly_rate
    fac_session_hours = faculty_profile.session_hours if faculty_profile.session_hours > 0 else faculty_profile.user.session_hours
    fac_salary = faculty_profile.salary if faculty_profile.salary > 0 else faculty_profile.user.salary
    effective_fac_hourly_rate = fac_hourly_rate if fac_hourly_rate > 0 else Decimal(0)
    if effective_fac_hourly_rate <= 0 and fac_salary and fac_salary > 0:
        work_hrs = Decimal(getattr(faculty_profile, 'working_hours', 8) or 8)
        effective_fac_hourly_rate = (fac_salary / Decimal(30)) / work_hrs
    """
    FRD §4.8.4 — Hour-Based Payroll Computation.
    Reconciles SessionReport hours with QR attendance hours.
    """
    # Ensure late entry threshold deductions are evaluated and synchronized for this month
    try:
        from leave.utils import check_late_entry_threshold
        if getattr(faculty_profile, 'user', None):
            check_late_entry_threshold(faculty_profile.user, month, year)
    except Exception as e:
        logger.error(f"Error checking late entry threshold for faculty {getattr(faculty_profile, 'id', None)}: {e}")

    from .models import PaySlip, SessionLatePenaltyLog
    from faculty.models import SessionReport, FacultyQRScanLog
    from leave.models import LeaveApplication

    # Role check once (supports primary faculty + additional_roles=["exam_supervisor"]
    # via RoleChecker.all_roles; consistent with exams/views.py and prior refactor)
    role_checker = _user_role(faculty_profile.user)
    all_roles = getattr(role_checker, 'all_roles', {str(role_checker)}) if role_checker else set()
    has_exam_supervisor_role = 'exam_supervisor' in all_roles

    # 1. Fetch session reports
    sessions = SessionReport.objects.filter(
        faculty=faculty_profile,
        session_date__year=year,
        session_date__month=month,
    ).select_related('subject')

    session_dates = set()
    subject_hours = defaultdict(Decimal)
    total_session_minutes = Decimal(0)
    
    chapter_monthly_minutes = defaultdict(Decimal)
    daily_stats = defaultdict(lambda: {
        'total_hours': Decimal(0),
        'gross_salary': Decimal(0),
        'deduction': Decimal(0),
        'late_minutes': 0,
        'early_out_minutes': 0,
        'penalty_minutes': 0,
        'late_penalty': Decimal(0),
        'absence_deduction': Decimal(0),
        'sessions': [],
    })

    used_att_ids_for_sessions = set()
    used_slot_ids_for_sessions = set()
    for s in sessions:
        session_dates.add(s.session_date)
        
        # Calculate scheduled duration — closest-match slot, no duplicates
        from batches.models import TimetableSlot
        from django.db.models import Q
        dow = s.session_date.weekday()
        s_dt = datetime.combine(s.session_date, s.start_time)
        candidate_slots = TimetableSlot.objects.filter(
            Q(day_of_week=dow) | Q(session_date=s.session_date),
            batch_id=s.batch_id, subject_id=s.subject_id
        )
        slot = None
        best_diff = 999999
        for c_slot in candidate_slots:
            if c_slot.id in used_slot_ids_for_sessions:
                continue
            if c_slot.start_time:
                c_dt = datetime.combine(s.session_date, c_slot.start_time)
                diff_sec = abs((c_dt - s_dt).total_seconds())
                if diff_sec < best_diff:
                    best_diff = diff_sec
                    slot = c_slot
        if not slot:
            fac_slots = TimetableSlot.objects.filter(
                Q(day_of_week=dow) | Q(session_date=s.session_date),
                faculty=faculty_profile,
            )
            for c_slot in fac_slots:
                if c_slot.id in used_slot_ids_for_sessions:
                    continue
                if c_slot.start_time:
                    c_dt = datetime.combine(s.session_date, c_slot.start_time)
                    diff_sec = abs((c_dt - s_dt).total_seconds())
                    if diff_sec < best_diff and diff_sec <= 60 * 60:
                        best_diff = diff_sec
                        slot = c_slot
        if slot:
            used_slot_ids_for_sessions.add(slot.id)

        from attendance.models import EmployeeAttendanceRecord
        candidate_atts = EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user,
            date=s.session_date,
            checked_in_at__isnull=False,
        )
        matched_att = None
        best_att_diff = 999999
        for cand in candidate_atts:
            if cand.id in used_att_ids_for_sessions:
                continue
            cand_in = dj_timezone.localtime(cand.checked_in_at).replace(tzinfo=None)
            diff_sec = abs((cand_in - s_dt).total_seconds())
            if diff_sec < best_att_diff and diff_sec <= 60 * 60:
                best_att_diff = diff_sec
                matched_att = cand

        if matched_att:
            used_att_ids_for_sessions.add(matched_att.id)

        s_mins = Decimal(s.duration_minutes)
        if matched_att and matched_att.checked_in_at and matched_att.checked_out_at and faculty_profile.employment_type in ('visiting', 'part_time'):
            in_dt = dj_timezone.localtime(matched_att.checked_in_at).replace(tzinfo=None)
            out_dt = dj_timezone.localtime(matched_att.checked_out_at).replace(tzinfo=None)
            worked_mins = max(Decimal(0), Decimal((out_dt - in_dt).total_seconds()) / Decimal(60))
            actual_minutes = min(s_mins, worked_mins)
        else:
            actual_minutes = s_mins

        scheduled_minutes = Decimal(0)
        if slot and slot.start_time and slot.end_time:
            slot_s_dt = datetime.combine(s.session_date, slot.start_time)
            slot_e_dt = datetime.combine(s.session_date, slot.end_time)
            if slot_e_dt < slot_s_dt:
                slot_e_dt += timedelta(days=1)
            scheduled_minutes = Decimal((slot_e_dt - slot_s_dt).total_seconds()) / Decimal(60)

        if scheduled_minutes > 0:
            actual_minutes = min(actual_minutes, scheduled_minutes)

        chapters = list(s.chapters.all())
        if chapters:
            mins_per_chap = actual_minutes / len(chapters)
            for c in chapters:
                chapter_monthly_minutes[c] += mins_per_chap
        else:
            hours = actual_minutes / Decimal(60)
            subject_hours[s.subject_id] += hours
            total_session_minutes += actual_minutes

        d_str = s.session_date.strftime('%Y-%m-%d')
        daily_stats[d_str]['total_hours'] += actual_minutes / Decimal(60)
        rate = get_subject_hourly_rate(faculty_profile, s.subject, month, year) if hasattr(s, 'subject') and s.subject else fac_hourly_rate
        if rate <= 0:
            rate = effective_fac_hourly_rate
        daily_stats[d_str]['gross_salary'] += (actual_minutes / Decimal(60)) * rate

    from payroll.models import ExtraHoursApproval
    from datetime import date
    first_of_month = date(year, month, 1)

    for chap, monthly_mins in chapter_monthly_minutes.items():
        prev_reports = SessionReport.objects.filter(
            faculty=faculty_profile,
            chapters=chap,
            session_date__lt=first_of_month
        ).distinct()
        
        prev_mins = Decimal(0)
        for pr in prev_reports:
            pr_chapters_count = pr.chapters.count()
            if pr_chapters_count > 0:
                prev_mins += Decimal(pr.duration_minutes) / pr_chapters_count

        allocated_mins = Decimal(chap.duration_hours * 60)
        remaining_allocated_mins = max(allocated_mins - prev_mins, Decimal(0))
        
        payable_mins = monthly_mins
        extra_mins = Decimal(0)
        
        if monthly_mins > remaining_allocated_mins:
            payable_mins = remaining_allocated_mins
            extra_mins = monthly_mins - remaining_allocated_mins
            
            approval, _ = ExtraHoursApproval.objects.get_or_create(
                faculty=faculty_profile,
                chapter=chap,
                payroll_month=month,
                payroll_year=year,
                defaults={'extra_minutes': int(extra_mins)}
            )
            approval.daily_details = build_daily_extra_details(
                sessions, faculty_profile, chap, allocated_mins, prev_mins
            )
            
            if approval.status == 'pending' and approval.extra_minutes != int(extra_mins):
                approval.extra_minutes = int(extra_mins)
                approval.save(update_fields=['extra_minutes', 'daily_details', 'updated_at'])
            elif approval.daily_details:
                approval.save(update_fields=['daily_details', 'updated_at'])

            if approval.status == 'approved':
                approved_mins = approval.approved_extra_minutes
                if approved_mins is None:
                    approved_mins = approval.extra_minutes
                payable_mins += Decimal(payable_extra_minutes(approved_mins, faculty_profile))

        hours = payable_mins / Decimal(60)
        subject_hours[chap.subject_id] += hours
        total_session_minutes += payable_mins

    # 3. QR attendance hours for dates WITHOUT session reports
    qr_logs = FacultyQRScanLog.objects.filter(
        faculty=faculty_profile,
        scanned_at__year=year,
        scanned_at__month=month,
    ).order_by('scanned_at')

    # Group QR logs by LOCAL date (not UTC) to avoid date crossing at midnight IST
    from django.utils import timezone
    qr_by_date = defaultdict(list)
    for log in qr_logs:
        local_scanned = dj_timezone.localtime(log.scanned_at)
        qr_by_date[local_scanned.date()].append(log)

    qr_extra_minutes = Decimal(0)
    # Also track per-slot check-in/out for buffer deduction computation
    qr_slot_deviation = defaultdict(lambda: {'late_in': Decimal(0), 'early_out': Decimal(0)})

    for log_date, logs in qr_by_date.items():
        d_str = log_date.strftime('%Y-%m-%d')
        diff_minutes = Decimal(0)
        
        from attendance.models import EmployeeAttendanceRecord
        att_records = EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user,
            date=log_date,
            timetable_slot__isnull=False,
            checked_in_at__isnull=False,
            checked_out_at__isnull=False,
        ).exclude(status__in=('absent', 'on_leave')).select_related('timetable_slot')
        
        if att_records.exists():
            # V3 logic: precise slot-based check-in/out
            scheduled_minutes = Decimal(0)
            for att in att_records:
                slot = att.timetable_slot
                if slot.start_time and slot.end_time:
                    s_dt = datetime.combine(log_date, slot.start_time)
                    e_dt = datetime.combine(log_date, slot.end_time)
                    if e_dt < s_dt:
                        e_dt += timedelta(days=1)
                    slot_mins = Decimal((e_dt - s_dt).total_seconds()) / Decimal(60)
                    if att.checked_in_at:
                        actual_in_dt = dj_timezone.localtime(att.checked_in_at).replace(tzinfo=None)
                        late_in = max(Decimal(0), Decimal((actual_in_dt - s_dt).total_seconds()) / Decimal(60))
                        qr_slot_deviation[d_str]['late_in'] += late_in
                        
                    if att.checked_out_at:
                        actual_out_dt = dj_timezone.localtime(att.checked_out_at).replace(tzinfo=None)
                        early_out = max(Decimal(0), Decimal((e_dt - actual_out_dt).total_seconds()) / Decimal(60))
                        qr_slot_deviation[d_str]['early_out'] += early_out

                    if faculty_profile.employment_type in ('visiting', 'part_time'):
                        worked_mins = max(
                            Decimal(0),
                            Decimal((actual_out_dt - actual_in_dt).total_seconds()) / Decimal(60),
                        )
                        scheduled_minutes += min(worked_mins, slot_mins)
                    else:
                        scheduled_minutes += slot_mins
            
            if scheduled_minutes > 0:
                diff_minutes = scheduled_minutes
        else:
            # Fallback for old records before V3
            check_ins = [l for l in logs if l.scan_type == 'check_in']
            check_outs = [l for l in logs if l.scan_type == 'check_out']
            if check_ins and check_outs:
                first_in_local = dj_timezone.localtime(min(l.scanned_at for l in check_ins))
                last_out_local = dj_timezone.localtime(max(l.scanned_at for l in check_outs))
                actual_in_dt = first_in_local.replace(tzinfo=None)
                actual_out_dt = last_out_local.replace(tzinfo=None)
                diff_minutes = Decimal((last_out_local - first_in_local).total_seconds()) / Decimal(60)

                from batches.models import TimetableSlot
                from django.db.models import Q
                dow = log_date.weekday()
                slots = TimetableSlot.objects.filter(
                    Q(day_of_week=dow) | Q(session_date=log_date),
                    faculty=faculty_profile,
                )
                scheduled_minutes = Decimal(0)
                earliest_s_dt = None
                latest_e_dt = None
                
                for slot in slots:
                    if slot.start_time and slot.end_time:
                        s_dt = datetime.combine(log_date, slot.start_time)
                        e_dt = datetime.combine(log_date, slot.end_time)
                        if e_dt < s_dt:
                            e_dt += timedelta(days=1)
                        scheduled_minutes += Decimal((e_dt - s_dt).total_seconds()) / Decimal(60)

                        if not earliest_s_dt or s_dt < earliest_s_dt:
                            earliest_s_dt = s_dt
                        if not latest_e_dt or e_dt > latest_e_dt:
                            latest_e_dt = e_dt

                if earliest_s_dt and latest_e_dt:
                    late_in = max(Decimal(0), Decimal((actual_in_dt - earliest_s_dt).total_seconds()) / Decimal(60))
                    early_out = max(Decimal(0), Decimal((latest_e_dt - actual_out_dt).total_seconds()) / Decimal(60))
                    qr_slot_deviation[d_str]['late_in'] += late_in
                    qr_slot_deviation[d_str]['early_out'] += early_out

                if scheduled_minutes > 0:
                    diff_minutes = scheduled_minutes

        if log_date in session_dates:
            continue  # SessionReport hours already counted for this date

        qr_extra_minutes += max(diff_minutes, Decimal(0))

        if diff_minutes > 0:
            d_str = log_date.strftime('%Y-%m-%d')
            daily_stats[d_str]['total_hours'] += diff_minutes / Decimal(60)
            qr_rate = fac_hourly_rate if fac_hourly_rate > 0 else effective_fac_hourly_rate
            daily_stats[d_str]['gross_salary'] += (diff_minutes / Decimal(60)) * qr_rate

    # Supervisor duty integration for faculty (primary or additional 'exam_supervisor' role).
    # Uses build_exam_supervisor_summary for duration-based pay (1.5, 2.0, 2.5, 3.0) and late deductions.
    supervisor_duty_pay = Decimal(0)
    supervisor_hours = Decimal(0)
    duty_rate = fac_hourly_rate if fac_hourly_rate > 0 else effective_fac_hourly_rate
    supervisor_summary = build_exam_supervisor_summary(
        getattr(faculty_profile, 'user', None), month, year, fallback_rate=duty_rate
    )
    if supervisor_summary:
        supervisor_duty_pay = Decimal(supervisor_summary['total_gross_pay'])
        supervisor_hours = Decimal(supervisor_summary['total_hours'])
        for ex in supervisor_summary['exams']:
            d_str = ex.get('scheduled_date')
            if d_str:
                daily_stats[d_str]['total_hours'] += Decimal(ex['duration_category'])
                daily_stats[d_str]['gross_salary'] += Decimal(ex['gross_amount'])
                if Decimal(ex['deduction']) > 0:
                    daily_stats[d_str]['deduction'] += Decimal(ex['deduction'])
                    daily_stats[d_str]['late_minutes'] += ex['late_minutes']
                    daily_stats[d_str]['penalty_minutes'] += ex['late_minutes']
                    daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + Decimal(ex['deduction'])

    # total_hours: only actual hours worked (no guaranteed base session_hours inflation)
    total_hours = (total_session_minutes + qr_extra_minutes + (supervisor_hours * Decimal(60))) / Decimal(60)

    # 4. Compute hour_based_amount per subject
    hour_based_amount = Decimal(0)
    for subject_id, hours in subject_hours.items():
        from batches.models import Subject
        try:
            subject = Subject.objects.get(id=subject_id)
        except Subject.DoesNotExist:
            subject = None
        rate = get_subject_hourly_rate(faculty_profile, subject, month, year) if subject else fac_hourly_rate
        hour_based_amount += hours * rate

    # Add QR-only hours at default rate (no base session_hours inflation for visiting/part-time)
    qr_extra_hours = qr_extra_minutes / Decimal(60)
    hour_based_amount += qr_extra_hours * fac_hourly_rate
    hour_based_amount += supervisor_duty_pay
    # NOTE: fac_session_hours is NOT added here. For visiting faculty, only actual worked hours
    # are paid. session_hours on profile is just a reference/default, not a guaranteed minimum.

    sessions_count = sessions.count()

    # 5. Late penalty computation
    late_penalty = Decimal(0)
    
    # Calculate deduction per minute based directly on salary/hourly_rate (no late policy model)
    if faculty_profile.employment_type == 'full_time':
        retention_pct = faculty_profile.salary_retention_percentage or Decimal(0)
        effective_salary = fac_salary * (1 - retention_pct / Decimal(100)) if fac_salary else Decimal(0)
        
        if faculty_profile.work_start_time and faculty_profile.work_end_time:
            s_dt = datetime.combine(datetime.today(), faculty_profile.work_start_time)
            e_dt = datetime.combine(datetime.today(), faculty_profile.work_end_time)
            if e_dt < s_dt:
                e_dt += timedelta(days=1)
            work_mins = Decimal((e_dt - s_dt).total_seconds()) / Decimal(60)
            if work_mins > 0:
                deduction_rate = (effective_salary / Decimal(30)) / work_mins
            else:
                deduction_rate = (effective_salary / Decimal(30)) / Decimal(8) / Decimal(60) if effective_salary else Decimal(0)
        else:
            deduction_rate = (effective_salary / Decimal(30)) / Decimal(8) / Decimal(60) if effective_salary else Decimal(0)
    else:
        # Hourly rate is the effective take-home rate for part-time/visiting
        deduction_rate = fac_hourly_rate / Decimal(60) if fac_hourly_rate else Decimal(0)
        
    grace = 5
    max_deduction = Decimal('999999')
    
    # 5. Build late penalty data
    #
    # For visiting/part-time faculty:
    #   The 5-minute COMBINED buffer applies per slot:
    #     total_deviation = late_check_in_minutes + early_checkout_minutes
    #     if total_deviation <= 5: no deduction
    #     else: deduct (total_deviation - 5) * per_minute_rate
    #
    # For full_time faculty:
    #   Legacy approach: separate late_in + early_out tracked in daily_delays.

    session_late_details = []
    daily_delays = defaultdict(int)  # Used for full_time and log audit
    used_att_ids_for_deviation = set()
    used_slot_ids_for_deviation = set()

    for s in sessions:
        from batches.models import TimetableSlot
        from django.db.models import Q
        dow = s.session_date.weekday()
        s_dt = datetime.combine(s.session_date, s.start_time)
        candidate_slots = TimetableSlot.objects.filter(
            Q(day_of_week=dow) | Q(session_date=s.session_date),
            batch_id=s.batch_id, subject_id=s.subject_id
        )
        slot = None
        best_diff = 999999
        for c_slot in candidate_slots:
            if c_slot.id in used_slot_ids_for_deviation:
                continue
            if c_slot.start_time:
                c_dt = datetime.combine(s.session_date, c_slot.start_time)
                diff_sec = abs((c_dt - s_dt).total_seconds())
                if diff_sec < best_diff:
                    best_diff = diff_sec
                    slot = c_slot
        if not slot:
            fac_slots = TimetableSlot.objects.filter(
                Q(day_of_week=dow) | Q(session_date=s.session_date),
                faculty=faculty_profile,
            )
            for c_slot in fac_slots:
                if c_slot.id in used_slot_ids_for_deviation:
                    continue
                if c_slot.start_time:
                    c_dt = datetime.combine(s.session_date, c_slot.start_time)
                    diff_sec = abs((c_dt - s_dt).total_seconds())
                    if diff_sec < best_diff and diff_sec <= 60 * 60:
                        best_diff = diff_sec
                        slot = c_slot
        if slot:
            used_slot_ids_for_deviation.add(slot.id)

        scheduled_time = slot.start_time if (slot and slot.start_time) else None
        scheduled_end_time = slot.end_time if (slot and slot.end_time) else None

        from attendance.models import EmployeeAttendanceRecord
        candidate_atts = EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user,
            date=s.session_date,
            checked_in_at__isnull=False,
        )
        matched_att = None
        best_att_diff = 999999
        for cand in candidate_atts:
            if cand.id in used_att_ids_for_deviation:
                continue
            cand_in = dj_timezone.localtime(cand.checked_in_at).replace(tzinfo=None)
            diff_sec = abs((cand_in - s_dt).total_seconds())
            if diff_sec < best_att_diff and diff_sec <= 60 * 60:
                best_att_diff = diff_sec
                matched_att = cand

        if matched_att:
            used_att_ids_for_deviation.add(matched_att.id)

        actual_start = s.start_time
        actual_end = s.end_time
        if matched_att:
            if matched_att.checked_in_at:
                actual_start = dj_timezone.localtime(matched_att.checked_in_at).time()
            if matched_att.checked_out_at:
                actual_end = dj_timezone.localtime(matched_att.checked_out_at).time()

        s_mins = Decimal(s.duration_minutes)
        if matched_att and matched_att.checked_in_at and matched_att.checked_out_at and faculty_profile.employment_type in ('visiting', 'part_time'):
            in_dt = dj_timezone.localtime(matched_att.checked_in_at).replace(tzinfo=None)
            out_dt = dj_timezone.localtime(matched_att.checked_out_at).replace(tzinfo=None)
            worked_mins = max(Decimal(0), Decimal((out_dt - in_dt).total_seconds()) / Decimal(60))
            session_actual_minutes = min(s_mins, worked_mins)
        else:
            session_actual_minutes = s_mins

        if scheduled_time and scheduled_end_time:
            slot_s_dt = datetime.combine(s.session_date, scheduled_time)
            slot_e_dt = datetime.combine(s.session_date, scheduled_end_time)
            if slot_e_dt < slot_s_dt:
                slot_e_dt += timedelta(days=1)
            scheduled_minutes = Decimal((slot_e_dt - slot_s_dt).total_seconds()) / Decimal(60)
            if scheduled_minutes > 0:
                session_actual_minutes = min(session_actual_minutes, scheduled_minutes)

        rate = get_subject_hourly_rate(faculty_profile, s.subject, month, year) if hasattr(s, 'subject') and s.subject else fac_hourly_rate
        if rate <= 0:
            rate = effective_fac_hourly_rate
        session_gross = (session_actual_minutes / Decimal(60)) * rate

        late_in_min = 0
        early_out_min = 0
        pen_min = 0
        pen_amt = Decimal(0)

        if scheduled_time and scheduled_end_time:
            sched_dt = datetime.combine(s.session_date, scheduled_time)
            actual_dt = datetime.combine(s.session_date, actual_start)
            diff_start = (actual_dt - sched_dt).total_seconds() / 60
            late_in_min = max(0, int(diff_start))

            sched_end_dt = datetime.combine(s.session_date, scheduled_end_time)
            actual_end_dt = datetime.combine(s.session_date, actual_end)
            if sched_end_dt < sched_dt:
                sched_end_dt += timedelta(days=1)
            if actual_end_dt < actual_dt:
                actual_end_dt += timedelta(days=1)
            diff_end = (sched_end_dt - actual_end_dt).total_seconds() / 60
            early_out_min = max(0, int(diff_end))

            total_dev = late_in_min + early_out_min
            pen_min = max(0, total_dev - grace) if total_dev > grace else 0
            pen_amt = min(Decimal(pen_min) * deduction_rate, max_deduction)

        s_exact_mins = s.duration_minutes
        if not s_exact_mins and s.start_time and s.end_time:
            s_dt_tmp = datetime.combine(s.session_date, s.start_time)
            e_dt_tmp = datetime.combine(s.session_date, s.end_time)
            if e_dt_tmp < s_dt_tmp:
                e_dt_tmp += timedelta(days=1)
            s_exact_mins = int((e_dt_tmp - s_dt_tmp).total_seconds() / 60)

        d_str = s.session_date.strftime('%Y-%m-%d')
        session_obj = {
            'id': str(s.id),
            'batch_name': s.batch.name if getattr(s, 'batch', None) else '',
            'subject_name': s.subject.name if getattr(s, 'subject', None) else '',
            'chapter_covered': s.chapter_covered or '',
            'scheduled_start': scheduled_time.strftime('%H:%M:%S') if scheduled_time else None,
            'scheduled_end': scheduled_end_time.strftime('%H:%M:%S') if scheduled_end_time else None,
            'actual_start': actual_start.strftime('%H:%M:%S') if actual_start else None,
            'actual_end': actual_end.strftime('%H:%M:%S') if actual_end else None,
            'duration_hours': str(round(session_actual_minutes / Decimal(60), 2)),
            'duration_minutes': s_exact_mins,
            'gross_salary': str(round(session_gross, 2)),
            'late_minutes': late_in_min,
            'early_out_minutes': early_out_min,
            'penalty_minutes': pen_min,
            'penalty_amount': str(round(pen_amt, 2)),
            'status': s.status or 'completed',
        }
        daily_stats[d_str]['sessions'].append(session_obj)

        if late_in_min > 0 or early_out_min > 0 or pen_min > 0:
            daily_delays[s.session_date] += late_in_min + early_out_min
            session_late_details.append({
                'session': s,
                'scheduled_time': scheduled_time or s.start_time,
                'scheduled_end': scheduled_end_time.strftime('%H:%M:%S') if scheduled_end_time else None,
                'actual_start': actual_start,
                'actual_end': actual_end.strftime('%H:%M:%S') if actual_end else None,
                'duration_minutes': s_exact_mins,
                'late_minutes': late_in_min,
                'early_out_minutes': early_out_min,
                'penalty_minutes': pen_min,
                'penalty_amount': pen_amt,
                'grace_applied': (pen_min == 0),
            })

    # Compute total late penalty
    late_penalty = Decimal(0)
    attendance_half_days = 0
    late_dates = []
    total_late_penalty_minutes = 0

    if faculty_profile.employment_type == 'visiting':
        # ── Visiting faculty: apply per-session deviations and penalties ─────────────
        processed_dates = set()

        for d_str, st in daily_stats.items():
            if st.get('sessions'):
                d_date = datetime.strptime(d_str, '%Y-%m-%d').date()
                processed_dates.add(d_date)
                day_late_mins = sum(so['late_minutes'] for so in st['sessions'])
                day_early_mins = sum(so['early_out_minutes'] for so in st['sessions'])
                day_pen_mins = sum(so['penalty_minutes'] for so in st['sessions'])
                day_pen_amt = sum(Decimal(so['penalty_amount']) for so in st['sessions'])

                st['late_minutes'] = day_late_mins
                st['early_out_minutes'] = day_early_mins
                st['penalty_minutes'] = day_pen_mins

                if day_pen_amt > st['gross_salary'] and st['gross_salary'] > 0:
                    day_pen_amt = st['gross_salary']

                late_penalty += day_pen_amt
                total_late_penalty_minutes += day_pen_mins
                if day_pen_mins > 0 or day_late_mins > 0 or day_early_mins > 0:
                    if d_str not in late_dates:
                        late_dates.append(d_str)
                st['late_penalty'] = day_pen_amt
                st['deduction'] += day_pen_amt

        # QR-based deviation for dates WITHOUT session reports
        for d_str, deviation in qr_slot_deviation.items():
            d_date = datetime.strptime(d_str, '%Y-%m-%d').date()
            if d_date in processed_dates:
                continue
            processed_dates.add(d_date)
            late_dev = deviation['late_in']
            early_dev = deviation['early_out']
            total_dev = late_dev + early_dev
            penalty_min = max(0, int(total_dev - Decimal(grace))) if total_dev > Decimal(grace) else 0
            daily_stats[d_str]['late_minutes'] += int(late_dev)
            daily_stats[d_str]['early_out_minutes'] += int(early_dev)
            if penalty_min > 0:
                day_penalty = min(Decimal(penalty_min) * deduction_rate, max_deduction)
                if day_penalty > daily_stats[d_str]['gross_salary'] and daily_stats[d_str]['gross_salary'] > 0:
                    day_penalty = daily_stats[d_str]['gross_salary']
                late_penalty += day_penalty
                total_late_penalty_minutes += penalty_min
                if d_str not in late_dates:
                    late_dates.append(d_str)
                daily_stats[d_str]['penalty_minutes'] += penalty_min
                daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + day_penalty
                daily_stats[d_str]['deduction'] += day_penalty
    else:
        processed_dates = set()
        for d_str, st in daily_stats.items():
            if st.get('sessions'):
                d_date = datetime.strptime(d_str, '%Y-%m-%d').date()
                processed_dates.add(d_date)
                day_late_mins = sum(so['late_minutes'] for so in st['sessions'])
                day_early_mins = sum(so['early_out_minutes'] for so in st['sessions'])
                day_pen_mins = sum(so['penalty_minutes'] for so in st['sessions'])
                day_pen_amt = sum(Decimal(so['penalty_amount']) for so in st['sessions'])

                st['late_minutes'] = day_late_mins
                st['early_out_minutes'] = day_early_mins
                st['penalty_minutes'] = day_pen_mins

                gross = st['gross_salary']
                if gross > 0:
                    curr_ded = st.get('deduction', Decimal(0))
                    if day_pen_amt > gross - curr_ded:
                        day_pen_amt = max(Decimal(0), gross - curr_ded)

                late_penalty += day_pen_amt
                total_late_penalty_minutes += day_pen_mins
                st['late_penalty'] = day_pen_amt
                st['deduction'] += day_pen_amt
                if day_pen_mins > 0 or day_late_mins > 0 or day_early_mins > 0:
                    if d_str not in late_dates:
                        late_dates.append(d_str)

        for d_date, d_delay in daily_delays.items():
            if d_date in processed_dates:
                continue
            d_str = d_date.strftime('%Y-%m-%d')
            daily_stats[d_str]['late_minutes'] += d_delay
            if d_delay > grace:
                penalty_min = d_delay - grace
                day_penalty = min(Decimal(penalty_min) * deduction_rate, max_deduction)
                gross = daily_stats[d_str]['gross_salary']
                if gross > 0:
                    current_ded = daily_stats[d_str].get('deduction', Decimal(0))
                    if day_penalty > gross - current_ded:
                        day_penalty = max(Decimal(0), gross - current_ded)
                late_penalty += day_penalty
                total_late_penalty_minutes += penalty_min
                daily_stats[d_str]['penalty_minutes'] += penalty_min
                daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + day_penalty
                daily_stats[d_str]['deduction'] += day_penalty
                if d_str not in late_dates:
                    late_dates.append(d_str)

    # Dedicated supervisor late-penalty block (post session/QR logic, after main visiting/full-time).
    if supervisor_summary:
        late_penalty += Decimal(supervisor_summary['total_late_deduction'])
        total_late_penalty_minutes += sum(ex['late_minutes'] for ex in supervisor_summary['exams'])
        for ex in supervisor_summary['exams']:
            d_str = ex.get('scheduled_date')
            if d_str and Decimal(ex['deduction']) > 0 and d_str not in late_dates:
                late_dates.append(d_str)

    # per_day_deduction_log is built AFTER absence deductions (below) so it can include per-absent-day entries.
    # Placeholder — will be populated after section 8.

    # 6. Leave deductions
    from datetime import date
    month_start = date(year, month, 1)
    last_day_of_month = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day_of_month)

    # Ensure late entry threshold deductions are evaluated and synchronized for this month
    try:
        from leave.utils import check_late_entry_threshold
        if getattr(faculty_profile, 'user', None):
            check_late_entry_threshold(faculty_profile.user, month, year)
    except Exception as e:
        logger.error(f"Error checking late entry threshold for faculty {getattr(faculty_profile, 'id', None)}: {e}")

    fac_user = faculty_profile.user
    has_custom_sched = bool(getattr(fac_user, 'weekly_schedule', None))
    resolved_fac_branch = getattr(payroll_run, 'branch', None) or getattr(faculty_profile, 'branch', None)
    public_holiday_dates = get_public_holiday_dates_for_month(
        fac_user,
        month,
        year,
        branch=resolved_fac_branch,
    )

    def _is_non_working_day(target_dt):
        if target_dt in public_holiday_dates:
            return True
        if hasattr(fac_user, 'is_day_off'):
            return fac_user.is_day_off(target_dt)
        return target_dt.weekday() == 6

    leave_summary = compute_monthly_leave_summary(
        fac_user,
        month,
        year,
        branch=resolved_fac_branch,
        public_holiday_dates=public_holiday_dates,
    )
    approved_leaves = leave_summary['approved_leaves']
    leave_dates_in_month = leave_summary['leave_dates_in_month']
    half_day_leave_dates = leave_summary['half_day_leave_dates']
    unpaid_leave_days = leave_summary['unpaid_leave_days']
    sandwich_leave_days = leave_summary['sandwich_leave_days']
    sandwich_deducted_dates = leave_summary['sandwich_deducted_dates']
    leave_dates = leave_summary['leave_dates']
    leave_days = leave_summary['leave_days']
    # Daily rate should be derived from monthly salary regardless of hourly rate
    daily_rate = fac_salary / Decimal(30) if fac_salary else Decimal(0)
    leave_deductions = unpaid_leave_days * daily_rate
    sandwich_deductions = sandwich_leave_days * daily_rate

    # 7. Working days (excluding scheduled off days and public holidays)
    working_days = sum(
        1 for d in range(1, last_day_of_month + 1)
        if not _is_non_working_day(date(year, month, d))
    )

    # 8. Absence deductions
    attended_dates = session_dates | set(qr_by_date.keys())
    attended_working_days = {d for d in attended_dates if not _is_non_working_day(d)}
    days_with_attendance = len(attended_working_days)
    
    absent_dates = []
    from attendance.models import EmployeeAttendanceRecord
    half_day_dates = set(EmployeeAttendanceRecord.objects.filter(
        user=faculty_profile.user,
        date__year=year,
        date__month=month,
        status='half_day'
    ).values_list('date', flat=True))
    all_absent_records = set(EmployeeAttendanceRecord.objects.filter(
        user=faculty_profile.user,
        date__year=year,
        date__month=month,
        status='absent'
    ).values_list('date', flat=True))
    
    today = date.today()
    if year < today.year or (year == today.year and month < today.month):
        working_days_passed = working_days
        last_day = last_day_of_month
    elif year == today.year and month == today.month:
        last_day = min(today.day, last_day_of_month)
        working_days_passed = sum(
            1 for d in range(1, last_day + 1)
            if not _is_non_working_day(date(year, month, d))
        )
    else:
        working_days_passed = 0
        last_day = 0
        
    # Subtract attended working days AND approved leave working days from working days passed
    if faculty_profile.employment_type == 'full_time':
        for d in range(1, last_day + 1):
            curr_date = date(year, month, d)
            if _is_non_working_day(curr_date):
                continue  # Scheduled off day or public holiday: no absence, no salary deduction!

            if curr_date in half_day_leave_dates:
                if curr_date not in attended_dates or curr_date in all_absent_records:
                    absent_dates.append(curr_date.strftime('%Y-%m-%d') + " (Half Day Leave - Worked < 5h / Absent)")
                continue

            if curr_date not in attended_dates and curr_date not in leave_dates_in_month:
                absent_dates.append(curr_date.strftime('%Y-%m-%d'))
            elif curr_date in half_day_dates:
                absent_dates.append(curr_date.strftime('%Y-%m-%d') + " (Half Day - Missing Checkout)")

        # Add late half days and missing checkout half days (excluding authorized half day leaves)
        unauthorized_half_days = {d for d in half_day_dates if d not in half_day_leave_dates}
        half_days_count = len({d for d in unauthorized_half_days if not _is_non_working_day(d)})
        attendance_half_days += half_days_count

        valid_hd_count = len({d for d in half_day_leave_dates if d in attended_dates and d not in all_absent_records and not _is_non_working_day(d)})
        reg_attended = len({d for d in attended_working_days if d not in half_day_leave_dates})
        full_day_leaves_count = len({d for d in leave_dates_in_month if not _is_non_working_day(d)})

        is_month_completed = (
            year == today.year
            and month == today.month
            and today.day >= last_day_of_month
        )

        if is_month_completed and working_days_passed > 0 and (reg_attended + valid_hd_count + full_day_leaves_count) == 0:
            absent_days = Decimal(30)
            absence_deductions = basic_salary if 'basic_salary' in locals() and basic_salary > 0 else fac_salary
        else:
            absent_days = Decimal(max(0, working_days_passed - reg_attended - valid_hd_count - full_day_leaves_count))
            absent_days += Decimal(attendance_half_days) * Decimal('0.5')
            absence_deduction_rate = daily_rate
            absence_deductions = min(fac_salary if fac_salary else Decimal(0), absent_days * absence_deduction_rate)
    else:
        absent_days = Decimal(0)
        absence_deductions = Decimal(0)

    # ── Build per_day_deduction_log now that absence deductions are known ──────
    # For full-time faculty: add basic-salary daily-rate to daily_stats gross for
    # days they attended (session or QR), then add absent-day entries with their deduction.
    per_day_deduction_log = []
    if faculty_profile.employment_type == 'full_time' and fac_salary > Decimal(0):
        daily_rate_for_log = fac_salary / Decimal(30)
        # Add basic salary contribution to attended days in daily_stats
        for d_str in list(daily_stats.keys()):
            d_obj = datetime.strptime(d_str, '%Y-%m-%d').date()
            if d_obj in attended_working_days:
                daily_stats[d_str]['gross_salary'] += daily_rate_for_log
        # Add absent-day entries
        for d_str_raw in absent_dates:
            d_str = d_str_raw.split(' ')[0]  # strip "(Half Day...)" suffix if present
            if d_str not in daily_stats:
                daily_stats[d_str]['gross_salary'] = Decimal(0)
            ded = daily_rate_for_log if '(Half Day' not in d_str_raw else daily_rate_for_log / Decimal(2)
            daily_stats[d_str]['deduction'] = daily_stats[d_str].get('deduction', Decimal(0)) + ded
            daily_stats[d_str]['absence_deduction'] = ded

    for d_str, stat in sorted(daily_stats.items()):
        gross = stat['gross_salary']
        late_pen = stat.get('late_penalty', Decimal(0))
        abs_ded = stat.get('absence_deduction', Decimal(0))
        total_ded = late_pen + abs_ded
        net_d = max(Decimal(0), gross - total_ded)
        per_day_deduction_log.append({
            'date': d_str,
            'total_hours': str(round(stat.get('total_hours', Decimal(0)), 2)),
            'duration_minutes': int(round(stat.get('total_hours', Decimal(0)) * Decimal(60))),
            'gross_salary': str(round(gross, 2)),
            'deduction': str(round(total_ded, 2)),
            'net_salary': str(round(net_d, 2)),
            'late_minutes': stat.get('late_minutes', 0),
            'early_out_minutes': stat.get('early_out_minutes', 0),
            'penalty_minutes': stat.get('penalty_minutes', 0),
            'penalty_amount': str(round(late_pen, 2)),
            'absence_deduction': str(round(abs_ded, 2)),
            'sessions': stat.get('sessions', []),
        })

    # 8.5 Attendance Bonus & Salary Retention (30-day base payroll, no 31st day auto-bonus)
    attendance_bonus = Decimal(0)

    basic_salary = fac_salary if faculty_profile.employment_type == 'full_time' else Decimal(0)

    leave_encashment = Decimal(0)
    if month == 3:
        from leave.models import LeaveBalance
        balances = LeaveBalance.objects.filter(user=faculty_profile.user, year=year - 1)
        for bal in balances:
            if bal.remaining_days > Decimal(0):
                leave_encashment += bal.remaining_days * daily_rate
                # Ensure it's not carried forward
                bal.used_days += bal.remaining_days
                bal.save(update_fields=['used_days'])

    # 9. Compute net salary (retention is applied AFTER all other deductions)
    if faculty_profile.employment_type == 'full_time':
        applied_hour_based_amount = hour_based_amount
        applied_leave_deductions = leave_deductions
        net_before_retention = (basic_salary + applied_hour_based_amount + attendance_bonus + leave_encashment
               - late_penalty - absence_deductions
               - applied_leave_deductions)
    else:
        applied_hour_based_amount = hour_based_amount
        applied_leave_deductions = Decimal(0)
        net_before_retention = applied_hour_based_amount + attendance_bonus + leave_encashment - late_penalty - absence_deductions

    # Retention is calculated AFTER all other deductions
    retention_deduction = Decimal(0)
    if faculty_profile.salary_retention_percentage > 0 and net_before_retention > 0:
        retention_deduction = net_before_retention * (faculty_profile.salary_retention_percentage / Decimal(100))

    retention_refund = get_retention_refund_amount(
        faculty_profile.user, faculty_profile, payroll_run.month, payroll_run.year
    )
    net = net_before_retention - retention_deduction + retention_refund
    net = max(net, Decimal(0))

    # Add approved expense reimbursements, travel odometer expenses, and released annual incentives
    reimbs, reimbursements_total = _get_reimbursements_for_user(faculty_profile.user, payroll_run)
    odometer_readings, odometer_total = _get_odometer_expenses_for_user(faculty_profile.user, payroll_run)
    incentive_entries, incentive_total = _get_incentives_for_user(faculty_profile.user, payroll_run)
    total_reimbursements = reimbursements_total + odometer_total
    net = max(Decimal(0), net + total_reimbursements + incentive_total)

    deduction_note_str = build_deduction_note(
        late_penalty=late_penalty,
        late_penalty_minutes=total_late_penalty_minutes,
        late_penalty_rate=deduction_rate,
        late_dates=late_dates,
        absence_deductions=absence_deductions,
        absent_dates=absent_dates,
        applied_leave_deductions=applied_leave_deductions,
        leave_dates=leave_dates,
        sandwich_deductions=sandwich_deductions if faculty_profile.employment_type == 'full_time' else Decimal('0'),
        sandwich_days=sandwich_leave_days if faculty_profile.employment_type == 'full_time' else Decimal('0'),
        sandwich_dates=sandwich_deducted_dates if faculty_profile.employment_type == 'full_time' else [],
        retention_deduction=retention_deduction,
        retention_percentage=faculty_profile.salary_retention_percentage,
        sunday_deduction=Decimal('0'),
        attendance_bonus=attendance_bonus,
    )

    # 10. Create PaySlip
    existing_ps = PaySlip.objects.filter(payroll_run=payroll_run, faculty=faculty_profile).first()
    manual_bonus = Decimal(0)
    manual_other_deductions = Decimal(0)
    was_manually_adjusted = False
    was_disbursed = payroll_run.status == 'disbursed'
    if existing_ps:
        was_disbursed = bool(existing_ps.is_disbursed) or was_disbursed
        if existing_ps.is_manually_adjusted:
            manual_bonus = existing_ps.bonus
            manual_other_deductions = existing_ps.other_deductions
            was_manually_adjusted = True
        # Null-out FK references before deleting to avoid IntegrityError on reimbursements/odometer
        from reimbursements.models import Reimbursement
        Reimbursement.objects.filter(payslip=existing_ps).update(payslip=None)
        try:
            from leads.models import OdometerReading
            OdometerReading.objects.filter(payslip=existing_ps).update(payslip=None)
        except Exception:
            pass
        try:
            from incentives.models import IncentiveEntry
            IncentiveEntry.objects.filter(payslip=existing_ps).update(payslip=None)
        except Exception:
            pass
        existing_ps.delete()

    if was_manually_adjusted:
        bonus = manual_bonus
        other_deductions = manual_other_deductions
        net = max(Decimal(0), net + bonus - other_deductions)
        is_manually_adjusted = True
    else:
        bonus = Decimal(0)
        other_deductions = Decimal(0)
        is_manually_adjusted = False

    payslip = PaySlip.objects.create(
        payroll_run=payroll_run,
        faculty=faculty_profile,
        user=faculty_profile.user,
        basic_salary=basic_salary,
        total_session_hours=total_hours,
        hour_based_amount=applied_hour_based_amount,
        late_penalty=late_penalty,
        late_penalty_minutes=total_late_penalty_minutes,
        per_day_deduction_log=per_day_deduction_log,
        absence_deductions=absence_deductions,
        leave_deductions=applied_leave_deductions,
        retention_deduction=retention_deduction,
        retention_refund_amount=retention_refund,
        other_deductions=other_deductions,
        bonus=bonus,
        is_manually_adjusted=is_manually_adjusted,
        is_disbursed=was_disbursed,
        attendance_bonus=attendance_bonus,
        leave_encashment=leave_encashment,
        reimbursements_amount=reimbursements_total,
        incentive_amount=incentive_total,
        deduction_note=deduction_note_str,
        net_salary=net,
        leaves_taken=int(leave_days),
        working_days=days_with_attendance if faculty_profile.employment_type != 'full_time' else working_days,
        sessions_conducted=sessions_count,
    )
    if reimbs:
        reimbs.update(payslip=payslip, payroll_run=payroll_run)
    if odometer_readings:
        odometer_readings.update(payslip=payslip, payroll_run=payroll_run)
    if incentive_entries:
        incentive_entries.update(payslip=payslip, payroll_run=payroll_run)


    # 11. Save Late penalty logs (per session)
    SessionLatePenaltyLog.objects.filter(payslip=payslip).delete()
    for detail in session_late_details:
        SessionLatePenaltyLog.objects.create(
            payslip=payslip,
            session_report=detail['session'],
            scheduled_time=detail['scheduled_time'],
            actual_start=detail['actual_start'],
            late_minutes=detail['late_minutes'],
            penalty_amount=detail.get('penalty_amount', Decimal(0)),
            grace_applied=detail['grace_applied'],
        )

    payslip._exam_supervisor_summary = supervisor_summary
    return payslip


def generate_employee_id(branch_code):
    """
    Auto-generate unique employee ID: EMP-{BRANCH_CODE}-{padded_4_digit_seq}
    Example: EMP-BRN-0001
    """
    from faculty.models import FacultyProfile
    if hasattr(branch_code, 'code'):
        code = branch_code.code
        branch = branch_code
    else:
        code = str(branch_code)[:4].upper()
        branch = None

    if branch:
        count = FacultyProfile.objects.filter(branch=branch).count() + 1
    else:
        count = FacultyProfile.objects.count() + 1

    return f"EMP-{code}-{str(count).zfill(4)}"


def preview_payslip_for_faculty(faculty_profile, month, year):
    fac_hourly_rate = faculty_profile.hourly_rate if faculty_profile.hourly_rate > 0 else faculty_profile.user.hourly_rate
    fac_session_hours = faculty_profile.session_hours if faculty_profile.session_hours > 0 else faculty_profile.user.session_hours
    fac_salary = faculty_profile.salary if faculty_profile.salary > 0 else faculty_profile.user.salary
    effective_fac_hourly_rate = fac_hourly_rate if fac_hourly_rate > 0 else Decimal(0)
    if effective_fac_hourly_rate <= 0 and fac_salary and fac_salary > 0:
        work_hrs = Decimal(getattr(faculty_profile, 'working_hours', 8) or 8)
        effective_fac_hourly_rate = (fac_salary / Decimal(30)) / work_hrs
    """
    Computes and returns a preview of the payslip calculation for a given month/year
    without creating any database records.
    """
    # Ensure late entry threshold deductions are evaluated and synchronized for this month
    try:
        from leave.utils import check_late_entry_threshold
        if getattr(faculty_profile, 'user', None):
            check_late_entry_threshold(faculty_profile.user, month, year)
    except Exception as e:
        logger.error(f"Error checking late entry threshold in preview for faculty {getattr(faculty_profile, 'id', None)}: {e}")

    from faculty.models import SessionReport, FacultyQRScanLog
    from attendance.models import EmployeeAttendanceRecord
    from leave.models import LeaveApplication

    # Role check once for consistency with compute_payslip_for_faculty (supports additional_roles)
    role_checker = _user_role(faculty_profile.user)
    all_roles = getattr(role_checker, 'all_roles', {str(role_checker)}) if role_checker else set()
    has_exam_supervisor_role = 'exam_supervisor' in all_roles

    sessions = SessionReport.objects.filter(
        faculty=faculty_profile,
        session_date__year=year,
        session_date__month=month,
    ).select_related('subject')

    session_dates = set()
    subject_hours = defaultdict(Decimal)
    total_session_minutes = Decimal(0)
    daily_stats = defaultdict(lambda: {
        'total_hours': Decimal(0),
        'gross_salary': Decimal(0),
        'deduction': Decimal(0),
        'late_minutes': 0,
        'early_out_minutes': 0,
        'penalty_minutes': 0,
        'late_penalty': Decimal(0),
        'absence_deduction': Decimal(0),
        'sessions': [],
    })

    used_att_ids_for_sessions = set()
    used_slot_ids_for_sessions = set()
    chapter_monthly_minutes = defaultdict(Decimal)
    for s in sessions:
        session_dates.add(s.session_date)
        
        # Calculate scheduled duration — closest-match slot, no duplicates
        from batches.models import TimetableSlot
        from django.db.models import Q
        dow = s.session_date.weekday()
        s_dt = datetime.combine(s.session_date, s.start_time)
        candidate_slots = TimetableSlot.objects.filter(
            Q(day_of_week=dow) | Q(session_date=s.session_date),
            batch_id=s.batch_id, subject_id=s.subject_id
        )
        slot = None
        best_diff = 999999
        for c_slot in candidate_slots:
            if c_slot.id in used_slot_ids_for_sessions:
                continue
            if c_slot.start_time:
                c_dt = datetime.combine(s.session_date, c_slot.start_time)
                diff_sec = abs((c_dt - s_dt).total_seconds())
                if diff_sec < best_diff:
                    best_diff = diff_sec
                    slot = c_slot
        if not slot:
            fac_slots = TimetableSlot.objects.filter(
                Q(day_of_week=dow) | Q(session_date=s.session_date),
                faculty=faculty_profile,
            )
            for c_slot in fac_slots:
                if c_slot.id in used_slot_ids_for_sessions:
                    continue
                if c_slot.start_time:
                    c_dt = datetime.combine(s.session_date, c_slot.start_time)
                    diff_sec = abs((c_dt - s_dt).total_seconds())
                    if diff_sec < best_diff and diff_sec <= 60 * 60:
                        best_diff = diff_sec
                        slot = c_slot
        if slot:
            used_slot_ids_for_sessions.add(slot.id)

        from attendance.models import EmployeeAttendanceRecord
        candidate_atts = EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user,
            date=s.session_date,
            checked_in_at__isnull=False,
        )
        matched_att = None
        best_att_diff = 999999
        for cand in candidate_atts:
            if cand.id in used_att_ids_for_sessions:
                continue
            cand_in = dj_timezone.localtime(cand.checked_in_at).replace(tzinfo=None)
            diff_sec = abs((cand_in - s_dt).total_seconds())
            if diff_sec < best_att_diff and diff_sec <= 60 * 60:
                best_att_diff = diff_sec
                matched_att = cand

        if matched_att:
            used_att_ids_for_sessions.add(matched_att.id)

        s_mins = Decimal(s.duration_minutes)
        if matched_att and matched_att.checked_in_at and matched_att.checked_out_at and faculty_profile.employment_type in ('visiting', 'part_time'):
            in_dt = dj_timezone.localtime(matched_att.checked_in_at).replace(tzinfo=None)
            out_dt = dj_timezone.localtime(matched_att.checked_out_at).replace(tzinfo=None)
            worked_mins = max(Decimal(0), Decimal((out_dt - in_dt).total_seconds()) / Decimal(60))
            actual_minutes = min(s_mins, worked_mins)
        else:
            actual_minutes = s_mins

        scheduled_minutes = Decimal(0)
        if slot and slot.start_time and slot.end_time:
            slot_s_dt = datetime.combine(s.session_date, slot.start_time)
            slot_e_dt = datetime.combine(s.session_date, slot.end_time)
            if slot_e_dt < slot_s_dt:
                slot_e_dt += timedelta(days=1)
            scheduled_minutes = Decimal((slot_e_dt - slot_s_dt).total_seconds()) / Decimal(60)

        if scheduled_minutes > 0:
            actual_minutes = min(actual_minutes, scheduled_minutes)

        chapters = list(s.chapters.all())
        if chapters:
            mins_per_chap = actual_minutes / len(chapters)
            for c in chapters:
                chapter_monthly_minutes[c] += mins_per_chap
        else:
            hours = actual_minutes / Decimal(60)
            subject_hours[s.subject_id] += hours
            total_session_minutes += actual_minutes

        d_str = s.session_date.strftime('%Y-%m-%d')
        daily_stats[d_str]['total_hours'] += actual_minutes / Decimal(60)
        rate = get_subject_hourly_rate(faculty_profile, s.subject, month, year) if hasattr(s, 'subject') and s.subject else fac_hourly_rate
        if rate <= 0:
            rate = effective_fac_hourly_rate
        daily_stats[d_str]['gross_salary'] += (actual_minutes / Decimal(60)) * rate

    from payroll.models import ExtraHoursApproval
    from datetime import date
    first_of_month = date(year, month, 1)

    for chap, monthly_mins in chapter_monthly_minutes.items():
        prev_reports = SessionReport.objects.filter(
            faculty=faculty_profile,
            chapters=chap,
            session_date__lt=first_of_month
        ).distinct()
        
        prev_mins = Decimal(0)
        for pr in prev_reports:
            pr_chapters_count = pr.chapters.count()
            if pr_chapters_count > 0:
                prev_mins += Decimal(pr.duration_minutes) / pr_chapters_count

        allocated_mins = Decimal(chap.duration_hours * 60)
        remaining_allocated_mins = max(allocated_mins - prev_mins, Decimal(0))
        
        payable_mins = monthly_mins
        
        if monthly_mins > remaining_allocated_mins:
            payable_mins = remaining_allocated_mins
            
            approval = ExtraHoursApproval.objects.filter(
                faculty=faculty_profile,
                chapter=chap,
                payroll_month=month,
                payroll_year=year
            ).first()
            if not approval:
                approval = ExtraHoursApproval.objects.create(
                    faculty=faculty_profile,
                    chapter=chap,
                    payroll_month=month,
                    payroll_year=year,
                    extra_minutes=int(monthly_mins - remaining_allocated_mins),
                    daily_details=build_daily_extra_details(
                        sessions, faculty_profile, chap, allocated_mins, prev_mins
                    ),
                )
            
            if approval and approval.status == 'approved':
                approved_mins = approval.approved_extra_minutes
                if approved_mins is None:
                    approved_mins = approval.extra_minutes
                payable_mins += Decimal(payable_extra_minutes(approved_mins, faculty_profile))

        hours = payable_mins / Decimal(60)
        subject_hours[chap.subject_id] += hours
        total_session_minutes += payable_mins

    qr_logs = FacultyQRScanLog.objects.filter(
        faculty=faculty_profile,
        scanned_at__year=year,
        scanned_at__month=month,
    ).order_by('scanned_at')

    # Group QR logs by LOCAL date (not UTC) to avoid date crossing at midnight IST
    from django.utils import timezone
    qr_by_date = defaultdict(list)
    for log in qr_logs:
        local_scanned = dj_timezone.localtime(log.scanned_at)
        qr_by_date[local_scanned.date()].append(log)

    qr_extra_minutes = Decimal(0)
    qr_slot_deviation = defaultdict(lambda: {'late_in': Decimal(0), 'early_out': Decimal(0)})

    for log_date, logs in qr_by_date.items():
        check_ins = [l for l in logs if l.scan_type == 'check_in']
        check_outs = [l for l in logs if l.scan_type == 'check_out']
        diff_minutes = Decimal(0)
        from attendance.models import EmployeeAttendanceRecord
        att_records = EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user,
            date=log_date,
            timetable_slot__isnull=False,
            checked_in_at__isnull=False,
            checked_out_at__isnull=False,
        ).exclude(status__in=('absent', 'on_leave')).select_related('timetable_slot')

        if att_records.exists():
            for att in att_records:
                slot = att.timetable_slot
                if not slot.start_time or not slot.end_time:
                    continue
                s_dt = datetime.combine(log_date, slot.start_time)
                e_dt = datetime.combine(log_date, slot.end_time)
                if e_dt < s_dt:
                    e_dt += timedelta(days=1)
                actual_in_dt = dj_timezone.localtime(att.checked_in_at).replace(tzinfo=None)
                actual_out_dt = dj_timezone.localtime(att.checked_out_at).replace(tzinfo=None)
                qr_slot_deviation[log_date.strftime('%Y-%m-%d')]['late_in'] += max(
                    Decimal(0), Decimal((actual_in_dt - s_dt).total_seconds()) / Decimal(60)
                )
                qr_slot_deviation[log_date.strftime('%Y-%m-%d')]['early_out'] += max(
                    Decimal(0), Decimal((e_dt - actual_out_dt).total_seconds()) / Decimal(60)
                )
                worked_mins = max(
                    Decimal(0),
                    Decimal((actual_out_dt - actual_in_dt).total_seconds()) / Decimal(60),
                )
                slot_mins = Decimal((e_dt - s_dt).total_seconds()) / Decimal(60)
                diff_minutes += min(worked_mins, slot_mins) if faculty_profile.employment_type in ('visiting', 'part_time') else slot_mins
        elif check_ins and check_outs:
            first_in_local = dj_timezone.localtime(min(l.scanned_at for l in check_ins))
            last_out_local = dj_timezone.localtime(max(l.scanned_at for l in check_outs))
            actual_in_dt = first_in_local.replace(tzinfo=None)
            actual_out_dt = last_out_local.replace(tzinfo=None)
            diff_minutes = Decimal((last_out_local - first_in_local).total_seconds()) / Decimal(60)

            from batches.models import TimetableSlot
            from django.db.models import Q
            dow = log_date.weekday()
            slots = TimetableSlot.objects.filter(
                Q(day_of_week=dow) | Q(session_date=log_date),
                faculty=faculty_profile,
            )
            scheduled_minutes = Decimal(0)
            earliest_s_dt = None
            latest_e_dt = None
            
            for slot in slots:
                if slot.start_time and slot.end_time:
                    s_dt = datetime.combine(log_date, slot.start_time)
                    e_dt = datetime.combine(log_date, slot.end_time)
                    if e_dt < s_dt:
                        e_dt += timedelta(days=1)
                    scheduled_minutes += Decimal((e_dt - s_dt).total_seconds()) / Decimal(60)

                    if not earliest_s_dt or s_dt < earliest_s_dt:
                        earliest_s_dt = s_dt
                    if not latest_e_dt or e_dt > latest_e_dt:
                        latest_e_dt = e_dt

            if earliest_s_dt and latest_e_dt:
                late_in = max(Decimal(0), Decimal((actual_in_dt - earliest_s_dt).total_seconds()) / Decimal(60))
                early_out = max(Decimal(0), Decimal((latest_e_dt - actual_out_dt).total_seconds()) / Decimal(60))
                d_str = log_date.strftime('%Y-%m-%d')
                qr_slot_deviation[d_str]['late_in'] += late_in
                qr_slot_deviation[d_str]['early_out'] += early_out

            if scheduled_minutes > 0:
                diff_minutes = scheduled_minutes

        if log_date in session_dates:
            continue

        qr_extra_minutes += max(diff_minutes, Decimal(0))

        if diff_minutes > 0:
            d_str = log_date.strftime('%Y-%m-%d')
            daily_stats[d_str]['total_hours'] += diff_minutes / Decimal(60)
            qr_rate = fac_hourly_rate if fac_hourly_rate > 0 else effective_fac_hourly_rate
            daily_stats[d_str]['gross_salary'] += (diff_minutes / Decimal(60)) * qr_rate

    # Supervisor duty integration for preview (duration-based pay and deductions).
    supervisor_duty_pay = Decimal(0)
    supervisor_hours = Decimal(0)
    duty_rate = fac_hourly_rate if fac_hourly_rate > 0 else effective_fac_hourly_rate
    supervisor_summary = build_exam_supervisor_summary(
        getattr(faculty_profile, 'user', None), month, year, fallback_rate=duty_rate
    )
    if supervisor_summary:
        supervisor_duty_pay = Decimal(supervisor_summary['total_gross_pay'])
        supervisor_hours = Decimal(supervisor_summary['total_hours'])
        for ex in supervisor_summary['exams']:
            d_str = ex.get('scheduled_date')
            if d_str:
                daily_stats[d_str]['total_hours'] += Decimal(ex['duration_category'])
                daily_stats[d_str]['gross_salary'] += Decimal(ex['gross_amount'])
                if Decimal(ex['deduction']) > 0:
                    daily_stats[d_str]['deduction'] += Decimal(ex['deduction'])
                    daily_stats[d_str]['late_minutes'] += ex['late_minutes']
                    daily_stats[d_str]['penalty_minutes'] += ex['late_minutes']
                    daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + Decimal(ex['deduction'])

    # total_hours: only actual hours worked (no guaranteed base session_hours inflation)
    total_hours = (total_session_minutes + qr_extra_minutes + (supervisor_hours * Decimal(60))) / Decimal(60)

    hour_based_amount = Decimal(0)
    for subject_id, hours in subject_hours.items():
        from batches.models import Subject
        try:
            subject = Subject.objects.get(id=subject_id)
        except Subject.DoesNotExist:
            subject = None
        rate = get_subject_hourly_rate(faculty_profile, subject, month, year) if subject else fac_hourly_rate
        hour_based_amount += hours * rate

    # Add QR-only hours at default rate (no base session_hours inflation for visiting/part-time)
    qr_extra_hours = qr_extra_minutes / Decimal(60)
    hour_based_amount += qr_extra_hours * fac_hourly_rate
    hour_based_amount += supervisor_duty_pay
    # NOTE: fac_session_hours is NOT added here.

    sessions_count = sessions.count()

    late_penalty = Decimal(0)

    from datetime import date
    month_start = date(year, month, 1)
    last_day_of_month = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day_of_month)

    # Ensure late entry threshold deductions are evaluated and synchronized for this month
    try:
        from leave.utils import check_late_entry_threshold
        if getattr(faculty_profile, 'user', None):
            check_late_entry_threshold(faculty_profile.user, month, year)
    except Exception as e:
        logger.error(f"Error checking late entry threshold in preview for faculty {getattr(faculty_profile, 'id', None)}: {e}")

    fac_user = faculty_profile.user
    has_custom_sched = bool(getattr(fac_user, 'weekly_schedule', None))
    resolved_fac_branch = getattr(faculty_profile, 'branch', None)
    public_holiday_dates = get_public_holiday_dates_for_month(
        fac_user,
        month,
        year,
        branch=resolved_fac_branch,
    )

    def _is_non_working_day(target_dt):
        if target_dt in public_holiday_dates:
            return True
        if hasattr(fac_user, 'is_day_off'):
            return fac_user.is_day_off(target_dt)
        return target_dt.weekday() == 6

    leave_summary = compute_monthly_leave_summary(
        fac_user,
        month,
        year,
        branch=resolved_fac_branch,
        public_holiday_dates=public_holiday_dates,
    )
    approved_leaves = leave_summary['approved_leaves']
    leave_dates_in_month = leave_summary['leave_dates_in_month']
    half_day_leave_dates = leave_summary['half_day_leave_dates']
    unpaid_leave_days = leave_summary['unpaid_leave_days']
    sandwich_leave_days = leave_summary['sandwich_leave_days']
    sandwich_deducted_dates = leave_summary['sandwich_deducted_dates']
    leave_dates = leave_summary['leave_dates']
    leave_days = leave_summary['leave_days']
    # Daily rate should be derived from monthly salary regardless of hourly rate
    daily_rate = fac_salary / Decimal(30) if fac_salary else Decimal(0)
    leave_deductions = unpaid_leave_days * daily_rate
    sandwich_deductions = sandwich_leave_days * daily_rate

    working_days = sum(
        1 for d in range(1, last_day_of_month + 1)
        if not _is_non_working_day(date(year, month, d))
    )

    # 5. Compute deduction rates and late penalty
    if faculty_profile.employment_type == 'full_time':
        retention_pct = faculty_profile.salary_retention_percentage or Decimal(0)
        effective_salary = fac_salary * (1 - retention_pct / Decimal(100)) if fac_salary else Decimal(0)
        if faculty_profile.work_start_time and faculty_profile.work_end_time:
            s_dt = datetime.combine(datetime.today(), faculty_profile.work_start_time)
            e_dt = datetime.combine(datetime.today(), faculty_profile.work_end_time)
            if e_dt < s_dt:
                e_dt += timedelta(days=1)
            work_mins = Decimal((e_dt - s_dt).total_seconds()) / Decimal(60)
            if work_mins > 0:
                implicit_deduction_per_minute = (effective_salary / Decimal(30)) / work_mins
            else:
                implicit_deduction_per_minute = (effective_salary / Decimal(30)) / Decimal(8) / Decimal(60) if effective_salary else Decimal(0)
        else:
            implicit_deduction_per_minute = (effective_salary / Decimal(30)) / Decimal(8) / Decimal(60) if effective_salary else Decimal(0)
    else:
        implicit_deduction_per_minute = fac_hourly_rate / Decimal(60) if fac_hourly_rate else Decimal(0)

    deduction_rate = implicit_deduction_per_minute
    grace = 5
    max_deduction = Decimal('999999')

    late_penalty = Decimal(0)
    total_late_penalty_minutes = 0

    session_late_details = []
    daily_delays = defaultdict(int)
    used_att_ids_for_deviation = set()
    used_slot_ids_for_deviation = set()

    for s in sessions:
        from batches.models import TimetableSlot
        from django.db.models import Q
        dow = s.session_date.weekday()
        s_dt = datetime.combine(s.session_date, s.start_time)
        candidate_slots = TimetableSlot.objects.filter(
            Q(day_of_week=dow) | Q(session_date=s.session_date),
            batch_id=s.batch_id, subject_id=s.subject_id
        )
        slot = None
        best_diff = 999999
        for c_slot in candidate_slots:
            if c_slot.id in used_slot_ids_for_deviation:
                continue
            if c_slot.start_time:
                c_dt = datetime.combine(s.session_date, c_slot.start_time)
                diff_sec = abs((c_dt - s_dt).total_seconds())
                if diff_sec < best_diff:
                    best_diff = diff_sec
                    slot = c_slot
        if not slot:
            fac_slots = TimetableSlot.objects.filter(
                Q(day_of_week=dow) | Q(session_date=s.session_date),
                faculty=faculty_profile,
            )
            for c_slot in fac_slots:
                if c_slot.id in used_slot_ids_for_deviation:
                    continue
                if c_slot.start_time:
                    c_dt = datetime.combine(s.session_date, c_slot.start_time)
                    diff_sec = abs((c_dt - s_dt).total_seconds())
                    if diff_sec < best_diff and diff_sec <= 60 * 60:
                        best_diff = diff_sec
                        slot = c_slot
        if slot:
            used_slot_ids_for_deviation.add(slot.id)

        scheduled_time = slot.start_time if (slot and slot.start_time) else None
        scheduled_end_time = slot.end_time if (slot and slot.end_time) else None

        from attendance.models import EmployeeAttendanceRecord
        candidate_atts = EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user,
            date=s.session_date,
            checked_in_at__isnull=False,
        )
        matched_att = None
        best_att_diff = 999999
        for cand in candidate_atts:
            if cand.id in used_att_ids_for_deviation:
                continue
            cand_in = dj_timezone.localtime(cand.checked_in_at).replace(tzinfo=None)
            diff_sec = abs((cand_in - s_dt).total_seconds())
            if diff_sec < best_att_diff and diff_sec <= 60 * 60:
                best_att_diff = diff_sec
                matched_att = cand

        if matched_att:
            used_att_ids_for_deviation.add(matched_att.id)

        actual_start = s.start_time
        actual_end = s.end_time
        if matched_att:
            if matched_att.checked_in_at:
                actual_start = dj_timezone.localtime(matched_att.checked_in_at).time()
            if matched_att.checked_out_at:
                actual_end = dj_timezone.localtime(matched_att.checked_out_at).time()

        s_mins = Decimal(s.duration_minutes)
        if matched_att and matched_att.checked_in_at and matched_att.checked_out_at and faculty_profile.employment_type in ('visiting', 'part_time'):
            in_dt = dj_timezone.localtime(matched_att.checked_in_at).replace(tzinfo=None)
            out_dt = dj_timezone.localtime(matched_att.checked_out_at).replace(tzinfo=None)
            worked_mins = max(Decimal(0), Decimal((out_dt - in_dt).total_seconds()) / Decimal(60))
            session_actual_minutes = min(s_mins, worked_mins)
        else:
            session_actual_minutes = s_mins

        if scheduled_time and scheduled_end_time:
            slot_s_dt = datetime.combine(s.session_date, scheduled_time)
            slot_e_dt = datetime.combine(s.session_date, scheduled_end_time)
            if slot_e_dt < slot_s_dt:
                slot_e_dt += timedelta(days=1)
            scheduled_minutes = Decimal((slot_e_dt - slot_s_dt).total_seconds()) / Decimal(60)
            if scheduled_minutes > 0:
                session_actual_minutes = min(session_actual_minutes, scheduled_minutes)

        rate = get_subject_hourly_rate(faculty_profile, s.subject, month, year) if hasattr(s, 'subject') and s.subject else fac_hourly_rate
        if rate <= 0:
            rate = effective_fac_hourly_rate
        session_gross = (session_actual_minutes / Decimal(60)) * rate

        late_in_min = 0
        early_out_min = 0
        pen_min = 0
        pen_amt = Decimal(0)

        if scheduled_time and scheduled_end_time:
            sched_dt = datetime.combine(s.session_date, scheduled_time)
            actual_dt = datetime.combine(s.session_date, actual_start)
            diff_start = (actual_dt - sched_dt).total_seconds() / 60
            late_in_min = max(0, int(diff_start))

            sched_end_dt = datetime.combine(s.session_date, scheduled_end_time)
            actual_end_dt = datetime.combine(s.session_date, actual_end)
            if sched_end_dt < sched_dt:
                sched_end_dt += timedelta(days=1)
            if actual_end_dt < actual_dt:
                actual_end_dt += timedelta(days=1)
            diff_end = (sched_end_dt - actual_end_dt).total_seconds() / 60
            early_out_min = max(0, int(diff_end))

            total_dev = late_in_min + early_out_min
            pen_min = max(0, total_dev - grace) if total_dev > grace else 0
            pen_amt = min(Decimal(pen_min) * deduction_rate, max_deduction)

        s_exact_mins = s.duration_minutes
        if not s_exact_mins and s.start_time and s.end_time:
            s_dt_tmp = datetime.combine(s.session_date, s.start_time)
            e_dt_tmp = datetime.combine(s.session_date, s.end_time)
            if e_dt_tmp < s_dt_tmp:
                e_dt_tmp += timedelta(days=1)
            s_exact_mins = int((e_dt_tmp - s_dt_tmp).total_seconds() / 60)

        d_str = s.session_date.strftime('%Y-%m-%d')
        session_obj = {
            'id': str(s.id),
            'batch_name': s.batch.name if getattr(s, 'batch', None) else '',
            'subject_name': s.subject.name if getattr(s, 'subject', None) else '',
            'chapter_covered': s.chapter_covered or '',
            'scheduled_start': scheduled_time.strftime('%H:%M:%S') if scheduled_time else None,
            'scheduled_end': scheduled_end_time.strftime('%H:%M:%S') if scheduled_end_time else None,
            'actual_start': actual_start.strftime('%H:%M:%S') if actual_start else None,
            'actual_end': actual_end.strftime('%H:%M:%S') if actual_end else None,
            'duration_hours': str(round(session_actual_minutes / Decimal(60), 2)),
            'duration_minutes': s_exact_mins,
            'gross_salary': str(round(session_gross, 2)),
            'late_minutes': late_in_min,
            'early_out_minutes': early_out_min,
            'penalty_minutes': pen_min,
            'penalty_amount': str(round(pen_amt, 2)),
            'status': s.status or 'completed',
        }
        daily_stats[d_str]['sessions'].append(session_obj)

        if late_in_min > 0 or early_out_min > 0 or pen_min > 0:
            daily_delays[s.session_date] += late_in_min + early_out_min
            session_late_details.append({
                'session': s,
                'scheduled_time': scheduled_time or s.start_time,
                'scheduled_end': scheduled_end_time.strftime('%H:%M:%S') if scheduled_end_time else None,
                'actual_start': actual_start,
                'actual_end': actual_end.strftime('%H:%M:%S') if actual_end else None,
                'duration_minutes': s_exact_mins,
                'late_minutes': late_in_min,
                'early_out_minutes': early_out_min,
                'penalty_minutes': pen_min,
                'penalty_amount': pen_amt,
                'grace_applied': (pen_min == 0),
            })

    # Compute total late penalty
    late_penalty = Decimal(0)
    attendance_half_days = 0
    late_dates = []
    total_late_penalty_minutes = 0

    if faculty_profile.employment_type == 'visiting':
        # ── Visiting faculty: apply per-session deviations and penalties ─────────────
        processed_dates = set()

        for d_str, st in daily_stats.items():
            if st.get('sessions'):
                d_date = datetime.strptime(d_str, '%Y-%m-%d').date()
                processed_dates.add(d_date)
                day_late_mins = sum(so['late_minutes'] for so in st['sessions'])
                day_early_mins = sum(so['early_out_minutes'] for so in st['sessions'])
                day_pen_mins = sum(so['penalty_minutes'] for so in st['sessions'])
                day_pen_amt = sum(Decimal(so['penalty_amount']) for so in st['sessions'])

                st['late_minutes'] = day_late_mins
                st['early_out_minutes'] = day_early_mins
                st['penalty_minutes'] = day_pen_mins

                if day_pen_amt > st['gross_salary'] and st['gross_salary'] > 0:
                    day_pen_amt = st['gross_salary']

                late_penalty += day_pen_amt
                total_late_penalty_minutes += day_pen_mins
                if day_pen_mins > 0 or day_late_mins > 0 or day_early_mins > 0:
                    if d_str not in late_dates:
                        late_dates.append(d_str)
                st['late_penalty'] = day_pen_amt
                st['deduction'] += day_pen_amt

        # QR-based deviation for dates WITHOUT session reports
        for d_str, deviation in qr_slot_deviation.items():
            d_date = datetime.strptime(d_str, '%Y-%m-%d').date()
            if d_date in processed_dates:
                continue
            processed_dates.add(d_date)
            late_dev = deviation['late_in']
            early_dev = deviation['early_out']
            total_dev = late_dev + early_dev
            penalty_min = max(0, int(total_dev - Decimal(grace))) if total_dev > Decimal(grace) else 0
            daily_stats[d_str]['late_minutes'] += int(late_dev)
            daily_stats[d_str]['early_out_minutes'] += int(early_dev)
            if penalty_min > 0:
                day_penalty = min(Decimal(penalty_min) * deduction_rate, max_deduction)
                if day_penalty > daily_stats[d_str]['gross_salary'] and daily_stats[d_str]['gross_salary'] > 0:
                    day_penalty = daily_stats[d_str]['gross_salary']
                late_penalty += day_penalty
                total_late_penalty_minutes += penalty_min
                if d_str not in late_dates:
                    late_dates.append(d_str)
                daily_stats[d_str]['penalty_minutes'] += penalty_min
                daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + day_penalty
                daily_stats[d_str]['deduction'] += day_penalty
    else:
        processed_dates = set()
        for d_str, st in daily_stats.items():
            if st.get('sessions'):
                d_date = datetime.strptime(d_str, '%Y-%m-%d').date()
                processed_dates.add(d_date)
                day_late_mins = sum(so['late_minutes'] for so in st['sessions'])
                day_early_mins = sum(so['early_out_minutes'] for so in st['sessions'])
                day_pen_mins = sum(so['penalty_minutes'] for so in st['sessions'])
                day_pen_amt = sum(Decimal(so['penalty_amount']) for so in st['sessions'])

                st['late_minutes'] = day_late_mins
                st['early_out_minutes'] = day_early_mins
                st['penalty_minutes'] = day_pen_mins

                gross = st['gross_salary']
                if gross > 0:
                    curr_ded = st.get('deduction', Decimal(0))
                    if day_pen_amt > gross - curr_ded:
                        day_pen_amt = max(Decimal(0), gross - curr_ded)

                late_penalty += day_pen_amt
                total_late_penalty_minutes += day_pen_mins
                st['late_penalty'] = day_pen_amt
                st['deduction'] += day_pen_amt
                if day_pen_mins > 0 or day_late_mins > 0 or day_early_mins > 0:
                    if d_str not in late_dates:
                        late_dates.append(d_str)

        for d_date, d_delay in daily_delays.items():
            if d_date in processed_dates:
                continue
            d_str = d_date.strftime('%Y-%m-%d')
            daily_stats[d_str]['late_minutes'] += d_delay
            if d_delay > grace:
                penalty_min = d_delay - grace
                day_penalty = min(Decimal(penalty_min) * deduction_rate, max_deduction)
                gross = daily_stats[d_str]['gross_salary']
                if gross > 0:
                    current_ded = daily_stats[d_str].get('deduction', Decimal(0))
                    if day_penalty > gross - current_ded:
                        day_penalty = max(Decimal(0), gross - current_ded)
                late_penalty += day_penalty
                total_late_penalty_minutes += penalty_min
                daily_stats[d_str]['penalty_minutes'] += penalty_min
                daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + day_penalty
                daily_stats[d_str]['deduction'] += day_penalty
                if d_str not in late_dates:
                    late_dates.append(d_str)

    # Dedicated supervisor late-penalty block (post session/QR logic, after main visiting/full-time).
    if supervisor_summary:
        late_penalty += Decimal(supervisor_summary['total_late_deduction'])
        total_late_penalty_minutes += sum(ex['late_minutes'] for ex in supervisor_summary['exams'])
        for ex in supervisor_summary['exams']:
            d_str = ex.get('scheduled_date')
            if d_str and Decimal(ex['deduction']) > 0 and d_str not in late_dates:
                late_dates.append(d_str)

    attended_dates = session_dates | set(qr_by_date.keys())
    attended_working_days = {d for d in attended_dates if not _is_non_working_day(d)}
    days_with_attendance = len(attended_working_days)
    
    from datetime import date
    today = date.today()
    last_day_of_month = calendar.monthrange(year, month)[1]
    if year < today.year or (year == today.year and month < today.month):
        working_days_passed = working_days
        last_day = last_day_of_month
    elif year == today.year and month == today.month:
        last_day = min(today.day, last_day_of_month)
        working_days_passed = sum(
            1 for d in range(1, last_day + 1)
            if not _is_non_working_day(date(year, month, d))
        )
    else:
        working_days_passed = 0
        last_day = 0

    absent_dates = []
    if faculty_profile.employment_type == 'full_time':
        half_day_dates = set(EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user, date__year=year, date__month=month, status='half_day'
        ).values_list('date', flat=True))
        all_absent_records = set(EmployeeAttendanceRecord.objects.filter(
            user=faculty_profile.user, date__year=year, date__month=month, status='absent'
        ).values_list('date', flat=True))
        for d in range(1, last_day + 1):
            curr_date = date(year, month, d)
            if _is_non_working_day(curr_date):
                continue
            if curr_date in half_day_leave_dates:
                if curr_date not in attended_dates or curr_date in all_absent_records:
                    absent_dates.append(curr_date.strftime('%Y-%m-%d') + " (Half Day Leave - Worked < 5h / Absent)")
                continue
            if curr_date not in attended_dates and curr_date not in leave_dates_in_month:
                absent_dates.append(curr_date.strftime('%Y-%m-%d'))
            elif curr_date in half_day_dates:
                absent_dates.append(curr_date.strftime('%Y-%m-%d') + " (Half Day - Missing Checkout)")

        valid_hd_count = len({d for d in half_day_leave_dates if d in attended_dates and d not in all_absent_records and not _is_non_working_day(d)})
        reg_attended = len({d for d in attended_working_days if d not in half_day_leave_dates})
        full_day_leaves_count = len({d for d in leave_dates_in_month if not _is_non_working_day(d)})

        is_month_completed = (
            year == today.year
            and month == today.month
            and today.day >= last_day_of_month
        )

        if is_month_completed and working_days_passed > 0 and (reg_attended + valid_hd_count + full_day_leaves_count) == 0:
            absent_days = Decimal(30)
            absence_deductions = fac_salary if fac_salary else Decimal(0)
        else:
            absent_days = Decimal(max(0, working_days_passed - reg_attended - valid_hd_count - full_day_leaves_count))
            absence_deduction_rate = daily_rate
            absence_deductions = min(fac_salary if fac_salary else Decimal(0), absent_days * absence_deduction_rate)
    else:
        absent_days = Decimal(0)
        absence_deductions = Decimal(0)

    # ── Build per_day_deduction_log now that absence deductions are known ──────
    # For full-time faculty: add basic-salary daily-rate to daily_stats gross for
    # days they attended (session or QR), then add absent-day entries with their deduction.
    per_day_deduction_log = []
    if faculty_profile.employment_type == 'full_time' and fac_salary > Decimal(0):
        daily_rate_for_log = fac_salary / Decimal(30)
        # Add basic salary contribution to attended days in daily_stats
        for d_str in list(daily_stats.keys()):
            d_obj = datetime.strptime(d_str, '%Y-%m-%d').date()
            if d_obj in attended_working_days:
                daily_stats[d_str]['gross_salary'] += daily_rate_for_log
        # Add absent-day entries
        for d_str_raw in absent_dates:
            d_str = d_str_raw.split(' ')[0]  # strip "(Half Day...)" suffix if present
            if d_str not in daily_stats:
                daily_stats[d_str]['gross_salary'] = Decimal(0)
            ded = daily_rate_for_log if '(Half Day' not in d_str_raw else daily_rate_for_log / Decimal(2)
            daily_stats[d_str]['deduction'] = daily_stats[d_str].get('deduction', Decimal(0)) + ded
            daily_stats[d_str]['absence_deduction'] = ded

    for d_str, stat in sorted(daily_stats.items()):
        gross = stat['gross_salary']
        late_pen = stat.get('late_penalty', Decimal(0))
        abs_ded = stat.get('absence_deduction', Decimal(0))
        total_ded = late_pen + abs_ded
        net_d = max(Decimal(0), gross - total_ded)
        per_day_deduction_log.append({
            'date': d_str,
            'total_hours': str(round(stat.get('total_hours', Decimal(0)), 2)),
            'duration_minutes': int(round(stat.get('total_hours', Decimal(0)) * Decimal(60))),
            'gross_salary': str(round(gross, 2)),
            'deduction': str(round(total_ded, 2)),
            'net_salary': str(round(net_d, 2)),
            'late_minutes': stat.get('late_minutes', 0),
            'early_out_minutes': stat.get('early_out_minutes', 0),
            'penalty_minutes': stat.get('penalty_minutes', 0),
            'penalty_amount': str(round(late_pen, 2)),
            'absence_deduction': str(round(abs_ded, 2)),
            'sessions': stat.get('sessions', []),
        })

    # 30-day base payroll: no automatic 1-day bonus for >80% attendance
    attendance_bonus = Decimal(0)

    basic_salary = fac_salary if faculty_profile.employment_type == 'full_time' else Decimal(0)

    leave_encashment = Decimal(0)
    if month == 3:
        from leave.models import LeaveBalance
        balances = LeaveBalance.objects.filter(user=faculty_profile.user, year=year - 1)
        for bal in balances:
            if bal.remaining_days > Decimal(0):
                leave_encashment += bal.remaining_days * daily_rate

    # Compute net salary (retention is applied AFTER all other deductions)
    if faculty_profile.employment_type == 'full_time':
        applied_hour_based_amount = hour_based_amount
        applied_leave_deductions = leave_deductions
        net_before_retention = (basic_salary + applied_hour_based_amount + attendance_bonus + leave_encashment
               - late_penalty - absence_deductions
               - applied_leave_deductions)
    else:
        applied_hour_based_amount = hour_based_amount
        applied_leave_deductions = Decimal(0)
        net_before_retention = applied_hour_based_amount + attendance_bonus + leave_encashment - late_penalty - absence_deductions

    # Retention is calculated AFTER all other deductions
    retention_deduction = Decimal(0)
    if faculty_profile.salary_retention_percentage > 0 and net_before_retention > 0:
        retention_deduction = net_before_retention * (faculty_profile.salary_retention_percentage / Decimal(100))

    retention_refund = get_retention_refund_amount(
        faculty_profile.user, faculty_profile, month, year
    )
    net = net_before_retention - retention_deduction + retention_refund
    net = max(net, Decimal(0))

    return {
        'basic_salary': str(basic_salary),
        'total_hours': str(round(total_hours, 2)),
        'total_session_hours': str(round(total_hours, 2)),
        'gross_salary': str(round(basic_salary + applied_hour_based_amount, 2)),
        'hour_based_amount': str(round(applied_hour_based_amount, 2)),
        'late_penalty': str(round(late_penalty, 2)),
        'late_penalty_minutes': total_late_penalty_minutes,
        'per_day_deduction_log': per_day_deduction_log,
        'late_deduction_log': [
            {
                'date': item['date'],
                'total_hours': item['total_hours'],
                'duration_minutes': item.get('duration_minutes', int(round(float(item['total_hours']) * 60))),
                'gross_salary': item['gross_salary'],
                'late_minutes': item['late_minutes'],
                'early_out_minutes': item.get('early_out_minutes', 0),
                'penalty_minutes': item['penalty_minutes'],
                'penalty_amount': item['penalty_amount'],
                'deduction': item['penalty_amount'],
                'net_salary': item['net_salary'],
                'sessions': item.get('sessions', []),
            }
            for item in per_day_deduction_log
            if item.get('late_minutes', 0) > 0 or item.get('early_out_minutes', 0) > 0 or item.get('penalty_minutes', 0) > 0 or Decimal(str(item.get('penalty_amount', '0') or 0)) > 0
        ],
        'absence_deduction_log': [
            {
                'date': item['date'],
                'absence_deduction': item['absence_deduction'],
                'deduction': item['absence_deduction'],
                'total_hours': item['total_hours'],
                'duration_minutes': item.get('duration_minutes', int(round(float(item['total_hours']) * 60))),
                'gross_salary': item['gross_salary'],
                'net_salary': item['net_salary'],
                'sessions': item.get('sessions', []),
            }
            for item in per_day_deduction_log
            if Decimal(str(item.get('absence_deduction', '0') or 0)) > 0
        ],
        'late_logs': [
            {
                'id': str(detail.get('id', detail['session'].id)),
                'session_report': str(detail['session'].id),
                'scheduled_time': detail['scheduled_time'].strftime('%H:%M:%S') if hasattr(detail['scheduled_time'], 'strftime') else str(detail['scheduled_time']),
                'scheduled_end': detail.get('scheduled_end'),
                'actual_start': detail['actual_start'].strftime('%H:%M:%S') if hasattr(detail['actual_start'], 'strftime') else str(detail['actual_start']),
                'actual_end': detail.get('actual_end'),
                'duration_minutes': detail.get('duration_minutes', getattr(detail['session'], 'duration_minutes', 0)),
                'late_minutes': detail['late_minutes'],
                'early_out_minutes': detail.get('early_out_minutes', 0),
                'penalty_minutes': detail.get('penalty_minutes', 0),
                'penalty_amount': str(round(detail.get('penalty_amount', Decimal(0)), 2)),
                'grace_applied': detail['grace_applied'],
            }
            for detail in session_late_details
        ],
        'absence_deductions': str(round(absence_deductions, 2)),
        'leave_deductions': str(round(applied_leave_deductions, 2)),
        'retention_deduction': str(round(retention_deduction, 2)),
        'retention_refund_amount': str(round(retention_refund, 2)),
        'attendance_bonus': str(round(attendance_bonus, 2)),
        'leave_encashment': str(round(leave_encashment, 2)),
        'bonus': "0.00",
        'other_deductions': "0.00",
        'net_salary': str(round(net, 2)),
        'leaves_taken': int(leave_days),
        'working_days': days_with_attendance if faculty_profile.employment_type != 'full_time' else working_days,
        'sessions_conducted': sessions_count,
        'exam_supervisor_summary': supervisor_summary,
    }


# Roles that are considered employees for payroll (not students/parents/super_admin)
EMPLOYEE_ROLES = [
    'branch_manager', 'admin_senior_executive', 'admin_executive',
    'front_desk', 'counsellor', 'sales_senior_executive', 'sales_executive',
    'tele_caller', 'head_coordinator', 'senior_tele_caller', 'cmo',
    'associate_bdm', 'exam_supervisor',
    'paper_checker', 'accountant', 'house_keeping', 'security',
]


def compute_payslip_for_user(user, month, year, payroll_run):
    """
    Simplified payroll computation for non-faculty employees.
    Uses User model fields (salary, hourly_rate, employment_type) directly.
    No session reports or chapter-based hour tracking — just:
      - base salary / hourly attendance
      - leave deductions (unpaid)
      - absence deductions
      - no late-entry deduction (reserved for visiting faculty)
      - retention deduction
      - attendance bonus
    - house_keeping/security: NO leave option; instead 2 Sundays required/month:
      * attend only 1 Sunday → deduct 1 day's pay (sunday_deduction)
      * attend 3+ Sundays → add 1 extra paid day (sunday_bonus)
      * Sundays excluded from regular working_days/days_attended
    - paper_checker: **per paper checked ONLY** (MarkSheet where paper_checker=user, is_submitted=True, checked in payroll month).
      Uses user.per_paper_rate (added to User model; defaults to 50 if 0). 
      Grace: 5 days after exam.scheduled_date. Then incremental penalty: first 7 days late=5%, next 7=10%, next=15% etc (5% * bracket).
      Penalty folded into `late_penalty`; paper amount into `hour_based_amount`; sessions_conducted = papers_checked.
      No attendance/leave/sunday/absence calcs applied for this role. Backward compatible.
    """
    from .models import PaySlip
    from leave.models import LeaveApplication
    from attendance.models import EmployeeAttendanceRecord
    from datetime import date, datetime, timedelta, time

    role = getattr(user, 'role', '')

    if role == 'paper_checker':
        # Per-paper payroll with late penalty + recheck handling + checker query support.
        # Removes count for pending/approved rechecks OR open queries.
        # For queries raised *after recheck starts*, payment (paper count) is cut/withheld
        # until query status='resolved' (then included in next payroll run).
        # Queries examples: answer_key_not_available, etc. (see QUERY_TYPE_CHOICES).
        from results.models import MarkSheet
        from django.db.models import Q
        papers_qs = MarkSheet.objects.filter(
            paper_checker=user,
            is_submitted=True,
            checked_at__year=year,
            checked_at__month=month,
        ).exclude(
            recheck_requests__status__in=['approval_pending', 'approved']
        ).exclude(
            queries__status='open'
        ).select_related('exam').distinct()
        papers_checked = papers_qs.count()
        per_paper_rate = getattr(user, 'per_paper_rate', Decimal('0'))
        if per_paper_rate <= 0:
            per_paper_rate = Decimal('50.00')  # fallback; update User profile as needed
        paper_amount = Decimal(papers_checked) * per_paper_rate
        late_submission_penalty = Decimal(0)
        for ms in papers_qs:
            if ms.exam and ms.exam.scheduled_date and ms.checked_at:
                due_date = ms.exam.scheduled_date + timedelta(days=5)
                checked_date = ms.checked_at.date()
                if checked_date > due_date:
                    days_late = (checked_date - due_date).days
                    bracket = (days_late // 7) + 1
                    penalty_pct = min(Decimal(5 * bracket), Decimal(100))
                    late_submission_penalty += per_paper_rate * (penalty_pct / Decimal(100))
        basic_salary = Decimal(0)
        total_hours = Decimal(papers_checked)
        hour_based_amount = paper_amount
        late_penalty = late_submission_penalty
        absence_deductions = Decimal(0)
        leave_deductions = Decimal(0)
        attendance_bonus = Decimal(0)
        retention_deduction = Decimal(0)
        leave_encashment = Decimal(0)
        working_days = 0
        sessions_conducted = papers_checked
        leaves_taken = 0
        net_before_retention = paper_amount - late_penalty
        if getattr(user, 'salary_retention_percentage', 0) > 0 and net_before_retention > 0:
            retention_deduction = net_before_retention * (Decimal(user.salary_retention_percentage) / Decimal(100))
        retention_refund = get_retention_refund_amount(user, None, payroll_run.month, payroll_run.year)
        net = net_before_retention - retention_deduction + retention_refund
        net = max(net, Decimal(0))

        deduction_note_str = build_deduction_note(
            late_penalty=late_penalty,
            retention_deduction=retention_deduction,
            retention_percentage=getattr(user, 'salary_retention_percentage', Decimal('0')),
            attendance_bonus=attendance_bonus,
        )

        # Add approved expense reimbursements, travel odometer expenses, and released annual incentives
        reimbs, reimbursements_total = _get_reimbursements_for_user(user, payroll_run)
        odometer_readings, odometer_total = _get_odometer_expenses_for_user(user, payroll_run)
        incentive_entries, incentive_total = _get_incentives_for_user(user, payroll_run)
        total_reimbursements = reimbursements_total + odometer_total
        net = max(Decimal(0), net + total_reimbursements + incentive_total)

        # Preserve manual adjustments and disbursement flag on regeneration
        existing_ps = PaySlip.objects.filter(payroll_run=payroll_run, user=user, faculty__isnull=True).first()
        manual_bonus = Decimal(0)
        manual_other_deductions = Decimal(0)
        was_manually_adjusted = False
        was_disbursed = payroll_run.status == 'disbursed'
        if existing_ps:
            was_disbursed = bool(existing_ps.is_disbursed) or was_disbursed
            if existing_ps.is_manually_adjusted:
                manual_bonus = existing_ps.bonus
                manual_other_deductions = existing_ps.other_deductions
                was_manually_adjusted = True
            from reimbursements.models import Reimbursement
            Reimbursement.objects.filter(payslip=existing_ps).update(payslip=None)
            try:
                from leads.models import OdometerReading
                OdometerReading.objects.filter(payslip=existing_ps).update(payslip=None)
            except Exception:
                pass
            try:
                from incentives.models import IncentiveEntry
                IncentiveEntry.objects.filter(payslip=existing_ps).update(payslip=None)
            except Exception:
                pass
            existing_ps.delete()

        if was_manually_adjusted:
            net = max(Decimal(0), net + manual_bonus - manual_other_deductions)

        payslip = PaySlip.objects.create(
            payroll_run=payroll_run,
            faculty=None,
            user=user,
            basic_salary=basic_salary,
            total_session_hours=total_hours,
            hour_based_amount=hour_based_amount,
            late_penalty=late_penalty,
            absence_deductions=absence_deductions,
            leave_deductions=leave_deductions,
            retention_deduction=retention_deduction,
            retention_refund_amount=retention_refund,
            other_deductions=manual_other_deductions,
            bonus=manual_bonus,
            is_manually_adjusted=was_manually_adjusted,
            is_disbursed=was_disbursed,
            attendance_bonus=attendance_bonus,
            leave_encashment=leave_encashment,
            reimbursements_amount=reimbursements_total,
            incentive_amount=incentive_total,
            deduction_note=deduction_note_str,
            net_salary=net,
            leaves_taken=leaves_taken,
            working_days=working_days,
            sessions_conducted=sessions_conducted,
        )
        if reimbs:
            reimbs.update(payslip=payslip, payroll_run=payroll_run)
        if odometer_readings:
            odometer_readings.update(payslip=payslip, payroll_run=payroll_run)
        if incentive_entries:
            incentive_entries.update(payslip=payslip, payroll_run=payroll_run)
        return payslip

    # Role check once (supports primary role + additional_roles=["exam_supervisor"]
    # via RoleChecker.all_roles; consistent with compute_payslip_for_faculty,
    # preview_payslip_for_faculty and exams/views.py:1869)
    role_checker = _user_role(user)
    all_roles = getattr(role_checker, 'all_roles', {str(role_checker)}) if role_checker else set()
    has_exam_supervisor_role = 'exam_supervisor' in all_roles

    has_custom_sched = bool(getattr(user, 'weekly_schedule', None))
    public_holiday_dates = get_public_holiday_dates_for_month(
        user,
        month,
        year,
        branch=getattr(payroll_run, 'branch', None) or getattr(user, 'branch', None),
    )

    def _is_non_working_day(target_dt):
        if target_dt in public_holiday_dates:
            return True
        if hasattr(user, 'is_day_off'):
            return user.is_day_off(target_dt)
        return target_dt.weekday() == 6

    # 1. Working days in month (excluding scheduled off days and public holidays)
    working_days = sum(
        1 for d in range(1, calendar.monthrange(year, month)[1] + 1)
        if not _is_non_working_day(date(year, month, d))
    )

    # 2. Daily rate
    if user.salary and user.salary > 0:
        daily_rate = user.salary / Decimal(30)
    elif user.hourly_rate and user.hourly_rate > 0:
        daily_rate = user.hourly_rate * Decimal(8)  # 8-hour workday
    else:
        daily_rate = Decimal(0)

    basic_salary = user.salary if user.employment_type == 'full_time' else Decimal(0)

    # 3. Attendance-based hours (from EmployeeAttendanceRecord)
    # Normalize any stale past-date 'checkout_pending' records (e.g. a past selfie check-in
    # approved later with no checkout) using the EOD missing-checkout rule:
    # half_day (or absent if a half-day leave was applied for that date).
    today_local = timezone.localtime(timezone.now()).date()
    stale_pending_qs = EmployeeAttendanceRecord.objects.filter(
        user=user,
        date__year=year,
        date__month=month,
        date__lt=today_local,
        status='checkout_pending',
        checked_in_at__isnull=False,
        checked_out_at__isnull=True,
    )
    stale_pending_dates = list(stale_pending_qs.values_list('date', flat=True).distinct())
    if stale_pending_dates:
        hd_leave_dates_for_pending = set()
        try:
            hd_leaves = LeaveApplication.objects.filter(
                applied_by=user,
                is_half_day=True,
                status__in=['approved', 'approval_pending'],
                from_date__lte=max(stale_pending_dates),
                to_date__gte=min(stale_pending_dates),
            )
            for l_obj in hd_leaves:
                c_dt = l_obj.from_date
                while c_dt <= l_obj.to_date:
                    hd_leave_dates_for_pending.add(c_dt)
                    c_dt += timedelta(days=1)
        except Exception:
            pass

        absent_pending_dates = [d for d in stale_pending_dates if d in hd_leave_dates_for_pending]
        half_day_pending_dates = [d for d in stale_pending_dates if d not in hd_leave_dates_for_pending]
        if absent_pending_dates:
            stale_pending_qs.filter(date__in=absent_pending_dates).update(status='absent')
        if half_day_pending_dates:
            stale_pending_qs.filter(date__in=half_day_pending_dates).update(status='half_day')

    # Exclude Sunday for house_keeping/security per requirement
    qs = EmployeeAttendanceRecord.objects.filter(
        user=user,
        date__year=year,
        date__month=month,
        status__in=['present', 'late', 'half_day'],
    )
    if role in ['house_keeping', 'security']:
        qs = qs.exclude(date__week_day=1)  # Django week_day: 1=Sunday
    attendance_records = qs
    days_attended = attendance_records.count()

    # Special Sunday rules for housekeeping/security (2 Sundays required per month)
    # - If only 1 Sunday attended: deduct 1 day's pay (cut 1 "leave")
    # - If 3+ Sundays attended: add 1 extra paid day to payslip
    sunday_deduction = Decimal(0)
    sunday_bonus = Decimal(0)
    if role in ['house_keeping', 'security']:
        sunday_qs = EmployeeAttendanceRecord.objects.filter(
            user=user,
            date__year=year,
            date__month=month,
            date__week_day=1,  # Sunday
            status__in=['present', 'late', 'half_day'],
        )
        sunday_attended = sunday_qs.count()
        if sunday_attended < 2:
            missing = 2 - sunday_attended
            sunday_deduction = Decimal(missing) * daily_rate
        elif sunday_attended >= 3:
            sunday_bonus = daily_rate  # add one day

    # Also count FacultyQRScanLog if user has a faculty profile (backward compat)
    total_hours = Decimal(0)
    hour_based_amount = Decimal(0)

    if user.employment_type != 'full_time' and user.hourly_rate:
        # Calculate actual hours from attendance check-in/check-out
        for rec in attendance_records:
            if rec.checked_in_at and rec.checked_out_at:
                diff_hours = Decimal((rec.checked_out_at - rec.checked_in_at).total_seconds()) / Decimal(3600)
                total_hours += max(diff_hours, Decimal(0))
        hour_based_amount = total_hours * user.hourly_rate

    # 4. Leave deductions (unpaid only)
    from datetime import date
    month_start = date(year, month, 1)
    last_day_of_month = calendar.monthrange(year, month)[1]
    month_end = date(year, month, last_day_of_month)

    # Ensure late entry threshold deductions are evaluated and synchronized for this month
    try:
        from leave.utils import check_late_entry_threshold
        if user:
            check_late_entry_threshold(user, month, year)
    except Exception as e:
        logger.error(f"Error checking late entry threshold for user {getattr(user, 'id', None)}: {e}")

    leave_summary = compute_monthly_leave_summary(
        user,
        month,
        year,
        branch=getattr(payroll_run, 'branch', None) or getattr(user, 'branch', None),
        public_holiday_dates=public_holiday_dates,
    )
    approved_leaves = leave_summary['approved_leaves']
    leave_dates_in_month = leave_summary['leave_dates_in_month']
    half_day_leave_dates = leave_summary['half_day_leave_dates']
    unpaid_leave_days = leave_summary['unpaid_leave_days']
    sandwich_leave_days = leave_summary['sandwich_leave_days']
    sandwich_deducted_dates = leave_summary['sandwich_deducted_dates']
    leave_dates = leave_summary['leave_dates']
    leave_days = leave_summary['leave_days']
    leave_deductions = unpaid_leave_days * daily_rate if user.employment_type == 'full_time' else Decimal(0)
    sandwich_deductions = sandwich_leave_days * daily_rate if user.employment_type == 'full_time' else Decimal(0)

    # Supervisor duty integration (pay + late penalties) for users with exam_supervisor role
    # (primary or via additional_roles). Uses RoleChecker.all_roles. Filters on
    # start_submitted_at__isnull=False, payable_hours__gt=0 (authoritative per SupervisorDutyLog).
    # Accumulates into daily_stats, hour_based_amount, total_hours, late_penalty (with
    # implicit rate, gross-salary cap), per_day_deduction_log.
    # Supervisor reporting deadline is 15 minutes before exam start; post-exam time excluded.
    late_penalty = Decimal(0)
    late_dates = []
    total_late_penalty_minutes = 0
    late_penalty_rate = Decimal('0')
    supervisor_duty_pay = Decimal(0)
    supervisor_hours = Decimal(0)
    daily_stats = defaultdict(lambda: {'total_hours': Decimal(0), 'gross_salary': Decimal(0), 'deduction': Decimal(0), 'late_minutes': 0, 'penalty_minutes': 0})
    # Supervisor duty integration for staff/exam_supervisor:
    # Uses build_exam_supervisor_summary for duration-based pay (1.5, 2.0, 2.5, 3.0) and late deductions.
    supervisor_summary = None
    user_hr_rate = Decimal(str(getattr(user, 'hourly_rate', 0) or 0))
    if user_hr_rate <= 0 and getattr(user, 'salary', 0) > 0:
        user_hr_rate = (Decimal(str(user.salary)) / Decimal(30)) / Decimal(getattr(user, 'working_hours', 8) or 8)

    deduction_rate = Decimal(0)
    if getattr(user, 'salary', 0) > 0:
        work_minutes = Decimal(getattr(user, 'working_hours', 8) or 8) * Decimal(60)
        deduction_rate = (Decimal(str(getattr(user, 'salary', 0))) / Decimal(30)) / work_minutes
    elif user_hr_rate > 0:
        deduction_rate = user_hr_rate / Decimal(60)
    late_penalty_rate = deduction_rate

    supervisor_summary = build_exam_supervisor_summary(user, month, year, fallback_rate=user_hr_rate)
    if supervisor_summary:
        supervisor_duty_pay = Decimal(supervisor_summary['total_gross_pay'])
        supervisor_hours = Decimal(supervisor_summary['total_hours'])
        late_penalty += Decimal(supervisor_summary['total_late_deduction'])
        total_late_penalty_minutes += sum(ex['late_minutes'] for ex in supervisor_summary['exams'])
        for ex in supervisor_summary['exams']:
            d_str = ex.get('scheduled_date')
            if d_str:
                daily_stats[d_str]['total_hours'] += Decimal(ex['duration_category'])
                daily_stats[d_str]['gross_salary'] += Decimal(ex['gross_amount'])
                if Decimal(ex['deduction']) > 0:
                    daily_stats[d_str]['deduction'] += Decimal(ex['deduction'])
                    daily_stats[d_str]['late_minutes'] += ex['late_minutes']
                    daily_stats[d_str]['penalty_minutes'] += ex['late_minutes']
                    daily_stats[d_str]['late_penalty'] = daily_stats[d_str].get('late_penalty', Decimal(0)) + Decimal(ex['deduction'])
                    if d_str not in late_dates:
                        late_dates.append(d_str)

    # Integrate supervisor duty into totals (align with compute_payslip_for_faculty).
    hour_based_amount += supervisor_duty_pay
    total_hours += supervisor_hours

    from datetime import date
    today = date.today()
    if year < today.year or (year == today.year and month < today.month):
        last_day = calendar.monthrange(year, month)[1]
        working_days_passed = working_days
    elif year == today.year and month == today.month:
        last_day = min(today.day, calendar.monthrange(year, month)[1])
        working_days_passed = sum(
            1 for d in range(1, last_day + 1)
            if not _is_non_working_day(date(year, month, d))
        )
    else:
        working_days_passed = 0
        last_day = 0

    attended_dates = set(attendance_records.values_list('date', flat=True))
    attended_working_days = {d for d in attended_dates if not _is_non_working_day(d)}
    days_attended_working = len(attended_working_days)
    
    absent_dates = []
    half_day_dates = set(attendance_records.filter(status='half_day').values_list('date', flat=True))
    all_absent_records = set(EmployeeAttendanceRecord.objects.filter(
        user=user, date__year=year, date__month=month, status='absent'
    ).values_list('date', flat=True))
    
    for d in range(1, last_day + 1):
        curr_date = date(year, month, d)
        if _is_non_working_day(curr_date):
            continue  # Scheduled off day or public holiday: NOT counted as absent, NO salary deduction!

        if curr_date in half_day_leave_dates:
            if curr_date not in attended_dates or curr_date in all_absent_records:
                absent_dates.append(curr_date.strftime('%Y-%m-%d') + " (Half Day Leave - Worked < 5h / Absent)")
            continue

        if curr_date not in attended_dates and curr_date not in leave_dates_in_month:
            absent_dates.append(curr_date.strftime('%Y-%m-%d'))
        elif curr_date in half_day_dates:
            absent_dates.append(curr_date.strftime('%Y-%m-%d') + " (Half Day - Missing Checkout)")

    if user.employment_type == 'full_time':
        unauthorized_half_days = {d for d in half_day_dates if d not in half_day_leave_dates}
        half_days_count = len({d for d in unauthorized_half_days if not _is_non_working_day(d)})

        valid_hd_count = len({d for d in half_day_leave_dates if d in attended_dates and d not in all_absent_records and not _is_non_working_day(d)})
        reg_attended = len({d for d in attended_working_days if d not in half_day_leave_dates})
        full_day_leaves_count = len({d for d in leave_dates_in_month if not _is_non_working_day(d)})

        is_month_completed = (
            year == today.year
            and month == today.month
            and today.day >= last_day_of_month
        )

        if is_month_completed and working_days_passed > 0 and (reg_attended + valid_hd_count + full_day_leaves_count) == 0:
            absent_days = Decimal(30)
            absence_deductions = basic_salary if basic_salary > 0 else Decimal(0)
        else:
            absent_days = Decimal(max(0, working_days_passed - reg_attended - valid_hd_count - full_day_leaves_count))
            absent_days += Decimal(half_days_count) * Decimal('0.5')
            absence_deduction_rate = daily_rate
            absence_deductions = min(basic_salary if basic_salary > 0 else Decimal(0), absent_days * absence_deduction_rate)
    else:
        absent_days = Decimal(0)
        absence_deductions = Decimal(0)

    # ── Build per_day_deduction_log now that absence deductions are known ──────
    # For salaried (non-exam-only) users spread daily_rate into daily_stats for
    # attended days and add per-absent-day entries with their deduction amount.
    per_day_deduction_log = []
    is_salaried = basic_salary > Decimal(0)
    if is_salaried:
        daily_rate_for_log = basic_salary / Decimal(30)
        for d_str in list(daily_stats.keys()):
            d_obj = datetime.strptime(d_str, '%Y-%m-%d').date()
            if d_obj in attended_working_days:
                daily_stats[d_str]['gross_salary'] += daily_rate_for_log
        for d_str_raw in absent_dates:
            d_str = d_str_raw.split(' ')[0]
            if d_str not in daily_stats:
                daily_stats[d_str] = {'gross_salary': Decimal(0), 'deduction': Decimal(0), 'total_hours': Decimal(0), 'late_minutes': 0, 'penalty_minutes': 0}
            ded = daily_rate_for_log if '(Half Day' not in d_str_raw else daily_rate_for_log / Decimal(2)
            daily_stats[d_str]['deduction'] = daily_stats[d_str].get('deduction', Decimal(0)) + ded
            daily_stats[d_str]['absence_deduction'] = ded

    for d_str, stat in sorted(daily_stats.items()):
        gross = stat['gross_salary']
        late_pen = stat.get('late_penalty', Decimal(0))
        abs_ded = stat.get('absence_deduction', Decimal(0))
        total_ded = late_pen + abs_ded
        net_d = max(Decimal(0), gross - total_ded)
        per_day_deduction_log.append({
            'date': d_str,
            'total_hours': str(round(stat.get('total_hours', Decimal(0)), 2)),
            'duration_minutes': int(round(stat.get('total_hours', Decimal(0)) * Decimal(60))),
            'gross_salary': str(round(gross, 2)),
            'deduction': str(round(total_ded, 2)),
            'net_salary': str(round(net_d, 2)),
            'late_minutes': stat.get('late_minutes', 0),
            'early_out_minutes': stat.get('early_out_minutes', 0),
            'penalty_minutes': stat.get('penalty_minutes', 0),
            'penalty_amount': str(round(late_pen, 2)),
            'absence_deduction': str(round(abs_ded, 2)),
            'sessions': stat.get('sessions', []),
        })

    absence_deductions += sunday_deduction  # include Sunday shortfall deduction for HK/security

    # 7. Extra shift allowance / Sunday bonus (30-day base payroll, no automatic 31st day bonus)
    attendance_bonus = sunday_bonus  # extra day bonus if 3+ Sundays attended

    # 8. Retention deduction
    # 8. Leave encashment (March)
    leave_encashment = Decimal(0)
    if month == 3:
        from leave.models import LeaveBalance
        balances = LeaveBalance.objects.filter(user=user, year=year - 1)
        for bal in balances:
            if bal.remaining_days > Decimal(0):
                leave_encashment += bal.remaining_days * daily_rate
                bal.used_days += bal.remaining_days
                bal.save(update_fields=['used_days'])

    # 9. Net salary before retention (supervisor_duty_pay now included in hour_based_amount)
    if user.employment_type == 'full_time':
        net_before_retention = (basic_salary + hour_based_amount + attendance_bonus + leave_encashment
                               - late_penalty - absence_deductions - leave_deductions)
    else:
        net_before_retention = (hour_based_amount + attendance_bonus + leave_encashment
                               - late_penalty - absence_deductions)

    # 10. Retention deduction
    retention_deduction = Decimal(0)
    if getattr(user, 'salary_retention_percentage', 0) > 0 and net_before_retention > 0:
        retention_deduction = net_before_retention * (Decimal(user.salary_retention_percentage) / Decimal(100))

    retention_refund = get_retention_refund_amount(user, None, payroll_run.month, payroll_run.year)
    net = net_before_retention - retention_deduction + retention_refund
    net = max(net, Decimal(0))

    # 11. Create PaySlip
    # Delete existing payslip for this user in this payroll run (for regeneration)
    existing_ps = PaySlip.objects.filter(payroll_run=payroll_run, user=user, faculty__isnull=True).first()
    manual_bonus = Decimal(0)
    manual_other_deductions = Decimal(0)
    was_manually_adjusted = False
    was_disbursed = payroll_run.status == 'disbursed'
    if existing_ps:
        was_disbursed = bool(existing_ps.is_disbursed) or was_disbursed
        if existing_ps.is_manually_adjusted:
            manual_bonus = existing_ps.bonus
            manual_other_deductions = existing_ps.other_deductions
            was_manually_adjusted = True
        # Null-out FK references before deleting to avoid IntegrityError on reimbursements/odometer
        from reimbursements.models import Reimbursement
        Reimbursement.objects.filter(payslip=existing_ps).update(payslip=None)
        try:
            from leads.models import OdometerReading
            OdometerReading.objects.filter(payslip=existing_ps).update(payslip=None)
        except Exception:
            pass
        try:
            from incentives.models import IncentiveEntry
            IncentiveEntry.objects.filter(payslip=existing_ps).update(payslip=None)
        except Exception:
            pass
        existing_ps.delete()

    late_penalty_minutes = total_late_penalty_minutes

    deduction_note_str = build_deduction_note(
        late_penalty=late_penalty,
        late_penalty_minutes=late_penalty_minutes,
        late_penalty_rate=late_penalty_rate,
        late_dates=late_dates,
        absence_deductions=absence_deductions,
        absent_dates=absent_dates,
        applied_leave_deductions=leave_deductions,
        leave_dates=leave_dates,
        sandwich_deductions=sandwich_deductions,
        sandwich_days=sandwich_leave_days if user.employment_type == 'full_time' else Decimal('0'),
        sandwich_dates=sandwich_deducted_dates if user.employment_type == 'full_time' else [],
        retention_deduction=retention_deduction,
        retention_percentage=user.salary_retention_percentage,
        sunday_deduction=sunday_deduction,
        attendance_bonus=attendance_bonus,
    )

    # Add approved expense reimbursements, travel odometer expenses, and released annual incentives
    reimbs, reimbursements_total = _get_reimbursements_for_user(user, payroll_run)
    odometer_readings, odometer_total = _get_odometer_expenses_for_user(user, payroll_run)
    incentive_entries, incentive_total = _get_incentives_for_user(user, payroll_run)
    total_reimbursements = reimbursements_total + odometer_total
    net = max(Decimal(0), net + total_reimbursements + incentive_total)

    if was_manually_adjusted:
        bonus = manual_bonus
        other_deductions = manual_other_deductions
        net = max(Decimal(0), net + bonus - other_deductions)
        is_manually_adjusted = True
    else:
        bonus = Decimal(0)
        other_deductions = Decimal(0)
        is_manually_adjusted = False

    payslip = PaySlip.objects.create(
        payroll_run=payroll_run,
        faculty=None,
        user=user,
        basic_salary=basic_salary,
        total_session_hours=total_hours,
        hour_based_amount=hour_based_amount,
        late_penalty=late_penalty,
        late_penalty_minutes=late_penalty_minutes,
        per_day_deduction_log=per_day_deduction_log,
        absence_deductions=absence_deductions,
        leave_deductions=leave_deductions,
        retention_deduction=retention_deduction,
        retention_refund_amount=retention_refund,
        other_deductions=other_deductions,
        bonus=bonus,
        is_manually_adjusted=is_manually_adjusted,
        is_disbursed=was_disbursed,
        attendance_bonus=attendance_bonus,
        leave_encashment=leave_encashment,
        reimbursements_amount=reimbursements_total,
        incentive_amount=incentive_total,
        deduction_note=deduction_note_str,
        net_salary=net,
        leaves_taken=int(leave_days),
        working_days=working_days,
        sessions_conducted=0,
    )
    if reimbs:
        reimbs.update(payslip=payslip, payroll_run=payroll_run)
    if odometer_readings:
        odometer_readings.update(payslip=payslip, payroll_run=payroll_run)
    if incentive_entries:
        incentive_entries.update(payslip=payslip, payroll_run=payroll_run)

    payslip._exam_supervisor_summary = supervisor_summary
    return payslip


_PAYROLL_CASCADE_ORIGIN_MODELS = frozenset({
    'auth_user.user',
    'auth_user.organization',
    'branch.branch',
    'faculty.facultyprofile',
    'payroll.payrollrun',
})


def is_cascade_deletion_of_payroll_owner(origin):
    """
    Return True when a Django ``post_delete`` signal's ``origin`` is a User,
    FacultyProfile, Branch, Organization, or PayrollRun (instance or QuerySet).

    During cascading deletes of these parent objects, Django's Collector can
    delete child records (EmployeeAttendanceRecord, LeaveApplication,
    LateEntryRecord, FacultyQRScanLog, SessionReport, PublicHoliday) and emit
    their ``post_delete`` signals BEFORE deleting ``PaySlip`` rows. Recomputing
    payslips inside that cascade replaces the Collector-tracked ``PaySlip`` with
    a newly created ``PaySlip`` UUID that the Collector never deletes, causing a
    deferred foreign-key ``IntegrityError`` on transaction commit.
    """
    if origin is None:
        return False
    origin_model = getattr(origin, 'model', None) or origin.__class__
    meta = getattr(origin_model, '_meta', None)
    if meta is None:
        return False
    concrete_model = getattr(meta, 'concrete_model', None) or origin_model
    concrete_meta = getattr(concrete_model, '_meta', meta)
    return concrete_meta.label_lower in _PAYROLL_CASCADE_ORIGIN_MODELS


def sync_payslips_for_attendance_change(
    user=None,
    target_date=None,
    branch=None,
    organization=None,
    month=None,
    year=None,
    include_approved=False,
):
    """
    Automatically recomputes and updates existing payslips whenever a change
    related to attendance or public holidays occurs.

    Safety guarantees (zero unintended impact on existing payroll):
      - Only touches PayrollRuns for the exact (month, year) of the change.
      - Never modifies disbursed PayrollRuns (status='disbursed').
      - For routine attendance/leave/late-entry changes (include_approved=False),
        only updates 'draft' runs; for public holiday changes (include_approved=True),
        updates non-disbursed runs ('draft', 'pending_approval', 'approved').
      - Only recalculates payslips that ALREADY exist in the matching run (never
        silently adds brand-new employees or creates new PayrollRuns).
      - Scopes strictly to branch or organization when provided.
    """
    from datetime import date, datetime
    from django.db import models
    from django.contrib.auth import get_user_model
    from .models import PayrollRun, PaySlip
    User = get_user_model()

    if target_date is not None:
        if isinstance(target_date, str):
            try:
                target_date = datetime.strptime(str(target_date)[:10], '%Y-%m-%d').date()
            except Exception:
                target_date = None
        elif isinstance(target_date, datetime):
            target_date = target_date.date()

    if target_date is not None:
        m = target_date.month
        y = target_date.year
    elif month and year:
        m = int(month)
        y = int(year)
    else:
        now = timezone.localtime(timezone.now()).date()
        m = now.month
        y = now.year

    # Resolve user
    user_obj = None
    if user is not None:
        if hasattr(user, 'role') or isinstance(user, User):
            user_obj = user
        elif hasattr(user, 'user') and (hasattr(user.user, 'role') or isinstance(getattr(user, 'user'), User)):
            user_obj = user.user
        else:
            try:
                user_obj = User.objects.filter(id=user).first()
            except Exception:
                user_obj = None

    if user_obj and getattr(user_obj, 'role', '') in ['student', 'parent', 'parents']:
        return

    # Find eligible payroll runs for this exact month/year (PayrollRun uses `status`, not `is_disbursed`)
    if include_approved:
        runs_qs = PayrollRun.objects.filter(month=m, year=y).exclude(status='disbursed')
    else:
        runs_qs = PayrollRun.objects.filter(month=m, year=y, status='draft')

    if branch:
        branch_id = getattr(branch, 'id', branch)
        runs_qs = runs_qs.filter(branch_id=branch_id)
    elif organization:
        org_id = getattr(organization, 'id', organization)
        runs_qs = runs_qs.filter(branch__organization_id=org_id)
    elif user_obj and getattr(user_obj, 'branch_id', None):
        user_branch_id = user_obj.branch_id
        runs_qs = runs_qs.filter(
            models.Q(branch_id=user_branch_id) | models.Q(payslips__user=user_obj)
        ).distinct()
    elif user_obj:
        runs_qs = runs_qs.filter(payslips__user=user_obj).distinct()

    runs = list(runs_qs)
    if not runs:
        return

    from faculty.models import FacultyProfile
    for run in runs:
        try:
            if user_obj:
                # Only update if this user already has a payslip in this run
                has_existing_ps = PaySlip.objects.filter(payroll_run=run).filter(
                    models.Q(user=user_obj) | models.Q(faculty__user=user_obj)
                ).exists()
                if not has_existing_ps:
                    continue

                fp = None
                try:
                    fp = FacultyProfile.objects.filter(user=user_obj, is_active=True).first()
                except Exception:
                    fp = None
                if not fp and getattr(user_obj, 'role', '') == 'faculty':
                    fp = getattr(user_obj, 'faculty_profile', None)
                if not fp and hasattr(user_obj, 'faculty_profile') and user_obj.faculty_profile:
                    fp = user_obj.faculty_profile

                if fp:
                    compute_payslip_for_faculty(fp, m, y, run)
                elif user_obj.role in EMPLOYEE_ROLES or getattr(user_obj, 'role', '') not in ['student', 'parent', 'parents']:
                    compute_payslip_for_user(user_obj, m, y, run)
            else:
                # Update only employees who already have a payslip in this run
                existing_faculty_ids = list(
                    run.payslips.filter(faculty__isnull=False)
                    .values_list('faculty_id', flat=True)
                    .distinct()
                )
                existing_staff_user_ids = list(
                    run.payslips.filter(faculty__isnull=True, user__isnull=False)
                    .values_list('user_id', flat=True)
                    .distinct()
                )
                if not existing_faculty_ids and not existing_staff_user_ids:
                    continue

                for fp in FacultyProfile.objects.filter(id__in=existing_faculty_ids).select_related('user', 'branch'):
                    compute_payslip_for_faculty(fp, m, y, run)

                for u in User.objects.filter(id__in=existing_staff_user_ids).select_related('branch'):
                    compute_payslip_for_user(u, m, y, run)

            total = sum((s.net_salary for s in run.payslips.all()), Decimal('0'))
            run.total_amount = total
            run.save(update_fields=['total_amount'])
            logger.info(f"[PAYSLIP SYNC] Updated payroll run {run.id} ({m}/{y}) on attendance/holiday change.")
        except Exception as err:
            logger.error(f"[PAYSLIP SYNC] Failed updating payroll run {run.id}: {err}", exc_info=True)


def regenerate_payroll_run(payroll_run, user_id=None, force=False, sync_holidays=True):
    """
    Explicitly regenerate payslips for an already-generated PayrollRun (e.g. after
    adding a retroactive public holiday for a past month such as November).

    - Protects disbursed runs unless force=True.
    - Fixes any stale 'absent' attendance records on PublicHoliday dates in that
      month before recomputing payslips (without recursive sync).
    - Preserves manual adjustments (bonus, other_deductions, is_manually_adjusted),
      is_disbursed status, and linked reimbursements/odometer readings.
    - Never touches any other month's PayrollRun.
    """
    from django.db.models import Q
    from django.contrib.auth import get_user_model
    from faculty.models import FacultyProfile

    if payroll_run.status == 'disbursed' and not force:
        raise ValueError(
            "Payroll run is already disbursed. Pass force=True to regenerate a disbursed payroll run."
        )

    User = get_user_model()
    month = payroll_run.month
    year = payroll_run.year
    branch = payroll_run.branch

    # Ensure any stale 'absent' attendance rows on public holidays in this month are marked 'public_holiday'
    if sync_holidays:
        try:
            from leave.models import PublicHoliday
            from attendance.utils import fix_attendance_for_holiday

            org = getattr(branch, 'organization', None)
            scope_q = Q(branch__isnull=True, organization__isnull=True)
            if branch is not None:
                scope_q |= Q(branch=branch)
            if org is not None:
                scope_q |= Q(branch__isnull=True, organization=org)

            month_holidays = PublicHoliday.objects.filter(
                date__year=year,
                date__month=month,
            ).filter(scope_q)
            for holiday in month_holidays:
                fix_attendance_for_holiday(holiday, sync_payslips=False)
        except Exception as e:
            logger.error(f"[PAYROLL REGENERATE] Failed syncing holiday attendance for run {payroll_run.id}: {e}")

    regenerated_count = 0

    if user_id:
        target_user = User.objects.filter(id=user_id).first()
        if not target_user:
            raise ValueError("Target user not found.")

        fp = FacultyProfile.objects.filter(user=target_user, branch=branch).first()
        if not fp:
            existing_fac_ps = payroll_run.payslips.filter(
                Q(user=target_user) | Q(faculty__user=target_user),
                faculty__isnull=False,
            ).select_related('faculty').first()
            if existing_fac_ps:
                fp = existing_fac_ps.faculty

        if fp:
            compute_payslip_for_faculty(fp, month, year, payroll_run)
            regenerated_count = 1
        else:
            compute_payslip_for_user(target_user, month, year, payroll_run)
            regenerated_count = 1
    else:
        # Regenerate all active branch faculty + any faculty who already have a payslip in this run
        existing_faculty_ids = set(
            payroll_run.payslips.filter(faculty__isnull=False).values_list('faculty_id', flat=True)
        )
        faculty_qs = FacultyProfile.objects.filter(
            Q(branch=branch, is_active=True) | Q(id__in=existing_faculty_ids)
        ).select_related('user', 'branch').distinct()
        faculty_list = list(faculty_qs)
        faculty_user_ids = {fp.user_id for fp in faculty_list}

        for fp in faculty_list:
            compute_payslip_for_faculty(fp, month, year, payroll_run)
            regenerated_count += 1

        # Regenerate all active branch staff + any non-faculty staff who already have a payslip in this run
        existing_staff_ids = set(
            payroll_run.payslips.filter(faculty__isnull=True, user__isnull=False).values_list('user_id', flat=True)
        )
        staff_qs = User.objects.filter(
            Q(branch=branch, role__in=EMPLOYEE_ROLES, is_active=True) | Q(id__in=existing_staff_ids)
        ).exclude(id__in=faculty_user_ids).select_related('branch').distinct()

        for u in staff_qs:
            compute_payslip_for_user(u, month, year, payroll_run)
            regenerated_count += 1

    total = sum((s.net_salary for s in payroll_run.payslips.all()), Decimal('0'))
    payroll_run.total_amount = total
    payroll_run.save(update_fields=['total_amount'])

    return {
        'payroll_run_id': str(payroll_run.id),
        'month': month,
        'year': year,
        'status': payroll_run.status,
        'regenerated_count': regenerated_count,
        'employee_count': payroll_run.payslips.count(),
        'total_amount': str(payroll_run.total_amount),
    }
