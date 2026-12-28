"""
fees/tasks.py
Periodic background tasks for:
  1. 24-hour fee escalation after token payment (applies uniformly to Online, Cash & Cheque)
  2. Fallback detection of expired Razorpay payment links (`ADM_` and `SF_`) + WhatsApp alerts
"""
import logging
from decimal import Decimal
from django.utils import timezone

logger = logging.getLogger(__name__)


def schedule_payment_link_expiry_check(link_id: str, expire_by: int, admission_id=None, student_fee_id=None, account_key=None):
    """
    Schedule a one-shot TaskScheduler job to fire ~15 seconds after a Razorpay link's
    `expire_by` timestamp so expired links are detected and WhatsApp alerts are sent
    immediately even if Razorpay's webhook is delayed, unconfigured, or unreachable (e.g. localhost).
    """
    if not link_id or not expire_by:
        return None
    try:
        from scheduler.services import TaskScheduler
        now_ts = int(timezone.now().timestamp())
        delay = max(15, int(expire_by) - now_ts + 15)
        task_kwargs = {
            'link_id': str(link_id),
            'admission_id': admission_id,
            'student_fee_id': str(student_fee_id) if student_fee_id else None,
        }
        if account_key:
            task_kwargs['account_key'] = str(account_key).strip().lower()
        return TaskScheduler.schedule(
            task_type='check_payment_link_expiry',
            task_kwargs=task_kwargs,
            delay_seconds=delay,
            is_recurring=False,
            max_retries=3,
        )
    except Exception as exc:
        logger.warning(f"[FeesTask] Could not schedule one-shot expiry check for {link_id}: {exc}")
        return None


def check_payment_link_expiry(link_id: str, admission_id=None, student_fee_id=None, account_key=None):
    """
    One-shot TaskScheduler handler fired right after a Razorpay payment link's `expire_by`.
    Checks live status on Razorpay and either syncs payment (if paid) or processes expiry
    (clears link, escalates fee if applicable, sends WhatsApp alert once).
    """
    from fees.razorpay_service import (
        fetch_payment_link,
        sync_payment_link_status,
        process_payment_link_cancelled_event,
        is_razorpay_enabled,
    )
    from onboarding.models import Admission

    if not link_id:
        return {'success': False, 'error': 'missing link_id'}

    live_status = None
    live_data = {}
    if is_razorpay_enabled():
        res = fetch_payment_link(link_id, account_key=account_key) if account_key else fetch_payment_link(link_id)
        if res.get('success'):
            live_data = res.get('data') or {}
            live_status = str(live_data.get('status') or '').lower()

    if live_status in ('paid', 'partially_paid'):
        fallback_ref = f"SF_{student_fee_id}" if student_fee_id else (f"ADM_{admission_id}" if admission_id else '')
        if account_key:
            return sync_payment_link_status(link_id, reference_id_fallback=fallback_ref, account_key=account_key)
        return sync_payment_link_status(link_id, reference_id_fallback=fallback_ref)

    if live_status == 'created':
        # Clock skew: Razorpay hasn't flipped to 'expired' yet — let the 1-min sweep catch it
        logger.info(f"[FeesTask] Link {link_id} still 'created' on Razorpay; recurring sweep will follow up.")
        return {'success': True, 'status': 'still_active'}

    if is_razorpay_enabled() and live_status not in ('expired', 'cancelled'):
        # Network/API error or unknown status — do not falsely send expiry WhatsApp; let sweep retry
        logger.warning(f"[FeesTask] Link {link_id} returned unexpected status '{live_status}'; skipping expiry alert.")
        return {'success': False, 'status': live_status or 'unknown'}

    effective_event = 'payment_link.cancelled' if live_status == 'cancelled' else 'payment_link.expired'
    effective_status = 'cancelled' if live_status == 'cancelled' else 'expired'

    admission = Admission.objects.filter(pk=admission_id).first() if admission_id else None
    if admission is None:
        admission = Admission.objects.filter(razorpay_payment_link_id=link_id).first()

    if admission is not None and admission.status in ('rejected', 'cancelled'):
        return {'success': True, 'status': 'skipped_inactive_admission'}

    is_sf_link = bool(student_fee_id) or (admission is not None and admission.status == 'enrolled')
    ref_id = (
        live_data.get('reference_id')
        or (f"SF_{student_fee_id or ''}" if is_sf_link else (f"ADM_{admission.id}" if admission else ''))
    )
    notes = dict(live_data.get('notes') or {})
    if student_fee_id and not notes.get('student_fee_id'):
        notes['student_fee_id'] = str(student_fee_id)

    amt_inr = live_data.get('amount') or (getattr(admission, 'payment_amount', None) if admission else 0) or 0
    simulated_payload = {
        'event': effective_event,
        'payload': {
            'payment_link': {
                'entity': {
                    'id': link_id,
                    'reference_id': ref_id,
                    'amount': int(float(amt_inr) * 100),
                    'status': effective_status,
                    'notes': notes,
                }
            }
        },
    }
    return process_payment_link_cancelled_event(simulated_payload)


def process_24h_fee_escalation_and_expired_links():
    """
    Runs periodically via TaskScheduler (every 10 minutes):
      1. Escalates any enrolled StudentFee past 24 hours of token payment to
         `FeeStructure.after_24_hours_till_15_days_amount` (unless paid or covered
         by an in-time pending Cash/Cheque proof).
      2. Checks active Razorpay payment links whose `expire_by` timestamp has passed
         (in case Razorpay's `payment_link.expired` webhook was missed or delayed),
         syncs paid links or triggers `process_payment_link_cancelled_event` to mark
         expired and send WhatsApp notifications.
    """
    from fees.models import StudentFee
    from fees.utils import sync_student_fee_after_24_hours
    from fees.razorpay_service import (
        fetch_payment_link,
        sync_payment_link_status,
        process_payment_link_cancelled_event,
        is_razorpay_enabled,
    )
    from onboarding.models import Admission

    now = timezone.now()
    now_ts = int(now.timestamp())
    escalated_count = 0
    expired_links_processed = 0

    # ── 1. 24-hour fee escalation sweep (Online, Cash, Cheque) ────────────────
    candidate_fees = StudentFee.objects.select_related(
        'fee_structure', 'student', 'student__admission'
    ).filter(
        after_24h_fee_applied=False,
        amount_paid__gt=Decimal('0'),
        fee_structure__after_24_hours_till_15_days_amount__isnull=False,
        status__in=('partial', 'approval_pending', 'overdue'),
    )
    for sf in candidate_fees:
        try:
            if sync_student_fee_after_24_hours(sf, now=now):
                escalated_count += 1
        except Exception as exc:
            logger.error(f"[FeesTask] 24h escalation error for StudentFee {sf.id}: {exc}")

    # ── 2. Expired Razorpay payment link fallback sweep ───────────────────────
    candidate_admissions = Admission.objects.select_related('student_profile').exclude(
        payment_history=[]
    ).exclude(payment_history__isnull=True).exclude(
        status__in=('rejected', 'cancelled')
    )

    for admission in candidate_admissions:
        try:
            history = list(admission.payment_history or [])
            for entry in reversed(history):
                if not isinstance(entry, dict):
                    continue
                if entry.get('event') != 'payment_link_created':
                    continue
                if entry.get('status') not in ('pending', 'payment_pending'):
                    continue
                if entry.get('expiry_notified'):
                    continue
                link_id = entry.get('razorpay_payment_link_id')
                if not link_id:
                    continue

                # ONLY process links that explicitly have `expire_by` recorded.
                # Never retroactively notify legacy admissions created before link expiry tracking.
                expire_by = entry.get('expire_by')
                if not expire_by:
                    continue
                try:
                    expire_ts = int(expire_by)
                except (ValueError, TypeError):
                    continue
                if now_ts < expire_ts:
                    continue

                # Expiry timestamp has passed — check live Razorpay status if enabled
                entry_account_key = entry.get('razorpay_account_key') or None
                live_status = None
                live_data = {}
                if is_razorpay_enabled():
                    res = (
                        fetch_payment_link(link_id, account_key=entry_account_key)
                        if entry_account_key
                        else fetch_payment_link(link_id)
                    )
                    if res.get('success'):
                        live_data = res.get('data') or {}
                        live_status = str(live_data.get('status') or '').lower()

                if live_status in ('paid', 'partially_paid'):
                    if entry_account_key:
                        sync_payment_link_status(link_id, reference_id_fallback=f"ADM_{admission.id}", account_key=entry_account_key)
                    else:
                        sync_payment_link_status(link_id, reference_id_fallback=f"ADM_{admission.id}")
                    continue

                if live_status == 'created':
                    # Still live on Razorpay (e.g. slight clock skew) — wait for next tick
                    continue

                if is_razorpay_enabled() and live_status not in ('expired', 'cancelled'):
                    # Fetch failed or unknown status — never blindly treat as expired
                    continue

                effective_event = 'payment_link.cancelled' if live_status == 'cancelled' else 'payment_link.expired'
                effective_status = 'cancelled' if live_status == 'cancelled' else 'expired'

                # Confirmed expired/cancelled
                is_sf_link = (
                    entry.get('link_scope') == 'student_fee'
                    or bool(entry.get('student_fee_id'))
                    or admission.status == 'enrolled'
                )
                ref_id = (
                    live_data.get('reference_id')
                    or (f"SF_{entry.get('student_fee_id', '')}" if is_sf_link else f"ADM_{admission.id}")
                )
                notes = dict(live_data.get('notes') or {})
                if entry.get('student_fee_id') and not notes.get('student_fee_id'):
                    notes['student_fee_id'] = str(entry['student_fee_id'])

                amt_inr = live_data.get('amount') or entry.get('amount') or 0
                simulated_payload = {
                    'event': effective_event,
                    'payload': {
                        'payment_link': {
                            'entity': {
                                'id': link_id,
                                'reference_id': ref_id,
                                'amount': int(float(amt_inr) * 100),
                                'status': effective_status,
                                'notes': notes,
                            }
                        }
                    },
                }
                proc_res = process_payment_link_cancelled_event(simulated_payload)
                if proc_res.get('success'):
                    expired_links_processed += 1
        except Exception as exc:
            logger.error(f"[FeesTask] Expired link sweep error for admission {admission.id}: {exc}")

    logger.info(
        f"[FeesTask] Completed sweep: escalated={escalated_count}, expired_links={expired_links_processed}"
    )
    return {
        'escalated_count': escalated_count,
        'expired_links_processed': expired_links_processed,
    }
