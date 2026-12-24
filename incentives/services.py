import calendar
import logging
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from incentives.models import (
    EXTERNAL_PAYOUT_ROLES,
    IncentiveBreakdown,
    IncentiveEntry,
    IncentiveSource,
    IncentiveSourceRoleRule,
    School,
    get_role_display_name,
)

logger = logging.getLogger(__name__)


# Mapping of auth_user.User roles -> incentive staff role buckets
STAFF_ROLE_BUCKETS = {
    'tele_caller': {'tele_caller', 'senior_tele_caller', 'telecaller'},
    'counsellor': {'counsellor'},
    'sales_person': {
        'sales_executive', 'sales_senior_executive',
        'associate_bdm', 'senior_bdm', 'deputy_bdm', 'cmo', 'sales',
    },
    'front_desk': {'front_desk', 'receptionist'},
}

# Fallback mapping from legacy Lead/Admission `reference` choice -> IncentiveSource.source_type
LEGACY_REFERENCE_TO_SOURCE_TYPE = {
    'social_media': 'social_media',
    'google': 'google_ads',
    'existing': 'existing_student',
    'seminar': 'seminar_workshop',
    'offline_ad': 'other',
    'other': 'other',
}


def _get_user_all_roles(user):
    if not user:
        return set()
    roles = set()
    if getattr(user, 'role', None):
        roles.add(user.role)
    for extra in (getattr(user, 'additional_roles', None) or []):
        if extra:
            roles.add(extra)
    return roles


def infer_role_bucket_for_user(user):
    """Return the primary incentive role bucket for a User, or None if not in any bucket."""
    if not user:
        return None
    primary = getattr(user, 'role', None)
    for bucket, role_set in STAFF_ROLE_BUCKETS.items():
        if primary in role_set:
            return bucket
    all_roles = _get_user_all_roles(user)
    for bucket, role_set in STAFF_ROLE_BUCKETS.items():
        if all_roles.intersection(role_set):
            return bucket
    return None


def _user_matches_role(user, role_code):
    """
    Check if `user` matches a dynamic `role_code`:
      - Exact match on user.role or user.additional_roles
      - Or matches legacy alias bucket (e.g. 'sales_person' matches sales_executive / sales_senior_executive / etc.)
    """
    if not user or not role_code:
        return False
    all_roles = _get_user_all_roles(user)
    if role_code in all_roles:
        return True
    if role_code in STAFF_ROLE_BUCKETS:
        return bool(all_roles.intersection(STAFF_ROLE_BUCKETS[role_code]))
    return False


def compute_annual_cycle(joining_date, earned_date=None):
    """
    Compute the employee's 12-month incentive year and 13th-month payout month/year.

    Business rule:
      - An employee's annual cycle starts in their joining month and spans 12 months.
      - The incentive for that year is released in the 13th month (the anniversary month).
      - Example: Joined July 2025 -> Cycle: 2025-07-01 .. 2026-06-30 -> Payout: July 2026 (month=7, year=2026).
      - Example: Earned in Feb 2026 by July-2025 joiner -> Cycle: 2025-07-01 .. 2026-06-30 -> Payout: July 2026.
      - Example: Earned in Aug 2026 by July-2025 joiner -> Cycle: 2026-07-01 .. 2027-06-30 -> Payout: July 2027.

    Returns:
        dict with keys: cycle_start_date, cycle_end_date, payout_month, payout_year
    """
    ref_earned = earned_date or timezone.localdate()
    if hasattr(ref_earned, 'date') and not isinstance(ref_earned, date):
        ref_earned = ref_earned.date()

    anchor = joining_date or ref_earned
    if hasattr(anchor, 'date') and not isinstance(anchor, date):
        anchor = anchor.date()

    join_month = anchor.month

    if ref_earned < anchor:
        start_year = anchor.year
    elif ref_earned.month >= join_month:
        start_year = ref_earned.year
    else:
        start_year = ref_earned.year - 1

    cycle_start = date(start_year, join_month, 1)
    payout_year = start_year + 1
    payout_month = join_month
    cycle_end = date(payout_year, payout_month, 1) - timedelta(days=1)

    return {
        'cycle_start_date': cycle_start,
        'cycle_end_date': cycle_end,
        'payout_month': payout_month,
        'payout_year': payout_year,
    }


def get_joining_date_for_user(user):
    """Resolve joining_date from User (or FacultyProfile fallback, then user.created_at)."""
    if not user:
        return None
    jd = getattr(user, 'joining_date', None)
    if jd:
        return jd
    faculty_profile = getattr(user, 'faculty_profile', None)
    if faculty_profile and getattr(faculty_profile, 'joining_date', None):
        return faculty_profile.joining_date
    created_at = getattr(user, 'created_at', None)
    if created_at:
        return created_at.date() if hasattr(created_at, 'date') else created_at
    return None


def is_cycle_completed(payout_year, payout_month, as_of_date=None):
    """Return True if the 13th-month payout period has been reached as of `as_of_date`."""
    if not payout_year or not payout_month:
        return False
    today = as_of_date or timezone.localdate()
    return (today.year, today.month) >= (int(payout_year), int(payout_month))


def resolve_incentive_breakdown(year=None, branch=None, organization=None, fallback_latest=False):
    """
    Resolve the active yearly IncentiveBreakdown for `year`.
    Priority:
      1. Exact (organization, branch, year)
      2. Branch-scoped (branch, year)
      3. Organization-wide (organization, branch=None, year)
      4. Global fallback (organization=None, branch=None, year)
    If `fallback_latest=True` and no breakdown exists for `year`, falls back to the
    most recent active breakdown for the organization/branch.
    """
    def _pick(qs):
        if organization and branch:
            match = qs.filter(organization=organization, branch=branch).first()
            if match:
                return match
        if branch:
            match = qs.filter(branch=branch).first()
            if match:
                return match
        if organization:
            match = qs.filter(organization=organization, branch__isnull=True).first()
            if match:
                return match
        return qs.filter(organization__isnull=True, branch__isnull=True).first() or qs.first()

    if year:
        base_qs = IncentiveBreakdown.objects.filter(year=int(year), is_active=True).prefetch_related('role_rules')
        found = _pick(base_qs)
        if found or not fallback_latest:
            return found

    if fallback_latest:
        latest_qs = IncentiveBreakdown.objects.filter(is_active=True).prefetch_related('role_rules').order_by('-year', '-created_at')
        return _pick(latest_qs)

    return None


@transaction.atomic
def apply_breakdown_to_source(breakdown, source):
    """
    Sync a single IncentiveSource with the yearly IncentiveBreakdown's amounts
    and role-wise percentage distribution (keeping school_percentage=0 on sources
    where requires_school=False).
    """
    if not breakdown or not source:
        return source

    legacy_sync = {
        'total_incentive_amount': breakdown.total_incentive_amount,
        'tele_caller_percentage': Decimal('0.00'),
        'counsellor_percentage': Decimal('0.00'),
        'sales_person_percentage': Decimal('0.00'),
        'front_desk_percentage': Decimal('0.00'),
    }

    source.role_rules.all().delete()
    for rule in breakdown.role_rules.all():
        IncentiveSourceRoleRule.objects.create(
            source=source,
            role=rule.role,
            role_label=rule.role_label or get_role_display_name(rule.role),
            percentage=rule.percentage,
        )
        if rule.role == 'tele_caller':
            legacy_sync['tele_caller_percentage'] = rule.percentage
        elif rule.role == 'counsellor':
            legacy_sync['counsellor_percentage'] = rule.percentage
        elif rule.role in ('sales_person', 'sales_executive'):
            legacy_sync['sales_person_percentage'] = rule.percentage
        elif rule.role == 'front_desk':
            legacy_sync['front_desk_percentage'] = rule.percentage

    IncentiveSource.objects.filter(pk=source.pk).update(**legacy_sync)
    source.refresh_from_db()
    return source


@transaction.atomic
def apply_breakdown_to_sources(breakdown):
    """
    Apply a yearly IncentiveBreakdown across ALL matching IncentiveSources
    (scoped by organization and optionally branch).
    Returns the number of updated sources.
    """
    if not breakdown or not breakdown.is_active:
        return 0

    qs = IncentiveSource.objects.all()
    if breakdown.organization_id:
        qs = qs.filter(Q(organization_id=breakdown.organization_id) | Q(organization__isnull=True))
    if breakdown.branch_id:
        qs = qs.filter(branch_id=breakdown.branch_id)

    sources = list(qs)
    for src in sources:
        apply_breakdown_to_source(breakdown, src)
    return len(sources)


def resolve_incentive_source_for_student(student):
    """
    Resolve the IncentiveSource for a Student from:
      1. student.admission.incentive_source
      2. student.admission.lead.incentive_source
      3. Active source matching legacy Admission/Lead `reference` field (if unique match in org/branch)
    """
    admission = getattr(student, 'admission', None)
    lead = getattr(admission, 'lead', None) if admission else None

    if admission and getattr(admission, 'incentive_source_id', None):
        return admission.incentive_source
    if lead and getattr(lead, 'incentive_source_id', None):
        return lead.incentive_source

    # Fallback: match legacy reference string if there's an active IncentiveSource of that type
    legacy_ref = (getattr(admission, 'reference', None) or getattr(lead, 'reference', None) or '').strip()
    mapped_type = LEGACY_REFERENCE_TO_SOURCE_TYPE.get(legacy_ref)
    if not mapped_type:
        return None

    qs = IncentiveSource.objects.filter(source_type=mapped_type, is_active=True)
    branch = getattr(student, 'branch', None) or (getattr(admission, 'branch', None) if admission else None)
    org = getattr(branch, 'organization', None) if branch else None

    if branch:
        branch_match = qs.filter(branch=branch).order_by('-created_at').first()
        if branch_match:
            return branch_match
    if org:
        org_match = qs.filter(organization=org).order_by('-created_at').first()
        if org_match:
            return org_match
    return qs.order_by('-created_at').first()


def detect_recipients_for_student(student, source=None, target_roles=None):
    """
    Auto-detect recipients for static 'school' + ANY dynamic staff role configured on the source.

    Priority for each staff role:
      1. Explicit Admission.role_attributions[role] -> Lead.role_attributions[role]
      2. Explicit legacy FK on Admission / Lead (tele_caller, counsellor, sales_person, front_desk)
         matching either exact role name or bucket alias
      3. Direct assignments (student.assigned_counsellor, admission.assigned_counsellor, lead.assigned_to, lead.updated_by)
      4. Chronological LeadAssignmentLog, LeadStage, AdmissionStatusHistory matched by exact role or additional_roles
    """
    from auth_user.models import User

    admission = getattr(student, 'admission', None)
    lead = getattr(admission, 'lead', None) if admission else None

    staff_roles = [r for r in (target_roles or ('tele_caller', 'counsellor', 'sales_person', 'front_desk')) if r != 'school']
    recipients = {role_key: None for role_key in staff_roles}

    adm_attr = (getattr(admission, 'role_attributions', None) or {}) if admission else {}
    lead_attr = (getattr(lead, 'role_attributions', None) or {}) if lead else {}

    def _resolve_user_id(uid):
        if not uid:
            return None
        try:
            return User.objects.filter(id=uid).first()
        except Exception:
            return None

    # 1. Explicit dynamic role_attributions map on Admission then Lead
    for role_key in staff_roles:
        uid = adm_attr.get(role_key) or lead_attr.get(role_key)
        if uid:
            recipients[role_key] = _resolve_user_id(uid)

    # 2. Explicit legacy FK fields on Admission then Lead
    legacy_fk_fields = ('tele_caller', 'counsellor', 'sales_person', 'front_desk')
    for role_key in staff_roles:
        if recipients[role_key] is not None:
            continue
        # Direct match on legacy field name (e.g. role_key='counsellor' -> admission.counsellor)
        if role_key in legacy_fk_fields:
            user = getattr(admission, role_key, None) if admission else None
            if not user and lead:
                user = getattr(lead, role_key, None)
            if user:
                recipients[role_key] = user
                continue
        # Role-compatible match against legacy fields (e.g. role_key='sales_executive' -> lead.sales_person)
        for fk_field in legacy_fk_fields:
            cand = (getattr(admission, fk_field, None) if admission else None) or (getattr(lead, fk_field, None) if lead else None)
            if cand and _user_matches_role(cand, role_key):
                recipients[role_key] = cand
                break

    # 3. Direct counsellor links (only if the assigned user actually holds the counsellor role)
    if 'counsellor' in recipients and recipients['counsellor'] is None:
        if getattr(student, 'assigned_counsellor_id', None) and _user_matches_role(student.assigned_counsellor, 'counsellor'):
            recipients['counsellor'] = student.assigned_counsellor
        elif admission and getattr(admission, 'assigned_counsellor_id', None) and _user_matches_role(admission.assigned_counsellor, 'counsellor'):
            recipients['counsellor'] = admission.assigned_counsellor

    # 4. Collect candidate users from lead & admission history
    candidates = []
    if getattr(student, 'assigned_counsellor_id', None):
        candidates.append(student.assigned_counsellor)
    if admission and getattr(admission, 'assigned_counsellor_id', None):
        candidates.append(admission.assigned_counsellor)
    if lead:
        if lead.assigned_to_id:
            candidates.append(lead.assigned_to)
        if lead.updated_by_id:
            candidates.append(lead.updated_by)
        for log in lead.assignment_logs.select_related('assigned_from', 'assigned_to', 'changed_by').order_by('-changed_at'):
            if log.assigned_to:
                candidates.append(log.assigned_to)
            if log.changed_by:
                candidates.append(log.changed_by)
            if log.assigned_from:
                candidates.append(log.assigned_from)
        for st in lead.stage_history.select_related('changed_by').order_by('-changed_at'):
            if st.changed_by:
                candidates.append(st.changed_by)

    if admission:
        for hist in admission.status_history.select_related('changed_by').order_by('-changed_at'):
            if hist.changed_by:
                candidates.append(hist.changed_by)

    for role_key in staff_roles:
        if recipients[role_key] is None:
            for cand in candidates:
                if _user_matches_role(cand, role_key):
                    recipients[role_key] = cand
                    break

    # Resolve School (static)
    school = None
    school_name_manual = ''
    if admission:
        school = getattr(admission, 'school', None)
        school_name_manual = (getattr(admission, 'school_name_manual', '') or '').strip()
    if not school and lead:
        school = getattr(lead, 'school', None)
    if not school_name_manual and lead:
        school_name_manual = (getattr(lead, 'school_name_manual', '') or '').strip()
    if not school and source and source.school_id:
        school = source.school
    if not school and school_name_manual:
        # Match School master by name (even if school was added after the lead Excel upload)
        norm_manual = ' '.join(school_name_manual.strip().lower().split())
        for cand_school in School.objects.filter(is_active=True):
            if ' '.join((cand_school.name or '').strip().lower().split()) == norm_manual:
                school = cand_school
                break

    # Resolve Seminar attribution roles from the linked School
    if school:
        if 'seminar_taken_by' in recipients and recipients['seminar_taken_by'] is None and school.seminar_taken_by_id:
            recipients['seminar_taken_by'] = school.seminar_taken_by
        if 'seminar_reference_by' in recipients and recipients['seminar_reference_by'] is None and school.seminar_reference_by_id:
            recipients['seminar_reference_by'] = school.seminar_reference_by

    return recipients, school, school_name_manual


def count_enrolled_students_for_school_source(school, source, year, current_student=None):
    """
    Count enrolled students for a given (school, source, year), ensuring
    `current_student` is included in the count (1-indexed).
    """
    if not school or not source or not year:
        return 1 if current_student else 0

    from students.models import Student

    qs = Student.objects.filter(
        enrolled_at__year=int(year),
        student_fees__status='paid',
    ).filter(
        Q(admission__school=school)
        | Q(admission__lead__school=school)
        | Q(admission__incentive_source__school=school)
        | Q(admission__lead__incentive_source__school=school)
        | Q(incentive_entries__school=school)
    ).filter(
        Q(admission__incentive_source=source)
        | Q(admission__lead__incentive_source=source)
        | Q(incentive_entries__source=source)
    ).distinct()

    student_ids = set(qs.values_list('id', flat=True))
    if current_student and getattr(current_student, 'id', None):
        student_ids.add(current_student.id)
    return len(student_ids)


def calculate_school_commission(school, admission, student, source, earned_date):
    """
    Calculate the commission amount for a student enrollment.

    When `school` has tiered commission slabs configured:
      1. Count enrolled students for (school, source, earned_date.year):
           - 1 to 5   -> school.commission_slab_1_to_5
           - 6 to 10  -> school.commission_slab_6_to_10
           - > 10     -> school.commission_slab_above_10
      2. Apply strict priority bonus % increase on base commission (1 -> 2 -> 3 -> 4, first match wins):
           - Priority 1: 12th percentage >= 90%          -> school.bonus_pct_twelfth_90_plus
           - Priority 2: 12th percentage 80% to <90%     -> school.bonus_pct_twelfth_80_to_90
           - Priority 3: CBSE board                      -> school.bonus_pct_cbse
           - Priority 4: English medium                  -> school.bonus_pct_english_medium
           - Else                                        -> 0%
      3. final_commission = base_commission + (base_commission * bonus_pct / 100)

    Otherwise falls back to `source.commission_amount` (fixed commission).
    """
    lead = getattr(admission, 'lead', None) if admission else None

    if school and school.has_tiered_commission():
        count = count_enrolled_students_for_school_source(
            school=school,
            source=source,
            year=earned_date.year,
            current_student=student,
        )
        if count <= 5:
            tier = '1_to_5'
            base = Decimal(str(school.commission_slab_1_to_5 or 0)).quantize(Decimal('0.01'))
        elif count <= 10:
            tier = '6_to_10'
            base = Decimal(str(school.commission_slab_6_to_10 or 0)).quantize(Decimal('0.01'))
        else:
            tier = 'above_10'
            base = Decimal(str(school.commission_slab_above_10 or 0)).quantize(Decimal('0.01'))

        # Extract student academic info (admission first, lead fallback)
        twelfth_pct = getattr(admission, 'twelfth_percentage', None) if admission else None
        if twelfth_pct is None and lead is not None:
            twelfth_pct = getattr(lead, 'twelfth_percentage', None)

        board_raw = (
            (getattr(admission, 'twelfth_board', None) if admission else None)
            or (getattr(admission, 'tenth_board', None) if admission else None)
            or (getattr(lead, 'twelfth_board', None) if lead else None)
            or (getattr(lead, 'tenth_board', None) if lead else None)
            or ''
        )
        board = str(board_raw).strip().lower()

        medium_raw = (
            (getattr(admission, 'twelfth_medium', None) if admission else None)
            or (getattr(admission, 'tenth_medium', None) if admission else None)
            or (getattr(lead, 'twelfth_medium', None) if lead else None)
            or (getattr(lead, 'tenth_medium', None) if lead else None)
            or ''
        )
        medium = str(medium_raw).strip().lower()

        pct_90 = Decimal(str(school.bonus_pct_twelfth_90_plus or 0)).quantize(Decimal('0.01'))
        pct_80_90 = Decimal(str(getattr(school, 'bonus_pct_twelfth_80_to_90', 0) or 0)).quantize(Decimal('0.01'))
        pct_cbse = Decimal(str(school.bonus_pct_cbse or 0)).quantize(Decimal('0.01'))
        pct_eng = Decimal(str(school.bonus_pct_english_medium or 0)).quantize(Decimal('0.01'))

        # Strict priority order: 1 (12th >= 90%) -> 2 (12th 80% to <90%) -> 3 (CBSE) -> 4 (English medium) -> none
        if twelfth_pct is not None and Decimal(str(twelfth_pct)) >= Decimal('90.00') and pct_90 > Decimal('0.00'):
            bonus_rule = 'twelfth_90_plus'
            bonus_pct = pct_90
        elif (
            twelfth_pct is not None
            and Decimal('80.00') <= Decimal(str(twelfth_pct)) < Decimal('90.00')
            and pct_80_90 > Decimal('0.00')
        ):
            bonus_rule = 'twelfth_80_to_90'
            bonus_pct = pct_80_90
        elif board == 'cbse' and pct_cbse > Decimal('0.00'):
            bonus_rule = 'cbse'
            bonus_pct = pct_cbse
        elif medium == 'english' and pct_eng > Decimal('0.00'):
            bonus_rule = 'english_medium'
            bonus_pct = pct_eng
        else:
            bonus_rule = 'none'
            bonus_pct = Decimal('0.00')

        bonus_amount = (base * bonus_pct / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        final_commission = (base + bonus_amount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        return {
            'enrolled_student_count': count,
            'commission_tier': tier,
            'commission_base_amount': base,
            'commission_bonus_rule': bonus_rule,
            'commission_bonus_percentage': bonus_pct,
            'final_commission': final_commission,
        }

    fixed_base = Decimal(str(getattr(source, 'commission_amount', 0) or 0)).quantize(Decimal('0.01'))
    return {
        'enrolled_student_count': None,
        'commission_tier': 'fixed' if fixed_base > Decimal('0.00') else '',
        'commission_base_amount': fixed_base,
        'commission_bonus_rule': 'none',
        'commission_bonus_percentage': Decimal('0.00'),
        'final_commission': fixed_base,
    }


def is_student_institute_fee_fully_paid(student):
    """
    Returns True iff the student has at least one StudentFee record and has paid
    100% of their Institute Fees (excluding ICSI fees):
      for every StudentFee: status == 'paid' OR (total_amount > 0 and total_amount - discount - amount_paid <= 0).
    ICSI fee status (icsi_total_amount / icsi_amount_paid / icsi_status) is intentionally ignored.
    """
    if not student:
        return False
    from fees.models import StudentFee

    student_fees = list(StudentFee.objects.filter(student=student))
    if not student_fees:
        return False

    for sf in student_fees:
        if sf.status == 'paid':
            continue
        total = Decimal(str(sf.total_amount or 0))
        discount = Decimal(str(sf.discount or 0))
        paid = Decimal(str(sf.amount_paid or 0))
        due = total - discount - paid
        if total <= Decimal('0.00') or due > Decimal('0.00'):
            return False
    return True


@transaction.atomic
def calculate_incentives_for_student(student, acting_user=None, force_recalculate=False):
    """
    Incentive Calculation Engine (Stage 4 of workflow).
    Triggered ONLY once a student has paid 100% of their Institute Fee (excluding ICSI fees).

    1. Verifies full institute fee payment (excluding ICSI).
    2. Resolves active yearly IncentiveBreakdown (or falls back to IncentiveSource).
    3. Computes tiered School/Agent commission (1-5 / 6-10 / >10 + strict priority
       bonus 12th>=90% -> CBSE -> English medium) or fixed source commission.
    4. Creates a Pending Approval commission entry for the School or Agent (based
       on school.payout_to) when a school is linked and commission > 0.
    5. Distributes remaining `total_incentive_amount - final_commission` across
       assigned staff roles by their configured percentages (skipping unassigned roles).
    Idempotent by (student, role_type).
    """
    if not student:
        return []

    if not is_student_institute_fee_fully_paid(student):
        logger.info(
            "Incentive calculation skipped for student %s: full institute fee (excluding ICSI) is not yet paid.",
            getattr(student, 'admission_number', student.id),
        )
        return []

    source = resolve_incentive_source_for_student(student)
    if not source or not source.is_active:
        logger.info(
            "Incentive calculation skipped for student %s: no active IncentiveSource linked.",
            getattr(student, 'admission_number', student.id),
        )
        return []

    admission = getattr(student, 'admission', None)
    lead = getattr(admission, 'lead', None) if admission else None
    branch = student.branch or (admission.branch if admission else None) or source.branch
    organization = (
        getattr(branch, 'organization', None)
        if branch else source.organization
    )

    earned_date = timezone.localdate()

    # Global yearly IncentiveBreakdown takes priority for ALL sources when configured for earned_date.year
    breakdown = resolve_incentive_breakdown(
        year=earned_date.year,
        branch=branch,
        organization=organization,
    )

    if breakdown is not None:
        total_amount = Decimal(str(breakdown.total_incentive_amount or 0)).quantize(Decimal('0.01'))
        role_percentages = breakdown.get_role_percentages()
    else:
        total_amount = Decimal(str(source.total_incentive_amount or 0)).quantize(Decimal('0.01'))
        role_percentages = source.get_role_percentages()

    if force_recalculate:
        # Only remove entries still pending approval; never delete approved/payable/paid entries
        IncentiveEntry.objects.filter(student=student, status='pending_approval').delete()

    staff_recipients, school, school_name_manual = detect_recipients_for_student(
        student, source=source, target_roles=list(role_percentages.keys())
    )

    comm_info = calculate_school_commission(
        school=school,
        admission=admission,
        student=student,
        source=source,
        earned_date=earned_date,
    )
    commission_amount = comm_info['final_commission']
    distributable_amount = max(Decimal('0.00'), (total_amount - commission_amount).quantize(Decimal('0.01')))

    created_entries = []

    # 1. Create School / Agent Commission Payout Entry (when school linked and commission > 0)
    if (school or school_name_manual) and commission_amount > Decimal('0.00'):
        payout_dest = school.payout_to if school else 'school'
        ext_role_type = 'agent' if payout_dest == 'agent' else 'school'
        ext_role_label = 'Agent Commission' if payout_dest == 'agent' else 'School Commission'
        cycle_info = compute_annual_cycle(None, earned_date=earned_date)

        comm_defaults = {
            'organization': organization,
            'branch': branch,
            'breakdown': breakdown,
            'source': source,
            'lead': lead,
            'admission': admission,
            'role_label': ext_role_label,
            'recipient_user': None,
            'school': school,
            'school_name_manual': school_name_manual,
            'payout_to': payout_dest,
            'agent_name': school.agent_name if school else '',
            'agent_contact': school.agent_contact if school else '',
            'enrolled_student_count': comm_info['enrolled_student_count'],
            'commission_tier': comm_info['commission_tier'],
            'commission_base_amount': comm_info['commission_base_amount'],
            'commission_bonus_rule': comm_info['commission_bonus_rule'],
            'commission_bonus_percentage': comm_info['commission_bonus_percentage'],
            'total_incentive_amount': total_amount,
            'commission_amount': commission_amount,
            'distributable_amount': distributable_amount,
            'percentage': Decimal('0.00'),
            'amount': commission_amount,
            'status': 'pending_approval',
            'earned_date': earned_date,
            'cycle_start_date': cycle_info['cycle_start_date'],
            'cycle_end_date': cycle_info['cycle_end_date'],
            'payout_month': cycle_info['payout_month'],
            'payout_year': cycle_info['payout_year'],
        }
        comm_entry, created = IncentiveEntry.objects.get_or_create(
            student=student,
            role_type=ext_role_type,
            defaults=comm_defaults,
        )
        if created:
            created_entries.append(comm_entry)

    # 2. Distribute remaining `distributable_amount` across assigned staff roles
    if distributable_amount > Decimal('0.00'):
        for role_type, pct in role_percentages.items():
            if role_type in EXTERNAL_PAYOUT_ROLES:
                continue
            pct = Decimal(str(pct or 0))
            if pct <= Decimal('0.00'):
                continue

            # Skip staff roles that were not assigned/involved with this lead/admission
            recipient_user = staff_recipients.get(role_type)
            if recipient_user is None:
                continue

            amount = (distributable_amount * pct / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if amount <= Decimal('0.00'):
                continue

            joining_date = get_joining_date_for_user(recipient_user)
            cycle_info = compute_annual_cycle(joining_date, earned_date=earned_date)

            defaults = {
                'organization': organization,
                'branch': branch,
                'breakdown': breakdown,
                'source': source,
                'lead': lead,
                'admission': admission,
                'recipient_user': recipient_user,
                'school': None,
                'school_name_manual': '',
                'enrolled_student_count': comm_info['enrolled_student_count'],
                'commission_tier': comm_info['commission_tier'],
                'commission_base_amount': comm_info['commission_base_amount'],
                'commission_bonus_rule': comm_info['commission_bonus_rule'],
                'commission_bonus_percentage': comm_info['commission_bonus_percentage'],
                'total_incentive_amount': total_amount,
                'commission_amount': commission_amount,
                'distributable_amount': distributable_amount,
                'percentage': pct,
                'amount': amount,
                'status': 'pending_approval',
                'earned_date': earned_date,
                'cycle_start_date': cycle_info['cycle_start_date'],
                'cycle_end_date': cycle_info['cycle_end_date'],
                'payout_month': cycle_info['payout_month'],
                'payout_year': cycle_info['payout_year'],
            }

            entry, created = IncentiveEntry.objects.get_or_create(
                student=student,
                role_type=role_type,
                defaults=defaults,
            )
            if created:
                created_entries.append(entry)

    if created_entries:
        try:
            from core.utils import notify_users_by_role
            total_created = sum((e.amount for e in created_entries), Decimal('0.00'))
            notify_users_by_role(
                roles=['super_admin'],
                title='New Incentive Entries Pending Approval',
                body=(
                    f"{len(created_entries)} incentive entry/entries totaling ₹{total_created} "
                    f"generated for student {student.full_name} ({student.admission_number}) "
                    f"via source '{source.name}'."
                ),
                organization=organization,
                branch=branch,
            )
        except Exception as exc:
            logger.error("Failed to notify Super Admin for new incentives: %s", exc)

    return created_entries


@transaction.atomic
def approve_incentive_entry(
    entry,
    reviewer,
    recipient_user=None,
    school=None,
    school_name_manual=None,
    amount=None,
    review_notes='',
):
    """
    Super Admin approves a pending incentive entry and schedules it for the
    recipient's 13th-month annual payout cycle.
    """
    if entry.status != 'pending_approval':
        raise ValueError(f"Only entries in 'pending_approval' can be approved (current status: {entry.status}).")

    if recipient_user is not None and entry.role_type not in EXTERNAL_PAYOUT_ROLES:
        entry.recipient_user = recipient_user

    if entry.role_type in EXTERNAL_PAYOUT_ROLES:
        if school is not None:
            entry.school = school
        if school_name_manual is not None:
            entry.school_name_manual = school_name_manual.strip()

    if amount is not None:
        entry.amount = Decimal(str(amount)).quantize(Decimal('0.01'))

    # Recompute 13th-month annual cycle using recipient's joining date
    joining_date = get_joining_date_for_user(entry.recipient_user) if entry.role_type not in EXTERNAL_PAYOUT_ROLES else None
    cycle_info = compute_annual_cycle(joining_date, earned_date=entry.earned_date)
    entry.cycle_start_date = cycle_info['cycle_start_date']
    entry.cycle_end_date = cycle_info['cycle_end_date']
    entry.payout_month = cycle_info['payout_month']
    entry.payout_year = cycle_info['payout_year']

    now = timezone.now()
    entry.reviewed_by = reviewer
    entry.reviewed_at = now
    if review_notes:
        entry.review_notes = review_notes

    # If the annual cycle has already completed as of today, release directly to 'payable'
    if is_cycle_completed(entry.payout_year, entry.payout_month, as_of_date=timezone.localdate()):
        entry.status = 'payable'
        entry.released_at = now
    else:
        entry.status = 'approved'

    entry.save()

    # Notify staff recipient
    if entry.recipient_user_id:
        try:
            from chat.notifications import send_system_notification
            payout_label = f"{calendar.month_name[entry.payout_month]} {entry.payout_year}"
            send_system_notification(
                user_id=str(entry.recipient_user_id),
                title='Incentive Approved',
                body=(
                    f"Your {entry.role_display} incentive of ₹{entry.amount} "
                    f"for student {entry.student.full_name} has been approved and scheduled "
                    f"for release in your {payout_label} payslip."
                ),
                metadata={
                    'incentive_entry_id': str(entry.id),
                    'amount': str(entry.amount),
                    'payout_month': entry.payout_month,
                    'payout_year': entry.payout_year,
                    'status': entry.status,
                },
            )
        except Exception as exc:
            logger.error("Failed to send approval notification for incentive %s: %s", entry.id, exc)

    return entry


@transaction.atomic
def reject_incentive_entry(entry, reviewer, rejection_reason=''):
    """Super Admin rejects a pending incentive entry (End - No Incentive)."""
    if entry.status != 'pending_approval':
        raise ValueError(f"Only entries in 'pending_approval' can be rejected (current status: {entry.status}).")

    entry.status = 'rejected'
    entry.reviewed_by = reviewer
    entry.reviewed_at = timezone.now()
    entry.rejection_reason = rejection_reason or ''
    entry.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'rejection_reason', 'updated_at'])
    return entry


@transaction.atomic
def release_due_incentives(year=None, month=None, user=None, branch=None, organization=None, send_notifications=True):
    """
    Transition all 'approved' IncentiveEntry records whose annual cycle has
    completed on or before (year, month) into status='payable' (claimable in payslip).

    Returns list of newly released IncentiveEntry instances.
    """
    today = timezone.localdate()
    target_year = int(year) if year else today.year
    target_month = int(month) if month else today.month

    qs = IncentiveEntry.objects.filter(
        status='approved',
        payout_year__isnull=False,
        payout_month__isnull=False,
    ).filter(
        Q(payout_year__lt=target_year) | Q(payout_year=target_year, payout_month__lte=target_month)
    ).select_related('recipient_user', 'student', 'source', 'school')

    if user is not None:
        qs = qs.filter(recipient_user=user)
    if branch is not None:
        qs = qs.filter(branch=branch)
    if organization is not None:
        qs = qs.filter(organization=organization)

    entries = list(qs)
    if not entries:
        return []

    now = timezone.now()
    entry_ids = [e.id for e in entries]
    IncentiveEntry.objects.filter(id__in=entry_ids).update(
        status='payable',
        released_at=now,
        updated_at=now,
    )
    for e in entries:
        e.status = 'payable'
        e.released_at = now

    if send_notifications:
        # Group by recipient_user to send one consolidated notification per staff member
        by_user = {}
        for e in entries:
            if e.recipient_user_id:
                by_user.setdefault(e.recipient_user, []).append(e)

        for recipient, user_entries in by_user.items():
            total_amt = sum((e.amount for e in user_entries), Decimal('0.00'))
            month_label = f"{calendar.month_name[target_month]} {target_year}"
            try:
                from chat.notifications import send_system_notification
                send_system_notification(
                    user_id=str(recipient.id),
                    title='Annual Incentive Released for Payslip',
                    body=(
                        f"Your annual incentive of ₹{total_amt} ({len(user_entries)} admission(s)) "
                        f"is now Payable and will be included in your {month_label} salary payslip."
                    ),
                    metadata={
                        'amount': str(total_amt),
                        'count': len(user_entries),
                        'payout_month': target_month,
                        'payout_year': target_year,
                    },
                )
            except Exception as exc:
                logger.error("Failed to notify user %s about released incentives: %s", recipient.id, exc)

    return entries


def release_due_incentives_task(**kwargs):
    """Scheduler entrypoint to auto-release due annual incentives daily."""
    released = release_due_incentives(send_notifications=True)
    logger.info("[INCENTIVES] Scheduled release check completed: %d entries released.", len(released))
    return {'released_count': len(released)}


def send_incentive_payout_whatsapp(payslip, entries=None):
    """
    Send WhatsApp notification when an employee's annual 13th-month salary
    includes released incentive payout.
    """
    recipient = payslip.faculty.user if payslip.faculty else payslip.user
    if not recipient or not getattr(recipient, 'phone', None):
        return False

    if entries is None:
        entries = list(payslip.incentive_entries.select_related('student', 'source').all())
    else:
        entries = list(entries)

    incentive_total = getattr(payslip, 'incentive_amount', Decimal('0.00')) or Decimal('0.00')
    if incentive_total <= Decimal('0.00') and not entries:
        return False
    if incentive_total <= Decimal('0.00') and entries:
        incentive_total = sum((e.amount for e in entries), Decimal('0.00'))

    pr = payslip.payroll_run
    month_name = calendar.month_name[pr.month]

    cycle_desc = ''
    if entries and entries[0].cycle_start_date and entries[0].cycle_end_date:
        cycle_desc = (
            f"\nAnnual Cycle: {entries[0].cycle_start_date.strftime('%b %Y')} – "
            f"{entries[0].cycle_end_date.strftime('%b %Y')}"
        )

    wa_body = (
        f"Hello {recipient.name},\n"
        f"Your {month_name} {pr.year} salary has been processed with your Annual Incentive!\n"
        f"Annual Incentive Credited: ₹{incentive_total:.2f} ({len(entries)} admission(s)){cycle_desc}\n"
        f"Total Net Salary: ₹{payslip.net_salary:.2f}\n"
        f"Thank you for your contribution!"
    )

    try:
        from chat.notifications import send_whatsapp_text
        send_whatsapp_text(
            to=recipient.phone,
            body=wa_body,
            user_id=str(recipient.id),
        )
        now = timezone.now()
        if entries:
            IncentiveEntry.objects.filter(id__in=[e.id for e in entries]).update(whatsapp_notified_at=now)
        return True
    except Exception as exc:
        logger.error("Failed to send incentive WhatsApp to %s: %s", recipient.phone, exc)
        return False
