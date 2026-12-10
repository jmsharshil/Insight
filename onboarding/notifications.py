"""
onboarding/notifications.py

Handles WhatsApp notification and interactive approval/rejection workflows
for admission fee payments using the Meta template 'payment_approve_reject'.

Template structure:
-------------------
Header: IMAGE (screenshot of payment)
Body:
    FEE PAYMENT VERIFICATION

    Student Details Student Name: {{1}} Admission ID: {{2}} Course Type: {{3}} Module: {{4}} Attempt: {{5}}

    Payment Details Payment Type: {{6}} Payment Mode: {{7}} Payment Amount: ₹{{8}} Transaction ID / Cheque No.: {{9}} Payment Submitted At: {{10}}

    Regards,
    Insight ERP

Buttons:
    - Approve (index 0, quick_reply: adm_pay_approve:<admission_id>)
    - Reject  (index 1, quick_reply: adm_pay_reject:<admission_id>)

2-Level Approval Flow:
----------------------
    Level 1: Accountant verifies payment (moves status to 'approved' and notifies Super Admin).
    Level 2: Super Admin final approval (moves status to 'enrolled', creates student & dispatches credentials).
"""
import logging
import re
from typing import Optional, Tuple, Dict, Any, List

from django.conf import settings
from django.utils import timezone
from django.db.models import Q

logger = logging.getLogger(__name__)

LEVEL1_APPROVER_ROLES = {'accountant'}

PAYMENT_APPROVER_ROLES = LEVEL1_APPROVER_ROLES | {'super_admin'}


def user_has_payment_role(user, allowed_roles) -> bool:
    """
    Checks if a user is authorized for one of the allowed roles,
    considering is_superuser, primary role, and additional_roles JSON list.
    """
    if not user:
        return False
    if getattr(user, 'is_superuser', False):
        return True
    if getattr(user, 'role', '') in allowed_roles:
        return True
    addl = getattr(user, 'additional_roles', None) or []
    if isinstance(addl, (list, set, tuple)) and any(r in allowed_roles for r in addl):
        return True
    return False


def get_payment_screenshot_url(admission) -> str:
    """
    Returns an absolute, publicly accessible URL for the uploaded payment screenshot.
    Handles Azure Blob Storage, full URLs, and relative MEDIA_URL paths.
    Checks admission.payment_screenshot and fallback to linked fees.Payment.payment_proof.
    """
    if not admission:
        return ""
    try:
        field = getattr(admission, 'payment_screenshot', None)
        if not field:
            from fees.models import Payment
            p = Payment.objects.filter(admission=admission).exclude(payment_proof='').exclude(payment_proof__isnull=True).first()
            if p and p.payment_proof:
                field = p.payment_proof

        if not field:
            return ""

        raw_val = str(getattr(field, 'name', field) or '')
        if raw_val.startswith("http://") or raw_val.startswith("https://"):
            return raw_val

        if hasattr(field, 'url'):
            url = str(field.url)
        else:
            url = str(field)

        if not url:
            return ""

        if url.startswith("http://") or url.startswith("https://"):
            return url

        media_url = getattr(settings, 'MEDIA_URL', '')
        if media_url.startswith("http://") or media_url.startswith("https://"):
            return f"{media_url.rstrip('/')}/{url.lstrip('/')}"

        base_domain = getattr(
            settings,
            'BACKEND_BASE_URL',
            getattr(settings, 'BASE_URL', 'https://insightinstitute-fufvf3dbe0grg2b3.centralindia-01.azurewebsites.net')
        ).rstrip('/')
        return f"{base_domain}/{url.lstrip('/')}"
    except Exception as e:
        logger.warning("[WA ADMISSION] Could not resolve payment screenshot url for admission %s: %s", getattr(admission, 'id', None), e)
        return ""


def build_payment_approve_reject_components(admission) -> Tuple[List[Dict[str, Any]], str]:
    """
    Builds Meta WhatsApp template components for 'payment_approve_reject'.
    Returns (components, fallback_body).
    """
    # 1. Student Name
    student_name = " ".join(f"{admission.first_name} {admission.surname}".split())[:60] or "Student"

    # 2. Admission Code
    admission_code_str = getattr(admission, 'admission_code', None) or (f"IIPS-{admission.id:06d}" if admission.id else str(admission.id))

    # 3. Course Type
    course_type = " ".join(str(
        admission.get_course_display() if hasattr(admission, 'get_course_display') else admission.course or 'N/A'
    ).split())[:60]

    # 4. Module
    module = " ".join(str(
        admission.get_group_module_display() if hasattr(admission, 'get_group_module_display') else admission.group_module or 'N/A'
    ).split())[:60]

    # 5. Attempt
    attempt_str = f"{admission.get_batch_attempt_display() if hasattr(admission, 'get_batch_attempt_display') else admission.batch_attempt or ''} {admission.attempt_year or ''}".strip() or "N/A"
    attempt = " ".join(attempt_str.split())[:60]

    # 6. Payment Type
    payment_type = " ".join(str(
        admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else admission.payment_type or 'Full Payment'
    ).split())[:60]

    # 7. Payment Mode
    payment_mode = " ".join(str(
        admission.get_payment_choice_display() if hasattr(admission, 'get_payment_choice_display') else admission.payment_choice or 'Cheque'
    ).split())[:60]

    # 8. Payment Amount (formatted without currency symbol because body includes ₹{{8}})
    amt = admission.payment_amount or admission.total_fees or 0
    try:
        amt_float = float(amt)
        amt_str = f"{amt_float:,.0f}" if amt_float.is_integer() else f"{amt_float:,.2f}"
    except Exception:
        amt_str = str(amt)
    amt_str = " ".join(amt_str.split())[:30]

    # 9. Transaction ID / Cheque No.
    txn_id = " ".join(str(admission.transaction_id or 'N/A').split())[:60]

    # 10. Payment Submitted At
    sub_dt = admission.payment_submitted_at or admission.updated_at or timezone.now()
    try:
        submitted_at = sub_dt.strftime('%d-%b-%Y %I:%M %p')
    except Exception:
        submitted_at = str(sub_dt)[:19]
    submitted_at = " ".join(submitted_at.split())[:60]

    # Resolve screenshot URL (student-uploaded payment proof)
    screenshot_url = get_payment_screenshot_url(admission)

    PLACEHOLDER_RECEIPT_URL = (
        "https://insightinstitute-fufvf3dbe0grg2b3.centralindia-01.azurewebsites.net"
        "/static/images/payment_receipt_placeholder.png"
    )

    # Determine header component:
    # WhatsApp IMAGE header requires a JPEG / PNG / WEBP image link.
    # - If we have a valid image URL → use it dynamically.
    # - If the file is a PDF, or no screenshot uploaded (e.g. online link, cash pending) →
    #   fall back to PLACEHOLDER_RECEIPT_URL so Meta accepts the template
    #   and preserves the quick-reply buttons (Approve / Reject).
    SUPPORTED_IMAGE_EXTS = ('.jpg', '.jpeg', '.png', '.webp')

    header_image_url = None
    if screenshot_url:
        clean_path = screenshot_url.split('?')[0].lower()
        if any(clean_path.endswith(ext) for ext in SUPPORTED_IMAGE_EXTS):
            header_image_url = screenshot_url
        else:
            import re as _re
            if _re.search(r'\.(jpg|jpeg|png|webp)(?:[^a-z0-9]|$)', clean_path):
                header_image_url = screenshot_url

    if not header_image_url:
        header_image_url = PLACEHOLDER_RECEIPT_URL

    header_component = {
        "type": "header",
        "parameters": [
            {
                "type": "image",
                "image": {"link": header_image_url}
            }
        ]
    }

    components: List[Dict[str, Any]] = [
        header_component,
        {
            "type": "body",
            "parameters": [
                {"type": "text", "text": student_name},       # {{1}}
                {"type": "text", "text": admission_code_str}, # {{2}}
                {"type": "text", "text": course_type},        # {{3}}
                {"type": "text", "text": module},             # {{4}}
                {"type": "text", "text": attempt},            # {{5}}
                {"type": "text", "text": payment_type},        # {{6}}
                {"type": "text", "text": payment_mode},        # {{7}}
                {"type": "text", "text": amt_str},            # {{8}}
                {"type": "text", "text": txn_id},             # {{9}}
                {"type": "text", "text": submitted_at},       # {{10}}
            ]
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "0",
            "parameters": [{"type": "payload", "payload": f"adm_pay_approve:{admission_code_str}"}]
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "1",
            "parameters": [{"type": "payload", "payload": f"adm_pay_reject:{admission_code_str}"}]
        }
    ]

    proof_display = screenshot_url if screenshot_url else 'N/A'
    fallback_body = (
        f"FEE PAYMENT VERIFICATION\n\n"
        f"Student Details\n"
        f"• Student Name: {student_name}\n"
        f"• Admission Code: {admission_code_str}\n"
        f"• Course Type: {course_type}\n"
        f"• Module: {module}\n"
        f"• Attempt: {attempt}\n\n"
        f"Payment Details\n"
        f"• Payment Type: {payment_type}\n"
        f"• Payment Mode: {payment_mode}\n"
        f"• Payment Amount: ₹{amt_str}\n"
        f"• Transaction ID / Cheque No.: {txn_id}\n"
        f"• Payment Submitted At: {submitted_at}\n\n"
        f"Proof Screenshot: {proof_display}\n\n"
        f"Reply with:\n"
        f"- APPROVE {admission_code_str} to approve\n"
        f"- REJECT {admission_code_str} to reject\n\n"
        f"Regards,\n"
        f"Insight ERP"
    )

    return components, fallback_body


def send_payment_verification_whatsapp(admission, level: int = 1, approver_user=None):
    """
    Sends WhatsApp payment verification notification using 'payment_approve_reject' template.
      - level 1: Sent to Level 1 approvers (Accountant, Branch Manager, Admin Executive)
      - level 2: Sent to Super Admins (for final enrollment approval)
    """
    from chat.notifications import send_whatsapp_template
    from auth_user.models import User

    if approver_user:
        recipients = [approver_user]
    else:
        if level == 1:
            from django.db.models import Q
            base_qs = User.objects.filter(is_active=True).exclude(phone='').exclude(phone__isnull=True)

            role_q = Q(role__in=LEVEL1_APPROVER_ROLES)
            for r in LEVEL1_APPROVER_ROLES:
                role_q |= Q(additional_roles__contains=r)
            qs = base_qs.filter(role_q)

            recipients = []
            if getattr(admission, 'branch', None):
                branch_qs = qs.filter(branch=admission.branch)
                branch_users = [u for u in branch_qs if getattr(u, 'phone', None) and str(u.phone).strip()]
                if branch_users:
                    accts = [u for u in branch_users if u.role == 'accountant' or ('accountant' in (getattr(u, 'additional_roles', None) or []))]
                    recipients = accts if accts else branch_users
                elif getattr(admission.branch, 'organization', None):
                    org_qs = qs.filter(branch__organization=admission.branch.organization)
                    org_users = [u for u in org_qs if getattr(u, 'phone', None) and str(u.phone).strip()]
                    accts = [u for u in org_users if u.role == 'accountant' or ('accountant' in (getattr(u, 'additional_roles', None) or []))]
                    recipients = accts if accts else org_users

            if not recipients:
                all_users = [u for u in qs if getattr(u, 'phone', None) and str(u.phone).strip()]
                accts = [u for u in all_users if u.role == 'accountant' or ('accountant' in (getattr(u, 'additional_roles', None) or []))]
                recipients = accts if accts else all_users

            # If level 1 has no active staff with phone in LEVEL1_APPROVER_ROLES, fallback to super_admin
            if not recipients:
                logger.warning(
                    "[WA ADMISSION] No Level 1 approver found with phone number for admission %s. Falling back to super_admin.",
                    admission.id
                )
                recipients = [u for u in base_qs.filter(role='super_admin') if getattr(u, 'phone', None) and str(u.phone).strip()]
        else:
            from django.db.models import Q
            base_qs = User.objects.filter(role='super_admin', is_active=True).exclude(phone='').exclude(phone__isnull=True)
            if getattr(admission, 'branch', None) and getattr(admission.branch, 'organization', None):
                scoped_qs = base_qs.filter(Q(branch__organization=admission.branch.organization) | Q(organization=admission.branch.organization))
                scoped_users = [u for u in scoped_qs if getattr(u, 'phone', None) and str(u.phone).strip()]
                recipients = scoped_users if scoped_users else [u for u in base_qs if getattr(u, 'phone', None) and str(u.phone).strip()]
            else:
                recipients = [u for u in base_qs if getattr(u, 'phone', None) and str(u.phone).strip()]

    components, fallback_body = build_payment_approve_reject_components(admission)

    for user in recipients:
        phone = getattr(user, 'phone', None)
        if not phone:
            continue
        try:
            send_whatsapp_template(
                to=phone,
                template_name="payment_approve_reject",
                language_code="en",
                components=components,
                user_id=str(user.id),
            )
            logger.info(
                "[WA ADMISSION] Sent payment_approve_reject (Level %s) to %s (%s) for admission %s",
                level, getattr(user, 'name', user.username), phone, admission.id
            )
        except Exception as exc:
            logger.error(
                "[WA ADMISSION] Failed to send payment_approve_reject to %s: %s",
                user.id, exc
            )


def parse_admission_payment_payload(payload_str: str, text_str: str = "") -> Tuple[Optional[str], Optional[str]]:
    """
    Parses action ('approve' or 'reject') and admission identifier (code or id) from incoming WhatsApp message.
    Supports quick_reply button payloads:
      - adm_pay_approve:<id_or_code>
      - adm_pay_reject:<id_or_code>
      - payment_approve:<id_or_code>
      - pay_approve:<id_or_code>
    Also supports text replies:
      - "APPROVE IIPS-000001" / "REJECT IIPS-000001"
      - "APPROVE 123" / "REJECT 123"
      - "APPROVE ADMISSION IIPS-000001"

    Specific adm_pay_* prefixes are checked FIRST. Explicit cross-namespace guard prevents
    leakage from sales_att_*, reimb_*, emp_leave_*, student_leave_* modules.
    """
    s = str(payload_str or "").strip()
    t = str(text_str or "").strip()

    # Explicit cross-namespace guard against other approval modules (prevents fall-through)
    s_lower = (s + " " + t).lower()
    if any(guard in s_lower for guard in ('sales_att', 'sales_attendance', 'reimb_', 'reimbursement', 'emp_leave_', 'employee_leave', 'student_leave_', 'leave_')):
        return None, None

    action = None
    adm_id_str = None

    # Specific-prefix-first matching (adm_pay_* before generic)
    for prefix in ("adm_pay_approve:", "adm_pay_approve_", "payment_approve:", "pay_approve:"):
        if s.startswith(prefix):
            action = "approve"
            adm_id_str = s[len(prefix):]
            break

    if not action:
        for prefix in ("adm_pay_reject:", "adm_pay_reject_", "payment_reject:", "pay_reject:"):
            if s.startswith(prefix):
                action = "reject"
                adm_id_str = s[len(prefix):]
                break

    # Check generic colon separation: e.g. "adm_pay:approve:123"
    if not action and ":" in s:
        parts = s.split(":")
        if len(parts) >= 2:
            first = parts[0].lower()
            last = parts[-1].strip()
            if any(p in first for p in ("adm_pay", "admission", "pay")) and ("approve" in first or (len(parts) > 2 and "approve" in parts[1].lower())):
                action = "approve"
                adm_id_str = last
            elif any(p in first for p in ("adm_pay", "admission", "pay")) and ("reject" in first or (len(parts) > 2 and "reject" in parts[1].lower())):
                action = "reject"
                adm_id_str = last

    # Check plain text commands (with admission keyword preference)
    if not action and t:
        upper_t = t.upper()
        match_approve = re.search(r'\bAPPROVE\b\s*(?:ADMISSION\s*)?([A-Z0-9_-]+)', upper_t)
        match_reject = re.search(r'\bREJECT\b\s*(?:ADMISSION\s*)?([A-Z0-9_-]+)', upper_t)
        if match_approve:
            action = "approve"
            adm_id_str = match_approve.group(1).strip()
        elif match_reject:
            action = "reject"
            adm_id_str = match_reject.group(1).strip()

    if adm_id_str:
        return action, str(adm_id_str).strip()

    return None, None


def handle_admission_payment_whatsapp_approval(sender_wa_id: str, payload_str: str, text_str: str = "") -> bool:
    """
    Webhook handler for WhatsApp button and text interactions with 'payment_approve_reject'.
    Restricts actions to Accountant (Level 1) and Super Admin (Level 2).
    """
    action, admission_identifier = parse_admission_payment_payload(payload_str, text_str)
    if not action or not admission_identifier:
        return False

    from auth_user.models import User
    from onboarding.models import Admission
    from onboarding.utils import AdmissionService
    from chat.notifications import send_whatsapp_text

    # 1. Resolve approver user by phone number
    phone_clean = str(sender_wa_id or '').strip()
    if phone_clean.startswith('+'):
        phone_clean = phone_clean[1:]
    phone_10 = phone_clean[2:] if (phone_clean.startswith('91') and len(phone_clean) == 12) else phone_clean

    candidates = list(User.objects.filter(
        Q(phone=sender_wa_id) |
        Q(phone=phone_clean) |
        Q(phone=phone_10) |
        Q(phone=f'+91{phone_10}') |
        Q(phone=f'91{phone_10}') |
        Q(phone=f'+{phone_clean}'),
        is_active=True
    ))

    if not candidates:
        logger.warning("[WA ADMISSION] No active user found for sender_wa_id=%s", sender_wa_id)
        send_whatsapp_text(
            to=sender_wa_id,
            body="Unauthorized: Your phone number is not registered as an authorized approver."
        )
        return True

    # Find candidate with approver role
    approver = None
    for c in candidates:
        if user_has_payment_role(c, PAYMENT_APPROVER_ROLES):
            approver = c
            break

    if not approver:
        logger.warning("[WA ADMISSION] User %s is not an authorized approver (role=%s, additional_roles=%s)", candidates[0].id, candidates[0].role, getattr(candidates[0], 'additional_roles', None))
        send_whatsapp_text(
            to=sender_wa_id,
            body="Unauthorized: Payment approval requires an authorized role: Accountant (Level 1) or Super Admin (Level 2)."
        )
        return True

    # 2. Fetch admission by ID or admission_code
    admission = None
    target_str = str(admission_identifier).strip()
    if target_str.isdigit():
        admission = Admission.objects.filter(id=int(target_str)).first()
    if not admission:
        admission = Admission.objects.filter(admission_code__iexact=target_str).first()
    if not admission and target_str.startswith('IIPS-'):
        num_part = target_str.replace('IIPS-', '').lstrip('0')
        if num_part.isdigit():
            admission = Admission.objects.filter(id=int(num_part)).first()

    if not admission:
        logger.warning("[WA ADMISSION] Admission identifier=%s not found.", admission_identifier)
        send_whatsapp_text(to=sender_wa_id, body=f"Admission {admission_identifier} not found.")
        return True

    adm_code = getattr(admission, 'admission_code', None) or (f"IIPS-{admission.id:06d}" if admission.id else str(admission.id))

    approver_name = getattr(approver, 'name', None) or approver.username
    is_superuser = getattr(approver, 'is_superuser', False) or user_has_payment_role(approver, {'super_admin'})
    role = approver.role
    if not is_superuser and role not in PAYMENT_APPROVER_ROLES:
        addl = getattr(approver, 'additional_roles', None) or []
        for r in PAYMENT_APPROVER_ROLES:
            if r in addl:
                role = r
                break

    # 3. Handle REJECT action
    if action == "reject":
        if admission.status == 'enrolled':
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"Admission {adm_code} ({admission.first_name}) is already enrolled and cannot be rejected."
            )
            return True

        reject_role_label = approver.get_role_display() if hasattr(approver, 'get_role_display') else role
        reject_note = f"Payment rejected via WhatsApp by {approver_name} ({reject_role_label})."
        AdmissionService.update_status(
            admission=admission,
            new_status='rejected',
            note=reject_note,
            user=approver,
        )
        from fees.models import Payment
        Payment.objects.filter(admission=admission).exclude(status__in=['verified', 'refunded']).update(
            status='rejected',
            note=reject_note,
        )
        admission.update_current_payment_history_entry('payment_rejected', {
            'payment_choice': admission.payment_choice,
            'amount': float(admission.payment_amount or admission.total_fees or 0),
            'transaction_id': admission.transaction_id,
            'status': 'rejected',
            'rejected_by': approver_name,
            'rejected_by_role': role,
            'rejected_at': timezone.now().isoformat(),
            'date': timezone.now().date().isoformat(),
            'note': reject_note,
        })
        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='admission',
                record_id=admission.id,
                is_final=True,
            )
            if approver:
                mark_approval_notification_as_read(
                    approval_type='admission',
                    record_id=admission.id,
                    user=approver,
                )
        except Exception as notif_e:
            logger.error("[WA ADMISSION] Failed to mark notification as read: %s", notif_e)

        send_whatsapp_text(
            to=sender_wa_id,
            body=f"❌ Payment for admission {adm_code} ({admission.first_name} {admission.surname}) has been REJECTED by {approver_name}."
        )
        logger.info("[WA ADMISSION] Admission %s (%s) rejected via WhatsApp by %s", admission.id, adm_code, approver.id)
        return True

    # 4. Handle APPROVE action
    if action == "approve":
        if admission.status == 'enrolled':
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"Admission {adm_code} ({admission.first_name} {admission.surname}) is already enrolled."
            )
            return True

        if admission.status == 'rejected':
            send_whatsapp_text(
                to=sender_wa_id,
                body=f"Admission {adm_code} is marked as rejected. Please reset its status in ERP before approving."
            )
            return True

        # Check approval level:
        # LEVEL 1: Pending verification
        if admission.status in ('approval_pending', 'payment_submitted', 'payment_pending'):
            role_label = approver.get_role_display() if hasattr(approver, 'get_role_display') else role.replace('_', ' ').title()
            level1_note = f"Level 1 payment approval completed via WhatsApp by {role_label} {approver_name}."
            AdmissionService.update_status(
                admission=admission,
                new_status='approved',
                note=level1_note,
                user=approver,
            )
            admission.update_current_payment_history_entry('payment_verified', {
                'payment_choice': admission.payment_choice,
                'amount': float(admission.payment_amount or admission.total_fees or 0),
                'transaction_id': admission.transaction_id,
                'status': 'level_1_approved',
                'level': 1,
                'approver_role': role,
                'verified_by': approver_name,
                'verified_at': timezone.now().isoformat(),
                'date': timezone.now().date().isoformat(),
                'note': level1_note,
            })

            # Synchronize Payment status to level_1_approved
            from fees.models import Payment
            payment = Payment.objects.filter(admission=admission).first()
            if payment:
                payment.status = 'level_1_approved'
                payment.verified_by = approver
                payment.note = level1_note
                payment.save(update_fields=['status', 'verified_by', 'note', 'updated_at'])
            else:
                mapped_mode = 'cheque' if str(admission.payment_choice).lower() in ('cheque', 'check') else ('cash' if str(admission.payment_choice).lower() == 'cash' else 'online')
                Payment.objects.create(
                    admission=admission,
                    amount=admission.payment_amount or admission.total_fees or 0,
                    payment_mode=mapped_mode,
                    transaction_ref=admission.transaction_id or '',
                    payment_proof=admission.payment_screenshot,
                    status='level_1_approved',
                    verified_by=approver,
                    payment_date=timezone.now().date(),
                    note=level1_note,
                )

            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='admission',
                    record_id=admission.id,
                    user=approver,
                    step=1,
                )
                if approver:
                    mark_approval_notification_as_read(
                        approval_type='admission',
                        record_id=admission.id,
                        user=approver,
                    )
            except Exception as notif_e:
                logger.error("[WA ADMISSION] Failed to mark notification as read: %s", notif_e)

            send_whatsapp_text(
                to=sender_wa_id,
                body=(
                    f"✅ Level 1 payment approval completed for admission {adm_code} "
                    f"({admission.first_name} {admission.surname}).\n\n"
                    f"Status is now 'Approved'. Notification dispatched to Super Admin for Level 2 (final) approval."
                )
            )

            # Send Level 2 template notification to Super Admins
            try:
                send_payment_verification_whatsapp(admission, level=2)
            except Exception as exc:
                logger.error("[WA ADMISSION] Failed to dispatch Level 2 WhatsApp notification: %s", exc)

            try:
                from core.utils import notify_users_by_role
                notify_users_by_role(
                    roles=['super_admin'],
                    title='Admission Payment Ready for Final Approval',
                    body=f"Payment for admission {adm_code} ({admission.first_name} {admission.surname}) was verified at Level 1 and requires Super Admin final approval.",
                    organization=admission.branch.organization if getattr(admission, 'branch', None) else None,
                    branch=admission.branch if getattr(admission, 'branch', None) else None,
                    email_subject=f'Final Approval Required: Admission {adm_code}',
                    metadata={'admission_id': str(admission.id), 'admission_code': adm_code, 'step': 'level_2_approval'},
                    notification_type='admission',
                )
            except Exception as exc:
                logger.error("[WA ADMISSION] Failed to notify super_admin of level 1 approval: %s", exc)
            return True

        # LEVEL 2: Admission is in 'approved' status (waiting for Super Admin)
        if admission.status == 'approved':
            if not user_has_payment_role(approver, {'super_admin'}):
                send_whatsapp_text(
                    to=sender_wa_id,
                    body=(
                        f"Admission {adm_code} has already completed Level 1 approval. "
                        f"Level 2 (final) approval must be performed by a Super Admin."
                    )
                )
                return True

            final_note = f"Level 2 final approval completed via WhatsApp by Super Admin {approver_name}."
            AdmissionService.update_status(
                admission=admission,
                new_status='enrolled',
                note=final_note,
                user=approver,
            )

            from auth_user.models import User as AuthUser
            student_user = AuthUser.objects.filter(email__iexact=admission.email, role='student').first()
            adm_no = f"ADM-{admission.id}"
            if student_user:
                try:
                    from students.utils import StudentService
                    student = StudentService.create_from_admission(admission=admission, user=student_user, acting_user=approver)
                    adm_no = student.admission_number
                except Exception as exc:
                    logger.error("[WA ADMISSION] StudentService.create_from_admission error: %s", exc)

            admission.update_current_payment_history_entry('payment_approved', {
                'payment_choice': admission.payment_choice,
                'amount': float(admission.payment_amount or admission.total_fees or 0),
                'transaction_id': admission.transaction_id,
                'status': 'verified',
                'level': 2,
                'approver_role': 'super_admin',
                'verified_by': approver_name,
                'verified_at': timezone.now().isoformat(),
                'date': timezone.now().date().isoformat(),
                'note': final_note,
            })

            try:
                from chat.notifications import mark_approval_notification_as_read
                mark_approval_notification_as_read(
                    approval_type='admission',
                    record_id=admission.id,
                    is_final=True,
                )
                if approver:
                    mark_approval_notification_as_read(
                        approval_type='admission',
                        record_id=admission.id,
                        user=approver,
                    )
            except Exception as notif_e:
                logger.error("[WA ADMISSION] Failed to mark notification as read: %s", notif_e)

            # Synchronize Payment status to verified and link student
            from fees.models import Payment
            from fees.services import send_payment_receipt
            from fees.utils import update_student_fee_status
            student_fee = None
            if 'student' in locals() and student and hasattr(student, 'student_fees'):
                student_fee = student.student_fees.first()

            payment = Payment.objects.filter(admission=admission).first()
            if payment:
                payment.status = 'verified'
                if student_user and 'student' in locals() and student:
                    try:
                        payment.student = student
                    except Exception:
                        pass
                if student_fee and not payment.student_fee:
                    payment.student_fee = student_fee
                payment.verified_by = approver
                payment.verified_at = timezone.now()
                payment.note = final_note
                payment.save(update_fields=['status', 'student', 'student_fee', 'verified_by', 'verified_at', 'note', 'updated_at'])
            else:
                mapped_mode = 'cheque' if str(admission.payment_choice).lower() in ('cheque', 'check') else ('cash' if str(admission.payment_choice).lower() == 'cash' else 'online')
                student_obj = None
                try:
                    from students.models import Student
                    if 'student' in locals() and isinstance(student, Student):
                        student_obj = student
                except Exception:
                    pass
                payment = Payment.objects.create(
                    admission=admission,
                    student=student_obj,
                    student_fee=student_fee,
                    amount=admission.payment_amount or admission.total_fees or 0,
                    payment_mode=mapped_mode,
                    transaction_ref=admission.transaction_id or '',
                    payment_proof=admission.payment_screenshot,
                    status='verified',
                    recorded_by=approver,
                    verified_by=approver,
                    verified_at=timezone.now(),
                    payment_date=timezone.now().date(),
                    note=final_note,
                )

            if payment.student_fee_id:
                try:
                    update_student_fee_status(payment.student_fee_id)
                except Exception as fee_err:
                    logger.error("[WA ADMISSION] Failed to update fee status: %s", fee_err)

            try:
                send_payment_receipt(payment)
            except Exception as exc:
                logger.error("[WA ADMISSION] Failed to send receipt: %s", exc)

            send_whatsapp_text(
                to=sender_wa_id,
                body=(
                    f"🎉 Level 2 final approval completed! Admission {adm_code} "
                    f"({admission.first_name} {admission.surname}) is now enrolled.\n\n"
                    f"Admission No: {adm_no}\n"
                    f"Student profile created & login credentials dispatched."
                )
            )
            logger.info("[WA ADMISSION] Admission %s (%s) enrolled via WhatsApp by Super Admin %s", admission.id, adm_code, approver.id)
            return True

    return False



def send_new_admission_completed_notification(admission, student):
    """
    Sends notification when an admission is completed and the Student profile has been created.
    Notifies super_admin, branch_manager, admin_senior_executive, accountant, counsellor,
    and specifically the assigned counsellor (if any).
    """
    try:
        from core.utils import notify_users_by_role
        from chat.notifications import send_system_notification

        student_name = f"{student.first_name} {student.surname or ''}".strip()
        adm_no = student.admission_number or f"ADM-{admission.id}"
        course_display = getattr(student, 'get_course_display', lambda: student.course)() if hasattr(student, 'get_course_display') else (student.course or '')

        branch = student.branch or getattr(admission, 'branch', None)
        org = getattr(branch, 'organization', None) if branch else None

        title = f"New Admission Completed: {student_name}"
        body = (
            f"Admission #{admission.id} completed. "
            f"Student {student_name} enrolled with Admission No: {adm_no} for {course_display}."
        )
        metadata = {
            "admission_id": str(admission.id),
            "student_id": str(student.id),
            "admission_number": str(adm_no),
            "route": f"/students/{student.id}",
            "type": "new_admission_completed",
            "skip_whatsapp": True,
        }

        # 1. Notify administrative roles in the branch/org
        roles_to_notify = ['super_admin', 'branch_manager', 'admin_senior_executive', 'accountant', 'counsellor']
        notify_users_by_role(
            roles=roles_to_notify,
            title=title,
            body=body,
            organization=org,
            branch=branch,
            metadata=metadata,
            notification_type='admission',
        )

        # 2. Targeted notification for the assigned counsellor if assigned
        assigned_counsellor = getattr(student, 'assigned_counsellor', None) or getattr(admission, 'assigned_counsellor', None)
        if assigned_counsellor and hasattr(assigned_counsellor, 'id'):
            try:
                counsellor_title = f"Admission Enrolled: {student_name}"
                counsellor_body = f"Your student {student_name} has been enrolled! Admission No: {adm_no} ({course_display})."
                send_system_notification(
                    user_id=str(assigned_counsellor.id),
                    title=counsellor_title,
                    body=counsellor_body,
                    metadata=metadata,
                    notification_type='admission',
                )
            except Exception as c_err:
                logger.error("[NEW ADMISSION NOTIF] Failed notifying counsellor %s: %s", assigned_counsellor.id, c_err)

        logger.info("[NEW ADMISSION NOTIF] New admission notification sent for student %s (admission %s)", adm_no, admission.id)

    except Exception as e:
        logger.error("[NEW ADMISSION NOTIF] Error sending new admission notification: %s", e)


def send_post_payment_document_reminder(admission):
    """
    After successful online Razorpay ADM payment (or enrollment), sends a WhatsApp message
    to student/parent with receipt details + direct link to fill remaining admission documents.
    Reuses patterns from build_payment_approve_reject_components for structured messaging.
    Attaches receipt PDF via send_whatsapp_media if available.
    """
    try:
        from chat.notifications import send_whatsapp_with_fallback, send_whatsapp_media
        from core.sender import WhatsAppSender
        from fees.models import Payment

        student_name = " ".join(
            f"{getattr(admission, 'first_name', '')} {getattr(admission, 'surname', '')}".split()
        ).strip() or "Student"

        # Build document upload link (frontend student portal pre-filled with admission_id)
        frontend_base = getattr(
            settings,
            'FRONTEND_BASE_URL',
            'https://insightinstitute-fufvf3dbe0grg2b3.centralindia-01.azurewebsites.net'
        )
        adm_code = (
            getattr(admission, 'admission_code', None)
            or getattr(admission, 'admission_number', None)
            or f"IIPS-{getattr(admission, 'id', 0):06d}"
        )
        doc_link = (
            f"{frontend_base.rstrip('/')}/insight/student/admission-form"
            f"?id={adm_code}"
        )

        # Try to attach latest verified receipt PDF
        pdf_url = None
        try:
            latest_payment = (
                Payment.objects.filter(admission=admission, status='verified')
                .order_by('-created_at')
                .first()
            )
            if (
                latest_payment
                and getattr(latest_payment, 'payment_document', None)
                and latest_payment.payment_document.name
            ):
                pdf_url = latest_payment.payment_document.url
        except Exception as pdf_err:
            logger.debug(f"[ADM Document Reminder] Could not resolve PDF for {admission.id}: {pdf_err}")

        receipt_number = f"ADM-{getattr(admission, 'id', 'N/A')}"
        amount = float(getattr(admission, 'payment_amount', 0) or 0)

        body = (
            f"✅ *Payment Confirmed — Complete Your Admission*\n\n"
            f"Dear {student_name},\n\n"
            f"Your payment of ₹{amount:,.0f} has been received (Receipt: {receipt_number}).\n\n"
            f"📋 Next step: Please fill/upload the remaining admission documents using "
            f"the secure link below:\n\n"
            f"{doc_link}\n\n"
            f"Login credentials (if not already received) will follow shortly.\n"
            f"Contact your counsellor for assistance.\n\n"
            f"Thank you!\nInsight Institute of Professional Studies"
        )

        # Build clean phone list (student + father)
        raw_phones = []
        if getattr(admission, 'phone_student', None):
            raw_phones.append(str(admission.phone_student))
        if getattr(admission, 'phone_father', None):
            raw_phones.append(str(admission.phone_father))

        phones = []
        seen_phones = set()
        for p in raw_phones:
            cleaned = WhatsAppSender.clean_phone(p) if hasattr(WhatsAppSender, 'clean_phone') else str(p).strip().replace('+', '')
            if cleaned and len(cleaned) >= 10 and cleaned not in seen_phones:
                seen_phones.add(cleaned)
                phones.append(cleaned)

        if not phones:
            logger.warning(f"[ADM Document Reminder] No valid phones for admission {admission.id}")
            return

        for phone in phones:
            try:
                if pdf_url:
                    send_whatsapp_media(
                        to=phone,
                        link=pdf_url,
                        media_type="document",
                        caption=body[:1024],  # WhatsApp caption limit
                        filename=f"Receipt_{receipt_number}.pdf",
                    )
                else:
                    send_whatsapp_with_fallback(
                        to=phone,
                        fallback_body=body,
                    )
                logger.info(
                    f"[ADM Document Reminder] Sent to {phone} for admission {admission.id} "
                    f"(link: {doc_link})"
                )
            except Exception as send_err:
                logger.error(f"[ADM Document Reminder] Failed to {phone}: {send_err}")

    except Exception as e:
        logger.error(
            f"[ADM Document Reminder] Failed for admission {getattr(admission, 'id', None)}: {e}",
            exc_info=True,
        )
