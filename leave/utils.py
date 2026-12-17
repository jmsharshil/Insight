import logging
from decimal import Decimal
from datetime import timedelta
from django.utils import timezone

logger = logging.getLogger(__name__)


# ── Stub notification helper ──────────────────────────────────────────────────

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
def get_public_holiday_dates_in_range(start_date, end_date, user=None, branch=None):
    """
    Return the set of PublicHoliday dates in [start_date, end_date] applicable
    to the given user / branch / organization.
    Matches branch-specific holidays, org-wide holidays (branch is NULL),
    and global holidays (branch is NULL and organization is NULL).
    """
    if not start_date or not end_date or start_date > end_date:
        return set()
    try:
        from django.db.models import Q
        from .models import PublicHoliday

        resolved_branch = branch
        if resolved_branch is None and user is not None:
            resolved_branch = getattr(user, 'branch', None)
            if resolved_branch is None:
                fac_profile = getattr(user, 'faculty_profile', None)
                if fac_profile is not None:
                    resolved_branch = getattr(fac_profile, 'branch', None)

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
                date__gte=start_date,
                date__lte=end_date,
            )
            .filter(scope_q)
            .values_list('date', flat=True)
        )
    except Exception as e:
        logger.error(f"Error fetching public holidays for {start_date}..{end_date}: {e}")
        return set()


def is_sandwich_off_day(target_date, public_holiday_dates=None, user=None):
    """
    Return True if `target_date` is a non-working off day for `user`:
    - A declared PublicHoliday in `public_holiday_dates`, OR
    - User's scheduled weekly off day via `user.is_day_off(target_date)` (defaults to Sunday).
    """
    if public_holiday_dates and target_date in public_holiday_dates:
        return True
    if user is not None and hasattr(user, 'is_day_off'):
        try:
            return bool(user.is_day_off(target_date))
        except Exception:
            pass
    return target_date.weekday() == 6


def evaluate_sandwich_for_leaves(leaves, user=None, branch=None, public_holiday_dates=None):
    """
    Evaluate sandwich leave across a set of employee LeaveApplications (both
    single spanning leaves like Sat–Mon and separate leaves like Sat + Mon).

    Rules:
    - Ignores auto-generated leaves (e.g. late-entry penalty half-days).
    - Same leave type ONLY: mixed leave types (e.g. Paid on Sat + Casual on Mon)
      are NOT considered a sandwich leave.
    - Whenever two working leave dates of the SAME leave_type have 1 or more
      intervening calendar dates and ALL intervening dates are off days
      (Sunday, user weekly off, or PublicHoliday):
        * All intervening off days are counted as sandwiched off days for that leave_type.
        * Every leave covering the working day before/after or spanning the off-day gap
          is flagged `is_sandwich = True`.
    - Returns a dict with:
        * sandwich_leave_ids: set of leave IDs that are sandwich leaves
        * sandwiched_off_dates: set of date objects (all intervening off days across all types)
        * sandwiched_off_dates_by_type: dict {date: leave_type}
        * unpaid_sandwiched_off_dates: set of date objects (only casual/unpaid/sandwich types -> salary cut)
        * sandwich_working_dates: dict {date: Decimal(0.5 or 1)} for working days of sandwich leaves
        * per_leave: dict {leave_id: {'is_sandwich': bool, 'sandwich_days': Decimal,
                                      'sandwich_dates': [ISO str, ...], 'working_days': Decimal,
                                      'effective_balance_days': Decimal}}
        * public_holiday_dates: set of date objects used
    """
    candidate_leaves = [
        l for l in (leaves or [])
        if l is not None
        and getattr(l, 'from_date', None) is not None
        and getattr(l, 'to_date', None) is not None
        and not getattr(l, 'is_auto_generated', False)
    ]

    if not candidate_leaves:
        return {
            'sandwich_leave_ids': set(),
            'sandwiched_off_dates': set(),
            'sandwiched_off_dates_by_type': {},
            'unpaid_sandwiched_off_dates': set(),
            'sandwich_working_dates': {},
            'per_leave': {},
            'public_holiday_dates': set(public_holiday_dates or ()),
        }

    min_date = min(l.from_date for l in candidate_leaves)
    max_date = max(l.to_date for l in candidate_leaves)

    if public_holiday_dates is None:
        holiday_dates = get_public_holiday_dates_in_range(
            min_date, max_date, user=user, branch=branch
        )
    else:
        holiday_dates = set(public_holiday_dates)

    # Sort deterministically by (from_date, to_date, id)
    candidate_leaves.sort(key=lambda l: (l.from_date, l.to_date, str(getattr(l, 'id', ''))))

    per_leave = {}
    leave_working_dates = {}
    leaves_by_type = {}

    for l in candidate_leaves:
        lid = getattr(l, 'id', id(l))
        ltype = getattr(l, 'leave_type', None) or ''
        leaves_by_type.setdefault(ltype, []).append(l)

        per_leave[lid] = {
            'is_sandwich': (ltype == 'sandwich'),
            'sandwich_days': Decimal('0'),
            'sandwich_dates': set(),
            'working_days': Decimal('0'),
            'effective_balance_days': Decimal('0'),
        }
        w_dates = []
        curr = l.from_date
        while curr <= l.to_date:
            if not is_sandwich_off_day(curr, holiday_dates, user=user):
                w_dates.append(curr)
            curr += timedelta(days=1)
        leave_working_dates[lid] = w_dates
        if getattr(l, 'is_half_day', False):
            per_leave[lid]['working_days'] = Decimal('0.5') if w_dates else Decimal('0')
        else:
            per_leave[lid]['working_days'] = Decimal(len(w_dates))

    sandwiched_off_dates = set()
    sandwiched_off_dates_by_type = {}
    unpaid_sandwiched_off_dates = set()
    UNPAID_LEAVE_TYPES = {'casual', 'unpaid', 'sandwich'}

    # Evaluate bridges strictly within each leave_type group (mixed types are NOT sandwich)
    for ltype, group_leaves in leaves_by_type.items():
        working_date_to_leaves = {}
        for l in group_leaves:
            lid = getattr(l, 'id', id(l))
            for w_dt in leave_working_dates[lid]:
                working_date_to_leaves.setdefault(w_dt, []).append(l)

        sorted_working_dates = sorted(working_date_to_leaves.keys())

        for i in range(len(sorted_working_dates) - 1):
            d_prev = sorted_working_dates[i]
            d_next = sorted_working_dates[i + 1]
            gap_len = (d_next - d_prev).days - 1
            if gap_len <= 0:
                continue

            gap_dates = [d_prev + timedelta(days=k) for k in range(1, gap_len + 1)]
            if all(is_sandwich_off_day(g, holiday_dates, user=user) for g in gap_dates):
                sandwiched_off_dates.update(gap_dates)
                for g in gap_dates:
                    sandwiched_off_dates_by_type[g] = ltype
                    if ltype in UNPAID_LEAVE_TYPES:
                        unpaid_sandwiched_off_dates.add(g)

                gap_start, gap_end = gap_dates[0], gap_dates[-1]
                left_leaves = working_date_to_leaves[d_prev]
                right_leaves = working_date_to_leaves[d_next]
                spanning_leaves = [
                    l for l in group_leaves
                    if l.from_date <= gap_start and l.to_date >= gap_end
                ]

                participating = []
                seen_ids = set()
                for l in left_leaves + right_leaves + spanning_leaves:
                    lid = getattr(l, 'id', id(l))
                    if lid not in seen_ids:
                        seen_ids.add(lid)
                        participating.append(l)

                for l in participating:
                    lid = getattr(l, 'id', id(l))
                    per_leave[lid]['is_sandwich'] = True
                    per_leave[lid]['sandwich_dates'].update(gap_dates)

                # Attribute bridge off-day count once (prefer spanning leave, else closing right-side leave)
                owner = spanning_leaves[0] if spanning_leaves else right_leaves[0]
                owner_id = getattr(owner, 'id', id(owner))
                per_leave[owner_id]['sandwich_days'] += Decimal(gap_len)

    # Also handle explicitly created leave_type == 'sandwich' leaves with internal off-days
    for l in candidate_leaves:
        if getattr(l, 'leave_type', None) == 'sandwich':
            lid = getattr(l, 'id', id(l))
            per_leave[lid]['is_sandwich'] = True
            curr = l.from_date
            extra_offs = []
            while curr <= l.to_date:
                if is_sandwich_off_day(curr, holiday_dates, user=user) and curr not in sandwiched_off_dates:
                    sandwiched_off_dates.add(curr)
                    sandwiched_off_dates_by_type[curr] = 'sandwich'
                    unpaid_sandwiched_off_dates.add(curr)
                    extra_offs.append(curr)
                curr += timedelta(days=1)
            if extra_offs:
                per_leave[lid]['sandwich_dates'].update(extra_offs)
                per_leave[lid]['sandwich_days'] += Decimal(len(extra_offs))

    sandwich_leave_ids = {lid for lid, info in per_leave.items() if info['is_sandwich']}
    sandwich_working_dates = {}
    for l in candidate_leaves:
        lid = getattr(l, 'id', id(l))
        per_leave[lid]['effective_balance_days'] = (
            per_leave[lid]['working_days'] + per_leave[lid]['sandwich_days']
        )
        if lid not in sandwich_leave_ids:
            continue
        weight = Decimal('0.5') if getattr(l, 'is_half_day', False) else Decimal('1')
        for w_dt in leave_working_dates[lid]:
            prev_w = sandwich_working_dates.get(w_dt, Decimal('0'))
            sandwich_working_dates[w_dt] = max(prev_w, weight)

    for lid, info in per_leave.items():
        info['sandwich_dates'] = sorted(d.isoformat() for d in info['sandwich_dates'])

    return {
        'sandwich_leave_ids': sandwich_leave_ids,
        'sandwiched_off_dates': sandwiched_off_dates,
        'sandwiched_off_dates_by_type': sandwiched_off_dates_by_type,
        'unpaid_sandwiched_off_dates': unpaid_sandwiched_off_dates,
        'sandwich_working_dates': sandwich_working_dates,
        'per_leave': per_leave,
        'public_holiday_dates': holiday_dates,
    }


def _refund_leave_balance_for_app(app):
    """Refund previously deducted LeaveBalance days for an application (e.g. on deletion)."""
    deducted = getattr(app, 'balance_deducted_days', Decimal('0')) or Decimal('0')
    if deducted <= 0:
        return Decimal('0')
    from .models import LeaveBalance
    balance = LeaveBalance.objects.filter(
        user=app.applied_by,
        leave_type=app.leave_type,
        year=app.from_date.year,
    ).first()
    if balance:
        balance.used_days = max(Decimal('0'), balance.used_days - deducted)
        balance.save(update_fields=['used_days'])
    return Decimal('0')


def _sync_leave_balance_for_app(app, target_days):
    """
    Synchronize LeaveBalance.used_days for an approved leave application so that
    total deducted days equals `target_days` (working days + owned sandwich off-days).
    Idempotent: applies only `delta = target_days - app.balance_deducted_days`.
    Returns the new `balance_deducted_days` value.
    """
    target_days = Decimal(str(target_days or 0))
    prev_deducted = Decimal(str(getattr(app, 'balance_deducted_days', 0) or 0))
    if app.leave_type in ('unpaid',):
        return Decimal('0')

    from .models import LeaveBalance
    balance = LeaveBalance.objects.filter(
        user=app.applied_by,
        leave_type=app.leave_type,
        year=app.from_date.year,
    ).first()
    if not balance:
        return Decimal('0')

    delta = target_days - prev_deducted
    if delta != Decimal('0'):
        balance.used_days = max(Decimal('0'), balance.used_days + delta)
        balance.save(update_fields=['used_days'])
    return target_days


def _deduct_leave_balance_for_app(app, days_to_deduct):
    """Deduct LeaveBalance days for an approved leave and return actual days deducted."""
    return _sync_leave_balance_for_app(app, days_to_deduct)


def sync_user_sandwich_leaves(user, branch=None):
    """
    Re-evaluate and persist sandwich leave flags (`is_sandwich`, `sandwich_days`,
    `sandwich_dates`, `total_days`, and `balance_deducted_days`) for all active leaves of `user`.

    Rules:
    - Same leave_type only (mixed leave types are not considered sandwich leave).
    - Approved leaves are evaluated ONLY against other approved leaves of the same type.
    - LeaveBalance is deducted for ALL leave types (paid, sick, casual) including
      sandwiched off days (e.g. 3 days for Sat + Sun + Mon), idempotently via
      `balance_deducted_days`.
    - Pending leaves are evaluated against (approved + pending) leaves of the same type
      so the applicant and approver immediately see sandwich status before approval.
    - Rejected/cancelled leaves are reset to `is_sandwich=False`.

    Uses QuerySet.update() to avoid triggering recursive post_save signals.
    Returns a set of affected (year, month) tuples whose approved sandwich state changed.
    """
    if user is None:
        return set()

    from .models import LeaveApplication

    resolved_branch = branch or getattr(user, 'branch', None)
    if resolved_branch is None:
        fac_profile = getattr(user, 'faculty_profile', None)
        if fac_profile is not None:
            resolved_branch = getattr(fac_profile, 'branch', None)

    all_non_auto = list(
        LeaveApplication.objects.filter(
            applied_by=user,
            is_auto_generated=False,
        ).order_by('from_date', 'created_at')
    )

    approved_leaves = [l for l in all_non_auto if l.status == 'approved']
    pending_leaves = [l for l in all_non_auto if l.status == 'approval_pending']
    inactive_leaves = [l for l in all_non_auto if l.status in ('rejected', 'cancelled')]

    approved_eval = evaluate_sandwich_for_leaves(
        approved_leaves, user=user, branch=resolved_branch
    )
    active_eval = evaluate_sandwich_for_leaves(
        approved_leaves + pending_leaves, user=user, branch=resolved_branch
    )

    affected_months = set()

    # 1. Sync approved leaves against approved_eval (including exact balance sync)
    for l in approved_leaves:
        info = approved_eval['per_leave'].get(l.id, {
            'is_sandwich': False,
            'sandwich_days': Decimal('0'),
            'sandwich_dates': [],
            'working_days': l.total_days,
            'effective_balance_days': l.total_days,
        })
        new_is_sw = bool(info['is_sandwich'])
        new_sw_days = info['sandwich_days']
        new_sw_dates = info['sandwich_dates']

        # For a single spanning leave, total_days includes its internal sandwiched off-days
        internal_sw_count = sum(
            1 for iso_d in new_sw_dates
            if l.from_date.isoformat() < iso_d < l.to_date.isoformat()
        )
        new_total_days = info['working_days'] + Decimal(internal_sw_count)
        if l.is_half_day:
            new_total_days = Decimal('0.5')
        elif new_total_days <= 0:
            new_total_days = l.total_days

        # Target leave balance deduction = working days + owned sandwich off-days
        target_bal_days = info.get('effective_balance_days', new_total_days)
        if l.is_half_day and new_sw_days == Decimal('0'):
            target_bal_days = Decimal('0.5')
        elif target_bal_days <= 0:
            target_bal_days = new_total_days

        new_bal_deducted = _sync_leave_balance_for_app(l, target_bal_days)

        changed = (
            l.is_sandwich != new_is_sw
            or l.sandwich_days != new_sw_days
            or (l.sandwich_dates or []) != new_sw_dates
            or l.total_days != new_total_days
            or l.balance_deducted_days != new_bal_deducted
        )
        if changed:
            LeaveApplication.objects.filter(id=l.id).update(
                is_sandwich=new_is_sw,
                sandwich_days=new_sw_days,
                sandwich_dates=new_sw_dates,
                total_days=new_total_days,
                balance_deducted_days=new_bal_deducted,
            )
            affected_months.add((l.from_date.year, l.from_date.month))
            affected_months.add((l.to_date.year, l.to_date.month))
            for iso_d in set(new_sw_dates) | set(l.sandwich_dates or []):
                try:
                    parts = iso_d.split('-')
                    affected_months.add((int(parts[0]), int(parts[1])))
                except Exception:
                    pass

    # 2. Sync pending leaves against active_eval (approved + pending)
    for l in pending_leaves:
        info = active_eval['per_leave'].get(l.id, {
            'is_sandwich': False,
            'sandwich_days': Decimal('0'),
            'sandwich_dates': [],
            'working_days': l.total_days,
        })
        new_is_sw = bool(info['is_sandwich'])
        new_sw_days = info['sandwich_days']
        new_sw_dates = info['sandwich_dates']

        internal_sw_count = sum(
            1 for iso_d in new_sw_dates
            if l.from_date.isoformat() < iso_d < l.to_date.isoformat()
        )
        new_total_days = info['working_days'] + Decimal(internal_sw_count)
        if l.is_half_day:
            new_total_days = Decimal('0.5')
        elif new_total_days <= 0:
            new_total_days = l.total_days

        if (
            l.is_sandwich != new_is_sw
            or l.sandwich_days != new_sw_days
            or (l.sandwich_dates or []) != new_sw_dates
            or l.total_days != new_total_days
        ):
            LeaveApplication.objects.filter(id=l.id).update(
                is_sandwich=new_is_sw,
                sandwich_days=new_sw_days,
                sandwich_dates=new_sw_dates,
                total_days=new_total_days,
            )

    # 3. Reset any inactive leaves that still had sandwich flags set
    stale_inactive_ids = [
        l.id for l in inactive_leaves
        if l.is_sandwich or l.sandwich_days != Decimal('0') or bool(l.sandwich_dates)
    ]
    if stale_inactive_ids:
        LeaveApplication.objects.filter(id__in=stale_inactive_ids).update(
            is_sandwich=False,
            sandwich_days=Decimal('0'),
            sandwich_dates=[],
        )

    return affected_months


def sync_sandwich_leaves_for_holiday(holiday):
    """
    When a PublicHoliday is added, updated, or deleted, re-evaluate sandwich
    leaves for any users who have active leaves near `holiday.date`.
    """
    if holiday is None or not getattr(holiday, 'date', None):
        return
    try:
        from django.db.models import Q
        from .models import LeaveApplication

        window_start = holiday.date - timedelta(days=15)
        window_end = holiday.date + timedelta(days=15)
        qs = LeaveApplication.objects.filter(
            status__in=['approved', 'approval_pending'],
            is_auto_generated=False,
            from_date__lte=window_end,
            to_date__gte=window_start,
        ).select_related('applied_by', 'branch')

        h_branch = getattr(holiday, 'branch', None)
        h_org = getattr(holiday, 'organization', None)
        if h_branch is not None:
            qs = qs.filter(Q(branch=h_branch) | Q(applied_by__branch=h_branch))
        elif h_org is not None:
            qs = qs.filter(Q(branch__organization=h_org) | Q(applied_by__organization=h_org))

        seen_users = {}
        for app in qs:
            if app.applied_by_id and app.applied_by_id not in seen_users:
                seen_users[app.applied_by_id] = (app.applied_by, app.branch)

        for _, (u, b) in seen_users.items():
            sync_user_sandwich_leaves(u, branch=b)
    except Exception as e:
        logger.error(f"Error syncing sandwich leaves for holiday {getattr(holiday, 'id', None)}: {e}")


def calculate_leave_days(from_date, to_date, is_half_day=False,
                         sandwich_rule=True, branch=None, user_role=None, user=None):
    """
    FRD §4.9.3 — Sandwich Leave + role rules.
    - is_half_day: always 0.5
    - sandwich_rule=True (default — always enabled):
      * Working days in [from_date, to_date] count as 1.0 (or 1.5 on Sunday for
        SPECIAL_SUNDAY_ROLES when Sunday is a working day for them).
      * Any Sunday / weekly off / PublicHoliday strictly BETWEEN the first and last
        working leave date in [from_date, to_date] is sandwiched and counted as 1.0.
      * Leading/trailing off days outside working dates are not counted in isolation.
    - sandwich_rule=False:
      * Public holidays: skipped
      * Sunday (weekday=6): 1.5 for SPECIAL_SUNDAY_ROLES; 0 for others
      * All other days: 1.0
    - Returns Decimal.
    """
    if is_half_day:
        return Decimal('0.5')

    public_holiday_dates = get_public_holiday_dates_in_range(
        from_date, to_date, user=user, branch=branch
    )

    SPECIAL_SUNDAY_ROLES = {'branch_manager', 'admin_senior_executive',
                            'admin_executive', 'front_desk'}

    if sandwich_rule:
        working_dates = []
        current = from_date
        while current <= to_date:
            if not is_sandwich_off_day(current, public_holiday_dates, user=user):
                working_dates.append(current)
            current += timedelta(days=1)

        if not working_dates:
            return Decimal('0')

        first_w, last_w = working_dates[0], working_dates[-1]
        days = Decimal('0')
        current = first_w
        while current <= last_w:
            if not is_sandwich_off_day(current, public_holiday_dates, user=user):
                if current.weekday() == 6 and user_role in SPECIAL_SUNDAY_ROLES:
                    days += Decimal('1.5')
                else:
                    days += Decimal('1')
            else:
                # Off day (Sunday / weekly off / public holiday) strictly between working leave dates
                days += Decimal('1')
            current += timedelta(days=1)
        return days

    days = Decimal(0)
    current = from_date
    while current <= to_date:
        weekday = current.weekday()
        is_holiday = current in public_holiday_dates

        if is_holiday:
            pass
        elif weekday == 6 and user_role in SPECIAL_SUNDAY_ROLES:
            days += Decimal('1.5')
        elif weekday == 6:
            pass
        else:
            days += Decimal(1)

        current += timedelta(days=1)
    return days


def check_leave_overlap(user, from_date, to_date, exclude_id=None):
    """Check if user has overlapping approved leave."""
    from .models import LeaveApplication
    qs = LeaveApplication.objects.filter(
        applied_by=user,
        status='approved',
        from_date__lte=to_date,
        to_date__gte=from_date,
    )
    if exclude_id:
        qs = qs.exclude(id=exclude_id)
    conflict = qs.first()
    return (conflict is not None, conflict)


def initialize_leave_balances_for_year(branch, year):
    """Initialize leave balances for all active staff in a branch for the given year."""
    from .models import LeavePolicy, LeaveBalance
    from django.contrib.auth import get_user_model
    User = get_user_model()

    staff_roles = [
        role for role, _ in User.ROLE_CHOICES
        if role not in ['student', 'parents', 'house_keeping', 'security']
    ]

    # Filter users to only those in the given branch (or if they are super_admin and want to test)
    from core.utils import get_user_branch_id, get_role_filter_q
    all_staff = User.objects.filter(get_role_filter_q(staff_roles), is_active=True)
    staff = []
    for u in all_staff:
        u_bid = get_user_branch_id(u)
        is_super = u.role == 'super_admin' or (u.additional_roles and 'super_admin' in u.additional_roles)
        if str(u_bid) == str(branch.id) or is_super:
            staff.append(u)
        elif not u_bid and getattr(u, 'organization_id', None) == getattr(branch, 'organization_id', None):
            staff.append(u)
    policies = LeavePolicy.objects.filter(branch=branch, is_active=True)

    created_count = 0
    for user in staff:
        for policy in policies:
            carried = Decimal(0)
            if policy.carry_forward:
                prev = LeaveBalance.objects.filter(
                    user=user, leave_type=policy.leave_type, year=year - 1
                ).first()
                if prev:
                    remaining = prev.remaining_days
                    carried = min(remaining, Decimal(policy.max_carry_days))
                    carried = max(carried, Decimal(0))

            balance, was_created = LeaveBalance.objects.get_or_create(
                user=user, leave_type=policy.leave_type, year=year,
                defaults={
                    'total_days': Decimal(policy.annual_quota),
                    'carried_forward': carried,
                },
            )
            if was_created:
                created_count += 1
            else:
                # Update existing balance according to changed policy
                balance.total_days = Decimal(policy.annual_quota)
                balance.save(update_fields=['total_days'])

    logger.info(f"Initialized {created_count} leave balances for branch={branch.id}, year={year}")
    return created_count


def check_late_entry_threshold(user, month, year):
    """
    FRD §4.9.3 — Late Entry Threshold Rules:
    - Every 3 late entries in a calendar month triggers 1 half-day deduction (0.5 day).
    - If late entry count is not a multiple of 3, the remainder has NO deduction.
    - Late entry counts are strictly monthly and refreshed each calendar month (no rollover).
    """
    from .models import LateEntryRecord, LeaveApplication, LeaveBalance
    from payroll.models import LateEntryPolicy

    # 1. Resolve branch
    branch_id = getattr(user, 'branch_id', None)
    if not branch_id and hasattr(user, 'faculty_profile'):
        branch_id = getattr(user.faculty_profile, 'branch_id', None)
    if not branch_id and hasattr(user, 'branch') and user.branch:
        branch_id = user.branch.id

    policy = None
    if branch_id:
        policy = LateEntryPolicy.objects.filter(branch_id=branch_id, is_active=True).first()

    # If policy explicitly disables auto halfday deduction, skip
    if policy and not policy.auto_halfday_deduction:
        return

    # Multiplier threshold (default: 3)
    threshold = (policy.late_entry_threshold if policy and policy.late_entry_threshold > 0 else 3)

    # 2. Count penalized late entries for THIS calendar month only (refreshed monthly)
    late_entries = list(LateEntryRecord.objects.filter(
        user=user,
        date__month=month,
        date__year=year,
        is_penalized=True,
    ).order_by('date', 'created_at'))
    count = len(late_entries)

    # 3. Calculate target half-days: 1 half-day per 3 late entries; remainder has no deduction
    target_half_days = count // threshold

    # 4. Check existing auto-generated leaves for this user in this calendar month
    existing_leaves = list(LeaveApplication.objects.filter(
        applied_by=user,
        is_auto_generated=True,
        from_date__month=month,
        from_date__year=year,
    ).order_by('from_date', 'created_at'))
    existing_count = len(existing_leaves)

    # 5. Add any newly triggered half-day deductions
    if target_half_days > existing_count:
        for k in range(existing_count + 1, target_half_days + 1):
            trigger_idx = (k * threshold) - 1
            if trigger_idx < len(late_entries):
                trigger_record = late_entries[trigger_idx]
                leave_date = trigger_record.date
                trigger_record.auto_deduction_triggered = True
                trigger_record.save(update_fields=['auto_deduction_triggered'])
            else:
                leave_date = timezone.now().date()
                if leave_date.month != month or leave_date.year != year:
                    leave_date = late_entries[-1].date if late_entries else timezone.now().date()

            # Determine leave type: try casual first, fall back to unpaid if balance exhausted
            leave_type = 'casual'
            balance = LeaveBalance.objects.filter(
                user=user, leave_type='casual', year=year,
            ).first()
            if not balance or balance.remaining_days < Decimal('0.5'):
                leave_type = 'unpaid'

            milestone = k * threshold
            leave = LeaveApplication.objects.create(
                applied_by=user,
                branch_id=branch_id,
                leave_type=leave_type,
                from_date=leave_date,
                to_date=leave_date,
                is_half_day=True,
                total_days=Decimal('0.5'),
                reason=f"Auto-deducted: {milestone} late entries in {month}/{year}",
                is_auto_generated=True,
                status='approved',
            )

            # Deduct balance if casual
            if leave_type != 'unpaid' and balance:
                balance.used_days += Decimal('0.5')
                balance.save(update_fields=['used_days'])

            # Notify user
            notify(
                str(user.id),
                title="Half-day auto-deducted",
                body=f"You have reached {milestone} late entries this month ({month}/{year}). 0.5 leave day auto-deducted.",
                metadata={"month": month, "year": year, "late_entries_count": milestone},
                email_template='emails/leave_auto_deducted.html',
                email_context={
                    'user_name': user.name,
                    'late_entries_count': milestone,
                    'month': month,
                    'year': year
                }
            )
            # WhatsApp: leave_auto_deducted_ to the employee
            try:
                if getattr(user, 'phone', None):
                    from chat.notifications import send_whatsapp_with_fallback
                    send_whatsapp_with_fallback(
                        to=user.phone,
                        template_name="leave_auto_deducted_",
                        language_code="en",
                        components=[{
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": user.name},
                                {"type": "text", "text": str(milestone)},
                                {"type": "text", "text": str(month)},
                                {"type": "text", "text": str(year)},
                            ]
                        }],
                        fallback_body=(
                            f"Hello {user.name},\n\n"
                            f"0.5 days of leave have been auto-deducted from your balance due to {milestone} late entries in {month}/{year}.\n\n"
                            "Please adhere to timing policies to avoid further deductions."
                        ),
                        user_id=str(user.id),
                    )
            except Exception as wa_err:
                logger.error(f"[Leave Auto-Deducted] WhatsApp to user {user.id} failed: {wa_err}")

            logger.info(f"Auto half-day deduction #{k} ({milestone} late entries) for user={user.id}, month={month}/{year}")

    elif target_half_days < existing_count:
        # Excess auto-deductions (e.g. late entries deleted or unmarked)
        for leave in existing_leaves[target_half_days:]:
            if leave.leave_type != 'unpaid':
                bal = LeaveBalance.objects.filter(user=user, leave_type=leave.leave_type, year=year).first()
                if bal:
                    bal.used_days = max(Decimal(0), bal.used_days - Decimal('0.5'))
                    bal.save(update_fields=['used_days'])
            leave.delete()

    # Ensure trigger flags on late entry records accurately reflect milestones
    for i, entry in enumerate(late_entries):
        is_trigger = ((i + 1) % threshold == 0) and ((i + 1) <= target_half_days * threshold)
        if entry.auto_deduction_triggered != is_trigger:
            entry.auto_deduction_triggered = is_trigger
            entry.save(update_fields=['auto_deduction_triggered'])


# ── WhatsApp Student Leave Parent Approval Handlers ───────────────────────────

def parse_student_leave_payload(payload_str, text_str=""):
    """
    Parses payload string (and optional text) to extract student leave action and ID.
    Returns (action, leave_id) or (None, None).
    """
    if not payload_str and not text_str:
        return None, None

    s = str(payload_str or "").strip()
    t = str(text_str or "").strip().lower()

    # Do not intercept employee leave, reimbursement, sales attendance, or admission payment payloads
    combined_lower = f"{s} {t}".lower()
    if any(
        guard in combined_lower
        for guard in (
            "emp_",
            "approve_emp_",
            "reject_emp_",
            "emp_leave",
            "employee_leave",
            "reimb_",
            "reimbursement",
            "sales_att",
            "sales_attendance",
            "adm_pay_",
            "admission_pay",
            "payment_approve",
            "payment_reject",
            "pay_approve",
            "pay_reject",
        )
    ):
        return None, None

    action = None
    leave_id = None

    if s.startswith("approve_student_leave_"):
        action = "approve"
        leave_id = s[len("approve_student_leave_"):]
    elif s.startswith("reject_student_leave_"):
        action = "reject"
        leave_id = s[len("reject_student_leave_"):]
    elif s.startswith("student_leave_approve_"):
        action = "approve"
        leave_id = s[len("student_leave_approve_"):]
    elif s.startswith("student_leave_reject_"):
        action = "reject"
        leave_id = s[len("student_leave_reject_"):]
    elif s.startswith("approve_leave_"):
        action = "approve"
        leave_id = s[len("approve_leave_"):]
    elif s.startswith("reject_leave_"):
        action = "reject"
        leave_id = s[len("reject_leave_"):]
    elif ":" in s:
        parts = s.split(":")
        if len(parts) >= 2:
            if parts[0] in ("approve_student_leave", "student_leave_approve", "approve"):
                action = "approve"
                leave_id = parts[-1]
            elif parts[0] in ("reject_student_leave", "student_leave_reject", "reject"):
                action = "reject"
                leave_id = parts[-1]

    # If action wasn't matched from prefix, check if payload is a raw UUID or text contains approve/reject
    if not action:
        if "approve" in t:
            action = "approve"
        elif "reject" in t:
            action = "reject"

        if action and not leave_id:
            try:
                import uuid
                uuid_obj = uuid.UUID(s)
                leave_id = str(uuid_obj)
            except (ValueError, TypeError):
                pass

    return action, leave_id


def handle_student_leave_whatsapp_approval(sender_wa_id, payload_str, text_str=""):
    """
    Handles parent approval/rejection for a student leave request triggered via WhatsApp template/interactive buttons.
    Returns True if processed as a student leave button reply, False otherwise.
    """
    action, leave_id = parse_student_leave_payload(payload_str, text_str)
    if not action:
        return False

    from .models import StudentLeaveApplication
    from django.contrib.auth import get_user_model
    from students.models import ParentLink
    from chat.notifications import send_whatsapp_text, send_system_notification
    from django.db.models import Q
    from django.conf import settings

    from core.utils import find_users_by_wa_phone, normalize_wa_phone

    User = get_user_model()
    sender_digits, phone_clean = normalize_wa_phone(sender_wa_id)

    # Resolve parent user(s) by sender_wa_id (handles '+91...', '91...', '0...', spaces/hyphens)
    matched_users = find_users_by_wa_phone(sender_wa_id, active_only=False)
    parent_user = next(
        (u for u in matched_users if getattr(u, 'is_active', False) and getattr(u, 'role', '') in ('parent', 'parents')),
        None,
    ) or next(
        (u for u in matched_users if getattr(u, 'is_active', False)),
        None,
    ) or (matched_users[0] if matched_users else None)

    # If leave_id is not specified in payload but action is approve/reject, try finding single pending leave for this parent
    if not leave_id and matched_users:
        pending = StudentLeaveApplication.objects.filter(
            student__parent_links__parent__in=matched_users,
            status='pending',
            parent_consulted=False
        ).distinct().order_by('-created_at')
        if pending.count() == 1:
            leave_id = str(pending.first().id)

    if not leave_id:
        logger.warning("[WA LEAVE APPROVAL] Could not identify leave_id for action=%s from sender=%s", action, sender_wa_id)
        return False

    try:
        app = StudentLeaveApplication.objects.select_related('student', 'student__branch', 'student__user').get(id=leave_id)
    except (StudentLeaveApplication.DoesNotExist, ValueError, TypeError):
        logger.warning("[WA LEAVE APPROVAL] StudentLeaveApplication id=%s not found.", leave_id)
        send_whatsapp_text(to=sender_wa_id, body="Student leave request not found.")
        return True

    student_name = getattr(app.student, 'full_name', None) or getattr(app.student, 'first_name', None) or str(app.student)

    # Check status
    if app.status != 'pending':
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"This leave request for {student_name} has already been {app.status}."
        )
        return True

    if app.parent_consulted and action == 'approve':
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"Parent approval for {student_name}'s leave ({app.from_date} to {app.to_date}) has already been recorded."
        )
        return True

    # Validate parent authorization
    is_parent = False
    if matched_users:
        matched_link = ParentLink.objects.filter(
            parent__in=matched_users, student=app.student
        ).select_related('parent').first()
        if matched_link:
            is_parent = True
            parent_user = matched_link.parent

    if not is_parent:
        parent_links = ParentLink.objects.filter(student=app.student).select_related('parent')
        for pl in parent_links:
            p = pl.parent
            if p and p.phone:
                p_digits, p_10 = normalize_wa_phone(p.phone)
                if (p_digits and p_digits == sender_digits) or (
                    len(phone_clean) == 10 and p_10 == phone_clean
                ):
                    is_parent = True
                    parent_user = p
                    break

    if not is_parent:
        logger.warning("[WA LEAVE APPROVAL] Sender %s is not linked as parent for student %s", sender_wa_id, app.student)
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"Unauthorized: Your phone number is not registered as a parent for {student_name}."
        )
        return True

    now = timezone.now()

    if action == 'approve':
        app.parent_consulted = True
        app.parent_signature_date = now.date()
        if parent_user:
            app.received_by = parent_user
        app.save(update_fields=['parent_consulted', 'parent_signature_date', 'received_by'])

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='student_leave',
                record_id=app.id,
                user=parent_user,
                step='parent_approval',
                exclude_user=getattr(app.student, 'user', None),
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error("[WA LEAVE APPROVAL] Failed to mark notification as read: %s", notif_e)

        # Confirm approval to parent via leave_status_update_ template
        try:
            from chat.notifications import send_whatsapp_with_fallback
            parent_name = getattr(parent_user, 'name', 'Parent') if parent_user else 'Parent'
            send_whatsapp_with_fallback(
                to=sender_wa_id,
                template_name="leave_status_update_",
                language_code="en",
                components=[{
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": parent_name},
                        {"type": "text", "text": app.leave_type},
                        {"type": "text", "text": "approved"},
                        {"type": "text", "text": parent_name},
                        {"type": "text", "text": ""},
                    ]
                }],
                fallback_body=f"\u2705 You have APPROVED the leave request for {student_name} ({app.from_date} to {app.to_date}). It is now pending final approval by the institute admin.",
                user_id=str(parent_user.id) if parent_user else None,
            )
        except Exception as wa_err:
            logger.error("[WA LEAVE APPROVAL] Template confirmation to parent failed: %s", wa_err)
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"\u2705 You have APPROVED the leave request for {student_name} ({app.from_date} to {app.to_date}). It is now pending final approval by the institute admin."
            )

        # Notify admins
        try:
            from .views import STUDENT_LEAVE_ADMIN_ROLES
        except Exception:
            STUDENT_LEAVE_ADMIN_ROLES = ['super_admin', 'branch_manager', 'admin_senior_executive']

        try:
            from core.utils import get_role_filter_q
            org = getattr(getattr(app.student, 'branch', None), 'organization', None)
            bid = getattr(app.student, 'branch_id', None)
            admin_qs = User.objects.filter(
                get_role_filter_q([r for r in STUDENT_LEAVE_ADMIN_ROLES if r != 'super_admin']),
                is_active=True,
            ).exclude(get_role_filter_q(['super_admin'])).exclude(is_superuser=True)
            if org:
                admin_qs = admin_qs.filter(organization=org)
            if bid:
                admin_qs = admin_qs.filter(Q(branch_id=bid) | Q(branch_id__isnull=True))

            for admin_user in admin_qs:
                send_system_notification(
                    user_id=str(admin_user.id),
                    title="Student Leave Ready for Admin Approval",
                    body=f"Parent approval completed via WhatsApp for {student_name}'s {app.leave_type} leave ({app.from_date} to {app.to_date}).",
                    metadata={"student_leave_id": str(app.id), "step": "admin_approval"},
                    action_required=True,
                )
        except Exception as admin_err:
            logger.error("[WA LEAVE APPROVAL] Failed notifying admins: %s", admin_err)

    elif action == 'reject':
        app.status = 'rejected'
        app.rejection_reason = "Rejected by parent via WhatsApp"
        if parent_user:
            app.reviewed_by = parent_user
        app.reviewed_at = now
        app.save(update_fields=['status', 'rejection_reason', 'reviewed_by', 'reviewed_at'])

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='student_leave',
                record_id=app.id,
                user=parent_user,
                step='parent_approval',
                is_final=True,
                exclude_user=getattr(app.student, 'user', None),
                action_status='rejected',
            )
        except Exception as notif_e:
            logger.error("[WA LEAVE APPROVAL] Failed to mark notification as read: %s", notif_e)

        parent_name = getattr(parent_user, 'name', 'Parent') if parent_user else 'Parent'
        rejection_reason = "Rejected by parent via WhatsApp"

        # Confirm rejection to parent via leave_status_update_ template
        try:
            from chat.notifications import send_whatsapp_with_fallback
            send_whatsapp_with_fallback(
                to=sender_wa_id,
                template_name="leave_status_update_",
                language_code="en",
                components=[{
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": parent_name},
                        {"type": "text", "text": app.leave_type},
                        {"type": "text", "text": "rejected"},
                        {"type": "text", "text": parent_name},
                        {"type": "text", "text": rejection_reason},
                    ]
                }],
                fallback_body=f"\u274c You have REJECTED the leave request for {student_name} ({app.from_date} to {app.to_date}).",
                user_id=str(parent_user.id) if parent_user else None,
            )
        except Exception as wa_err:
            logger.error("[WA LEAVE APPROVAL] Template rejection confirmation to parent failed: %s", wa_err)
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"\u274c You have REJECTED the leave request for {student_name} ({app.from_date} to {app.to_date})."
            )

        # Notify student via leave_status_update_ template + in-app notification
        try:
            if hasattr(app.student, 'user') and app.student.user and app.student.user.id:
                send_system_notification(
                    user_id=str(app.student.user.id),
                    title="Student Leave Rejected by Parent",
                    body=f"Your {app.leave_type} leave request was rejected by parent via WhatsApp.",
                    metadata={"student_leave_id": str(app.id), "status": "rejected"},
                )
                # WhatsApp to student
                student_phone = getattr(app.student.user, 'phone', None)
                if student_phone:
                    try:
                        from chat.notifications import send_whatsapp_with_fallback
                        student_name_str = getattr(app.student.user, 'name', student_name)
                        send_whatsapp_with_fallback(
                            to=student_phone,
                            template_name="leave_status_update_",
                            language_code="en",
                            components=[{
                                "type": "body",
                                "parameters": [
                                    {"type": "text", "text": student_name_str},
                                    {"type": "text", "text": app.leave_type},
                                    {"type": "text", "text": "rejected"},
                                    {"type": "text", "text": parent_name},
                                    {"type": "text", "text": rejection_reason},
                                ]
                            }],
                            fallback_body=f"Hello {student_name_str}, your {app.leave_type} leave request was rejected by {parent_name} via WhatsApp.",
                            user_id=str(app.student.user.id),
                        )
                    except Exception as st_wa_err:
                        logger.error("[WA LEAVE APPROVAL] Template notification to student failed: %s", st_wa_err)
        except Exception as st_err:
            logger.error("[WA LEAVE APPROVAL] Failed notifying student: %s", st_err)

    return True


def send_student_leave_whatsapp_request(parent_user, student, app):
    """
    Sends WhatsApp notification with template quick-reply buttons or interactive buttons
    to a parent asking for approval of a student leave application.
    """
    if not parent_user or not getattr(parent_user, 'phone', None):
        return

    from django.conf import settings

    student_name = student.full_name or student.first_name or "Your child"
    leave_type_display = getattr(app, 'leave_type_display', app.leave_type)

    body_text = (
        f"📋 *Student Leave Request*\n\n"
        f"Student: *{student_name}*\n"
        f"Leave Type: *{leave_type_display}*\n"
        f"Dates: *{app.from_date}* to *{app.to_date}*\n"
        f"Reason: {app.reason}\n\n"
        f"Please approve or reject this leave request using the buttons below."
    )

    template_name = getattr(settings, 'WHATSAPP_STUDENT_LEAVE_TEMPLATE', None)

    if template_name:
        try:
            from chat.notifications import send_whatsapp_template
            components = [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": str(student_name)},
                        {"type": "text", "text": str(leave_type_display)},
                        {"type": "text", "text": str(app.from_date)},
                        {"type": "text", "text": str(app.to_date)},
                        {"type": "text", "text": str(app.reason)[:50]},
                    ]
                },
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": "0",
                    "parameters": [{"type": "payload", "payload": f"approve_student_leave_{app.id}"}]
                },
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": "1",
                    "parameters": [{"type": "payload", "payload": f"reject_student_leave_{app.id}"}]
                }
            ]
            send_whatsapp_template(
                to=parent_user.phone,
                template_name=template_name,
                components=components,
                user_id=str(parent_user.id),
                fallback_body=body_text
            )
            logger.info("[WA LEAVE] Template button request sent to parent %s", parent_user.phone)
            return
        except Exception as e:
            logger.warning("[WA LEAVE] Template send failed for parent %s (%s) — falling back to interactive buttons.", parent_user.phone, e)

    # Fallback to interactive buttons
    try:
        from core.utils import _get_sender
        sender = _get_sender()
        sender.send_interactive_buttons(
            to=parent_user.phone,
            body_text=body_text,
            buttons=[
                {"id": f"approve_student_leave_{app.id}", "title": "Approve Leave"},
                {"id": f"reject_student_leave_{app.id}", "title": "Reject Leave"}
            ]
        )
        logger.info("[WA LEAVE] Interactive button request sent to parent %s", parent_user.phone)
    except Exception as exc:
        logger.warning("[WA LEAVE] Interactive button send failed: %s. Sending text fallback.", exc)
        from chat.notifications import send_whatsapp_text
        text_fallback = body_text + "\n\nReply 'Approve' or 'Reject' to respond."
        send_whatsapp_text(to=parent_user.phone, body=text_fallback, user_id=str(parent_user.id))


# ── WhatsApp Employee Leave Multi-Step Approval Handlers ──────────────────────

SALES_ROLES = [
    'counsellor', 'sales_senior_executive', 'sales_executive', 'tele_caller',
    'senior_tele_caller', 'telecaller', 'associate_bdm', 'deputy_bdm', 'senior_bdm', 'sales'
]


def get_leave_approver_roles(applicant_role):
    """
    Returns (step1_role, step2_role) for a given applicant role.
    For branch_manager, step2_role is None (single-step approval by super_admin).
    """
    if applicant_role in SALES_ROLES:
        return 'cmo', 'super_admin'
    elif applicant_role == 'branch_manager':
        return 'super_admin', None
    elif applicant_role == 'head_coordinator':
        return 'branch_manager', 'super_admin'
    else:
        return 'head_coordinator', 'branch_manager'


def get_initial_approver_roles(applicant_role):
    """
    Returns a list of roles that must receive approval notifications simultaneously
    when a leave application is created.
    - Sales: CMO and Super Admin at the same time.
    - Branch Manager: Super Admin.
    - Head Coordinator: Branch Manager and Super Admin.
    - Other Employees (Faculty, Front Desk, etc.): Head Coordinator and Super Admin at the same time.
    """
    if applicant_role in SALES_ROLES:
        return ['cmo', 'super_admin']
    elif applicant_role == 'branch_manager':
        return ['super_admin']
    elif applicant_role == 'head_coordinator':
        return ['branch_manager', 'super_admin']
    else:
        return ['head_coordinator', 'super_admin']


def get_approvers_for_step(app, step_role):
    """
    Retrieves active User objects matching the given step_role for this leave application.
    Focuses strictly on user's primary role (not additional_roles) so that approvers for
    different steps (e.g. head_coordinator vs branch_manager) do not overlap inappropriately.
    Applies organization and branch filtering.
    """
    from django.contrib.auth import get_user_model
    from django.db import models

    User = get_user_model()
    if not step_role:
        return User.objects.none()

    if step_role == 'branch_manager':
        qs = User.objects.filter(
            models.Q(role='branch_manager') | models.Q(role='admin_senior_executive'),
            is_active=True
        )
    else:
        qs = User.objects.filter(role=step_role, is_active=True)

    org = getattr(getattr(app, 'branch', None), 'organization', None) or getattr(app.applied_by, 'organization', None)
    if org:
        qs = qs.filter(organization=org)

    # super_admin and cmo are organization-level roles, not branch-restricted
    if app.branch_id and step_role not in ['super_admin', 'cmo']:
        qs = qs.filter(
            models.Q(branch_id=app.branch_id) |
            models.Q(branch_id__isnull=True) |
            models.Q(branches__id=app.branch_id)
        )

    return qs.distinct()


def finalize_leave_approval(app, approver, now=None):
    """
    Syncs sandwich leave status, deducts leave balance (only for non-sandwich leaves),
    updates EmployeeAttendanceRecord, and sends approval notifications (push + WhatsApp) to applicant.
    """
    from .models import LeaveApplication
    from chat.notifications import send_whatsapp_with_fallback
    now = now or timezone.now()

    # Sync sandwich leaves & exact LeaveBalance deduction across all approved leaves
    affected_months = sync_user_sandwich_leaves(app.applied_by, branch=app.branch)
    app.refresh_from_db()

    # Update or create EmployeeAttendanceRecord with approved leave type (matches web API approval)
    try:
        from attendance.models import EmployeeAttendanceRecord
        from attendance.utils import get_leave_type_status
        leave_status = 'sandwich_leave' if app.is_sandwich else get_leave_type_status(app.leave_type)
        holiday_dates = get_public_holiday_dates_in_range(
            app.from_date, app.to_date, user=app.applied_by, branch=app.branch
        )
        curr_date = app.from_date
        while curr_date <= app.to_date:
            # Preserve public_holiday / week_off records on intervening off days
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
        logger.error("[WA EMP LEAVE] Failed to update EmployeeAttendanceRecord: %s", att_err)

    # Sync payslips for any additional affected months (e.g. cross-month sandwich)
    if affected_months:
        try:
            from datetime import date as dt_date
            from payroll.utils import sync_payslips_for_attendance_change
            for y, m in affected_months:
                sync_payslips_for_attendance_change(
                    user=app.applied_by,
                    target_date=dt_date(y, m, 1),
                    branch=app.branch or getattr(app.applied_by, 'branch', None),
                )
        except Exception as ps_err:
            logger.error("[LEAVE APPROVE] Failed syncing affected sandwich payslip months: %s", ps_err)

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

    if getattr(app.applied_by, 'phone', None):
        try:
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


def send_employee_leave_whatsapp_notification(app, approver, approval_step=1):
    """
    Sends WhatsApp notification with template quick-reply buttons (Approve / Reject)
    to the designated approver for an employee leave application.
    """
    if not approver or not getattr(approver, 'phone', None):
        return

    from chat.notifications import send_whatsapp_with_fallback

    applicant_name = getattr(app.applied_by, 'name', 'Employee')
    leave_type_display = getattr(app, 'get_leave_type_display', lambda: app.leave_type)()
    reason_text = (app.reason or '')[:100]

    notif_body = (
        f"Leave Request (Step {approval_step}): {applicant_name} applied for {leave_type_display} "
        f"from {app.from_date} to {app.to_date}. Reason: {reason_text or 'No reason provided'}"
    )

    components = [
        {
            "type": "body",
            "parameters": [
                {"type": "text", "text": str(applicant_name)},
                {"type": "text", "text": str(leave_type_display)},
                {"type": "text", "text": str(app.from_date)},
                {"type": "text", "text": str(app.to_date)},
                {"type": "text", "text": str(reason_text or "No reason provided")},
            ]
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "0",
            "parameters": [{"type": "payload", "payload": f"emp_leave_approve:{app.id}"}]
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "1",
            "parameters": [{"type": "payload", "payload": f"emp_leave_reject:{app.id}"}]
        }
    ]

    try:
        send_whatsapp_with_fallback(
            to=approver.phone,
            template_name="leave_applied_",
            language_code="en",
            components=components,
            fallback_body=notif_body,
            user_id=str(approver.id),
        )
        logger.info("[WA EMP LEAVE] Sent leave_applied_ (step %s) to %s (%s)", approval_step, approver.name, approver.phone)
    except Exception as e:
        logger.error("[WA EMP LEAVE] Failed to send leave_applied_ to %s: %s", approver.id, e)


def parse_employee_leave_payload(payload_str, text_str=""):
    """
    Parses payload string (and optional text) to extract employee leave action and UUID.
    Returns (action, leave_id) or (None, None).
    """
    if not payload_str and not text_str:
        return None, None

    s = str(payload_str or "").strip()
    t = str(text_str or "").strip().lower()

    action = None
    leave_id = None

    if s.startswith("emp_leave_approve:"):
        action = "approve"
        leave_id = s[len("emp_leave_approve:"):]
    elif s.startswith("emp_leave_reject:"):
        action = "reject"
        leave_id = s[len("emp_leave_reject:"):]
    elif s.startswith("emp_leave_approve_"):
        action = "approve"
        leave_id = s[len("emp_leave_approve_"):]
    elif s.startswith("emp_leave_reject_"):
        action = "reject"
        leave_id = s[len("emp_leave_reject_"):]
    elif s.startswith("approve_emp_leave_"):
        action = "approve"
        leave_id = s[len("approve_emp_leave_"):]
    elif s.startswith("reject_emp_leave_"):
        action = "reject"
        leave_id = s[len("reject_emp_leave_"):]
    elif ":" in s and ("emp_leave" in s or "employee_leave" in s):
        parts = s.split(":")
        if len(parts) >= 2:
            if "approve" in parts[0]:
                action = "approve"
                leave_id = parts[-1]
            elif "reject" in parts[0]:
                action = "reject"
                leave_id = parts[-1]

    if not action:
        for prefix, act in [("approve", "approve"), ("reject", "reject")]:
            for check_str in [s, t]:
                if check_str.lower().startswith(prefix):
                    remainder = check_str[len(prefix):].strip(" :_-#")
                    if remainder:
                        action = act
                        leave_id = remainder
                        break
            if action:
                break

    # Validate leave_id as UUID if present
    if leave_id:
        try:
            import uuid
            uuid_obj = uuid.UUID(leave_id.strip())
            leave_id = str(uuid_obj)
        except (ValueError, TypeError):
            leave_id = None

    return action, leave_id


def handle_employee_leave_whatsapp_approval(sender_wa_id, payload_str, text_str=""):
    """
    Handles staff/approver action (Approve or Reject) for an employee LeaveApplication
    triggered via WhatsApp template Quick Reply buttons.
    - Sales user: CMO and Super Admin receive notifications simultaneously.
      Super Admin approval at any time immediately fully approves the leave.
      CMO approval records Step 1, then Super Admin approval finalizes.
    - Other staff: Head Coordinator and Super Admin receive notifications simultaneously.
      Super Admin approval at any time immediately fully approves the leave.
      Head Coordinator approval records Step 1 and forwards to Branch Manager.
      Branch Manager approval (or Super Admin approval) finalizes.
    """
    action, leave_id = parse_employee_leave_payload(payload_str, text_str)
    if not action or not leave_id:
        return False

    from .models import LeaveApplication
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    from chat.notifications import send_whatsapp_text, send_whatsapp_with_fallback, send_system_notification

    try:
        app = LeaveApplication.objects.select_related('applied_by', 'branch').get(id=leave_id)
    except (LeaveApplication.DoesNotExist, ValueError, TypeError):
        logger.warning("[WA EMP LEAVE] LeaveApplication id=%s not found.", leave_id)
        send_whatsapp_text(to=sender_wa_id, body="Leave application not found.")
        return True

    applicant_name = getattr(app.applied_by, 'name', 'Employee')

    if app.status != 'approval_pending':
        status_disp = getattr(app, 'get_status_display', lambda: app.status)()
        send_whatsapp_text(
            to=sender_wa_id,
            body=f"This leave request for {applicant_name} has already been {status_disp.lower()}."
        )
        return True

    applicant_role = getattr(app.applied_by, 'role', '')

    # Resolve approver user by sender phone number (handles '+91...', '91...', '0...', spaces/hyphens).
    from core.utils import find_users_by_wa_phone
    candidates = find_users_by_wa_phone(sender_wa_id, active_only=True)

    if not candidates:
        logger.warning("[WA EMP LEAVE] No active user found for sender_wa_id=%s", sender_wa_id)
        send_whatsapp_text(
            to=sender_wa_id,
            body="Unauthorized: Your phone number is not registered as an authorized approver."
        )
        return True

    # Filter out applicant if other candidates exist with the same phone
    eligible_candidates = [u for u in candidates if u.id != app.applied_by_id] or candidates

    def user_has_role(u, r):
        if not u or not r:
            return False
        if u.role == r:
            return True
        if r == 'branch_manager' and u.role in ('branch_manager', 'admin_senior_executive'):
            return True
        add_roles = getattr(u, 'additional_roles', None) or []
        return r in add_roles

    sa_candidate = next((u for u in eligible_candidates if user_has_role(u, 'super_admin')), None)
    cmo_candidate = next((u for u in eligible_candidates if user_has_role(u, 'cmo')), None)
    hc_candidate = next((u for u in eligible_candidates if user_has_role(u, 'head_coordinator')), None)
    bm_candidate = next((u for u in eligible_candidates if user_has_role(u, 'branch_manager')), None)

    # Pick the most appropriate user profile for this application
    if applicant_role in SALES_ROLES:
        approver = cmo_candidate or sa_candidate
    elif applicant_role == 'branch_manager':
        approver = sa_candidate
    elif applicant_role == 'head_coordinator':
        approver = bm_candidate or sa_candidate
    else:
        # Other employees (faculty, front desk, etc.)
        if app.first_approver:
            approver = bm_candidate or sa_candidate or hc_candidate
        else:
            approver = hc_candidate or sa_candidate or bm_candidate

    if not approver:
        approver = eligible_candidates[0]

    if app.applied_by == approver:
        send_whatsapp_text(
            to=sender_wa_id,
            body="You cannot approve or reject your own leave application."
        )
        return True

    is_super_admin = user_has_role(approver, 'super_admin')
    is_cmo = user_has_role(approver, 'cmo')
    is_head_coordinator = user_has_role(approver, 'head_coordinator')
    is_branch_manager = user_has_role(approver, 'branch_manager')

    now = timezone.now()

    # ── Action: REJECT ──────────────────────────────────────────────
    if action == 'reject':
        is_authorized = False
        if is_super_admin:
            is_authorized = True
        elif applicant_role in SALES_ROLES:
            is_authorized = is_cmo
        elif applicant_role == 'branch_manager':
            is_authorized = is_super_admin
        elif applicant_role == 'head_coordinator':
            is_authorized = is_branch_manager
        else:
            is_authorized = is_head_coordinator or is_branch_manager

        if not is_authorized:
            send_whatsapp_text(
                to=sender_wa_id,
                body="Permission denied: You are not authorized to reject this leave request."
            )
            return True

        app.status = 'rejected'
        app.rejection_reason = f"Rejected via WhatsApp by {approver.name}"
        app.reviewed_by = approver
        app.reviewed_at = now
        app.save(update_fields=['status', 'rejection_reason', 'reviewed_by', 'reviewed_at'])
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
            logger.error("[WA EMP LEAVE] Failed to mark notification as read: %s", notif_e)

        send_whatsapp_text(
            to=sender_wa_id,
            body=f"❌ You have REJECTED the leave request for {applicant_name} ({app.from_date} to {app.to_date})."
        )

        try:
            send_system_notification(
                user_id=str(app.applied_by.id),
                title="Leave Rejected",
                body=f"Your {app.leave_type} leave was rejected by {approver.name}.",
                metadata={"leave_id": str(app.id), "status": "rejected", "skip_whatsapp": True},
            )
            if getattr(app.applied_by, 'phone', None):
                send_whatsapp_with_fallback(
                    to=app.applied_by.phone,
                    template_name="leave_status_update_",
                    language_code="en",
                    components=[{
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": applicant_name},
                            {"type": "text", "text": app.leave_type},
                            {"type": "text", "text": "rejected"},
                            {"type": "text", "text": approver.name},
                            {"type": "text", "text": "Rejected via WhatsApp"},
                        ]
                    }],
                    fallback_body=f"Hello {applicant_name}, your {app.leave_type} leave has been rejected by {approver.name}.",
                    user_id=str(app.applied_by.id),
                )
        except Exception as e:
            logger.error("[WA EMP LEAVE] Failed notifying applicant of rejection: %s", e)

        return True

    # ── Action: APPROVE ─────────────────────────────────────────────
    # Case 1: Super Admin Approves (Immediate full approval at any point)
    if is_super_admin:
        if not app.first_approver:
            app.first_approver = approver
            app.first_approved_at = now
        app.second_approver = approver
        app.second_approved_at = now
        app.status = 'approved'
        app.reviewed_by = approver
        app.reviewed_at = now
        app.save()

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
            logger.error("[WA EMP LEAVE] Failed to mark notification as read: %s", notif_e)

        finalize_leave_approval(app, approver, now)

        send_whatsapp_text(
            to=sender_wa_id,
            body=f"✅ Leave application for {applicant_name} ({app.from_date} to {app.to_date}) is now fully APPROVED."
        )
        return True

    # Case 2: Applicant is Sales User
    if applicant_role in SALES_ROLES:
        if is_cmo:
            if app.first_approver:
                send_whatsapp_text(
                    to=sender_wa_id,
                    body=f"Step 1 approval for {applicant_name}'s leave has already been completed."
                )
                return True

            app.first_approver = approver
            app.first_approved_at = now
            app.save(update_fields=['first_approver', 'first_approved_at'])

            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='leave',
                    record_id=app.id,
                    user=approver,
                    step=1,
                    exclude_user=app.applied_by,
                    action_status='approved',
                )
            except Exception as notif_e:
                logger.error("[WA EMP LEAVE] Failed to mark notification as read: %s", notif_e)

            send_whatsapp_text(
                to=sender_wa_id,
                body=f"✅ Step 1 approval recorded for {applicant_name}. Awaiting Super Admin final approval."
            )
            return True
        else:
            send_whatsapp_text(
                to=sender_wa_id,
                body="Permission denied: Only CMO or Super Admin can approve leave for sales staff."
            )
            return True

    # Case 3: Applicant is Branch Manager (Super Admin was handled in Case 1)
    if applicant_role == 'branch_manager':
        send_whatsapp_text(
            to=sender_wa_id,
            body="Only Super Admin can approve a Branch Manager's leave."
        )
        return True

    # Case 4: Applicant is Head Coordinator
    if applicant_role == 'head_coordinator':
        if is_branch_manager:
            if app.first_approver:
                send_whatsapp_text(
                    to=sender_wa_id,
                    body=f"Step 1 approval for {applicant_name}'s leave has already been completed."
                )
                return True

            app.first_approver = approver
            app.first_approved_at = now
            app.save(update_fields=['first_approver', 'first_approved_at'])

            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='leave',
                    record_id=app.id,
                    user=approver,
                    step=1,
                    exclude_user=app.applied_by,
                    action_status='approved',
                )
            except Exception as notif_e:
                logger.error("[WA EMP LEAVE] Failed to mark notification as read: %s", notif_e)

            send_whatsapp_text(
                to=sender_wa_id,
                body=f"✅ Step 1 approval recorded for {applicant_name}. Awaiting Super Admin final approval."
            )
            return True
        else:
            send_whatsapp_text(
                to=sender_wa_id,
                body="Permission denied: You are not authorized to approve this leave request."
            )
            return True

    # Case 5: Other Staff (Faculty, Front Desk, Housekeeping, etc.)
    # 5a. If Step 1 has already been approved by Head Coordinator
    if app.first_approver:
        if is_branch_manager:
            app.second_approver = approver
            app.second_approved_at = now
            app.status = 'approved'
            app.reviewed_by = approver
            app.reviewed_at = now
            app.save()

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
                logger.error("[WA EMP LEAVE] Failed to mark notification as read: %s", notif_e)

            finalize_leave_approval(app, approver, now)

            send_whatsapp_text(
                to=sender_wa_id,
                body=f"✅ Leave application for {applicant_name} is now fully APPROVED."
            )
            return True
        elif is_head_coordinator:
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"Step 1 approval for {applicant_name}'s leave has already been completed. Awaiting Branch Manager or Super Admin approval."
            )
            return True
        else:
            send_whatsapp_text(
                to=sender_wa_id,
                body="Permission denied: You are not authorized to approve this leave request."
            )
            return True

    # 5b. Step 1 is NOT yet approved
    if is_head_coordinator:
        app.first_approver = approver
        app.first_approved_at = now
        app.save(update_fields=['first_approver', 'first_approved_at'])

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='leave',
                record_id=app.id,
                user=approver,
                step=1,
                exclude_user=app.applied_by,
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error("[WA EMP LEAVE] Failed to mark notification as read: %s", notif_e)

        send_whatsapp_text(
            to=sender_wa_id,
            body=f"✅ Step 1 approval recorded for {applicant_name}. Notification forwarded to Branch Manager for final approval."
        )

        bm_users = get_approvers_for_step(app, 'branch_manager')
        if not bm_users.exists():
            app.status = 'approved'
            app.reviewed_by = approver
            app.reviewed_at = now
            app.save()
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
                logger.error("[WA EMP LEAVE] Failed to mark notification as read on auto-finalise: %s", notif_e)
            finalize_leave_approval(app, approver, now)
            return True

        for bm in bm_users:
            notify(
                str(bm.id),
                title="Leave awaiting your approval",
                body=f"{applicant_name} leave approved by Head Coordinator. Your approval needed.",
                metadata={"leave_id": str(app.id), "approval_step": 2, "skip_whatsapp": True},
                email_template='emails/leave_applied.html',
                email_context={
                    'applicant_name': applicant_name,
                    'leave_type': app.leave_type,
                    'from_date': app.from_date,
                    'to_date': app.to_date,
                    'reason': app.reason,
                },
                action_required=True,
            )
            send_employee_leave_whatsapp_notification(app, bm, approval_step=2)

        return True

    if is_branch_manager:
        send_whatsapp_text(
            to=sender_wa_id,
            body="First approval by Head Coordinator is required before Branch Manager approval."
        )
        return True

    send_whatsapp_text(
        to=sender_wa_id,
        body="Permission denied: You are not authorized to approve this leave request."
    )
    return True

