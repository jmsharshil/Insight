from django.db import transaction
from django.db.models import Q, Sum
from .models import (
    StudentFee, Payment, InstallmentItem, Refund, InstallmentPlan, BankAccount,
    FINAL_APPROVED_PAYMENT_STATUSES, PENDING_PAYMENT_STATUSES,
)
from decimal import Decimal
import logging
import random
from django.utils import timezone
from datetime import timedelta

logger = logging.getLogger(__name__)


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


def get_fee_structure_installment_items(fee_structure, base_date=None):
    """
    Build installment schedule dicts from FeeStructure.installment_1_amount..installment_4_amount.

    - Only non-null positive amounts (> 0) are included, in order (1st -> 4th).
    - Due dates are spaced 30 days apart from `base_date` (default: today):
      +30, +60, +90, +120 days.
    - Returns an empty list if no installment amounts are configured.
    """
    if not fee_structure:
        return []

    start_date = base_date or timezone.now().date()
    fields = (
        'installment_1_amount',
        'installment_2_amount',
        'installment_3_amount',
        'installment_4_amount',
    )
    items = []
    for field_name in fields:
        raw_amount = getattr(fee_structure, field_name, None)
        if raw_amount is None:
            continue
        amount = Decimal(str(raw_amount))
        if amount <= Decimal('0'):
            continue
        idx = len(items) + 1
        items.append({
            'amount': amount,
            'due_date': start_date + timedelta(days=30 * idx),
        })
    return items


def create_installment_plan_from_fee_structure(
    student_fee,
    created_by=None,
    base_date=None,
    fallback_lumpsum=True,
    lumpsum_due_date=None,
):
    """
    Create an InstallmentPlan + InstallmentItems for `student_fee` using the linked
    FeeStructure's installment_1_amount..installment_4_amount when configured.

    - If the FeeStructure defines one or more positive installment amounts, creates
      one InstallmentItem per configured installment (+30, +60, +90, +120 days).
    - Otherwise, if `fallback_lumpsum=True`, creates a single lumpsum InstallmentItem
      for `student_fee.total_amount`.
    - Returns `(plan, created_items)` or `(None, [])` when nothing was created.
    """
    fee_structure = getattr(student_fee, 'fee_structure', None)
    items_data = get_fee_structure_installment_items(fee_structure, base_date=base_date)

    if not items_data:
        if not fallback_lumpsum:
            return None, []
        due_date = lumpsum_due_date or student_fee.due_date or (
            (base_date or timezone.now().date()) + timedelta(days=30)
        )
        items_data = [{
            'amount': student_fee.total_amount,
            'due_date': due_date,
        }]

    level_name = (
        getattr(getattr(fee_structure, 'level', None), 'name', '')
        or getattr(getattr(fee_structure, 'course', None), 'name', '')
        or ''
    )
    if not level_name and getattr(student_fee, 'student', None):
        level_name = getattr(student_fee.student, 'course', '') or ''

    plan_status = get_installment_plan_status(level_name, len(items_data))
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
            amount=item['amount'],
            due_date=item['due_date'],
            is_paid=False,
        )
        for item in items_data
    ]
    return plan, created_items


def select_bank_accounts_for_payment(amount, limit=None, require_razorpay_linked_account=False):
    """Return a shuffled list of active BankAccount objects that either have no limit
    enabled (has_limit=False / max_payment_amount is None) or whose max_payment_amount
    is greater than or equal to the total payments received in the current financial year
    plus the given amount.

    Args:
        amount (Decimal): The payment amount to compare against thresholds.
        limit (int, optional): Maximum number of accounts to return. If None, returns all.
        require_razorpay_linked_account (bool): Only include accounts configured for
            Razorpay Route transfers.
    Returns:
        list[BankAccount]: Shuffled list of eligible bank accounts.
    """
    bank_accounts = BankAccount.objects.filter(is_active=True)
    if require_razorpay_linked_account:
        bank_accounts = bank_accounts.filter(razorpay_account_id__startswith='acc_')
    eligible_accounts = [acc for acc in bank_accounts if acc.is_under_threshold(amount)]
    random.shuffle(eligible_accounts)
    if limit is not None:
        return eligible_accounts[:limit]
    return eligible_accounts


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

    student_fee.save(update_fields=[
        'amount_paid', 'status',
        'icsi_total_amount', 'icsi_amount_paid', 'icsi_status',
        'updated_at',
    ])
    logger.info(
        f"Updated StudentFee {student_fee.id} (status={student_fee.status}, "
        f"paid={net_paid}, due={amount_due}, icsi_status={student_fee.icsi_status}, "
        f"icsi_paid={icsi_net_paid}/{icsi_total})"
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

        # If all items in plan are now paid, complete the plan
        if not plan.items.filter(is_paid=False).exists():
            if plan.status != 'completed':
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
