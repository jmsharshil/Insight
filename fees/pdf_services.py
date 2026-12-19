import logging
import sys
import hashlib
from io import BytesIO
from django.template.loader import get_template
from django.conf import settings
from core.number_utils import num2words
from asgiref.sync import async_to_sync

# ── Python 3.8 compat: hashlib.md5 doesn't support usedforsecurity kwarg.
# reportlab 4.x and xhtml2pdf pass it, causing TypeError on Python 3.8.
if sys.version_info < (3, 9):
    _original_md5 = hashlib.md5

    def _md5_compat(*args, **kwargs):
        kwargs.pop('usedforsecurity', None)
        return _original_md5(*args, **kwargs)

    hashlib.md5 = _md5_compat

logger = logging.getLogger(__name__)

DEFAULT_RECEIPT_LOGO_URL = 'https://insightsinstitutes.blob.core.windows.net/media/IIPS_logo.png'
_WATERMARK_LOGO_CACHE = {}


def _get_watermark_logo_png_bytes(logo_url=None, opacity: float = 0.12):
    """
    Fetch (or decode) the institute logo and return translucent PNG bytes suitable
    for drawing as a centered background watermark on PDF receipts.
    Results are cached in memory per (source, opacity). Returns None on failure.
    """
    source = (logo_url or DEFAULT_RECEIPT_LOGO_URL or '').strip()
    if not source:
        return None

    cache_key = (source, round(float(opacity), 3))
    if cache_key in _WATERMARK_LOGO_CACHE:
        return _WATERMARK_LOGO_CACHE[cache_key]

    try:
        import os
        import base64
        from PIL import Image

        raw_bytes = None
        if source.startswith('data:image/') and ';base64,' in source:
            raw_bytes = base64.b64decode(source.split(';base64,', 1)[1])
        elif source.startswith(('http://', 'https://')):
            import requests
            resp = requests.get(source, timeout=3)
            if resp.status_code == 200 and resp.content:
                raw_bytes = resp.content
        elif os.path.isfile(source):
            with open(source, 'rb') as f:
                raw_bytes = f.read()

        if not raw_bytes:
            return None

        img = Image.open(BytesIO(raw_bytes)).convert('RGBA')
        pixels = list(img.getdata())

        # If image has no transparency (e.g. solid white background), strip near-white background
        has_transparency = any(p[3] < 250 for p in pixels)
        alpha_factor = max(0.0, min(1.0, float(opacity)))
        faded = []
        for r, g, b, a in pixels:
            if not has_transparency and r > 245 and g > 245 and b > 245:
                faded.append((255, 255, 255, 0))
            else:
                faded.append((r, g, b, int(a * alpha_factor)))
        img.putdata(faded)

        bbox = img.getbbox()
        if bbox:
            img = img.crop(bbox)

        out = BytesIO()
        img.save(out, format='PNG')
        png_bytes = out.getvalue()
        _WATERMARK_LOGO_CACHE[cache_key] = png_bytes
        return png_bytes
    except Exception as exc:
        logger.warning(f"Failed to prepare receipt watermark logo from '{source[:80]}': {exc}")
        return None


def resolve_receipt_batch_name(payment=None, admission=None, student=None):
    """
    Resolve the student's assigned batch name for payment receipts.

    Priority:
      1. Assigned student's primary Batch (`student.batch.name`)
      2. Assigned student's `current_batch_name`
      3. Assigned student's latest `BatchStudent` enrollment (`batch.name`)
      4. FeeStructure's linked batch (`student_fee.fee_structure.batch.name`)
      5. Admission's linked batch or fee_structure batch
      6. Admission's course string (fallback only if no batch is assigned yet)
      7. 'N/A'
    """
    try:
        resolved_student = student
        if resolved_student is None and payment is not None:
            resolved_student = getattr(payment, 'student', None)

        resolved_admission = admission
        if resolved_admission is None and payment is not None:
            resolved_admission = getattr(payment, 'admission', None)
        if resolved_admission is None and resolved_student is not None:
            try:
                resolved_admission = getattr(resolved_student, 'admission', None)
            except Exception:
                resolved_admission = None

        # If we have an admission but no student object on the payment yet,
        # look up the student created for this admission.
        if resolved_student is None and resolved_admission is not None:
            try:
                resolved_student = getattr(resolved_admission, 'student_profile', None)
            except Exception:
                resolved_student = None
            if resolved_student is None and getattr(resolved_admission, 'pk', None):
                try:
                    from students.models import Student
                    resolved_student = (
                        Student.objects.select_related('batch')
                        .filter(admission_id=resolved_admission.pk)
                        .first()
                    )
                except Exception:
                    resolved_student = None

        # 1-3. Check student's assigned batch
        if resolved_student is not None:
            student_batch = getattr(resolved_student, 'batch', None)
            if student_batch and getattr(student_batch, 'name', None):
                return student_batch.name

            current_batch_name = (getattr(resolved_student, 'current_batch_name', '') or '').strip()
            if current_batch_name:
                return current_batch_name

            # Re-check DB in case the in-memory student instance is stale
            # (e.g. auto_assign_batch updated Student via queryset.update()).
            if getattr(resolved_student, 'pk', None):
                try:
                    from students.models import Student
                    fresh_student = (
                        Student.objects.select_related('batch')
                        .filter(pk=resolved_student.pk)
                        .first()
                    )
                    if fresh_student is not None:
                        if fresh_student.batch and fresh_student.batch.name:
                            return fresh_student.batch.name
                        fresh_name = (fresh_student.current_batch_name or '').strip()
                        if fresh_name:
                            return fresh_name
                except Exception:
                    pass

                try:
                    from batches.models import BatchStudent
                    latest_enrollment = (
                        BatchStudent.objects.select_related('batch')
                        .filter(student_id=resolved_student.pk)
                        .order_by('-enrolled_at')
                        .first()
                    )
                    if latest_enrollment and latest_enrollment.batch and latest_enrollment.batch.name:
                        return latest_enrollment.batch.name
                except Exception:
                    pass

        # 4. Fee structure's batch
        if (
            payment is not None
            and getattr(payment, 'student_fee', None)
            and getattr(payment.student_fee, 'fee_structure', None)
            and getattr(payment.student_fee.fee_structure, 'batch', None)
            and getattr(payment.student_fee.fee_structure.batch, 'name', None)
        ):
            return payment.student_fee.fee_structure.batch.name

        # 5. Admission's batch or fee_structure batch
        if resolved_admission is not None:
            adm_batch = getattr(resolved_admission, 'batch', None)
            if adm_batch and getattr(adm_batch, 'name', None):
                return adm_batch.name
            adm_fs = getattr(resolved_admission, 'fee_structure', None)
            if adm_fs and getattr(adm_fs, 'batch', None) and getattr(adm_fs.batch, 'name', None):
                return adm_fs.batch.name
            # 6. Last fallback: admission course
            if getattr(resolved_admission, 'course', None):
                return str(resolved_admission.course)
    except Exception:
        pass

    return 'N/A'


def _ordinal(number: int) -> str:
    """Return English ordinal string for positive integers (1 -> '1st', 2 -> '2nd', ...)."""
    if 11 <= (number % 100) <= 13:
        suffix = 'th'
    else:
        suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    return f"{number}{suffix}"


def resolve_receipt_payment_type_and_installment(payment, admission=None):
    """
    Determine `(payment_type, installment_info)` for a payment receipt.

    `payment_type` is one of `'token'`, `'full'`, `'installment'`.
    `installment_info` is a dict:
        {
            'installment_number': int | None,
            'total_installments': int | None,
            'installment_ordinal': str,   # e.g. '1st', '2nd', '3rd', '4th'
            'installment_label': str,     # e.g. '2nd Installment (2 of 4)'
        }
    """
    empty_info = {
        'installment_number': None,
        'total_installments': None,
        'installment_ordinal': '',
        'installment_label': '',
    }
    if payment is None:
        return 'installment', empty_info

    if getattr(payment, 'fee_type', 'institute') == 'icsi':
        return 'icsi_fees', empty_info

    resolved_admission = admission
    if resolved_admission is None:
        resolved_admission = getattr(payment, 'admission', None)
    if resolved_admission is None and getattr(payment, 'student', None):
        try:
            resolved_admission = getattr(payment.student, 'admission', None)
        except Exception:
            resolved_admission = None

    from decimal import Decimal

    try:
        student_fee = getattr(payment, 'student_fee', None)
        student_fee_total = student_fee.total_amount if student_fee else None
        student_fee_discount = (
            getattr(student_fee, 'discount', Decimal('0')) or Decimal('0')
            if student_fee else Decimal('0')
        )
        student_fee_net_total = (
            max(Decimal('0'), Decimal(str(student_fee_total)) - Decimal(str(student_fee_discount)))
            if student_fee_total is not None
            else None
        )
    except Exception:
        student_fee = None
        student_fee_total = None
        student_fee_net_total = None

    # Inspect linked InstallmentItem chronology first
    inst_item = getattr(payment, 'installment_item', None)
    plan_item_ids = []
    linked_position = None
    if inst_item is not None and getattr(inst_item, 'plan_id', None):
        try:
            from .models import InstallmentItem
            plan_item_ids = list(
                InstallmentItem.objects.filter(plan_id=inst_item.plan_id)
                .order_by('due_date', 'id')
                .values_list('id', flat=True)
            )
            if inst_item.id in plan_item_ids:
                linked_position = plan_item_ids.index(inst_item.id) + 1
        except Exception:
            plan_item_ids = []
            linked_position = None

    total_plan_items = len(plan_item_ids)

    # Check if student_fee has an approved/active/completed multi-installment plan (>1 item)
    active_multi_plan_count = 0
    if student_fee is not None and getattr(student_fee, 'pk', None):
        try:
            from .models import InstallmentPlan
            plan = (
                InstallmentPlan.objects.filter(
                    student_fee_id=student_fee.pk,
                    status__in=('approved', 'active', 'completed'),
                )
                .order_by('-created_at')
                .first()
            )
            if plan is not None:
                plan_count = plan.items.count()
                if plan_count > 1:
                    active_multi_plan_count = plan_count
        except Exception:
            active_multi_plan_count = 0

    has_multi_installment_plan = (total_plan_items > 1) or (active_multi_plan_count > 1)

    # Check chronological prior institute payments on this StudentFee so we can:
    #  1) avoid misclassifying a later remaining-fee payment as token when token == remaining
    #  2) detect remaining-fee full payments (token + remaining == net_total) as 'full'
    prior_institute_payment_exists = False
    prior_approved_institute_paid = Decimal('0')
    if student_fee is not None and getattr(student_fee, 'pk', None):
        try:
            from .models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
            inst_payments = list(
                Payment.objects.filter(
                    student_fee_id=student_fee.pk,
                    fee_type='institute',
                )
                .exclude(status__in=('rejected', 'bounced'))
                .order_by('payment_date', 'created_at', 'id')
                .values('id', 'amount', 'status')
            )
            pay_pk = getattr(payment, 'pk', None)
            for row in inst_payments:
                if pay_pk is not None and row['id'] == pay_pk:
                    break
                prior_institute_payment_exists = True
                if row['status'] in FINAL_APPROVED_PAYMENT_STATUSES:
                    prior_approved_institute_paid += Decimal(str(row['amount'] or 0))
        except Exception:
            pass

    # Determine payment_type
    payment_type = 'installment'
    is_admission_token = False
    if resolved_admission is not None and student_fee_total is not None and not prior_institute_payment_exists:
        try:
            adm_payment_type = getattr(resolved_admission, 'payment_type', None)
            adm_payment_amount = getattr(resolved_admission, 'payment_amount', None)
            if (
                adm_payment_amount is not None
                and payment.amount == adm_payment_amount
                and payment.amount < student_fee_total
                and (adm_payment_type == 'token' or (linked_position is None and total_plan_items <= 1))
            ):
                # Never classify 2nd+ installment items as token even if amounts match
                if linked_position is None or linked_position == 1:
                    is_admission_token = True
        except TypeError:
            pass

    if is_admission_token:
        payment_type = 'token'
    elif linked_position is not None and total_plan_items > 1:
        # Explicitly linked to an item in a multi-installment plan
        payment_type = 'installment'
    elif student_fee_net_total is not None:
        try:
            payment_amount_dec = Decimal(str(payment.amount or 0))
            if payment_amount_dec >= student_fee_net_total:
                payment_type = 'full'
            elif (
                not has_multi_installment_plan
                and student_fee_net_total > Decimal('0')
                and (prior_approved_institute_paid + payment_amount_dec) >= (student_fee_net_total - Decimal('0.01'))
            ):
                # Remaining fee payment after token (Online / Cash / Cheque) that settles the full balance
                payment_type = 'full'
            elif (
                not has_multi_installment_plan
                and student_fee_net_total > Decimal('0')
                and prior_approved_institute_paid == Decimal('0')
            ):
                # Fallback when token payment wasn't linked to student_fee FK, but student_fee is now fully paid
                from .models import FINAL_APPROVED_PAYMENT_STATUSES
                sf_paid = Decimal(str(getattr(student_fee, 'amount_paid', 0) or 0))
                if (
                    getattr(payment, 'status', None) in FINAL_APPROVED_PAYMENT_STATUSES
                    and sf_paid >= (student_fee_net_total - Decimal('0.01'))
                ):
                    payment_type = 'full'
        except TypeError:
            pass
    elif resolved_admission is not None and getattr(resolved_admission, 'payment_type', None):
        raw_pt = str(resolved_admission.payment_type).strip().lower()
        if raw_pt in ('full', 'full_payment'):
            payment_type = 'full'
        elif raw_pt == 'token':
            payment_type = 'token'
        else:
            payment_type = 'installment'

    if payment_type != 'installment':
        return payment_type, empty_info

    # Resolve installment chronology (1, 2, 3, 4, ...)
    installment_number = linked_position
    total_installments = total_plan_items if total_plan_items > 0 else None

    if installment_number is None and active_multi_plan_count > 1 and student_fee is not None and getattr(student_fee, 'pk', None):
        try:
            from .models import Payment
            total_installments = active_multi_plan_count
            prior_payments = list(
                Payment.objects.filter(student_fee_id=student_fee.pk, fee_type='institute')
                .exclude(status__in=('rejected', 'bounced'))
                .order_by('payment_date', 'created_at', 'id')
                .values_list('id', flat=True)
            )
            if getattr(payment, 'pk', None) in prior_payments:
                installment_number = prior_payments.index(payment.pk) + 1
            else:
                installment_number = len(prior_payments) + 1
        except Exception:
            pass

    if installment_number is None:
        return payment_type, empty_info

    ordinal = _ordinal(installment_number)
    if total_installments and total_installments > 1:
        label = f"{ordinal} Installment ({installment_number} of {total_installments})"
    else:
        label = f"{ordinal} Installment"

    return payment_type, {
        'installment_number': installment_number,
        'total_installments': total_installments,
        'installment_ordinal': ordinal,
        'installment_label': label,
    }


def resolve_payment_type_display(
    payment=None,
    admission=None,
    *,
    is_partial: bool = False,
    is_admission_payment: bool = None,
) -> str:
    """
    Resolve a human-readable payment type label for receipts & WhatsApp messages
    (e.g. 'Full Payment', 'Token Payment', 'Installment/Finance',
    'Remaining Fee', '2nd Installment (2 of 4)').
    """
    if payment is not None and getattr(payment, 'fee_type', 'institute') == 'icsi':
        return 'ICSI Fees'

    resolved_admission = admission
    if resolved_admission is None and payment is not None:
        resolved_admission = getattr(payment, 'admission', None)
    if resolved_admission is None and payment is not None and getattr(payment, 'student', None):
        try:
            resolved_admission = getattr(payment.student, 'admission', None)
        except Exception:
            resolved_admission = None

    raw_adm_pt = getattr(resolved_admission, 'payment_type', None) if resolved_admission is not None else None
    adm_pt = raw_adm_pt.strip().lower() if isinstance(raw_adm_pt, str) else ''

    note_raw = getattr(payment, 'note', '') if payment is not None else ''
    note_lower = note_raw.lower() if isinstance(note_raw, str) else ''
    if 'remaining' in note_lower:
        return 'Remaining Fee'

    if payment is not None:
        pt_code, inst_info = resolve_receipt_payment_type_and_installment(payment, admission=resolved_admission)
        if pt_code == 'installment' and inst_info.get('installment_label'):
            return inst_info['installment_label']

        if is_admission_payment is False:
            if pt_code == 'full':
                return 'Full Payment'
            student_fee = getattr(payment, 'student_fee', None)
            if student_fee is not None:
                try:
                    if payment.amount < student_fee.total_amount:
                        if adm_pt == 'token':
                            return 'Remaining Fee'
                        if adm_pt == 'finance':
                            return 'Installment/Finance'
                        return 'Installment'
                except TypeError:
                    pass
            if pt_code == 'token':
                return 'Token Payment'
            if adm_pt == 'finance':
                return 'Installment/Finance'
            return 'Installment'

        if adm_pt == 'finance':
            return 'Installment/Finance'
        if adm_pt in ('full', 'full_payment'):
            return 'Full Payment'
        if adm_pt == 'token':
            if pt_code == 'full':
                return 'Full Payment'
            return 'Token Payment'
        if pt_code == 'full':
            return 'Full Payment'
        if pt_code == 'token':
            return 'Token Payment'
        return 'Installment'

    if adm_pt in ('full', 'full_payment'):
        return 'Full Payment'
    if adm_pt == 'token':
        return 'Token Payment'
    if adm_pt == 'finance':
        return 'Installment/Finance'
    if adm_pt == 'installment':
        return 'Installment'
    if resolved_admission is not None and hasattr(resolved_admission, 'get_payment_type_display'):
        try:
            disp = resolved_admission.get_payment_type_display()
            if isinstance(disp, str) and disp.strip():
                return disp.strip()
        except Exception:
            pass
    return 'Token Payment' if is_partial else 'Full Payment'


def _reportlab_receipt_pdf(context):
    """
    Generate a receipt PDF using reportlab (pure Python, no system libs needed).
    Serves as a reliable fallback when WeasyPrint/Playwright/xhtml2pdf all fail.
    Accepts the same `context` dict as the Django template.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm, mm
    from reportlab.lib.colors import HexColor, black, white
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=1.5 * cm, rightMargin=1.5 * cm,
        topMargin=1.5 * cm, bottomMargin=1.5 * cm,
    )

    orange = HexColor('#ed7c31')
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle('ReceiptTitle', parent=styles['Title'],
                                  fontSize=22, textColor=white, alignment=TA_CENTER)
    heading_style = ParagraphStyle('ReceiptHeading', parent=styles['Heading2'],
                                    fontSize=14, textColor=orange, alignment=TA_CENTER)
    label_style = ParagraphStyle('Label', parent=styles['Normal'],
                                  fontSize=11, textColor=black, leading=16)
    value_style = ParagraphStyle('Value', parent=styles['Normal'],
                                  fontSize=11, textColor=HexColor('#333333'), leading=16)
    small_style = ParagraphStyle('Small', parent=styles['Normal'],
                                  fontSize=9, textColor=HexColor('#666666'), leading=12)

    elements = []

    inst_name_style = ParagraphStyle('InstName', parent=styles['Normal'],
                                     fontSize=12, textColor=orange, fontName='Helvetica-Bold', leading=14)
    inst_sub_style = ParagraphStyle('InstSub', parent=styles['Normal'],
                                    fontSize=8.5, textColor=HexColor('#555555'), fontName='Helvetica-Bold', leading=11)
    inst_addr_style = ParagraphStyle('InstAddr', parent=styles['Normal'],
                                     fontSize=7.5, textColor=HexColor('#333333'), leading=10)
    inst_contact_style = ParagraphStyle('InstContact', parent=styles['Normal'],
                                        fontSize=7.5, textColor=orange, fontName='Helvetica-Bold', leading=10)

    # Header: Institute info
    header_left = [
        Paragraph('INSIGHT INSTITUTE OF PROFESSIONAL STUDIES', inst_name_style),
        Paragraph('(Exclusively for CS - Since 2012)', inst_sub_style),
        Spacer(1, 1 * mm),
        Paragraph('<b>ADDRESS:</b> SF/201, RATNA HIGH STREET, BESIDE CROMA,<br/>'
                  'NEAR NARANPURA CROSS ROAD, ANKUR ROAD,<br/>'
                  'NARANPURA, AHMEDABAD : 380013.', inst_addr_style),
        Spacer(1, 1 * mm),
        Paragraph('77780 50578 | 99745 45456 &nbsp;|&nbsp; '
                  '<font color="#666666" name="Helvetica">www.insightinstitute.co &bull; insightinstitute.ips@gmail.com</font>', inst_contact_style),
    ]

    header_data = [[header_left]]
    header_table = Table(header_data, colWidths=[doc.width])
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LINEBELOW', (0, 0), (-1, 0), 2, orange),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
    ]))
    elements.append(header_table)
    elements.append(Spacer(1, 5 * mm))

    # Title bar
    title_data = [[Paragraph('RECEIPT', title_style)]]
    title_table = Table(title_data, colWidths=[doc.width])
    title_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), orange),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('ROUNDEDCORNERS', [4, 4, 4, 4]),
    ]))
    elements.append(title_table)
    elements.append(Spacer(1, 5 * mm))

    subtitle = Paragraph('Experience - Expertise - Excellence', heading_style)
    elements.append(subtitle)
    elements.append(Spacer(1, 8 * mm))

    # Receipt No & Date row
    meta_data = [
        [
            Paragraph(f'<b>Receipt Date:</b> {context.get("receipt_date", "")}', label_style),
            Paragraph(f'<b>Receipt No:</b> <font size="13">{context.get("receipt_no", "")}</font>', label_style),
        ]
    ]
    meta_table = Table(meta_data, colWidths=[doc.width * 0.5, doc.width * 0.5])
    meta_table.setStyle(TableStyle([
        ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
    ]))
    elements.append(meta_table)
    elements.append(Spacer(1, 5 * mm))

    # Details rows
    raw_amount = context.get('amount', '')
    safe_amount = str(raw_amount).replace('\u20b9', 'Rs. ')
    details = [
        ('Received From M/s.', context.get('student_name', 'N/A')),
        ('Amount', safe_amount),
        ('Amount in Words', context.get('amount_words', '')),
        ('Batch', context.get('batch_name', 'N/A')),
    ]
    installment_label = (context.get('installment_label') or '').strip()
    if installment_label:
        details.append(('Installment', installment_label))
    for lbl, val in details:
        row = Table(
            [[Paragraph(f'<b>{lbl}:</b>', label_style),
              Paragraph(str(val), value_style)]],
            colWidths=[doc.width * 0.3, doc.width * 0.7],
        )
        row.setStyle(TableStyle([
            ('LINEBELOW', (1, 0), (1, 0), 0.5, HexColor('#999999')),
            ('VALIGN', (0, 0), (-1, -1), 'BOTTOM'),
        ]))
        elements.append(row)
        elements.append(Spacer(1, 2 * mm))

    elements.append(Spacer(1, 3 * mm))

    # Payment type checkboxes
    pt = context.get('payment_type', 'installment')
    installment_ordinal = (context.get('installment_ordinal') or '').strip()
    installment_cb_label = (
        f"Installment ({installment_ordinal})"
        if pt == 'installment' and installment_ordinal
        else 'Installment'
    )
    checks = []
    for key, label in [('token', 'Token'), ('full', 'Full Payment'), ('installment', installment_cb_label)]:
        mark = '✓' if pt == key else '  '
        checks.append(f'[ {mark} ] {label}')
    elements.append(Paragraph('    '.join(checks), label_style))
    elements.append(Spacer(1, 3 * mm))

    # Payment mode checkboxes
    pm = (context.get('payment_mode', '') or '').lower()
    mode_checks = []
    for keys, label in [(['cash'], 'Cash'), (['cheque', 'dd'], 'Cheque'), (['online', 'upi'], 'Online')]:
        mark = '✓' if pm in keys else '  '
        mode_checks.append(f'[ {mark} ] {label}')
    elements.append(Paragraph(f'<b>By</b>    ' + '    '.join(mode_checks), label_style))
    elements.append(Spacer(1, 5 * mm))

    # Transaction details
    tx_details = [
        ('Cheque / Transaction No.', context.get('transaction_ref', 'N/A')),
        ('Cheque/Transaction Date', context.get('transaction_date', '')),
    ]
    for lbl, val in tx_details:
        row = Table(
            [[Paragraph(f'<b>{lbl}:</b>', label_style),
              Paragraph(str(val), value_style)]],
            colWidths=[doc.width * 0.35, doc.width * 0.65],
        )
        row.setStyle(TableStyle([
            ('LINEBELOW', (1, 0), (1, 0), 0.5, HexColor('#999999')),
            ('VALIGN', (0, 0), (-1, -1), 'BOTTOM'),
        ]))
        elements.append(row)
        elements.append(Spacer(1, 2 * mm))

    elements.append(Spacer(1, 15 * mm))

    # Footer
    footer_note_style = ParagraphStyle('FooterNote', parent=styles['Normal'],
                                       fontSize=8, textColor=HexColor('#666666'),
                                       fontName='Helvetica-Oblique', leading=11)
    footer_data = [
        [
            Paragraph(
                '<b>Note:</b> This is an electronically generated receipt.<br/>'
                'No physical signature is required.', footer_note_style),
            Paragraph(
                'FOR, Insight Institute of Professional Studies<br/><br/><br/>'
                '<i>(Electronically Generated)</i><br/><br/>'
                '<b>Authorised Signatory</b>',
                ParagraphStyle('Footer', parent=small_style, alignment=TA_RIGHT)),
        ]
    ]
    footer_table = Table(footer_data, colWidths=[doc.width * 0.55, doc.width * 0.45])
    footer_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    elements.append(footer_table)

    # Measure exact vertical offset of the bottom of the orange RECEIPT bar
    # so the watermark logo starts cleanly right underneath it.
    _, header_h = header_table.wrap(doc.width, doc.height)
    _, title_h = title_table.wrap(doc.width, doc.height)
    receipt_bar_offset_from_top = doc.topMargin + header_h + (5 * mm) + title_h

    # Background institute logo watermark (drawn before page flowables)
    wm_bytes = _get_watermark_logo_png_bytes(
        context.get('logo_url') or DEFAULT_RECEIPT_LOGO_URL,
        opacity=0.12,
    )

    def _draw_logo_watermark(canvas_obj, doc_obj):
        if not wm_bytes:
            return
        try:
            from reportlab.lib.utils import ImageReader
            page_w, page_h = doc_obj.pagesize
            top_y = page_h - receipt_bar_offset_from_top - (3 * mm)
            max_w = 19.8 * cm
            max_h = min(20.8 * cm, max(top_y - doc_obj.bottomMargin, 5 * cm))
            x = (page_w - max_w) / 2.0
            y = top_y - max_h
            canvas_obj.saveState()
            canvas_obj.drawImage(
                ImageReader(BytesIO(wm_bytes)),
                x,
                y,
                width=max_w,
                height=max_h,
                mask='auto',
                preserveAspectRatio=True,
                anchor='n',
            )
            canvas_obj.restoreState()
        except Exception as wm_err:
            logger.warning(f"Failed to draw receipt watermark logo: {wm_err}")

    doc.build(elements, onFirstPage=_draw_logo_watermark, onLaterPages=_draw_logo_watermark)
    buffer.seek(0)
    return buffer


def playwright_pdf(html: str) -> BytesIO:
    """Helper for Playwright fallback using async_to_sync + Chromium for accurate
    CSS/watermark rendering (used when WeasyPrint fails on fonts or complex layouts).
    """
    try:
        from playwright.async_api import async_playwright

        async def _render():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html, wait_until="networkidle")
                pdf_bytes = await page.pdf(
                    format="A4",
                    print_background=True,
                    margin={"top": "1cm", "right": "1cm", "bottom": "1cm", "left": "1cm"},
                )
                await browser.close()
                return pdf_bytes

        pdf_bytes = async_to_sync(_render)()
        buffer = BytesIO(pdf_bytes)
        buffer.seek(0)
        return buffer
    except ImportError:
        logger.error(
            "Playwright not installed. Cannot use PDF fallback. "
            "Install with: pip install playwright && playwright install chromium"
        )
        return None
    except Exception as pw_err:
        logger.error(f"Playwright fallback failed: {pw_err}", exc_info=True)
        return None

def generate_payment_receipt_pdf(payment):
    """
    Generate a professional PDF receipt. Primary: WeasyPrint (with FontConfiguration
    + Indian-rupee num2words). On exception or empty buffer, falls back to Playwright
    via dedicated helper (async_to_sync). Returns (BytesIO, method) tuple or (None, None).
    """
    try:
        template = get_template('fees/receipt.html')
        
        # Determine payment type (token vs full vs installment) + installment chronology
        admission = getattr(payment, 'admission', None)
        if not admission and payment.student:
            try:
                admission = getattr(payment.student, 'admission', None)
            except Exception:
                admission = None

        payment_type, installment_info = resolve_receipt_payment_type_and_installment(
            payment, admission=admission
        )

        # Safe date fallback
        from django.utils import timezone as tz
        if payment.payment_date:
            receipt_date_str = payment.payment_date.strftime('%d %b, %Y')
        else:
            try:
                receipt_date_str = tz.localtime(payment.created_at).strftime('%d %b, %Y')
            except Exception:
                receipt_date_str = tz.localtime().strftime('%d %b, %Y')

        # Safe batch name (prefers student's assigned batch over course fallback)
        batch_name = resolve_receipt_batch_name(payment=payment, admission=admission)

        # Process signature to remove white background (if any)
        raw_sig_url = 'https://insightsinstitutes.blob.core.windows.net/media/WhatsApp%20Image%202026-05-28%20at%2010.00.48%20PM.jpeg'
        processed_sig_url = raw_sig_url
        try:
            import requests
            import base64
            from PIL import Image
            resp = requests.get(raw_sig_url, timeout=1.5)
            if resp.status_code == 200:
                img = Image.open(BytesIO(resp.content)).convert("RGBA")
                datas = img.getdata()
                new_data = []
                for item in datas:
                    # Calculate luminance
                    lum = (item[0]*299 + item[1]*587 + item[2]*114) / 1000
                    if lum > 160:  # Light background threshold
                        new_data.append((255, 255, 255, 0))
                    else:
                        # Make the pen strokes solid
                        new_data.append((item[0], item[1], item[2], 255))
                img.putdata(new_data)
                
                # Crop the bounding box of the signature to remove excess transparent padding
                bbox = img.getbbox()
                if bbox:
                    img = img.crop(bbox)

                buf = BytesIO()
                img.save(buf, format="PNG")
                b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
                processed_sig_url = f"data:image/png;base64,{b64}"
        except Exception as e:
            logger.warning(f"Failed to strip background from signature: {e}")

        context = {
            'receipt_no': payment.receipt_number or f"REC-{payment.id}",
            'receipt_date': receipt_date_str,
            'student_name': getattr(payment.student, 'full_name', None) or (f"{payment.admission.first_name} {payment.admission.surname}".strip() if getattr(payment, 'admission', None) else 'N/A'),
            'amount': f"\u20b9{payment.amount:,.2f}",
            'amount_words': num2words(payment.amount),
            'batch_name': batch_name,
            'payment_type': payment_type,
            'installment_number': installment_info['installment_number'],
            'total_installments': installment_info['total_installments'],
            'installment_ordinal': installment_info['installment_ordinal'],
            'installment_label': installment_info['installment_label'],
            'payment_mode': payment.payment_mode or 'N/A',
            'transaction_ref': payment.transaction_ref or 'N/A',
            'transaction_date': (
                payment.payment_date.strftime('%d %b, %Y') if payment.payment_date else ''
            ),
            # 'school_name': getattr(settings, 'SCHOOL_NAME', 'Your School Name'),
            # 'school_address': getattr(settings, 'SCHOOL_ADDRESS', ''),
            'logo_url': DEFAULT_RECEIPT_LOGO_URL,
            'signature_url': processed_sig_url,
        }
        
        html = template.render(context)
        
        # Primary: WeasyPrint (fast, no browser required)
        try:
            from weasyprint import HTML
            from weasyprint.text.fonts import FontConfiguration
            font_config = FontConfiguration()
            html_doc = HTML(string=html, base_url=str(settings.BASE_DIR))
            buffer = BytesIO()
            html_doc.write_pdf(buffer, font_config=font_config)
            buffer.seek(0)
            if buffer.getvalue():  # ensure non-empty
                logger.info(f"Successfully generated PDF receipt using WeasyPrint for payment {payment.id}")
                return buffer, 'weasyprint'
            raise ValueError("WeasyPrint produced empty buffer")
        except Exception as weasy_err:
            logger.warning(
                f"WeasyPrint failed for payment {getattr(payment, 'id', 'N/A')}: {weasy_err}. "
                "Falling back to Playwright."
            )
        
        # Fallback 1: Playwright
        buffer = playwright_pdf(html)
        if buffer and buffer.getvalue():
            logger.info(f"Successfully generated PDF receipt using Playwright fallback for payment {payment.id}")
            return buffer, 'playwright'
            
        logger.warning(f"Both WeasyPrint and Playwright failed for payment {getattr(payment, 'id', 'N/A')}. Falling back to xhtml2pdf.")
        
        # Fallback 2: xhtml2pdf (Pure Python, highest reliability on unconfigured servers)
        try:
            from xhtml2pdf import pisa
            buffer = BytesIO()
            # xhtml2pdf expects bytes input
            pisa_status = pisa.pisaDocument(BytesIO(html.encode('utf-8')), buffer)
            if not pisa_status.err and buffer.getvalue():
                buffer.seek(0)
                logger.info(f"Successfully generated PDF receipt using xhtml2pdf fallback for payment {payment.id}")
                return buffer, 'xhtml2pdf'
        except Exception as xhtml_err:
            logger.error(f"xhtml2pdf fallback failed: {xhtml_err}")

        # Fallback 3: reportlab (pure Python, no system libs needed — works everywhere)
        try:
            buffer = _reportlab_receipt_pdf(context)
            if buffer and buffer.getvalue():
                logger.info(f"Successfully generated PDF receipt using reportlab fallback for payment {payment.id}")
                return buffer, 'reportlab'
        except Exception as rl_err:
            logger.error(f"reportlab fallback failed: {rl_err}")

        logger.error(f"ALL PDF generation methods (WeasyPrint, Playwright, xhtml2pdf, reportlab) failed for payment {getattr(payment, 'id', 'N/A')}")
        return None, None
            
    except Exception as e:
        logger.error(f"Failed to generate PDF for payment {getattr(payment, 'id', 'N/A')}: {str(e)}", exc_info=True)
        return None, None

