"""
fees/services.py
Fee auto-creation logic on admission approval (replaces deprecated course_type mapping).
"""
import logging
from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.db import transaction

from .utils import (
    get_installment_plan_status, update_student_fee_status,
    get_recipient_emails, log_pdf_fallback_usage,
    get_applicable_icsi_fee,
)
from .models import (
    StudentFee, InstallmentPlan, InstallmentItem,
    Payment, FeeStructure, FINAL_APPROVED_PAYMENT_STATUSES,
)

logger = logging.getLogger(__name__)


@transaction.atomic
def create_student_fee(student, acting_user=None):
    """
    Called from StudentService.create_from_admission().
    Creates StudentFee, InstallmentPlan + Item(s), and a verified Payment
    if admission had payment data. Uses level.name for status rules.
    """
    if not hasattr(student, 'admission') or not student.admission:
        raise ValidationError("Student must be linked to an Admission.")

    admission = student.admission
    fs = admission.fee_structure

    # Fallback to latest active FeeStructure matching student's course via level name
    if fs is None:
        level_name_map = {
            'cseet': 'CSEET',
            'cs_executive': 'CS Executive',
            'cs_professional': 'CS Professional',
        }
        target_level_name = level_name_map.get(admission.course, admission.course)
        fs = FeeStructure.objects.filter(
            level__name__icontains=target_level_name,
            is_active=True,
        ).order_by('-created_at').first()

        if not fs:
            fs = FeeStructure.objects.filter(
                course__name__icontains=target_level_name,
                is_active=True,
            ).order_by('-created_at').first()

    if fs is None:
        raise ValidationError(
            f"No active FeeStructure found for course '{admission.course}'. "
            "Please create one before enrolling students."
        )

    # Compute separate ICSI fees when student opted to pay ICSI fees through institute
    icsi_total = get_applicable_icsi_fee(fs, admission=admission)

    # Gross institute fee and approved scholarship discount (kept separate on StudentFee
    # so fee breakdown shows both original institute fees and scholarship deduction).
    gross_total = (
        admission.original_total_fees
        if (admission and getattr(admission, 'original_total_fees', None) and admission.original_total_fees > Decimal('0'))
        else fs.total_amount
    )
    approved_scholarship = (
        admission.scholarship_amount
        if (admission and getattr(admission, 'scholarship_amount', None))
        else Decimal('0')
    )
    scholarship_discount = min(
        Decimal(str(gross_total or 0)),
        Decimal(str(approved_scholarship or 0)),
    ).quantize(Decimal('0.01'))
    scholarship_reason = (
        admission.scholarship_discount_reason
        if (admission and scholarship_discount > Decimal('0'))
        else ''
    )

    # Create or get StudentFee
    student_fee, created = StudentFee.objects.get_or_create(
        student=student,
        fee_structure=fs,
        defaults={
            'total_amount': gross_total,
            'discount': scholarship_discount,
            'discount_reason': scholarship_reason,
            'amount_paid': Decimal('0'),
            'status': 'approval_pending',
            'icsi_total_amount': icsi_total,
            'icsi_amount_paid': Decimal('0'),
            'icsi_status': 'pending' if icsi_total > Decimal('0') else 'not_applicable',
            'token_paid_at': timezone.now(),
            'due_date': timezone.now().date() + timezone.timedelta(days=30),
        },
    )

    if not created:
        logger.warning(f"StudentFee already existed for student {student.admission_number}")
        return student_fee

    # Create InstallmentPlan + default 1 item (lumpsum).
    # Do NOT auto-assign FeeStructure installment_1..4_amount plans here;
    # installments are opt-in via POST /api/v1/installments/create/ (e.g. if SchoFee finance is rejected).
    level_name = getattr(fs.level, 'name', '') or getattr(fs.course, 'name', '') or admission.course
    num_items = 1
    plan_status = get_installment_plan_status(level_name, num_items)
    plan = InstallmentPlan.objects.create(
        student_fee=student_fee,
        created_by=acting_user,
        status=plan_status,
    )

    # Create verified Payment if admission has payment info (as in approval flow)
    payment_amount = getattr(admission, 'payment_amount', Decimal('0')) or Decimal('0')
    # For lumpsum default plan, the installment item represents the net payable amount
    # (after deducting any approved scholarship/discount).
    item_amount = max(
        Decimal('0.00'),
        Decimal(str(student_fee.total_amount or 0)) - Decimal(str(student_fee.discount or 0)),
    )

    item = InstallmentItem.objects.create(
        plan=plan,
        amount=item_amount,
        due_date=student_fee.due_date or (timezone.now().date() + timezone.timedelta(days=30)),
        is_paid=False,
    )

    # Link existing active (non-bounced, non-rejected) Payments for this admission.
    # If final-approved payments already exist (e.g. Razorpay online verified), only link
    # those so a stale unsubmitted approval_pending offline attempt is never linked alongside them.
    active_payments = list(
        Payment.objects.filter(admission=admission)
        .exclude(status__in=('bounced', 'rejected'))
        .order_by('created_at')
    )
    final_approved_payments = [
        p for p in active_payments if p.status in FINAL_APPROVED_PAYMENT_STATUSES
    ]
    existing_payments = final_approved_payments if final_approved_payments else active_payments
    if existing_payments:
        has_final_approved = False
        for existing_payment in existing_payments:
            existing_payment.student = student
            existing_payment.student_fee = student_fee
            if not existing_payment.installment_item and getattr(existing_payment, 'fee_type', 'institute') != 'icsi':
                existing_payment.installment_item = item
            existing_payment.save(update_fields=['student', 'student_fee', 'installment_item', 'updated_at'])

            if existing_payment.status in FINAL_APPROVED_PAYMENT_STATUSES:
                has_final_approved = True

        if has_final_approved and plan.status == 'pending_approval':
            plan.status = 'approved'
            plan.approved_by = acting_user
            plan.approved_at = timezone.now()
            plan.save(update_fields=['status', 'approved_by', 'approved_at'])

        for existing_payment in existing_payments:
            if existing_payment.status in FINAL_APPROVED_PAYMENT_STATUSES:
                payment_doc = getattr(existing_payment, 'payment_document', None)
                has_doc = bool(
                    payment_doc
                    and getattr(payment_doc, 'name', None)
                    and isinstance(payment_doc.name, str)
                    and payment_doc.name.strip()
                )
                if not has_doc:
                    try:
                        send_payment_receipt(existing_payment)
                    except Exception as e:
                        logger.error(f"Receipt dispatch error: {e}")
        return student_fee

    # Create Payment if admission has payment info or offline choice
    if payment_amount <= Decimal('0'):
        if getattr(admission, 'payment_type', None) == 'token' and getattr(admission, 'fee_structure', None):
            payment_amount = getattr(admission.fee_structure, 'token_amount', Decimal('0')) or Decimal('0')

    has_payment_info = (
        payment_amount > 0
        or admission.payment_screenshot
        or admission.transaction_id
        or getattr(admission, 'payment_choice', None) in ('cash', 'cheque', 'check')
    )

    if has_payment_info:
        mapped_mode = 'online'
        if getattr(admission, 'payment_choice', None):
            pc = str(admission.payment_choice).lower()
            if pc in ('cheque', 'check'):
                mapped_mode = 'cheque'
            elif pc == 'cash':
                mapped_mode = 'cash'
            else:
                mapped_mode = 'online'

        is_offline = mapped_mode in ('cash', 'cheque') or getattr(admission, 'payment_choice', None) in ('cash', 'cheque', 'check')
        is_rp_paid = bool(getattr(admission, 'is_razorpay_paid', False))
        is_admission_approved = (
            getattr(admission, 'status', None) == 'enrolled'
            or any(
                isinstance(h, dict) and h.get('event') in ('payment_approved', 'payment_verified')
                for h in (getattr(admission, 'payment_history', []) or [])
            )
        )

        if is_offline and not is_admission_approved:
            # Offline payments (cash/cheque) that haven't completed 2-level admission approval must arrive pending approval
            payment = Payment.objects.create(
                student=student,
                admission=admission,
                student_fee=student_fee,
                installment_item=item,
                amount=payment_amount or student_fee.total_amount,
                payment_mode=mapped_mode,
                transaction_ref=admission.transaction_id or f'{mapped_mode.upper()}-ADM-{admission.id}',
                payment_proof=admission.payment_screenshot,
                status='approval_pending',
                recorded_by=acting_user,
                verified_by=None,
                verified_at=None,
                payment_date=timezone.now().date(),
                note=f'Offline ({mapped_mode.capitalize()}) payment from admission #{admission.id}. Pending approval in Student Fees.',
            )
            logger.info(f"Created pending approval Payment {payment.receipt_number} ({mapped_mode}) for admission {admission.id}")

            try:
                from core.utils import notify_users_by_role
                notify_users_by_role(
                    roles=['super_admin', 'branch_manager'],
                    title='Payment Approval Required',
                    body=f"A new {mapped_mode} payment of ₹{payment.amount} by {student.first_name} requires approval in Student Fees.",
                    organization=student.branch.organization if getattr(student, 'branch', None) else None,
                    branch=student.branch if getattr(student, 'branch', None) else None,
                    metadata={
                        'payment_id': str(payment.id),
                        'admission_id': str(admission.id),
                        'type': 'payment_approval_pending',
                    },
                    email_subject='Pending Payment Approval',
                    notification_type='fees',
                    action_required=True,
                )
            except Exception as e:
                logger.error(f"Failed to notify admins of pending payment: {e}")

            proof_url = None
            if admission.payment_screenshot:
                try:
                    proof_url = admission.payment_screenshot.url
                except Exception:
                    proof_url = str(admission.payment_screenshot)

            admission.add_payment_history_entry('payment_approval_pending', {
                'payment_choice': mapped_mode,
                'payment_type': admission.payment_type,
                'payment_type_display': admission.get_payment_type_display(),
                'amount': float(payment.amount),
                'total_fees': float(admission.total_fees),
                'remaining_fees': float(admission.remaining_fees),
                'transaction_id': payment.transaction_ref,
                'receipt_number': payment.receipt_number,
                'status': 'approval_pending',
                'payment_screenshot': proof_url,
                'payment_proof': proof_url,
                'date': timezone.now().date().isoformat(),
                'note': f"Payment submitted via {mapped_mode}. Awaiting approval in Student Fees.",
            })

        else:
            # Verified payment (either Razorpay paid or 2-level approved at admission)
            payment = Payment.objects.create(
                student=student,
                admission=admission,
                student_fee=student_fee,
                installment_item=item,
                amount=payment_amount or student_fee.total_amount,
                payment_mode=mapped_mode,
                transaction_ref=admission.transaction_id or f'{"ADM" if is_offline else "AUTO"}-{mapped_mode.upper()}-{admission.id}',
                payment_proof=admission.payment_screenshot,
                status='verified',
                recorded_by=acting_user,
                verified_by=acting_user,
                verified_at=timezone.now(),
                payment_date=timezone.now().date(),
                note=(
                    f'Auto-verified from admission #{admission.id} (2-level payment approval completed). Mode: {mapped_mode}.'
                    if is_offline
                    else f'Auto-verified from admission #{admission.id}. Tx: {admission.transaction_id or "N/A"}'
                ),
            )
            # Hook will trigger update_student_fee_status + mark_installment_paid
            logger.info(f"Auto-created verified Payment {payment.receipt_number} ({mapped_mode}) for admission {admission.id}")

            send_payment_receipt(payment)

            # Auto-approve plan if it was pending
            if plan.status == 'pending_approval':
                plan.status = 'approved'
                plan.approved_by = acting_user
                plan.approved_at = timezone.now()
                plan.save(update_fields=['status', 'approved_by', 'approved_at'])

    logger.info(
        f"StudentFee (with InstallmentPlan) created for {student.admission_number} "
        f"from admission {admission.id} using FeeStructure {fs.name}"
    )
    return student_fee


def payment_approval_reminders_task(*args, **kwargs):
    """
    Background task to notify branch managers and super admins about payments
    that are pending approval for more than 2 hours.
    Scheduled to run every 2 hours globally.
    """
    from django.utils import timezone
    from datetime import timedelta
    from .models import Payment
    from core.utils import notify_users_by_role

    two_hours_ago = timezone.now() - timedelta(hours=2)

    # Get payments that are approval_pending and created older than 2 hours
    pending_payments = Payment.objects.filter(
        status='approval_pending',
        created_at__lte=two_hours_ago
    ).select_related('student__branch')

    if not pending_payments.exists():
        return

    # Group by branch
    branch_map = {}
    for payment in pending_payments:
        if not payment.student:
            continue
        branch_id = payment.student.branch_id if payment.student.branch else None
        if branch_id not in branch_map:
            branch_map[branch_id] = {
                'branch': payment.student.branch,
                'count': 0,
                'total_amount': 0
            }
        branch_map[branch_id]['count'] += 1
        branch_map[branch_id]['total_amount'] += payment.amount

    # Send notifications per branch to branch managers + super admins
    for branch_id, data in branch_map.items():
        count = data['count']
        total = data['total_amount']
        branch = data['branch']
        branch_name = branch.name if branch else "Global"

        notify_users_by_role(
            roles=['super_admin', 'branch_manager'],
            title=f'Pending Payment Approvals ({branch_name})',
            body=f"There are {count} payments totaling ₹{total} pending approval for over 2 hours.",
            organization=branch.organization if branch else None,
            branch=branch,
            email_subject=f"Action Required: {count} Payments Pending Approval"
        )

def send_payment_receipt(payment, force_regenerate=False, resend_notifications=True):
    """
    Shared utility to generate PDF receipt (with WeasyPrint or Playwright fallback),
    persist it to payment.payment_document, and email *using a Django template*
    (templates/emails/payment_receipt.html extending emails/base.html, for consistency
    with all other system emails like payslip/student_credentials) + plain-text fallback
    to student/parent via core.sender.send_email (with tuple attachment).
    Uses _receipt_generated guard to prevent recursion on payment_document.save().
    Falls back to sending an email without PDF attachment if PDF generation fails.

    force_regenerate=True will clear any existing payment_document and force PDF regeneration.
    resend_notifications=False will skip email/WhatsApp (useful for bulk regeneration).
    """
    if not payment:
        return

    # Never generate or dispatch a fee receipt for bounced, rejected, or unverified payments
    payment_status = getattr(payment, 'status', None)
    if isinstance(payment_status, str) and payment_status not in FINAL_APPROVED_PAYMENT_STATUSES:
        logger.warning(
            f"Skipping receipt generation for payment {getattr(payment, 'id', 'N/A')} "
            f"because status is '{payment_status}' (must be in {FINAL_APPROVED_PAYMENT_STATUSES})."
        )
        return

    # In-memory deduplication: prevent repeated sends within the same request lifecycle
    if not force_regenerate and getattr(payment, '_receipt_notified', None) is True:
        logger.info(f"Receipt notification already dispatched for payment {getattr(payment, 'id', 'N/A')} — skipping duplicate.")
        return

    if not force_regenerate and getattr(payment, '_receipt_generated', False):
        logger.debug(f"Receipt already generated for payment {getattr(payment, 'id', 'N/A')}")
        return

    # DB-persisted deduplication: if receipt document already exists and regeneration is not forced, skip
    payment_doc = getattr(payment, 'payment_document', None)
    if not force_regenerate and payment_doc:
        doc_name = getattr(payment_doc, 'name', None)
        if isinstance(doc_name, str) and doc_name.strip():
            logger.info(f"Receipt already generated for payment {getattr(payment, 'id', 'N/A')} ({doc_name}) — skipping duplicate dispatch.")
            payment._receipt_notified = True
            payment._receipt_generated = True
            return

    if force_regenerate and payment.payment_document:
        try:
            payment.payment_document.delete(save=False)
            payment.payment_document = None
            payment.save(update_fields=['payment_document'])
            logger.info(f"Cleared existing receipt document for regeneration on payment {payment.id}")
        except Exception as del_err:
            logger.warning(f"Failed to clear existing receipt document: {del_err}")

    try:
        from core.sender import send_email
        from django.core.files.base import ContentFile
        from .pdf_services import generate_payment_receipt_pdf

        # --- Build recipient list first so we can always send at least a text email ---
        raw_recipients = set()
        adm = getattr(payment, 'admission', None)
        if not adm and getattr(payment, 'student', None) and hasattr(payment.student, 'admission'):
            adm = payment.student.admission

        if payment.student:
            parent_email = getattr(payment.student, 'email_parent', None)
            if parent_email:
                raw_recipients.add(parent_email)
            
            student_email = getattr(payment.student, 'email', None)
            if student_email:
                raw_recipients.add(student_email)

            try:
                if (getattr(payment.student, 'user', None)
                        and getattr(payment.student.user, 'email', None)):
                    raw_recipients.add(payment.student.user.email)
            except Exception:
                pass
            
            for em in get_recipient_emails(payment.student):
                if em:
                    raw_recipients.add(em)

        if adm:
            if getattr(adm, 'email', None):
                raw_recipients.add(adm.email)
            if getattr(adm, 'email_parent', None):
                raw_recipients.add(adm.email_parent)

        recipients = []
        seen_emails = set()
        for em in raw_recipients:
            if em and isinstance(em, str):
                cleaned_em = em.strip().lower()
                if cleaned_em and '@' in cleaned_em and cleaned_em not in seen_emails:
                    seen_emails.add(cleaned_em)
                    recipients.append(cleaned_em)
        if not recipients:
            logger.warning(
                f"No email recipients found for payment {payment.id} "
                f"(student: {getattr(payment.student, 'id', 'N/A')}, admission: {getattr(payment.admission, 'id', 'N/A')}). "
                "Ensure student.email, student.user.email, or admission.email is set. "
                "Skipping email only; WhatsApp will still be attempted."
            )

        student_name = ''
        if payment.student:
            student_name = (
                getattr(payment.student, 'full_name', '')
                or f"{getattr(payment.student, 'first_name', '')} {getattr(payment.student, 'surname', '')}".strip()
                or getattr(payment.student, 'name', '')
                or getattr(payment.student, 'first_name', '')
            )
        elif getattr(payment, 'admission', None):
            student_name = f"{payment.admission.first_name} {payment.admission.surname}".strip()
        if not student_name:
            student_name = 'Student'
        subject = f"Payment Receipt - {payment.receipt_number or payment.id}"
        text_body = (
            f"Dear Parent / Student ({student_name}),\n\n"
            f"A payment of \u20b9{payment.amount} has been successfully verified. "
            f"Please find the official receipt attached as PDF.\n\n"
            f"Receipt No: {payment.receipt_number or 'N/A'}\n"
            f"Amount: \u20b9{payment.amount}\n"
            f"Payment Mode: {getattr(payment, 'payment_mode', 'N/A')}\n"
            f"Transaction Ref: {payment.transaction_ref or 'N/A'}\n\n"
            f"Thank you,\nInsight Institute of Professional Studies"
        )
        template_context = {
            'student_name': student_name,
            'amount': f"{payment.amount:,.2f}",
            'receipt_number': payment.receipt_number or f'REC-{payment.id}',
            'payment_mode': getattr(payment, 'payment_mode', 'N/A').title(),
            'transaction_ref': payment.transaction_ref or 'N/A',
            'payment_date': (
                payment.payment_date.strftime('%d %b %Y')
                if getattr(payment, 'payment_date', None) else ''
            ),
            'primary_color': '#ed7c31',
            'org_name': 'Insight Institute of Professional Studies',
        }

        # --- Attempt PDF generation ---
        pdf_attachment = None
        try:
            result = generate_payment_receipt_pdf(payment)
            if result and result[0]:
                pdf_buffer, method = result
                filename = f"Receipt_{payment.receipt_number or payment.id}.pdf"
                pdf_bytes = pdf_buffer.getvalue()
                log_pdf_fallback_usage(
                    payment,
                    used_fallback=(method == 'playwright'),
                    method=method,
                    size_bytes=len(pdf_bytes)
                )
                # Save to payment.payment_document (save=True triggers a model save)
                try:
                    payment.payment_document.save(
                        filename, ContentFile(pdf_bytes), save=True
                    )
                    logger.info(f"PDF saved to payment_document for payment {payment.id}")
                except Exception as save_err:
                    logger.error(
                        f"Failed to save PDF to payment_document for payment {payment.id}: {save_err}",
                        exc_info=True
                    )
                pdf_attachment = (filename, pdf_bytes, 'application/pdf')
                payment._receipt_generated = True
            else:
                logger.warning(
                    f"PDF generation returned empty/None for payment {payment.id}. "
                    "Sending email without PDF attachment."
                )
        except Exception as pdf_err:
            logger.error(
                f"PDF generation failed for payment {payment.id}: {pdf_err}",
                exc_info=True
            )

        # Fallback to direct ReportLab if generate_payment_receipt_pdf returned empty or None
        if not pdf_attachment:
            try:
                logger.info(f"Direct ReportLab fallback triggered for payment {payment.id}")
                from .pdf_services import (
                    _reportlab_receipt_pdf,
                    resolve_receipt_batch_name,
                    resolve_receipt_payment_type_and_installment,
                )
                from core.number_utils import num2words
                rl_batch = resolve_receipt_batch_name(payment=payment, admission=adm)
                rl_payment_type, rl_inst_info = resolve_receipt_payment_type_and_installment(
                    payment, admission=adm
                )

                rl_context = {
                    'receipt_no': payment.receipt_number or f"REC-{payment.id}",
                    'receipt_date': template_context.get('payment_date') or timezone.now().strftime('%d %b, %Y'),
                    'student_name': student_name,
                    'amount': f"Rs. {payment.amount:,.2f}",
                    'amount_words': num2words(payment.amount),
                    'batch_name': rl_batch,
                    'payment_type': rl_payment_type,
                    'installment_number': rl_inst_info['installment_number'],
                    'total_installments': rl_inst_info['total_installments'],
                    'installment_ordinal': rl_inst_info['installment_ordinal'],
                    'installment_label': rl_inst_info['installment_label'],
                    'payment_mode': payment.payment_mode or 'N/A',
                    'transaction_ref': payment.transaction_ref or 'N/A',
                    'transaction_date': template_context.get('payment_date', ''),
                }
                rl_buffer = _reportlab_receipt_pdf(rl_context)
                if rl_buffer and rl_buffer.getvalue():
                    filename = f"Receipt_{payment.receipt_number or payment.id}.pdf"
                    pdf_bytes = rl_buffer.getvalue()
                    try:
                        payment.payment_document.save(
                            filename, ContentFile(pdf_bytes), save=True
                        )
                        logger.info(f"ReportLab PDF saved to payment_document for payment {payment.id}")
                    except Exception as save_err:
                        logger.error(f"Failed to save ReportLab PDF to payment_document: {save_err}")
                    pdf_attachment = (filename, pdf_bytes, 'application/pdf')
                    payment._receipt_generated = True
            except Exception as rl_err:
                logger.error(f"Direct ReportLab fallback failed for payment {payment.id}: {rl_err}", exc_info=True)

        # --- Send email/WhatsApp only if requested (default True for normal flow) ---
        if resend_notifications:
            if getattr(payment, '_receipt_notified', None) is True:
                logger.info(f"Receipt notification already dispatched for payment {getattr(payment, 'id', 'N/A')} — skipping duplicate.")
                return
            payment._receipt_notified = True

            # --- Send email to all recipients ---
            attachments = [pdf_attachment] if pdf_attachment else []
            for recipient in recipients:
                try:
                    send_email(
                        to=recipient,
                        subject=subject,
                        text=text_body,
                        template="emails/payment_receipt.html",
                        template_context=template_context,
                        attachments=attachments,
                    )
                    logger.info(
                        f"Receipt email sent to {recipient} for payment "
                        f"{payment.receipt_number or payment.id}"
                        + (" (with PDF)" if pdf_attachment else " (NO PDF — generation failed)")
                    )
                except Exception as mail_err:
                    logger.error(
                        f"Email to {recipient} failed for payment {payment.id}: {mail_err}",
                        exc_info=True
                    )

            # --- Send WhatsApp to student + parent phones (with PDF document) ---
            try:
                from chat.notifications import send_whatsapp_with_fallback, send_whatsapp_media
                from core.sender import WhatsAppSender

                raw_wa_phones = []
                if getattr(payment.student, 'phone_student', None):
                    raw_wa_phones.append(payment.student.phone_student)
                if getattr(payment.student, 'phone_father', None):
                    raw_wa_phones.append(payment.student.phone_father)
                try:
                    if (getattr(payment.student, 'user', None)
                            and getattr(payment.student.user, 'phone', None)):
                        raw_wa_phones.append(payment.student.user.phone)
                except Exception:
                    pass

                if adm:
                    for attr in ('phone_student', 'phone_father', 'phone_student_2', 'phone_father_2'):
                        val = getattr(adm, attr, None)
                        if val:
                            raw_wa_phones.append(val)

                wa_phones = []
                seen_phones = set()
                for phone_candidate in raw_wa_phones:
                    cleaned = WhatsAppSender.clean_phone(phone_candidate)
                    if cleaned and len(cleaned) >= 10 and cleaned not in seen_phones:
                        seen_phones.add(cleaned)
                        wa_phones.append(cleaned)

                if not wa_phones:
                    logger.info(f"No WhatsApp phones found for payment {payment.id} — skipping WA.")
                else:
                    # Try to get a publicly accessible PDF URL from the saved payment_document
                    pdf_url = None
                    try:
                        doc = payment.payment_document
                        if doc and doc.name:
                            pdf_url = doc.url  # Azure Blob / S3 / local URL
                    except Exception:
                        pass

                    import uuid as _uuid
                    direct_adm = getattr(payment, 'admission', None)
                    payment_note_lower = str(getattr(payment, 'note', '') or '').lower()
                    has_prior_adm_payment = False
                    payment_pk = getattr(payment, 'pk', None)
                    adm_pk = getattr(direct_adm, 'pk', None)
                    if (
                        direct_adm is not None
                        and getattr(payment, 'student_id', None) is not None
                        and isinstance(adm_pk, int)
                        and isinstance(payment_pk, (_uuid.UUID, int, str))
                    ):
                        try:
                            qs = Payment.objects.filter(
                                admission_id=adm_pk,
                                status='verified',
                            ).exclude(pk=payment_pk)
                            has_prior_adm_payment = qs.exists()
                        except Exception:
                            has_prior_adm_payment = False
                    is_admission_payment = (
                        direct_adm is not None
                        and 'remaining fee' not in payment_note_lower
                        and not has_prior_adm_payment
                    )
                    from .pdf_services import resolve_payment_type_display
                    payment_type_display = resolve_payment_type_display(
                        payment=payment,
                        admission=direct_adm or adm,
                        is_admission_payment=is_admission_payment,
                    )
                    adm_code = None
                    admission_form_link = None
                    if is_admission_payment:
                        adm_code = (
                            getattr(direct_adm, 'admission_code', None)
                            or getattr(direct_adm, 'admission_number', None)
                            or f"IIPS-{direct_adm.id:06d}"
                        )
                        frontend_base = getattr(settings, 'FRONTEND_BASE_URL', 'http://127.0.0.1:5173').rstrip('/')
                        admission_form_link = f"{frontend_base}/insight/student/admission-form?id={adm_code}"

                    if is_admission_payment:
                        wa_caption = (
                            f"Dear {student_name},\n\n"
                            f"Your admission fee payment of ₹{payment.amount:,.2f} has been successfully verified.\n\n"
                            f"Receipt No: {payment.receipt_number or 'N/A'}\n"
                            f"Payment Mode: {getattr(payment, 'payment_mode', 'N/A').title()}\n"
                            f"Payment Type: {payment_type_display}\n"
                            f"Transaction Ref: {payment.transaction_ref or 'N/A'}\n"
                            f"Admission ID: {adm_code}\n\n"
                            f"Please complete your admission form and upload the required documents here:\n"
                            f"{admission_form_link}\n\n"
                            f"Thank you,\n"
                            f"Insight Institute of Professional Studies"
                        )
                    else:
                        wa_caption = (
                            f"Dear {student_name},\n\n"
                            f"A payment of ₹{payment.amount:,.2f} has been successfully verified.\n\n"
                            f"Receipt No: {payment.receipt_number or 'N/A'}\n"
                            f"Payment Mode: {getattr(payment, 'payment_mode', 'N/A').title()}\n"
                            f"Payment Type: {payment_type_display}\n"
                            f"Transaction Ref: {payment.transaction_ref or 'N/A'}\n\n"
                            f"Thank you,\n"
                            f"Insight Institute of Professional Studies"
                        )

                    if pdf_url and not (pdf_url.startswith('http://') or pdf_url.startswith('https://')):
                        backend_url = getattr(settings, 'BACKEND_URL', 'https://insightinstitute.co').rstrip('/')
                        pdf_url = f"{backend_url}{pdf_url if pdf_url.startswith('/') else '/' + pdf_url}"

                    receipt_template_name = (
                        getattr(settings, 'WHATSAPP_ADMISSION_RECEIPT_TEMPLATE', 'admission_payment_receipt')
                        if is_admission_payment
                        else "payment_reciept_"
                    )

                    for phone in wa_phones:
                        try:
                            body_params = [
                                {"type": "text", "text": student_name},
                                {"type": "text", "text": f"{payment.amount:,.2f}"},
                                {"type": "text", "text": payment.receipt_number or "N/A"},
                                {"type": "text", "text": getattr(payment, 'payment_mode', 'N/A').title()},
                                {"type": "text", "text": payment_type_display or "Full Payment"},
                                {"type": "text", "text": payment.transaction_ref or "N/A"},
                            ]
                            components = [{
                                "type": "body",
                                "parameters": body_params,
                            }]
                            if is_admission_payment and adm_code:
                                body_params.append({"type": "text", "text": str(adm_code)})
                                components.append({
                                    "type": "button",
                                    "sub_type": "url",
                                    "index": 0,
                                    "parameters": [
                                        {"type": "text", "text": str(adm_code)},
                                    ],
                                })
                            if pdf_url:
                                components.insert(0, {
                                    "type": "header",
                                    "parameters": [{
                                        "type": "document",
                                        "document": {
                                            "link": pdf_url,
                                            "filename": f"Receipt_{payment.receipt_number or payment.id}.pdf"
                                        }
                                    }]
                                })

                            send_whatsapp_with_fallback(
                                to=phone,
                                template_name=receipt_template_name if pdf_url else None,
                                language_code="en",
                                components=components if pdf_url else None,
                                fallback_body=wa_caption,
                            )
                            logger.info(
                                f"WhatsApp receipt ({receipt_template_name if pdf_url else 'text'}) sent to {phone} "
                                f"for payment {payment.id}"
                            )
                        except Exception as wa_phone_err:
                            logger.error(
                                f"WhatsApp to {phone} failed for payment {payment.id}: {wa_phone_err}"
                            )
            except Exception as wa_err:
                logger.error(
                    f"WhatsApp receipt notification failed for payment "
                    f"{getattr(payment, 'id', 'N/A')}: {wa_err}"
                )

    except Exception as e:
        logger.error(
            f"Failed to process receipt for payment {getattr(payment, 'id', 'N/A')}: {e}",
            exc_info=True
        )
