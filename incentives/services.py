import calendar
import logging
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from incentives.models import IncentiveEntry, IncentiveSource, School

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

    # 3. Direct counsellor links
    if 'counsellor' in recipients and recipients['counsellor'] is None:
        if getattr(student, 'assigned_counsellor_id', None):
            recipients['counsellor'] = student.assigned_counsellor
        elif admission and getattr(admission, 'assigned_counsellor_id', None):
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
        for log in lead.assignment_logs.select_related('assigned_to', 'changed_by').order_by('-changed_at'):
            if log.assigned_to:
                candidates.append(log.assigned_to)
            if log.changed_by:
                candidates.append(log.changed_by)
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

    return recipients, school, school_name_manual


@transaction.atomic
def calculate_incentives_for_student(student, acting_user=None, force_recalculate=False):
    """
    Incentive Calculation Engine (Stage 4 of workflow).
    Triggered when a Student record is created after admission payment completes.

    Creates Pending Approval IncentiveEntry records for each role whose
    configured percentage on the lead/admission's IncentiveSource is > 0.
    Idempotent by (student, role_type).
    """
    if not student:
        return []

    source = resolve_incentive_source_for_student(student)
    if not source or not source.is_active:
        logger.info(
            "Incentive calculation skipped for student %s: no active IncentiveSource linked.",
            getattr(student, 'admission_number', student.id),
        )
        return []

    total_amount = Decimal(str(source.total_incentive_amount or 0)).quantize(Decimal('0.01'))
    commission_amount = Decimal(str(source.commission_amount or 0)).quantize(Decimal('0.01'))
    distributable_amount = max(Decimal('0.00'), (total_amount - commission_amount).quantize(Decimal('0.01')))
    if distributable_amount <= Decimal('0.00'):
        logger.info(
            "Incentive calculation skipped for student %s: source '%s' has 0 distributable amount (total=%s, commission=%s).",
            getattr(student, 'admission_number', student.id), source.name, total_amount, commission_amount,
        )
        return []

    admission = getattr(student, 'admission', None)
    lead = getattr(admission, 'lead', None) if admission else None
    branch = student.branch or (admission.branch if admission else None) or source.branch
    organization = (
        getattr(branch, 'organization', None)
        if branch else source.organization
    )

    if force_recalculate:
        # Only remove entries still pending approval; never delete approved/payable/paid entries
        IncentiveEntry.objects.filter(student=student, status='pending_approval').delete()

    role_percentages = source.get_role_percentages()
    staff_recipients, school, school_name_manual = detect_recipients_for_student(
        student, source=source, target_roles=list(role_percentages.keys())
    )
    earned_date = (
        student.enrolled_at.date()
        if getattr(student, 'enrolled_at', None)
        else timezone.localdate()
    )

    created_entries = []

    for role_type, pct in role_percentages.items():
        pct = Decimal(str(pct or 0))
        if pct <= Decimal('0.00'):
            continue

        # Skip school entry if no school is linked (dropdown or manual)
        if role_type == 'school' and not school and not school_name_manual:
            continue

        # Skip staff roles that were not assigned/involved with this lead/admission
        recipient_user = None if role_type == 'school' else staff_recipients.get(role_type)
        if role_type != 'school' and recipient_user is None:
            continue

        amount = (distributable_amount * pct / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if amount <= Decimal('0.00'):
            continue

        joining_date = get_joining_date_for_user(recipient_user) if recipient_user else None
        cycle_info = compute_annual_cycle(joining_date, earned_date=earned_date)

        defaults = {
            'organization': organization,
            'branch': branch,
            'source': source,
            'lead': lead,
            'admission': admission,
            'recipient_user': recipient_user,
            'school': school if role_type == 'school' else None,
            'school_name_manual': school_name_manual if role_type == 'school' else '',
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

    if recipient_user is not None and entry.role_type != 'school':
        entry.recipient_user = recipient_user

    if entry.role_type == 'school':
        if school is not None:
            entry.school = school
        if school_name_manual is not None:
            entry.school_name_manual = school_name_manual.strip()

    if amount is not None:
        entry.amount = Decimal(str(amount)).quantize(Decimal('0.01'))

    # Recompute 13th-month annual cycle using recipient's joining date
    joining_date = get_joining_date_for_user(entry.recipient_user) if entry.role_type != 'school' else None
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
