from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from .models import (
    FeeStructureMonthPlan,
    StudentFee, Payment, InstallmentItem, Refund, InstallmentPlan, BankAccount,
    FeeTimingConfig,
    FINAL_APPROVED_PAYMENT_STATUSES, PENDING_PAYMENT_STATUSES,
)
from decimal import Decimal, ROUND_HALF_UP
import logging
import random
from django.utils import timezone
from datetime import timedelta

logger = logging.getLogger(__name__)

# Fallback defaults if FeeTimingConfig table is unavailable (e.g. before migration).
# In normal operation, edit `Fee Timing & Link Expiry Config` directly in Django Admin!
REMAINING_FEE_WINDOW_DAYS = 15
AFTER_24H_WINDOW_HOURS = 24


def get_fee_timing_config():
    """
    Returns live timing values from the singleton `FeeTimingConfig` row (editable in Django Admin),
    falling back gracefully to code defaults if the table hasn't been migrated yet.
    """
    defaults = {
        'admission_link_expiry_minutes': AFTER_24H_WINDOW_HOURS * 60,
        'fee_escalation_after_minutes': AFTER_24H_WINDOW_HOURS * 60,
        'first_remaining_link_expiry_minutes': AFTER_24H_WINDOW_HOURS * 60,
        'second_remaining_link_expiry_minutes': REMAINING_FEE_WINDOW_DAYS * 24 * 60,
        'remaining_fee_window_days': REMAINING_FEE_WINDOW_DAYS,
    }
    try:
        cfg = FeeTimingConfig.objects.filter(pk=1).first()
        if cfg is not None:
            return {
                'admission_link_expiry_minutes': max(16, int(cfg.admission_link_expiry_minutes or defaults['admission_link_expiry_minutes'])),
                'fee_escalation_after_minutes': max(1, int(cfg.fee_escalation_after_minutes or defaults['fee_escalation_after_minutes'])),
                'first_remaining_link_expiry_minutes': max(16, int(cfg.first_remaining_link_expiry_minutes or defaults['first_remaining_link_expiry_minutes'])),
                'second_remaining_link_expiry_minutes': max(16, int(cfg.second_remaining_link_expiry_minutes or defaults['second_remaining_link_expiry_minutes'])),
                'remaining_fee_window_days': max(1, int(cfg.remaining_fee_window_days or defaults['remaining_fee_window_days'])),
            }
    except Exception:
        pass
    return defaults


def format_duration_label(minutes: int) -> str:
    """Format a duration in minutes into a clean label ('15 days', '24 hours', '1 hour', '16 minutes')."""
    mins = int(minutes or 0)
    if mins >= 1440 and mins % 1440 == 0:
        days = mins // 1440
        if days == 1:
            return '24 hours'
        return f'{days} days'
    if mins >= 60 and mins % 60 == 0:
        hours = mins // 60
        return '1 hour' if hours == 1 else f'{hours} hours'
    return '1 minute' if mins == 1 else f'{mins} minutes'


def get_installment_plan_status(level_or_course, num_installments):
    """
    Determine initial status for an InstallmentPlan based on level name
    (CSEET, CSExecutive, CS Professional) instead of the deprecated course_type
    on CourseLevel. Also supports legacy course_type strings for backward compat.
    
    Rules:
    - CSEET: pending_approval if >2 installments
    - CSExecutive / CS Professional: pending_approval if >4 installments
    - Otherwise: approved (no approval needed)
    """
    if not level_or_course:
        return 'approved'
    
    val = str(level_or_course).strip().lower().replace(' ', '').replace('_', '').replace('-', '')
    is_cseet = any(x in val for x in ['cseet', 'cse et'])
    
    if is_cseet:
        return 'pending_approval' if num_installments > 2 else 'approved'
    return 'pending_approval' if num_installments > 4 else 'approved'


def normalize_installment_months(value):
    """
    Validate and normalize installment month options (e.g. [2, 4, 6], 2, or "2,4,6")
    into a sorted, deduplicated list of positive integers.
    Raises ValueError on invalid inputs.
    """
    if value is None or value == '' or value == []:
        return []

    if isinstance(value, bool):
        raise ValueError("Installment months must be positive integer(s), e.g. [2, 4, 6].")

    if isinstance(value, int):
        raw_items = [value]
    elif isinstance(value, str):
        raw_items = [part.strip() for part in value.split(',') if part.strip()]
    elif isinstance(value, (list, tuple)):
        raw_items = list(value)
    else:
        raise ValueError("Installment months must be a list of positive integers, e.g. [2, 4, 6].")

    months = []
    for item in raw_items:
        if isinstance(item, bool):
            raise ValueError("Installment months must contain only positive integers.")
        try:
            if isinstance(item, float) and not item.is_integer():
                raise ValueError("Installment months must contain whole numbers.")
            m = int(item)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid installment month value: {item!r}. Must be a positive integer.")
        if m < 1:
            raise ValueError(f"Installment month must be at least 1 (got {m}).")
        if m > 60:
            raise ValueError(f"Installment month cannot exceed 60 (got {m}).")
        if m not in months:
            months.append(m)

    return sorted(months)


def get_fee_structure_icsi_total(fee_structure):
    """
    Compute total ICSI fees configured on a FeeStructure (registration + exam).
    When both `icsi_registration_fees_via_cseet` and `icsi_registration_fees_direct`
    are populated on the same structure, takes the higher value instead of double-counting.
    """
    if not fee_structure:
        return Decimal('0.00')
    zero = Decimal('0.00')
    reg = Decimal(str(getattr(fee_structure, 'icsi_registration_fees', 0) or 0))
    exam = Decimal(str(getattr(fee_structure, 'icsi_exam_fees', 0) or 0))
    via_cseet = Decimal(str(getattr(fee_structure, 'icsi_registration_fees_via_cseet', 0) or 0))
    direct = Decimal(str(getattr(fee_structure, 'icsi_registration_fees_direct', 0) or 0))
    extra_reg = max(via_cseet, direct) if (via_cseet > zero and direct > zero) else (via_cseet + direct)
    return (reg + extra_reg + exam).quantize(Decimal('0.01'))


def calculate_fee_structure_month_plan_amounts(fee_structure, months):
    """
    Calculate Institute installment amounts AND SchoFee course amounts for a given
    `fee_structure` and tenure `months` (N):
      - Institute (no ICSI):
          per_installment = round((institute_base / N) + (institute_base * charge_pct / 100))
          total = per_installment * N
      - SchoFee (includes ICSI fees):
          schofee_base = institute_base + icsi_fees
          per_inst_before_proc = round((schofee_base / N) + (schofee_base * charge_pct / 100))
          processing_fee = round(schofee_base * processing_fee_pct / 100)
          schofee_total = (per_inst_before_proc * N) + processing_fee
          schofee_per_installment = round(schofee_total / N)
    """
    if not isinstance(months, int) or isinstance(months, bool) or months < 1:
        raise ValueError("months must be a positive integer.")

    months_dec = Decimal(months)
    institute_base = max(Decimal('0.00'), Decimal(str(getattr(fee_structure, 'total_amount', 0) or 0))).quantize(Decimal('0.01'))
    icsi_fees = get_fee_structure_icsi_total(fee_structure)

    raw_charge = getattr(fee_structure, 'installment_charge_percent', None)
    charge_pct = (Decimal(str(raw_charge)) if raw_charge is not None else Decimal('1.00')).quantize(Decimal('0.01'))

    raw_proc = getattr(fee_structure, 'schofee_processing_fee_percent', None)
    proc_pct = (Decimal(str(raw_proc)) if raw_proc is not None else Decimal('1.00')).quantize(Decimal('0.01'))

    # Institute installment breakdown (institute fee only)
    inst_per_inst = (
        ((institute_base / months_dec) + (institute_base * charge_pct / Decimal('100')))
        .quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        .quantize(Decimal('0.01'))
    )
    inst_total = (inst_per_inst * months_dec).quantize(Decimal('0.01'))

    # SchoFee breakdown (base includes ICSI fees + charge_pct per installment on base + proc_pct overall on base)
    schofee_base = (institute_base + icsi_fees).quantize(Decimal('0.01'))
    schofee_per_inst_before_proc = (
        ((schofee_base / months_dec) + (schofee_base * charge_pct / Decimal('100')))
        .quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        .quantize(Decimal('0.01'))
    )
    schofee_proc_amt = (
        (schofee_base * proc_pct / Decimal('100'))
        .quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        .quantize(Decimal('0.01'))
    )
    schofee_total = ((schofee_per_inst_before_proc * months_dec) + schofee_proc_amt).quantize(Decimal('0.01'))
    schofee_per_inst = (
        (schofee_total / months_dec)
        .quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        .quantize(Decimal('0.01'))
    )

    base_name = (getattr(fee_structure, 'name', '') or 'FEE').strip()
    sub_name = f"{base_name}_{months}M"
    # Course code safe for external SchoFee API (alphanumeric + underscore, <= 100 chars)
    clean_code = ''.join(ch if ch.isalnum() or ch == '_' else '_' for ch in sub_name.upper()).strip('_')
    course_code = clean_code[:100]

    return {
        'months': months,
        'name': sub_name[:240],
        'course_code': course_code,
        'institute_base_amount': institute_base,
        'installment_charge_percent': charge_pct,
        'institute_per_installment_amount': inst_per_inst,
        'institute_total_amount': inst_total,
        'icsi_fees_amount': icsi_fees,
        'schofee_base_amount': schofee_base,
        'schofee_processing_fee_percent': proc_pct,
        'schofee_processing_fee_amount': schofee_proc_amt,
        'schofee_per_installment_amount': schofee_per_inst,
        'schofee_total_amount': schofee_total,
    }


def sync_fee_structure_month_plans(fee_structure):
    """
    Create or update one `FeeStructureMonthPlan` sub-structure for each month
    configured in `fee_structure.installment_months`.
    Removes unsynced plans for deselected months and deactivates already-synced ones.
    Returns the list of active `FeeStructureMonthPlan` instances ordered by `months`.
    """
    if not fee_structure or not getattr(fee_structure, 'pk', None):
        return []

    months_list = normalize_installment_months(getattr(fee_structure, 'installment_months', None))
    months_set = set(months_list)

    # Remove unsynced plans and deactivate synced plans that are no longer selected
    removed_qs = FeeStructureMonthPlan.objects.filter(fee_structure=fee_structure).exclude(months__in=months_set)
    for old_plan in removed_qs:
        if old_plan.schofee_course_id:
            if old_plan.is_active:
                old_plan.is_active = False
                old_plan.save(update_fields=['is_active', 'updated_at'])
        else:
            old_plan.delete()

    active_plans = []
    for m in months_list:
        calc = calculate_fee_structure_month_plan_amounts(fee_structure, m)
        existing = FeeStructureMonthPlan.objects.filter(fee_structure=fee_structure, months=m).first()
        if existing is None:
            plan = FeeStructureMonthPlan.objects.create(
                fee_structure=fee_structure,
                months=m,
                name=calc['name'],
                course_code=calc['course_code'],
                institute_base_amount=calc['institute_base_amount'],
                installment_charge_percent=calc['installment_charge_percent'],
                institute_per_installment_amount=calc['institute_per_installment_amount'],
                institute_total_amount=calc['institute_total_amount'],
                icsi_fees_amount=calc['icsi_fees_amount'],
                schofee_base_amount=calc['schofee_base_amount'],
                schofee_processing_fee_percent=calc['schofee_processing_fee_percent'],
                schofee_processing_fee_amount=calc['schofee_processing_fee_amount'],
                schofee_per_installment_amount=calc['schofee_per_installment_amount'],
                schofee_total_amount=calc['schofee_total_amount'],
                is_active=True,
            )
        else:
            amount_changed = existing.schofee_total_amount != calc['schofee_total_amount']
            existing.name = calc['name']
            existing.course_code = calc['course_code']
            existing.institute_base_amount = calc['institute_base_amount']
            existing.installment_charge_percent = calc['installment_charge_percent']
            existing.institute_per_installment_amount = calc['institute_per_installment_amount']
            existing.institute_total_amount = calc['institute_total_amount']
            existing.icsi_fees_amount = calc['icsi_fees_amount']
            existing.schofee_base_amount = calc['schofee_base_amount']
            existing.schofee_processing_fee_percent = calc['schofee_processing_fee_percent']
            existing.schofee_processing_fee_amount = calc['schofee_processing_fee_amount']
            existing.schofee_per_installment_amount = calc['schofee_per_installment_amount']
            existing.schofee_total_amount = calc['schofee_total_amount']
            existing.is_active = True
            if amount_changed and not existing.schofee_course_id:
                existing.schofee_sync_status = 'pending'
                existing.schofee_sync_error = ''
            existing.save()
            plan = existing
        active_plans.append(plan)

    return active_plans


def get_student_fee_paid_token_amount(student_fee):
    """
    Return the net verified institute payment (admission token / prior paid amount)
    already recorded for `student_fee`.
    """
    if not student_fee:
        return Decimal('0.00')

    paid_sum = Payment.objects.filter(
        student_fee=student_fee,
        fee_type='institute',
        status__in=FINAL_APPROVED_PAYMENT_STATUSES,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    refund_sum = Refund.objects.filter(
        payment__student_fee=student_fee,
        payment__fee_type='institute',
        status='completed',
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    net_paid = max(Decimal('0.00'), Decimal(str(paid_sum)) - Decimal(str(refund_sum)))
    if net_paid > Decimal('0.00'):
        return net_paid.quantize(Decimal('0.01'))

    fallback_paid = Decimal(str(getattr(student_fee, 'amount_paid', 0) or 0))
    return max(Decimal('0.00'), fallback_paid).quantize(Decimal('0.01'))


def calculate_month_based_installment_schedule(
    student_fee,
    installment_months,
    base_date=None,
    charge_percent=None,
    token_paid=None,
):
    """
    Calculate a month-based institute installment schedule for `student_fee`:
      1. Divide net institute fee (`total_amount - discount`) by `installment_months`.
      2. Add `charge_percent` (default FeeStructure.installment_charge_percent or 1.00%)
         of `base_amount` (`total_amount - discount`) to EACH installment.
      3. Round any decimal per-installment amount to the nearest whole rupee (ROUND_HALF_UP).
      4. Compute `total_amount_after_installment = per_installment_amount * installment_months`.
      5. Deduct `token_paid` from the 1st installment, automatically carrying over any excess
         token amount into the 2nd (and subsequent) installments.
      6. Space due dates every 30 days from `base_date` (+30, +60, ..., +30*N).
    """
    if not isinstance(installment_months, int) or isinstance(installment_months, bool) or installment_months < 1:
        raise ValueError("installment_months must be a positive integer.")

    fee_structure = getattr(student_fee, 'fee_structure', None)
    if charge_percent is None:
        raw_charge = getattr(fee_structure, 'installment_charge_percent', None)
        charge_pct = Decimal(str(raw_charge)) if raw_charge is not None else Decimal('1.00')
    else:
        charge_pct = Decimal(str(charge_percent))
    if charge_pct < Decimal('0'):
        raise ValueError("charge_percent cannot be negative.")
    charge_pct = charge_pct.quantize(Decimal('0.01'))

    total_fee = Decimal(str(getattr(student_fee, 'total_amount', 0) or 0))
    discount = Decimal(str(getattr(student_fee, 'discount', 0) or 0))
    base_amount = max(Decimal('0.00'), total_fee - discount).quantize(Decimal('0.01'))

    if token_paid is None:
        paid_token = get_student_fee_paid_token_amount(student_fee)
    else:
        paid_token = max(Decimal('0.00'), Decimal(str(token_paid))).quantize(Decimal('0.01'))

    months_dec = Decimal(installment_months)
    raw_per_installment = base_amount / months_dec
    per_installment_charge = base_amount * (charge_pct / Decimal('100'))
    per_installment_amount = (
        (raw_per_installment + per_installment_charge)
        .quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        .quantize(Decimal('0.01'))
    )
    total_amount_after_installment = (per_installment_amount * months_dec).quantize(Decimal('0.01'))

    start_date = base_date or timezone.now().date()
    remaining_token = min(paid_token, total_amount_after_installment)
    total_token_deducted = Decimal('0.00')
    items = []

    for idx in range(1, installment_months + 1):
        deduct = min(per_installment_amount, remaining_token).quantize(Decimal('0.01'))
        payable_amount = (per_installment_amount - deduct).quantize(Decimal('0.01'))
        remaining_token = (remaining_token - deduct).quantize(Decimal('0.01'))
        total_token_deducted = (total_token_deducted + deduct).quantize(Decimal('0.01'))

        items.append({
            'installment_number': idx,
            'original_amount': per_installment_amount,
            'token_deducted': deduct,
            'amount': payable_amount,
            'due_date': start_date + timedelta(days=30 * idx),
            'is_paid': payable_amount == Decimal('0.00'),
        })

    return {
        'installment_months': installment_months,
        'charge_percentage': charge_pct,
        'base_amount': base_amount,
        'per_installment_amount': per_installment_amount,
        'token_deducted': total_token_deducted.quantize(Decimal('0.01')),
        'total_amount_after_installment': total_amount_after_installment,
        'items': items,
    }


def create_installment_plan_from_fee_structure(
    student_fee,
    installment_months=None,
    created_by=None,
    base_date=None,
    fallback_lumpsum=True,
    lumpsum_due_date=None,
):
    """
    Create an InstallmentPlan + InstallmentItems for `student_fee` using the linked
    FeeStructure's `installment_months` configuration (e.g. [2, 4, 6]) and
    `installment_charge_percent` (default 1%).

    - Month-based institute installment plans ALWAYS start in `pending_approval`
      so they must be approved by Super Admin.
    - If no month option is configured and `fallback_lumpsum=True`, creates a single
      lumpsum placeholder InstallmentItem for `student_fee.total_amount`.
    """
    fee_structure = getattr(student_fee, 'fee_structure', None)
    allowed_months = normalize_installment_months(
        getattr(fee_structure, 'installment_months', None) if fee_structure else []
    )

    chosen_months = installment_months
    if chosen_months is None and allowed_months:
        chosen_months = allowed_months[0]

    if chosen_months:
        schedule = calculate_month_based_installment_schedule(
            student_fee=student_fee,
            installment_months=int(chosen_months),
            base_date=base_date,
        )
        now_ts = timezone.now()
        plan = InstallmentPlan.objects.create(
            student_fee=student_fee,
            installment_months=schedule['installment_months'],
            charge_percentage=schedule['charge_percentage'],
            base_amount=schedule['base_amount'],
            per_installment_amount=schedule['per_installment_amount'],
            token_deducted=schedule['token_deducted'],
            total_amount_after_installment=schedule['total_amount_after_installment'],
            created_by=created_by,
            status='pending_approval',
        )
        created_items = [
            InstallmentItem.objects.create(
                plan=plan,
                original_amount=item['original_amount'],
                token_deducted=item['token_deducted'],
                amount=item['amount'],
                due_date=item['due_date'],
                is_paid=item['is_paid'],
                paid_at=now_ts if item['is_paid'] else None,
            )
            for item in schedule['items']
        ]
        return plan, created_items

    if not fallback_lumpsum:
        return None, []

    due_date = lumpsum_due_date or student_fee.due_date or (
        (base_date or timezone.now().date()) + timedelta(days=30)
    )
    level_name = (
        getattr(getattr(fee_structure, 'level', None), 'name', '')
        or getattr(getattr(fee_structure, 'course', None), 'name', '')
        or ''
    )
    if not level_name and getattr(student_fee, 'student', None):
        level_name = getattr(student_fee.student, 'course', '') or ''

    plan_status = get_installment_plan_status(level_name, 1)
    approved_at = timezone.now() if plan_status == 'approved' else None

    plan = InstallmentPlan.objects.create(
        student_fee=student_fee,
        created_by=created_by,
        status=plan_status,
        approved_at=approved_at,
    )
    created_items = [
        InstallmentItem.objects.create(
            plan=plan,
            original_amount=student_fee.total_amount,
            token_deducted=Decimal('0.00'),
            amount=student_fee.total_amount,
            due_date=due_date,
            is_paid=False,
        )
    ]
    return plan, created_items


def select_bank_accounts_for_payment(
    amount,
    limit=None,
    require_razorpay_linked_account=False,
    require_razorpay_account_key=False,
    auto_reset_if_exhausted=False,
):
    """Return a shuffled list of active BankAccount objects that either have no limit
    enabled (has_limit=False / max_payment_amount is None) or whose max_payment_amount
    is greater than or equal to the total payments received in the current cycle
    plus the given amount.

    Args:
        amount (Decimal): The payment amount to compare against thresholds.
        limit (int, optional): Maximum number of accounts to return. If None, returns all.
        require_razorpay_linked_account (bool): Only include accounts configured for
            Razorpay Route transfers (acc_...).
        require_razorpay_account_key (bool): Only include accounts mapped to a configured
            multi-account Razorpay key in settings.RAZORPAY_ACCOUNTS.
        auto_reset_if_exhausted (bool): When True and no eligible account is available,
            automatically reset exhausted limited accounts for a new cycle and re-evaluate.
    Returns:
        list[BankAccount]: Shuffled list of eligible bank accounts.
    """
    from django.db import transaction

    def _query_pool():
        qs = BankAccount.objects.filter(is_active=True)
        if require_razorpay_linked_account:
            qs = qs.filter(razorpay_account_id__startswith='acc_')
        accounts = list(qs)
        if require_razorpay_account_key:
            from .razorpay_service import get_configured_razorpay_accounts
            configured_keys = set(get_configured_razorpay_accounts().keys())
            accounts = [
                acc for acc in accounts
                if (acc.razorpay_account_key or '').strip().lower() in configured_keys
            ]
        return accounts

    pool = _query_pool()
    eligible_accounts = [acc for acc in pool if acc.is_under_threshold(amount)]

    if not eligible_accounts and auto_reset_if_exhausted and pool:
        with transaction.atomic():
            # First try exact exhaustion reset
            reset_done = BankAccount.reset_all_limited_accounts_if_exhausted()
            if not reset_done:
                # If all limited accounts in this pool have some usage and none can fit
                # `amount`, start a fresh cycle when at least one account's full limit can fit `amount`.
                pool_limited_ids = [
                    acc.id for acc in pool
                    if acc.has_limit and acc.max_payment_amount is not None
                ]
                if pool_limited_ids:
                    locked_limited = list(
                        BankAccount.objects.select_for_update().filter(
                            id__in=pool_limited_ids,
                            is_active=True,
                            has_limit=True,
                            max_payment_amount__isnull=False,
                        )
                    )
                    any_used = any(Decimal(str(acc.credited_amount or 0)) > Decimal('0') for acc in locked_limited)
                    can_fit_after_reset = any(
                        Decimal(str(acc.max_payment_amount)) >= Decimal(str(amount))
                        for acc in locked_limited
                    )
                    if locked_limited and any_used and can_fit_after_reset:
                        now = timezone.now()
                        for acc in locked_limited:
                            acc.credited_amount = Decimal('0.00')
                            acc.remaining_capacity = acc.max_payment_amount
                            acc.last_reset_at = now
                            acc.save(update_fields=['credited_amount', 'remaining_capacity', 'last_reset_at'])
                        reset_done = True
            if reset_done:
                pool = _query_pool()
                eligible_accounts = [acc for acc in pool if acc.is_under_threshold(amount)]

    random.shuffle(eligible_accounts)
    if limit is not None:
        return eligible_accounts[:limit]
    return eligible_accounts


def select_razorpay_bank_account(amount):
    """
    Pick a random eligible BankAccount for a new Razorpay payment link (for both
    Admission and StudentFee flows) with automatic cycle reset when all limited
    accounts reach their limit.

    - If any active BankAccount has a `razorpay_account_key` matching a configured
      account in `settings.RAZORPAY_ACCOUNTS`, rotates exclusively among those
      configured multi-account BankAccounts.
    - Otherwise falls back to regular active eligible BankAccounts using the default
      Razorpay credentials (`account_key=None`).

    Returns:
        tuple[BankAccount | None, str | None]: (selected_bank_account, razorpay_account_key)
    """
    from .razorpay_service import get_configured_razorpay_accounts

    configured_keys = set(get_configured_razorpay_accounts().keys())
    has_multi_accounts = bool(configured_keys) and any(
        (acc.razorpay_account_key or '').strip().lower() in configured_keys
        for acc in BankAccount.objects.filter(is_active=True).only('id', 'razorpay_account_key')
    )

    if has_multi_accounts:
        eligible = select_bank_accounts_for_payment(
            amount,
            require_razorpay_account_key=True,
            auto_reset_if_exhausted=True,
        )
        if eligible:
            chosen = eligible[0]
            return chosen, (chosen.razorpay_account_key or '').strip().lower() or None
        return None, None

    eligible = select_bank_accounts_for_payment(
        amount,
        auto_reset_if_exhausted=True,
    )
    if eligible:
        chosen = eligible[0]
        return chosen, (chosen.razorpay_account_key or '').strip().lower() or None
    return None, None


def is_sc_st_category(category):
    """Returns True if the admission/student category is SC/ST (eligible for 50% ICSI fee concession)."""
    if not category:
        return False
    c = str(category).strip().lower().replace('/', '_').replace('-', '_').replace(' ', '_')
    return c in ('sc_st', 'sc', 'st', 'scst')


def get_icsi_fee_components(fee_structure, admission=None):
    """
    Returns a dict of applicable ICSI fee components for a fee_structure + optional admission.
    - When `admission` is provided and `admission.icsi_fees_payment` is NOT pay-through-institute,
      all amounts are Decimal('0').
    - When `admission.category` is SC/ST ('sc_st'), a 50% concession is applied to the ICSI fees
      (both registration and exam fees).
    """
    zero = Decimal('0')
    empty = {
        'icsi_registration_fees': zero,
        'icsi_exam_fees': zero,
        'total': zero,
        'base_icsi_registration_fees': zero,
        'base_icsi_exam_fees': zero,
        'base_total': zero,
        'discount_percent': zero,
        'is_sc_st_concession': False,
    }
    if not fee_structure:
        return empty

    if admission is not None:
        from onboarding.utils import is_icsi_pay_through_institute
        if not is_icsi_pay_through_institute(getattr(admission, 'icsi_fees_payment', None)):
            return empty

    reg = Decimal(str(getattr(fee_structure, 'icsi_registration_fees', 0) or 0))
    exam = Decimal(str(getattr(fee_structure, 'icsi_exam_fees', 0) or 0))
    via_cseet = Decimal(str(getattr(fee_structure, 'icsi_registration_fees_via_cseet', 0) or 0))
    direct = Decimal(str(getattr(fee_structure, 'icsi_registration_fees_direct', 0) or 0))

    if via_cseet > zero and direct > zero and admission is not None:
        qual = str(getattr(admission, 'qualification', '') or '').strip().lower()
        if getattr(admission, 'cseet_percentage', None) is not None or 'cseet' in qual:
            extra_reg = via_cseet
        elif 'grad' in qual or getattr(admission, 'grad_university', ''):
            extra_reg = direct
        else:
            extra_reg = via_cseet
    else:
        extra_reg = via_cseet + direct

    base_reg = (reg + extra_reg).quantize(Decimal('0.01'))
    base_exam = exam.quantize(Decimal('0.01'))
    base_total = (base_reg + base_exam).quantize(Decimal('0.01'))

    sc_st = is_sc_st_category(getattr(admission, 'category', None)) if admission is not None else False
    if sc_st and base_total > zero:
        final_reg = (base_reg * Decimal('0.50')).quantize(Decimal('0.01'))
        final_exam = (base_exam * Decimal('0.50')).quantize(Decimal('0.01'))
        final_total = (base_total * Decimal('0.50')).quantize(Decimal('0.01'))
        discount_percent = Decimal('50')
    else:
        final_reg = base_reg
        final_exam = base_exam
        final_total = base_total
        discount_percent = zero

    return {
        'icsi_registration_fees': final_reg,
        'icsi_exam_fees': final_exam,
        'total': final_total,
        'base_icsi_registration_fees': base_reg,
        'base_icsi_exam_fees': base_exam,
        'base_total': base_total,
        'discount_percent': discount_percent,
        'is_sc_st_concession': bool(sc_st and base_total > zero),
    }


def get_applicable_icsi_fee(fee_structure, admission=None):
    """Returns total applicable ICSI fee (Decimal) when payable through institute, else Decimal('0')."""
    return get_icsi_fee_components(fee_structure, admission=admission)['total']


def compute_icsi_fee_status(total_amount, paid_amount, pending_statuses=None):
    """
    Compute display status for ICSI fees:
      - 'not_applicable' if total_amount <= 0
      - 'paid' if paid_amount >= total_amount
      - 'received' / 'approval_pending' if an active cash payment is in progress (when pending_statuses passed)
      - 'partial' if 0 < paid_amount < total_amount
      - 'pending' otherwise
    """
    total = Decimal(str(total_amount or 0))
    paid = Decimal(str(paid_amount or 0))
    if total <= Decimal('0'):
        return 'not_applicable'
    if paid >= total:
        return 'paid'
    if pending_statuses:
        if 'received' in pending_statuses:
            return 'received'
        if any(s in pending_statuses for s in ('approval_pending', 'level_1_approved')):
            return 'approval_pending'
    if paid > Decimal('0'):
        return 'partial'
    return 'pending'


def get_student_fee_token_paid_at(student_fee):
    """
    Resolve the timestamp when the student's initial token/enrollment payment occurred.
    The 24-hour fee window starts from this timestamp.
    """
    if not student_fee:
        return None
    if getattr(student_fee, 'token_paid_at', None):
        return student_fee.token_paid_at

    first_approved = Payment.objects.filter(
        student_fee=student_fee,
        fee_type='institute',
        status__in=FINAL_APPROVED_PAYMENT_STATUSES,
    ).order_by('created_at').first()
    if first_approved:
        return first_approved.verified_at or first_approved.created_at

    student = getattr(student_fee, 'student', None)
    if student is not None:
        enrolled_at = getattr(student, 'enrolled_at', None)
        if enrolled_at:
            return enrolled_at

    return getattr(student_fee, 'created_at', None)


def send_fee_escalated_after_24h_whatsapp(
    *,
    student=None,
    admission=None,
    previous_total=None,
    new_total=None,
    remaining_amount=None,
) -> bool:
    """
    Notify the student via WhatsApp whenever their institute fee escalates after the
    24-hour post-token window (applies uniformly to all payment modes: Online, Cash, Cheque).

    Uses Meta WhatsApp template: `student_fee_increased_after_24h` (language: `en`)
    Body variables:
      {{1}} -> Student full name
      {{2}} -> Previous total fee (formatted, e.g. "50,000")
      {{3}} -> New increased total fee (formatted, e.g. "53,000")
      {{4}} -> Updated remaining fee payable (formatted, e.g. "43,000")
    """
    phone = None
    name = 'Student'
    if student is not None:
        name = (
            getattr(student, 'full_name', None)
            or f"{getattr(student, 'first_name', '')} {getattr(student, 'surname', '')}".strip()
            or 'Student'
        )
        phone = (
            getattr(student, 'phone_student', None)
            or getattr(student, 'phone', None)
            or (getattr(student.user, 'phone', None) if getattr(student, 'user', None) else None)
        )
    if admission is not None:
        if name == 'Student':
            name = (
                f"{getattr(admission, 'first_name', '')} {getattr(admission, 'surname', '')}".strip()
                or 'Student'
            )
        if not phone:
            phone = getattr(admission, 'phone_student', None)

    if not phone:
        logger.warning("[24h Fee Escalation WA] No student phone number available; skipping WhatsApp alert.")
        return False

    prev_num = f"{float(previous_total):,.0f}" if previous_total is not None else "0"
    new_num = f"{float(new_total):,.0f}" if new_total is not None else "0"
    rem_num = f"{float(remaining_amount):,.0f}" if remaining_amount is not None else "0"
    org_name = "Insight Institute of Professional Studies"

    body = (
        f"Dear {name},\n\n"
        f"Since your remaining course fee was not paid within 24 hours of your token payment, "
        f"your total fee has been updated from ₹{prev_num} to ₹{new_num}.\n\n"
        f"Your updated remaining fee is ₹{rem_num}. Please log in to your student portal (My Fees) "
        f"to complete your fee payment.\n\n"
        f"Best Regards,\n{org_name}"
    )

    try:
        from chat.notifications import send_whatsapp_with_fallback
        send_whatsapp_with_fallback(
            to=phone,
            template_name="student_fee_increased_after_24h",
            language_code="en",
            components=[
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": str(name)},
                        {"type": "text", "text": str(prev_num)},
                        {"type": "text", "text": str(new_num)},
                        {"type": "text", "text": str(rem_num)},
                    ],
                }
            ],
            fallback_body=body,
        )
        logger.info(
            f"[24h Fee Escalation WA] Sent template 'student_fee_increased_after_24h' to {phone} "
            f"(prev=₹{prev_num}, new=₹{new_num}, remaining=₹{rem_num})."
        )
        return True
    except Exception as exc:
        logger.error(f"[24h Fee Escalation WA] Failed to send WhatsApp to {phone}: {exc}")
        return False


def sync_student_fee_after_24_hours(student_fee, now=None, notify_whatsapp: bool = True):
    """
    Idempotent 24-hour fee escalation helper (applies uniformly to Online, Cash & Cheque):
    - If an enrolled student paid a token (amount_paid > 0, amount_due > 0) and 24 hours have
      elapsed since `token_paid_at` without paying the remaining fee, escalates
      `student_fee.total_amount` to `fee_structure.after_24_hours_till_15_days_amount`
      (e.g. 50,000 -> 53,000, making remaining fee 43,000 instead of 40,000).
    - Respects pending Cash/Cheque proofs submitted BEFORE the 24-hour cutoff: does not
      escalate while a covering payment submitted in time is awaiting approval (escalates
      automatically if that payment is later rejected or bounced).
    Returns True if escalation was applied in this call, else False.
    """
    if not student_fee or getattr(student_fee, 'after_24h_fee_applied', False):
        return False

    if getattr(student_fee, 'total_fees_after_installment', None) is not None:
        return False

    fs = getattr(student_fee, 'fee_structure', None)
    if not fs:
        return False

    raw_after_24h = getattr(fs, 'after_24_hours_till_15_days_amount', None)
    if raw_after_24h is None:
        return False
    after_24h_amount = Decimal(str(raw_after_24h))
    if after_24h_amount <= Decimal(str(student_fee.total_amount or 0)):
        return False

    amount_paid = Decimal(str(student_fee.amount_paid or 0))
    amount_due = Decimal(str(student_fee.amount_due or 0))
    if amount_paid <= Decimal('0') or amount_due <= Decimal('0'):
        return False

    now_ts = now or timezone.now()
    token_paid_at = get_student_fee_token_paid_at(student_fee)
    if not token_paid_at:
        return False

    if not student_fee.token_paid_at:
        StudentFee.objects.filter(pk=student_fee.pk, token_paid_at__isnull=True).update(
            token_paid_at=token_paid_at
        )
        student_fee.token_paid_at = token_paid_at

    timing = get_fee_timing_config()
    deadline_24h = token_paid_at + timedelta(minutes=timing['fee_escalation_after_minutes'])
    if now_ts < deadline_24h:
        return False

    # Do not escalate if a covering Cash/Cheque payment proof was submitted BEFORE the 24h deadline
    pending_before_deadline = Payment.objects.filter(
        student_fee=student_fee,
        fee_type='institute',
        status__in=PENDING_PAYMENT_STATUSES,
        created_at__lte=deadline_24h,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
    if Decimal(str(pending_before_deadline)) >= amount_due - Decimal('0.01'):
        return False

    with transaction.atomic():
        sf = StudentFee.objects.select_for_update().select_related(
            'fee_structure', 'student', 'student__admission'
        ).get(pk=student_fee.pk)
        if sf.after_24h_fee_applied:
            student_fee.total_amount = sf.total_amount
            student_fee.original_total_amount = sf.original_total_amount
            student_fee.after_24h_fee_applied = True
            student_fee.after_24h_fee_applied_at = sf.after_24h_fee_applied_at
            return False

        sf_due = Decimal(str(sf.amount_due or 0))
        if Decimal(str(sf.amount_paid or 0)) <= Decimal('0') or sf_due <= Decimal('0'):
            return False
        if after_24h_amount <= Decimal(str(sf.total_amount or 0)):
            return False

        orig_total = sf.total_amount
        sf.original_total_amount = orig_total
        sf.total_amount = after_24h_amount
        sf.after_24h_fee_applied = True
        sf.after_24h_fee_applied_at = now_ts
        if not sf.token_paid_at:
            sf.token_paid_at = token_paid_at
        sf.save(update_fields=[
            'original_total_amount', 'total_amount',
            'after_24h_fee_applied', 'after_24h_fee_applied_at',
            'token_paid_at', 'updated_at',
        ])

        # Keep auto-created single-item default lumpsum InstallmentItem in sync
        for plan in InstallmentPlan.objects.filter(student_fee=sf).prefetch_related('items'):
            items = list(plan.items.all())
            if len(items) == 1 and not items[0].is_paid and abs(Decimal(str(items[0].amount)) - Decimal(str(orig_total))) <= Decimal('0.01'):
                items[0].amount = after_24h_amount
                items[0].save(update_fields=['amount'])

        new_due = max(Decimal('0'), sf.total_amount - sf.discount - sf.amount_paid)
        admission = getattr(getattr(sf, 'student', None), 'admission', None)
        if admission is not None:
            try:
                admission.add_payment_history_entry('fee_escalated_after_24h', {
                    'fee_type': 'institute',
                    'fee_type_display': 'Institute Fee',
                    'previous_total_fees': float(orig_total),
                    'new_total_fees': float(sf.total_amount),
                    'paid_amount': float(sf.amount_paid),
                    'remaining_fees': float(new_due),
                    'status': 'fee_updated',
                    'date': now_ts.date().isoformat(),
                    'note': (
                        f"24-hour window after token payment expired. Total fee updated from "
                        f"₹{float(orig_total):,.0f} to ₹{float(sf.total_amount):,.0f} "
                        f"(remaining fee: ₹{float(new_due):,.0f})."
                    ),
                })
            except Exception as exc:
                logger.error(f"Failed to log 24h fee escalation history for admission {admission.id}: {exc}")

        # Sync in-memory instance for callers
        student_fee.original_total_amount = sf.original_total_amount
        student_fee.total_amount = sf.total_amount
        student_fee.after_24h_fee_applied = sf.after_24h_fee_applied
        student_fee.after_24h_fee_applied_at = sf.after_24h_fee_applied_at
        student_fee.token_paid_at = sf.token_paid_at

        logger.info(
            f"[24h Fee Escalation] StudentFee {sf.id} escalated from ₹{orig_total} to "
            f"₹{sf.total_amount} (paid=₹{sf.amount_paid}, remaining=₹{new_due})."
        )

    if notify_whatsapp:
        try:
            send_fee_escalated_after_24h_whatsapp(
                student=sf.student,
                admission=admission,
                previous_total=orig_total,
                new_total=sf.total_amount,
                remaining_amount=new_due,
            )
        except Exception as wa_exc:
            logger.error(f"[24h Fee Escalation] WhatsApp notification error for StudentFee {sf.id}: {wa_exc}")

    return True


def get_remaining_fee_link_expiry(student_fee, now=None):
    """
    Compute Razorpay `expire_by` for a remaining-fee payment link (`SF_...`):
    - First calls `sync_student_fee_after_24_hours(student_fee, now=now)`.
    - If after 24-hour fee tier is active (`after_24h_fee_applied=True`):
      link expires in **15 days** from link generation.
    - If within the initial 24-hour window after token payment:
      link expires at `token_paid_at + 24 hours` (min 20 minutes from now for Razorpay API safety).
    """
    now_ts = now or timezone.now()
    sync_student_fee_after_24_hours(student_fee, now=now_ts)

    timing = get_fee_timing_config()
    if getattr(student_fee, 'after_24h_fee_applied', False):
        second_mins = timing['second_remaining_link_expiry_minutes']
        expires_at = now_ts + timedelta(minutes=second_mins)
        return {
            'expire_by': int(expires_at.timestamp()),
            'expires_at': expires_at,
            'expiry_label': format_duration_label(second_mins),
            'fee_tier': 'after_24h',
        }

    first_mins = timing['first_remaining_link_expiry_minutes']
    esc_mins = timing['fee_escalation_after_minutes']
    token_paid_at = get_student_fee_token_paid_at(student_fee) or now_ts
    deadline_24h = token_paid_at + timedelta(minutes=esc_mins)
    min_safe = now_ts + timedelta(minutes=16)
    if deadline_24h > min_safe and first_mins >= esc_mins:
        expires_at = deadline_24h
    else:
        expires_at = now_ts + timedelta(minutes=first_mins)
    return {
        'expire_by': int(expires_at.timestamp()),
        'expires_at': expires_at,
        'expiry_label': format_duration_label(first_mins),
        'fee_tier': 'within_24h',
    }


def update_student_fee_status(student_fee_id):
    """
    Recalculates amount_paid/status (institute fees) and icsi_amount_paid/icsi_status (ICSI fees)
    for a StudentFee based on all verified/approved payments and completed refunds.
    Institute and ICSI fees are tracked completely separately.
    """
    if not student_fee_id:
        return None
    try:
        student_fee = StudentFee.objects.select_related(
            'fee_structure', 'student', 'student__admission'
        ).get(id=student_fee_id)
    except StudentFee.DoesNotExist:
        logger.warning(f"StudentFee {student_fee_id} not found during status update.")
        return None

    # ── 1. Institute Fees (exclude ICSI payments) ─────────────────────────
    paid_sum = Payment.objects.filter(
        student_fee=student_fee,
        fee_type='institute',
        status__in=FINAL_APPROVED_PAYMENT_STATUSES,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    # Subtract completed refunds on institute payments
    refund_sum = Refund.objects.filter(
        payment__student_fee=student_fee,
        payment__fee_type='institute',
        status='completed',
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    net_paid = paid_sum - refund_sum
    student_fee.amount_paid = net_paid

    # Sync every installment item (per-item payment sums drive is_paid flags).
    for item in InstallmentItem.objects.filter(
        plan__student_fee=student_fee
    ).select_related('plan').order_by('due_date', 'id'):
        mark_installment_paid(item.id)

    # Determine StudentFee institute status (matches summary: paid/partial/overdue/approval_pending)
    amount_due = student_fee.total_amount - student_fee.discount - net_paid
    if amount_due <= 0:
        student_fee.status = 'paid'
    elif net_paid > 0:
        student_fee.status = 'partial'
    else:
        if (student_fee.due_date and student_fee.due_date < timezone.now().date()):
            student_fee.status = 'overdue'
        else:
            student_fee.status = 'approval_pending'

    # ── 2. ICSI Fees (separate from institute fees) ───────────────────────
    admission = getattr(getattr(student_fee, 'student', None), 'admission', None)
    icsi_total = Decimal(str(student_fee.icsi_total_amount or 0))
    if icsi_total <= Decimal('0') and admission is not None:
        inferred_icsi = get_applicable_icsi_fee(student_fee.fee_structure, admission=admission)
        if inferred_icsi > Decimal('0'):
            student_fee.icsi_total_amount = inferred_icsi
            icsi_total = inferred_icsi

    icsi_paid_sum = Payment.objects.filter(
        student_fee=student_fee,
        fee_type='icsi',
        status__in=FINAL_APPROVED_PAYMENT_STATUSES,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    icsi_refund_sum = Refund.objects.filter(
        payment__student_fee=student_fee,
        payment__fee_type='icsi',
        status='completed',
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    icsi_net_paid = max(Decimal('0'), Decimal(str(icsi_paid_sum)) - Decimal(str(icsi_refund_sum)))
    student_fee.icsi_amount_paid = icsi_net_paid

    if icsi_total <= Decimal('0'):
        student_fee.icsi_status = 'not_applicable'
    elif icsi_net_paid >= icsi_total:
        student_fee.icsi_status = 'paid'
    elif icsi_net_paid > Decimal('0'):
        student_fee.icsi_status = 'partial'
    else:
        student_fee.icsi_status = 'pending'

    update_fields = [
        'amount_paid', 'status',
        'icsi_total_amount', 'icsi_amount_paid', 'icsi_status',
        'updated_at',
    ]
    if not student_fee.token_paid_at and net_paid > Decimal('0') and amount_due > Decimal('0'):
        first_paid = Payment.objects.filter(
            student_fee=student_fee,
            fee_type='institute',
            status__in=FINAL_APPROVED_PAYMENT_STATUSES,
        ).order_by('created_at').first()
        student_fee.token_paid_at = (
            (first_paid.verified_at or first_paid.created_at) if first_paid else timezone.now()
        )
        update_fields.append('token_paid_at')

    student_fee.save(update_fields=update_fields)
    logger.info(
        f"Updated StudentFee {student_fee.id} (status={student_fee.status}, "
        f"paid={net_paid}, due={amount_due}, icsi_status={student_fee.icsi_status}, "
        f"icsi_paid={icsi_net_paid}/{icsi_total})"
    )

    # Trigger Incentive Calculation Engine once full Institute Fee (excluding ICSI) is paid
    if student_fee.status == 'paid' and student_fee.student_id:
        try:
            from incentives.services import calculate_incentives_for_student
            calculate_incentives_for_student(student_fee.student)
        except Exception as inc_exc:
            logger.error(
                f"Incentive calculation failed for student {student_fee.student_id} "
                f"after full institute fee payment: {inc_exc}"
            )

    return student_fee


@transaction.atomic
def mark_installment_paid(installment_item_id):
    """Sync an InstallmentItem's is_paid status based on sum of its verified
    linked Payments. Marks paid (and updates plan to completed if all items paid)
    or unmarks if underpaid (reverts plan from completed). This is called from
    update_student_fee_status(), Payment create/verify flows, and signals.
    """
    item = InstallmentItem.objects.select_related('plan').get(id=installment_item_id)
    paid_sum = Payment.objects.filter(
        installment_item=item,
        fee_type='institute',
        status__in=FINAL_APPROVED_PAYMENT_STATUSES,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    # Ensure Decimal (handles both None/0 from aggregate and SQLite quirks)
    paid = Decimal(str(paid_sum))

    plan = item.plan
    if paid >= item.amount:
        if not item.is_paid:
            item.is_paid = True
            item.paid_at = timezone.now()
            item.save(update_fields=['is_paid', 'paid_at'])
            logger.debug(f"Marked InstallmentItem {item.id} as paid (₹{paid}/{item.amount})")

        # If all items in plan are now paid, complete the plan (only once approved/active)
        if not plan.items.filter(is_paid=False).exists():
            if plan.status in ('approved', 'active'):
                plan.status = 'completed'
                plan.save(update_fields=['status'])
                logger.info(f"Completed InstallmentPlan {plan.id} for StudentFee {plan.student_fee_id}")
    else:
        if item.is_paid:
            item.is_paid = False
            item.paid_at = None
            item.save(update_fields=['is_paid', 'paid_at'])
            logger.debug(f"Unmarked InstallmentItem {item.id} (paid ₹{paid} < ₹{item.amount})")

        # If plan was completed but now not, revert status
        if plan.status == 'completed':
            plan.status = 'approved'
            plan.save(update_fields=['status'])
            logger.info(f"Reverted InstallmentPlan {plan.id} to approved (due to partial payment/refund)")

    return item


def has_overdue_installment(student_id):
    """
    Returns True if the student has any unpaid InstallmentItem that is
    more than 15 days past its due_date (the 'expiry date of installment').
    This is used to block attendance QR check-in.
    """
    today = timezone.now().date()
    # due_date < (today - 15 days) = overdue by more than 15 days
    threshold = today - timedelta(days=15)

    return InstallmentItem.objects.filter(
        plan__student_fee__student_id=student_id,
        is_paid=False,
        due_date__lt=threshold,
        plan__status__in=['approved', 'active'],
    ).exists()


def get_refund_policy(payment, requested_amount=None):
    """Return refund eligibility and the capped amount based on payment age and issued inventory."""
    payment_date = getattr(payment, 'payment_date', None) or getattr(payment, 'created_at', None)
    if payment_date is None:
        return {
            'eligible': False,
            'reason': 'Payment date is unavailable.',
            'max_refundable_amount': Decimal('0'),
            'deduction_percent': Decimal('100'),
        }

    if hasattr(payment_date, 'date'):
        payment_date_val = payment_date.date()
    else:
        payment_date_val = payment_date
        
    age_days = (timezone.now().date() - payment_date_val).days
    cap = Decimal('0')
    deduction_percent = Decimal('100')

    if age_days > 7:
        return {
            'eligible': False,
            'reason': 'Refund not allowed after 7 days from payment date.',
            'max_refundable_amount': cap,
            'deduction_percent': deduction_percent,
        }

    if age_days <= 7:
        deduction_percent = Decimal('10')
        payment_amount = Decimal(str(getattr(payment, 'amount', 0)))
        inventory_cost = Decimal('0')

        try:
            from inventory.models import ItemAllocation
            student_id = getattr(payment, 'student_id', None)
            if student_id:
                allocations = ItemAllocation.objects.filter(student_id=student_id, status='issued')
                for allocation in allocations.select_related('item'):
                    unit_price = getattr(allocation.item, 'unit_price', 0) or 0
                    inventory_cost += Decimal(str(unit_price)) * Decimal(str(getattr(allocation, 'quantity', 0) or 0))
        except Exception:
            inventory_cost = Decimal('0')

        adjusted_payment_amount = max(payment_amount - inventory_cost, Decimal('0'))
        cap = (adjusted_payment_amount * (Decimal('100') - deduction_percent)) / Decimal('100')

    requested = Decimal(str(requested_amount if requested_amount is not None else getattr(payment, 'amount', 0)))
    max_refundable = min(requested, cap)

    return {
        'eligible': True,
        'reason': 'Refund allowed with 10% deduction within 7 days.',
        'max_refundable_amount': max_refundable,
        'deduction_percent': deduction_percent,
    }


def get_recipient_emails(student):
    """
    Returns deduplicated list of email addresses for a student (self, parent, user account).
    Always includes the student's own email, parent email (if set), and the linked
    user account email (login email). Used for receipt and rejection notifications.
    """
    emails = set()
    # Student's own email (direct field on profile)
    if getattr(student, 'email', None):
        emails.add(student.email)
    # Parent's email
    if getattr(student, 'email_parent', None):
        emails.add(student.email_parent)
    # User account email (login email — always include, not just as fallback)
    try:
        if getattr(student, 'user', None) and getattr(student.user, 'email', None):
            emails.add(student.user.email)
    except Exception:
        pass
    return list(filter(None, emails))


def log_pdf_fallback_usage(payment, used_fallback=False, method='weasyprint', size_bytes=0):
    """
    Helper for fallback detection and logging. Called from send_payment_receipt() or
    pdf_services to track WeasyPrint vs Playwright usage (for monitoring complex CSS cases).
    """
    if used_fallback:
        logger.warning(
            f"Playwright fallback USED for payment {getattr(payment, 'id', 'N/A')} "
            f"receipt PDF (size: {size_bytes} bytes)"
        )
    else:
        logger.info(
            f"Receipt PDF generated with {method} for payment {getattr(payment, 'id', 'N/A')} "
            f"(size: {size_bytes} bytes)"
        )
