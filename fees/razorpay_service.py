"""
fees/razorpay_service.py
────────────────────────
Reusable Razorpay helper functions. Import from here wherever you need
Razorpay functionality — views, tasks, signals, management commands, etc.

All functions return a plain dict:
    { "success": True/False, "data": ..., "error": "..." }
so callers can decide how to surface errors (HTTP response, log, retry, etc.).
"""
import hmac
import hashlib
import json
import logging
import threading
from decimal import Decimal

import requests as http_requests
from requests.auth import HTTPBasicAuth
from django.conf import settings
from django.db import transaction, close_old_connections
from django.db.models import Q

logger = logging.getLogger(__name__)


# ── Internal helpers ──────────────────────────────────────────────────────────

def get_configured_razorpay_accounts() -> dict:
    """
    Return normalized dict of configured multi-account Razorpay credentials:
        { "<alias>": {"key_id": "...", "key_secret": "...", "webhook_secret": "..."} }
    """
    raw = getattr(settings, 'RAZORPAY_ACCOUNTS', None) or {}
    accounts = {}
    if isinstance(raw, dict):
        for alias, creds in raw.items():
            if not isinstance(creds, dict):
                continue
            norm_alias = str(alias or '').strip().lower()
            key_id = str(creds.get('key_id') or '').strip()
            key_secret = str(creds.get('key_secret') or '').strip()
            webhook_secret = str(creds.get('webhook_secret') or '').strip()
            if norm_alias and key_id and key_secret:
                accounts[norm_alias] = {
                    'key_id': key_id,
                    'key_secret': key_secret,
                    'webhook_secret': webhook_secret,
                }
    return accounts


def _resolve_credentials(account_key=None) -> tuple:
    """
    Resolve (key_id, key_secret, resolved_account_key) for an optional account alias.
    Falls back to global RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET, or the first configured
    entry in RAZORPAY_ACCOUNTS if global keys are empty.
    """
    accounts = get_configured_razorpay_accounts()
    norm_key = str(account_key or '').strip().lower()
    if norm_key and norm_key in accounts:
        creds = accounts[norm_key]
        return creds['key_id'], creds['key_secret'], norm_key

    default_id = str(getattr(settings, 'RAZORPAY_KEY_ID', '') or '').strip()
    default_secret = str(getattr(settings, 'RAZORPAY_KEY_SECRET', '') or '').strip()
    if default_id and default_secret:
        return default_id, default_secret, None

    if accounts:
        first_alias = next(iter(accounts))
        creds = accounts[first_alias]
        return creds['key_id'], creds['key_secret'], first_alias

    return default_id, default_secret, None


def _auth(account_key=None) -> HTTPBasicAuth:
    key_id, key_secret, _ = _resolve_credentials(account_key)
    return HTTPBasicAuth(key_id, key_secret)


def is_razorpay_enabled(account_key=None) -> bool:
    """Return True if Razorpay credentials are configured in settings."""
    key_id, key_secret, _ = _resolve_credentials(account_key)
    return bool(key_id and (key_secret or getattr(settings, 'RAZORPAY_KEY_ID', '')))


def _candidate_account_keys(preferred_key=None) -> list:
    """
    Build an ordered, deduplicated list of candidate account keys to try when looking up
    or modifying an existing Razorpay link/payment across multiple accounts.
    """
    accounts = get_configured_razorpay_accounts()
    candidates = []
    seen_creds = set()

    def _add(key):
        key_id, key_secret, resolved = _resolve_credentials(key)
        if not key_id:
            return
        cred_sig = (key_id, key_secret)
        if cred_sig not in seen_creds:
            seen_creds.add(cred_sig)
            candidates.append(resolved)

    if preferred_key:
        _add(preferred_key)
    _add(None)
    for alias in accounts.keys():
        _add(alias)
    return candidates or [None]


def resolve_account_key_for_link(link_id: str):
    """Best-effort lookup of the Razorpay account alias that created `link_id`."""
    if not link_id:
        return None
    try:
        from onboarding.models import Admission
        from .models import BankAccount

        adm = Admission.objects.select_related('bank_account').filter(
            razorpay_payment_link_id=link_id
        ).first()
        if adm:
            for entry in reversed(adm.payment_history or []):
                if isinstance(entry, dict) and entry.get('razorpay_payment_link_id') == link_id:
                    if entry.get('razorpay_account_key'):
                        return str(entry['razorpay_account_key']).strip().lower()
                    if entry.get('bank_account_id'):
                        b = BankAccount.objects.filter(pk=entry['bank_account_id']).only('razorpay_account_key').first()
                        if b and b.razorpay_account_key:
                            return b.razorpay_account_key.strip().lower()
            if adm.bank_account and adm.bank_account.razorpay_account_key:
                return adm.bank_account.razorpay_account_key.strip().lower()

        # Scan recent admissions with payment_history in case link_id was replaced on admission
        for cand in Admission.objects.exclude(payment_history=[]).exclude(payment_history__isnull=True).only(
            'id', 'payment_history', 'bank_account_id'
        ).iterator():
            for entry in reversed(cand.payment_history or []):
                if isinstance(entry, dict) and entry.get('razorpay_payment_link_id') == link_id:
                    if entry.get('razorpay_account_key'):
                        return str(entry['razorpay_account_key']).strip().lower()
                    if entry.get('bank_account_id'):
                        b = BankAccount.objects.filter(pk=entry['bank_account_id']).only('razorpay_account_key').first()
                        if b and b.razorpay_account_key:
                            return b.razorpay_account_key.strip().lower()
                    return None
    except Exception as exc:
        logger.debug(f"[Razorpay] resolve_account_key_for_link({link_id}) fallback error: {exc}")
    return None


def resolve_account_key_for_payment(rp_payment_id: str):
    """Best-effort lookup of the Razorpay account alias that received `rp_payment_id`."""
    if not rp_payment_id:
        return None
    try:
        from .models import Payment
        from onboarding.models import Admission

        pay = Payment.objects.select_related(
            'deposit_bank_account', 'admission__bank_account'
        ).filter(transaction_ref=rp_payment_id).first()
        if pay:
            if pay.deposit_bank_account and pay.deposit_bank_account.razorpay_account_key:
                return pay.deposit_bank_account.razorpay_account_key.strip().lower()
            if pay.admission and pay.admission.bank_account and pay.admission.bank_account.razorpay_account_key:
                return pay.admission.bank_account.razorpay_account_key.strip().lower()

        adm = Admission.objects.select_related('bank_account').filter(
            razorpay_payment_id=rp_payment_id
        ).first()
        if adm and adm.bank_account and adm.bank_account.razorpay_account_key:
            return adm.bank_account.razorpay_account_key.strip().lower()
    except Exception as exc:
        logger.debug(f"[Razorpay] resolve_account_key_for_payment({rp_payment_id}) fallback error: {exc}")
    return None


def _resolve_bank_account_for_webhook(notes: dict, link_id: str = '', admission=None):
    """
    Determine which BankAccount received a Razorpay payment so we can record
    `Payment.deposit_bank_account` and update `credited_amount` / `remaining_capacity`.
    """
    from .models import BankAccount

    notes = notes if isinstance(notes, dict) else {}
    bank_id = notes.get('bank_account_id')
    if bank_id:
        try:
            bank = BankAccount.objects.filter(pk=bank_id).first()
            if bank:
                return bank
        except Exception:
            pass

    if admission is not None and link_id:
        for entry in reversed(getattr(admission, 'payment_history', None) or []):
            if isinstance(entry, dict) and entry.get('razorpay_payment_link_id') == link_id:
                entry_bank_id = entry.get('bank_account_id')
                if entry_bank_id:
                    try:
                        bank = BankAccount.objects.filter(pk=entry_bank_id).first()
                        if bank:
                            return bank
                    except Exception:
                        pass
                entry_acc_key = entry.get('razorpay_account_key')
                if entry_acc_key:
                    bank = BankAccount.objects.filter(
                        razorpay_account_key__iexact=str(entry_acc_key).strip()
                    ).first()
                    if bank:
                        return bank
                break

    acc_key = notes.get('razorpay_account_key')
    if acc_key:
        bank = BankAccount.objects.filter(
            razorpay_account_key__iexact=str(acc_key).strip()
        ).first()
        if bank:
            return bank

    if admission is not None and getattr(admission, 'bank_account', None):
        return admission.bank_account

    return None


def _credit_bank_account_for_razorpay_payment(bank_account, amount) -> bool:
    """
    Increment `credited_amount` and `total_credited_amount` on `bank_account`
    (which recalculates `remaining_capacity`), and auto-reset all limited accounts
    for a new cycle once every active limited account is exhausted.

    Must be called inside a `transaction.atomic()` block.
    Returns True if a cycle reset occurred, False otherwise.
    """
    if not bank_account or amount is None:
        return False
    credit_amt = Decimal(str(amount))
    if credit_amt <= Decimal('0'):
        return False

    from .models import BankAccount

    bank = BankAccount.objects.select_for_update().get(pk=bank_account.pk)
    bank.credited_amount = Decimal(str(bank.credited_amount or 0)) + credit_amt
    bank.total_credited_amount = Decimal(str(bank.total_credited_amount or 0)) + credit_amt
    bank.save()
    cycle_reset = BankAccount.reset_all_limited_accounts_if_exhausted()
    logger.info(
        f"[Razorpay BankLimit] Credited ₹{credit_amt} to BankAccount {bank.id} "
        f"({bank.name}, key={bank.razorpay_account_key}). "
        f"remaining_capacity={bank.remaining_capacity}, cycle_reset={cycle_reset}"
    )
    return cycle_reset


def _to_paise(amount_inr) -> int:
    """Convert an INR amount (int/float/Decimal) to paise (integer)."""
    return int(float(amount_inr) * 100)


# ── Payment Link ──────────────────────────────────────────────────────────────

def create_payment_link(
    *,
    amount,
    reference_id,
    customer_name,
    customer_email,
    customer_contact,
    description="Fee Payment",
    upi_id=None,
    notes=None,
    expire_by=None,
    account_key=None,
) -> dict:
    """
    Create a Razorpay Payment Link.

    Args:
        amount              – Amount in INR (int/float/Decimal).
        reference_id        – Unique reference string (max 40 chars).
        customer_name       – Student / payer full name.
        customer_email      – Customer email.
        customer_contact    – Customer phone (10-digit, no country code prefix needed).
        description         – Short description shown on the payment page.
        upi_id              – (Unused in API; UPI deep-link is built separately.)
        notes               – Optional dictionary of metadata key-value pairs (max 15 pairs).
        account_key         – Optional Razorpay account alias (e.g. 'acc1'..'acc4').

    Returns:
        { "success": True, "data": <razorpay response dict>, "account_key": <alias|None> }
        or
        { "success": False, "error": "<message>", "detail": <raw response> }
    """
    if not is_razorpay_enabled(account_key):
        return {"success": False, "error": "Razorpay is not configured on this server."}

    try:
        if float(amount) <= 0:
            return {"success": False, "error": "Amount must be greater than zero to create a payment link."}
    except (ValueError, TypeError):
        return {"success": False, "error": "Invalid amount provided."}

    ref_str = str(reference_id or '')
    if len(ref_str) > 40:
        ref_str = ref_str[:40]

    _, _, resolved_key = _resolve_credentials(account_key)
    merged_notes = {}
    if notes and isinstance(notes, dict):
        merged_notes.update({str(k): str(v)[:256] for k, v in notes.items() if v is not None and v != ''})
    if resolved_key and 'razorpay_account_key' not in merged_notes:
        merged_notes['razorpay_account_key'] = resolved_key

    payload = {
        "amount": _to_paise(amount),
        "currency": "INR",
        "accept_partial": False,
        "reference_id": ref_str,
        "description": description,
        "customer": {
            "name": customer_name or "",
            "email": customer_email or "",
            "contact": str(customer_contact or ""),
        },
        "notify": {
            "sms": True,
            "email": True
        },
        "reminder_enable": True,
    }
    if merged_notes:
        payload["notes"] = merged_notes
    if expire_by is not None:
        try:
            expire_ts = int(expire_by.timestamp()) if hasattr(expire_by, 'timestamp') else int(expire_by)
            if expire_ts > 0:
                payload["expire_by"] = expire_ts
        except (ValueError, TypeError):
            logger.warning(f"Invalid expire_by value ignored: {expire_by}")

    try:
        resp = http_requests.post(
            "https://api.razorpay.com/v1/payment_links",
            json=payload,
            auth=_auth(account_key),
            timeout=15,
        )
        if resp.status_code in (200, 201):
            return {"success": True, "data": resp.json(), "account_key": resolved_key}
        logger.error(f"Razorpay create_payment_link error [{resp.status_code}] (account={resolved_key or 'default'}): {resp.text}")
        return {"success": False, "error": "Razorpay rejected the request.", "detail": resp.json()}
    except Exception as exc:
        logger.error(f"Razorpay create_payment_link exception: {exc}")
        return {"success": False, "error": str(exc)}


def collect_student_and_father_phones(*, admission=None, student=None, fallback_phone=None) -> list:
    """
    Collect cleaned, deduplicated WhatsApp phone numbers for both the student
    and the student's father (student first, then father).
    """
    from core.sender import WhatsAppSender

    student_candidates = []
    father_candidates = []

    if student is not None:
        if getattr(student, 'phone_student', None):
            student_candidates.append(student.phone_student)
        elif getattr(student, 'phone', None):
            student_candidates.append(student.phone)
        else:
            student_user = getattr(student, 'user', None)
            if student_user and getattr(student_user, 'phone', None):
                student_candidates.append(student_user.phone)

        if getattr(student, 'phone_father', None):
            father_candidates.append(student.phone_father)

    if admission is not None:
        if not student_candidates and getattr(admission, 'phone_student', None):
            student_candidates.append(admission.phone_student)
        if not father_candidates and getattr(admission, 'phone_father', None):
            father_candidates.append(admission.phone_father)

    if not father_candidates and student is not None and getattr(student, 'pk', None):
        try:
            from students.models import ParentLink
            father_link = (
                ParentLink.objects.select_related('parent')
                .filter(student=student, relationship='father')
                .first()
            )
            if father_link and getattr(father_link.parent, 'phone', None):
                father_candidates.append(father_link.parent.phone)
        except Exception:
            pass

    if not student_candidates and fallback_phone:
        student_candidates.append(fallback_phone)

    phones = []
    seen = set()
    for raw in student_candidates + father_candidates:
        cleaned = WhatsAppSender.clean_phone(raw)
        if cleaned and len(cleaned) >= 10 and cleaned not in seen:
            seen.add(cleaned)
            phones.append(cleaned)
    return phones


def send_razorpay_payment_link_whatsapp(
    *,
    link_url: str,
    amount,
    admission=None,
    student=None,
    fallback_phone=None,
    phones=None,
    log_context: str = "",
) -> list:
    """
    Send the `razorpay_link` WhatsApp template (with plain-text fallback) to both
    the student and the student's father (deduplicated).
    """
    if not link_url:
        return []

    target_phones = (
        list(phones)
        if phones is not None
        else collect_student_and_father_phones(
            admission=admission,
            student=student,
            fallback_phone=fallback_phone,
        )
    )
    if not target_phones:
        return []

    from chat.notifications import send_whatsapp_with_fallback

    rzp_suffix = str(link_url).strip()
    for prefix in ("https://rzp.io/", "http://rzp.io/", "rzp.io/"):
        if rzp_suffix.startswith(prefix):
            rzp_suffix = rzp_suffix[len(prefix):]
            break

    amount_str = f"{float(amount):,.0f}"
    components = [
        {
            "type": "body",
            "parameters": [
                {"type": "text", "text": amount_str},
            ],
        },
        {
            "type": "button",
            "sub_type": "url",
            "index": 0,
            "parameters": [
                {"type": "text", "text": rzp_suffix},
            ],
        },
    ]
    fallback_body = (
        f"INSIGHT INSTITUTE OF PROFESSIONAL STUDIES has requested payment of INR {amount_str}. "
        f"You can pay through clicking below: {link_url}"
    )

    sent_phones = []
    ctx = f" ({log_context})" if log_context else ""
    for phone in target_phones:
        try:
            send_whatsapp_with_fallback(
                to=phone,
                template_name="razorpay_link",
                language_code="en",
                components=components,
                fallback_body=fallback_body,
            )
            sent_phones.append(phone)
            logger.info(f"WhatsApp razorpay_link dispatched to {phone}{ctx}")
        except Exception as wa_err:
            logger.error(f"Failed to send WhatsApp razorpay_link to {phone}{ctx}: {wa_err}")
    return sent_phones


def build_upi_link(*, upi_id, amount, payee_name="Insight Institute", note="Fee Payment") -> str:
    """
    Build a UPI deep-link (works on mobile; opens GPay / PhonePe / Paytm).

    Returns a raw URI string, e.g.
        upi://pay?pa=abc@okaxis&pn=Insight%20Institute&am=5000&cu=INR&tn=Fee%20Payment
    Returns "" if upi_id is empty.
    """
    if not upi_id:
        return ""
    from urllib.parse import quote
    return (
        f"upi://pay?pa={quote(upi_id)}"
        f"&pn={quote(payee_name)}"
        f"&am={float(amount)}"
        f"&cu=INR"
        f"&tn={quote(note)}"
    )


def fetch_payment_link(link_id: str, account_key=None) -> dict:
    """
    Fetch live status of a Razorpay payment link.
    Automatically resolves the Razorpay account from DB or checks other configured
    accounts on 404/400 when `account_key` is omitted.

    Returns:
        { "success": True, "data": { id, reference_id, short_url, amount, amount_paid, status, payments } }
    """
    if not is_razorpay_enabled(account_key):
        return {"success": False, "error": "Razorpay is not configured."}

    resolved_hint = account_key or resolve_account_key_for_link(link_id)
    candidates = [account_key] if account_key else _candidate_account_keys(resolved_hint)
    last_error = {"success": False, "error": "Payment link not found."}

    for cand_key in candidates:
        try:
            resp = http_requests.get(
                f"https://api.razorpay.com/v1/payment_links/{link_id}",
                auth=_auth(cand_key),
                timeout=15,
            )
            if resp.status_code == 200:
                rp = resp.json()
                return {
                    "success": True,
                    "account_key": cand_key,
                    "data": {
                        "id": rp.get("id"),
                        "reference_id": rp.get("reference_id"),
                        "short_url": rp.get("short_url"),
                        "amount": rp.get("amount", 0) / 100,
                        "amount_paid": rp.get("amount_paid", 0) / 100,
                        "status": rp.get("status"),
                        "expire_by": rp.get("expire_by"),
                        "notes": rp.get("notes") or {},
                        "payments": rp.get("payments", []),
                    },
                }
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            last_error = {"success": False, "error": "Payment link not found.", "detail": detail}
            if resp.status_code not in (400, 404):
                logger.error(f"Razorpay fetch_payment_link [{resp.status_code}]: {resp.text}")
                return last_error
        except Exception as exc:
            logger.error(f"Razorpay fetch_payment_link exception: {exc}")
            return {"success": False, "error": str(exc)}

    logger.error(f"Razorpay fetch_payment_link failed across candidate accounts for {link_id}: {last_error}")
    return last_error


def cancel_payment_link(link_id: str, account_key=None) -> dict:
    """
    Cancel / expire a Razorpay payment link so it can no longer be paid.
    Automatically resolves the Razorpay account from DB or checks other configured
    accounts on 404/400 when `account_key` is omitted.

    Returns:
        { "success": True, "data": <razorpay response> }
    """
    if not is_razorpay_enabled(account_key):
        return {"success": False, "error": "Razorpay is not configured."}

    resolved_hint = account_key or resolve_account_key_for_link(link_id)
    candidates = [account_key] if account_key else _candidate_account_keys(resolved_hint)
    last_error = {"success": False, "error": "Failed to cancel payment link."}

    for cand_key in candidates:
        try:
            resp = http_requests.post(
                f"https://api.razorpay.com/v1/payment_links/{link_id}/cancel",
                auth=_auth(cand_key),
                timeout=15,
            )
            if resp.status_code == 200:
                return {"success": True, "data": resp.json(), "account_key": cand_key}
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            last_error = {"success": False, "error": "Failed to cancel payment link.", "detail": detail}
            if resp.status_code not in (400, 404):
                logger.error(f"Razorpay cancel_payment_link [{resp.status_code}]: {resp.text}")
                return last_error
        except Exception as exc:
            logger.error(f"Razorpay cancel_payment_link exception: {exc}")
            return {"success": False, "error": str(exc)}

    logger.error(f"Razorpay cancel_payment_link failed across candidate accounts for {link_id}: {last_error}")
    return last_error


# ── Payments ──────────────────────────────────────────────────────────────────

def fetch_payment(razorpay_payment_id: str, account_key=None) -> dict:
    """
    Fetch full details of a specific Razorpay payment.

    Returns:
        { "success": True, "data": <razorpay payment object> }
    """
    if not is_razorpay_enabled(account_key):
        return {"success": False, "error": "Razorpay is not configured."}

    resolved_hint = account_key or resolve_account_key_for_payment(razorpay_payment_id)
    candidates = [account_key] if account_key else _candidate_account_keys(resolved_hint)
    last_error = {"success": False, "error": "Payment not found."}

    for cand_key in candidates:
        try:
            resp = http_requests.get(
                f"https://api.razorpay.com/v1/payments/{razorpay_payment_id}",
                auth=_auth(cand_key),
                timeout=15,
            )
            if resp.status_code == 200:
                return {"success": True, "data": resp.json(), "account_key": cand_key}
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            last_error = {"success": False, "error": "Payment not found.", "detail": detail}
            if resp.status_code not in (400, 404):
                logger.error(f"Razorpay fetch_payment [{resp.status_code}]: {resp.text}")
                return last_error
        except Exception as exc:
            logger.error(f"Razorpay fetch_payment exception: {exc}")
            return {"success": False, "error": str(exc)}

    logger.error(f"Razorpay fetch_payment failed across candidate accounts for {razorpay_payment_id}: {last_error}")
    return last_error


# ── Refunds ───────────────────────────────────────────────────────────────────

def create_refund(*, payment_id: str, amount, reason: str = "", account_key=None) -> dict:
    """
    Trigger a refund for a Razorpay payment.

    Args:
        payment_id  – Razorpay payment ID (e.g. "pay_xxx").
        amount      – Amount to refund in INR.
        reason      – Human-readable reason string (stored in notes).
        account_key – Optional Razorpay account alias.

    Returns:
        { "success": True, "data": <razorpay refund object> }
    """
    if not is_razorpay_enabled(account_key):
        return {"success": False, "error": "Razorpay is not configured."}

    resolved_hint = account_key or resolve_account_key_for_payment(payment_id)
    candidates = [account_key] if account_key else _candidate_account_keys(resolved_hint)
    last_error = {"success": False, "error": "Razorpay refund failed."}

    for cand_key in candidates:
        try:
            resp = http_requests.post(
                f"https://api.razorpay.com/v1/payments/{payment_id}/refund",
                json={
                    "amount": _to_paise(amount),
                    "notes": {"reason": reason},
                },
                auth=_auth(cand_key),
                timeout=15,
            )
            if resp.status_code in (200, 201):
                return {"success": True, "data": resp.json(), "account_key": cand_key}
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            last_error = {"success": False, "error": "Razorpay refund failed.", "detail": detail}
            if resp.status_code not in (400, 404):
                logger.error(f"Razorpay create_refund [{resp.status_code}]: {resp.text}")
                return last_error
        except Exception as exc:
            logger.error(f"Razorpay create_refund exception: {exc}")
            return {"success": False, "error": str(exc)}

    logger.error(f"Razorpay create_refund failed across candidate accounts for {payment_id}: {last_error}")
    return last_error


# ── Webhook ───────────────────────────────────────────────────────────────────

def verify_webhook_signature(body: bytes, signature: str) -> bool:
    """
    Verify a Razorpay webhook signature using HMAC-SHA256.

    Supports:
      - A single shared secret in RAZORPAY_WEBHOOK_SECRET (recommended when all
        accounts share one webhook secret), AND/OR
      - Multiple secrets in RAZORPAY_WEBHOOK_SECRETS or per-account RAZORPAY_ACCOUNTS.

    Args:
        body       – Raw request body bytes.
        signature  – Value of the X-Razorpay-Signature header.

    Returns True if the signature matches any configured secret, False otherwise.
    If no webhook secret is configured at all, returns True (no verification).
    """
    secrets = []
    primary = str(getattr(settings, 'RAZORPAY_WEBHOOK_SECRET', '') or '').strip()
    if primary:
        secrets.append(primary)
    for extra in (getattr(settings, 'RAZORPAY_WEBHOOK_SECRETS', None) or []):
        s = str(extra or '').strip()
        if s and s not in secrets:
            secrets.append(s)
    for creds in get_configured_razorpay_accounts().values():
        s = str(creds.get('webhook_secret') or '').strip()
        if s and s not in secrets:
            secrets.append(s)

    if not secrets:
        return True  # No secret configured — skip verification (not recommended in prod)
    if not signature:
        return False

    for secret in secrets:
        expected = hmac.new(
            secret.encode('utf-8'),
            body,
            hashlib.sha256,
        ).hexdigest()
        if hmac.compare_digest(expected, signature):
            return True
    return False


def send_admission_payment_notification(
    admission,
    amount_paid: float,
    rp_payment_id: str,
    *,
    is_partial: bool = False,
):
    """
    Send payment confirmation email + WhatsApp to the student (and parent if available)
    when a Razorpay payment event is received for an Admission (ADM_ flow).
    Generates an auto-PDF receipt using _reportlab_receipt_pdf and attaches it to both
    the email and the WhatsApp document message.
    """
    try:
        from core.sender import send_email
        from io import BytesIO
        from django.utils import timezone as tz
        from .pdf_services import _reportlab_receipt_pdf

        student_name = f"{getattr(admission, 'first_name', '')} {getattr(admission, 'surname', '')}".strip()
        receipt_number = f"ADM-RZP-{rp_payment_id[:10]}" if rp_payment_id else f"ADM-{admission.id}"
        receipt_date = tz.localtime().strftime('%d %b, %Y')

        token_note = getattr(admission, 'token_payment_terms_note', None)
        token_notice_block = (
            f"\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"IMPORTANT NOTICE (REMAINING FEES):\n"
            f"{token_note}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        ) if token_note else ""
        payment_status = (
            "Partial Payment Received — Remaining Payment Pending"
            if is_partial
            else "Payment Received — Enrolled"
        )
        enrollment_message = (
            "Please complete the remaining payment to finish your enrollment."
            if is_partial
            else "Your enrollment is complete. Login credentials will be sent separately."
        )

        subject = f"Payment Receipt – ₹{amount_paid:,.0f} | Insight Institute"
        text_body = (
            f"Dear {student_name},\n\n"
            f"We have received your payment of ₹{amount_paid:,.2f} via Razorpay.\n\n"
            f"Receipt No     : {receipt_number}\n"
            f"Transaction ID : {rp_payment_id or 'N/A'}\n"
            f"Amount         : ₹{amount_paid:,.2f}\n"
            f"Date           : {receipt_date}\n"
            f"Status         : {payment_status}\n\n"
            f"Your official receipt is attached to this email. "
            f"{enrollment_message}"
            f"{token_notice_block}\n\n"
            f"Thank you,\nInsight Institute of Professional Studies"
        )
        template_context = {
            'student_name': student_name,
            'amount': f"{float(amount_paid):,.2f}",
            'receipt_number': receipt_number,
            'payment_mode': 'Razorpay (Online)',
            'transaction_ref': rp_payment_id or 'N/A',
            'payment_date': receipt_date,
            'token_note': token_note,
            'primary_color': '#ed7c31',
            'org_name': 'Insight Institute of Professional Studies',
        }

        # ── Generate PDF receipt using reportlab (pure Python, no WeasyPrint needed) ──
        pdf_attachment = None
        pdf_bytes = None
        try:
            from core.number_utils import num2words
            from .pdf_services import resolve_receipt_batch_name
            reportlab_context = {
                'receipt_no': receipt_number,
                'receipt_date': receipt_date,
                'student_name': student_name,
                'amount': f"₹{float(amount_paid):,.2f}",
                'amount_words': num2words(amount_paid),
                'batch_name': resolve_receipt_batch_name(admission=admission),
                'payment_type': (
                    'full'
                    if getattr(admission, 'payment_type', None) in ('full', 'full_payment')
                    else (getattr(admission, 'payment_type', None) or 'token')
                ),
                'payment_mode': 'online',
                'transaction_ref': rp_payment_id or 'N/A',
                'transaction_date': receipt_date,
            }
            pdf_buffer = _reportlab_receipt_pdf(reportlab_context)
            if pdf_buffer and pdf_buffer.getvalue():
                pdf_bytes = pdf_buffer.getvalue()
                pdf_filename = f"Receipt_{receipt_number}.pdf"
                pdf_attachment = (pdf_filename, pdf_bytes, 'application/pdf')
                logger.info(f"[Razorpay] ADM receipt PDF generated ({len(pdf_bytes)} bytes)")
            else:
                logger.warning(f"[Razorpay] ADM receipt PDF empty for admission {admission.id}")
        except Exception as pdf_err:
            logger.error(f"[Razorpay] ADM receipt PDF generation failed: {pdf_err}", exc_info=True)

        # ── Save PDF to Payment.payment_document ────────────────────────────────────
        # Look up the Payment record linked to this admission and persist the PDF so
        # that the receipt is accessible via the admin/portal (payment_document field).
        adm_payment_obj = None
        if pdf_bytes:
            try:
                from .models import Payment as _Payment
                from django.core.files.base import ContentFile as _ContentFile
                # Prefer the active payment that matches this specific Razorpay transaction ID
                _qs = _Payment.objects.filter(admission=admission).exclude(status__in=('bounced', 'rejected'))
                if rp_payment_id:
                    adm_payment_obj = _qs.filter(transaction_ref=rp_payment_id).first()
                if adm_payment_obj is None:
                    adm_payment_obj = _qs.order_by('-created_at').first()
                if adm_payment_obj and not (
                    adm_payment_obj.payment_document and adm_payment_obj.payment_document.name
                ):
                    adm_payment_obj.payment_document.save(
                        pdf_filename, _ContentFile(pdf_bytes), save=True
                    )
                    logger.info(
                        f"[Razorpay] ADM receipt PDF saved to payment_document "
                        f"(payment id={adm_payment_obj.id})"
                    )
                elif adm_payment_obj:
                    logger.debug(
                        f"[Razorpay] payment_document already set for payment {adm_payment_obj.id} — skipping save"
                    )
                else:
                    logger.warning(
                        f"[Razorpay] No Payment record found for admission {admission.id} — "
                        f"cannot save to payment_document"
                    )
            except Exception as doc_save_err:
                logger.error(
                    f"[Razorpay] ADM receipt PDF save to payment_document failed: {doc_save_err}",
                    exc_info=True,
                )

        # ── Build recipient email list ──────────────────────────────────────────────
        raw_recipients = set()
        if getattr(admission, 'email', None):
            raw_recipients.add(admission.email)
        if getattr(admission, 'email_parent', None):
            raw_recipients.add(admission.email_parent)

        recipients = []
        seen_emails = set()
        for em in raw_recipients:
            if em and isinstance(em, str):
                cleaned_em = em.strip().lower()
                if cleaned_em and '@' in cleaned_em and cleaned_em not in seen_emails:
                    seen_emails.add(cleaned_em)
                    recipients.append(cleaned_em)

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
                    organization=admission.branch.organization if getattr(admission, 'branch', None) else None,
                )
                logger.info(
                    f"[Razorpay] ADM payment receipt email sent to {recipient}"
                    + (" (with PDF)" if pdf_attachment else " (no PDF)")
                )
            except Exception as mail_err:
                logger.error(f"[Razorpay] ADM payment email failed to {recipient}: {mail_err}")

        # ── WhatsApp notification with PDF document ─────────────────────────────────
        try:
            from chat.notifications import send_whatsapp_with_fallback, send_whatsapp_media
            from core.sender import WhatsAppSender

            raw_phones = []
            if getattr(admission, 'phone_student', None):
                raw_phones.append(admission.phone_student)
            if getattr(admission, 'phone_father', None):
                raw_phones.append(admission.phone_father)

            phones = []
            seen_phones = set()
            for p in raw_phones:
                cleaned_p = WhatsAppSender.clean_phone(p)
                if cleaned_p and len(cleaned_p) >= 10 and cleaned_p not in seen_phones:
                    seen_phones.add(cleaned_p)
                    phones.append(cleaned_p)

            if not phones:
                logger.info(f"[Razorpay] No WhatsApp phones for ADM {admission.id} — skipping WA.")
            else:
                from .pdf_services import resolve_payment_type_display
                payment_type_display = resolve_payment_type_display(
                    payment=adm_payment_obj,
                    admission=admission,
                    is_partial=is_partial,
                )
                adm_code = (
                    getattr(admission, 'admission_code', None)
                    or getattr(admission, 'admission_number', None)
                    or f"IIPS-{admission.id:06d}"
                )
                frontend_base = getattr(settings, 'FRONTEND_BASE_URL', 'http://127.0.0.1:5173').rstrip('/')
                admission_form_link = f"{frontend_base}/insight/student/admission-form?id={adm_code}"
                adm_receipt_template = getattr(
                    settings, 'WHATSAPP_ADMISSION_RECEIPT_TEMPLATE', 'admission_payment_receipt'
                )

                wa_token_part = f"\n\n⚠️ *Important Notice:*\n{token_note}" if token_note else ""
                wa_caption = (
                    f"✅ *Payment Receipt — Insight Institute*\n"
                    f"Dear {student_name},\n\n"
                    f"Your payment of ₹{amount_paid:,.0f} has been received via Razorpay.\n"
                    f"Receipt No    : {receipt_number}\n"
                    f"Payment Mode  : Razorpay (Online)\n"
                    f"Payment Type  : {payment_type_display}\n"
                    f"Transaction ID: {rp_payment_id or 'N/A'}\n"
                    f"Admission ID  : {adm_code}\n"
                    f"Date          : {receipt_date}\n\n"
                    f"{enrollment_message}\n\n"
                    f"📋 Please complete your admission form and upload the required documents here:\n"
                    f"{admission_form_link}"
                    f"{wa_token_part}\n\n"
                    f"— Insight Institute of Professional Studies"
                )

                # Derive a public URL for the WhatsApp document link.
                # Prefer the URL from the payment_document field (already saved above);
                # fall back to a direct blob upload if that wasn't possible.
                pdf_public_url = None
                if adm_payment_obj and getattr(adm_payment_obj, 'payment_document', None) and adm_payment_obj.payment_document.name:
                    try:
                        pdf_public_url = adm_payment_obj.payment_document.url
                        logger.info(
                            f"[Razorpay] Using payment_document URL for WhatsApp: {pdf_public_url}"
                        )
                    except Exception as url_err:
                        logger.warning(
                            f"[Razorpay] Could not get payment_document URL: {url_err}; will try direct upload"
                        )
                if not pdf_public_url and pdf_bytes:
                    try:
                        from django.core.files.base import ContentFile
                        from django.core.files.storage import default_storage
                        blob_path = f"receipts/admissions/{receipt_number}.pdf"
                        blob_name = default_storage.save(blob_path, ContentFile(pdf_bytes))
                        pdf_public_url = default_storage.url(blob_name)
                        logger.info(f"[Razorpay] ADM receipt PDF uploaded to blob (fallback): {pdf_public_url}")
                    except Exception as upload_err:
                        logger.error(f"[Razorpay] ADM PDF upload for WhatsApp failed: {upload_err}")
                if pdf_public_url:
                    wa_caption += f"\n\n📄 Download receipt: {pdf_public_url}"

                for phone in phones:
                    try:
                        components = [
                            {
                                "type": "body",
                                "parameters": [
                                    {"type": "text", "text": student_name},
                                    {"type": "text", "text": f"{float(amount_paid):,.2f}"},
                                    {"type": "text", "text": receipt_number},
                                    {"type": "text", "text": "Razorpay (Online)"},
                                    {"type": "text", "text": payment_type_display},
                                    {"type": "text", "text": rp_payment_id or "N/A"},
                                    {"type": "text", "text": str(adm_code)},
                                ],
                            },
                            {
                                "type": "button",
                                "sub_type": "url",
                                "index": 0,
                                "parameters": [
                                    {"type": "text", "text": str(adm_code)},
                                ],
                            },
                        ]
                        if pdf_public_url:
                            components.insert(0, {
                                "type": "header",
                                "parameters": [{
                                    "type": "document",
                                    "document": {
                                        "link": pdf_public_url,
                                        "filename": f"Receipt_{receipt_number}.pdf"
                                    }
                                }]
                            })

                        send_whatsapp_with_fallback(
                            to=phone,
                            template_name=adm_receipt_template if pdf_public_url else None,
                            language_code="en",
                            components=components if pdf_public_url else None,
                            fallback_body=wa_caption,
                        )
                        logger.info(f"[Razorpay] ADM WhatsApp receipt sent to {phone}")
                    except Exception as wa_err:
                        logger.error(f"[Razorpay] ADM WhatsApp failed to {phone}: {wa_err}")

        except Exception as wa_import_err:
            logger.error(f"[Razorpay] WhatsApp import failed: {wa_import_err}")

    except Exception as exc:
        logger.error(f"[Razorpay] send_admission_payment_notification error: {exc}", exc_info=True)


def transfer_payment_to_linked_account(payment_id: str, amount_in_inr: float, linked_account_id: str) -> bool:
    """
    Transfers funds from the primary Razorpay account to a specific Linked Account using Razorpay Route.
    """
    if not (linked_account_id or '').strip().startswith('acc_'):
        logger.error("[Razorpay Route] Invalid linked-account ID; expected an acc_... ID.")
        return False

    payload = {
        "transfers": [
            {
                "account": linked_account_id,
                "amount": int(Decimal(str(amount_in_inr)) * 100),
                "currency": "INR"
            }
        ]
    }
    try:
        resp = http_requests.post(
            f"https://api.razorpay.com/v1/payments/{payment_id}/transfers",
            json=payload,
            auth=_auth(),
            timeout=15,
        )
        if resp.status_code in (200, 201):
            logger.info(f"[Razorpay Route] Successfully routed payment {payment_id} to {linked_account_id}")
            return True
        else:
            logger.error(f"[Razorpay Route] Failed to route payment {payment_id}: {resp.text}")
            return False
    except Exception as e:
        logger.error(f"[Razorpay Route] Exception routing payment {payment_id}: {e}")
        return False


def _dispatch_sf_post_payment_tasks(payment_id, sf_id, rp_payment_id, amount_paid, student_email):
    """
    Runs slow post-payment tasks (receipt PDF generation, Azure upload, email/WhatsApp dispatch,
    Route transfer) in a background thread so the Razorpay webhook immediately returns HTTP 200
    within milliseconds (<5s timeout).
    """
    def _worker():
        close_old_connections()
        try:
            from .models import Payment
            from .services import send_payment_receipt
            payment = Payment.objects.filter(id=payment_id).first()
            if payment:
                try:
                    send_payment_receipt(payment)
                    logger.info(f"[Razorpay Async] Receipt sent for Payment {payment.id}")
                except Exception as receipt_err:
                    logger.error(f"[Razorpay Async] Failed to send receipt for Payment {payment.id}: {receipt_err}")

            if student_email:
                try:
                    from onboarding.models import Admission
                    target_bank = getattr(payment, 'deposit_bank_account', None) if payment else None
                    if target_bank is None:
                        admission = Admission.objects.filter(email=student_email).order_by('-submitted_at').first()
                        target_bank = getattr(admission, 'bank_account', None) if admission else None
                    if (
                        target_bank
                        and target_bank.razorpay_account_id
                        and not (target_bank.razorpay_account_key or '').strip()
                    ):
                        transfer_payment_to_linked_account(rp_payment_id, amount_paid, target_bank.razorpay_account_id)
                except Exception as e:
                    logger.error(f"[Razorpay Route Async] Transfer failed for SF {sf_id}: {e}")
        except Exception as outer_err:
            logger.error(f"[Razorpay Async] Error in SF worker for Payment {payment_id}: {outer_err}")
        finally:
            close_old_connections()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def _dispatch_adm_post_payment_tasks(payment_id, admission_id, rp_payment_id, transaction_amount, is_partial, bank_account_rp_id=None):
    """
    Runs slow admission post-payment tasks (receipt PDF generation, Azure upload, email/WhatsApp,
    Route transfer) in a background thread so the Razorpay webhook returns HTTP 200 immediately.
    """
    def _worker():
        close_old_connections()
        try:
            from .models import Payment
            from .services import send_payment_receipt
            from onboarding.models import Admission

            receipt_sent = False
            payment = Payment.objects.filter(id=payment_id).first() if payment_id else None

            if payment:
                has_existing_receipt = bool(
                    getattr(payment, '_receipt_notified', None) is True
                    or (
                        getattr(payment, 'payment_document', None)
                        and isinstance(getattr(payment.payment_document, 'name', None), str)
                        and payment.payment_document.name.strip()
                    )
                )
                if has_existing_receipt:
                    receipt_sent = True
                    logger.info(f"[Razorpay Async] Receipt already dispatched for payment {payment.id} — skipping duplicate.")
                elif not (getattr(payment, '_receipt_notified', None) is True):
                    try:
                        send_payment_receipt(payment)
                        receipt_sent = True
                        logger.info(f"[Razorpay Async] Receipt sent for ADM Payment {payment.id}")
                    except Exception as exc:
                        logger.error(f"[Razorpay Async] Receipt dispatch failed for {rp_payment_id}: {exc}")

            if not receipt_sent or is_partial:
                try:
                    admission = Admission.objects.filter(id=admission_id).first()
                    if admission:
                        send_admission_payment_notification(
                            admission,
                            float(transaction_amount),
                            rp_payment_id,
                            is_partial=is_partial,
                        )
                except Exception as notify_err:
                    logger.error(f"[Razorpay Async] ADM notification failed for {admission_id}: {notify_err}")

            if bank_account_rp_id:
                try:
                    transfer_payment_to_linked_account(
                        rp_payment_id,
                        transaction_amount,
                        bank_account_rp_id,
                    )
                except Exception as exc:
                    logger.error(f"[Razorpay Route Async] Transfer failed for ADM {admission_id}: {exc}")
        except Exception as outer_err:
            logger.error(f"[Razorpay Async] Error in ADM worker for {admission_id}: {outer_err}")
        finally:
            close_old_connections()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def process_payment_link_paid_event(payload: dict, async_dispatch: bool = True) -> dict:
    """
    Handle the 'payment_link.paid' Razorpay webhook event.

    Supports two reference_id conventions:
        - "SF_<student_fee_uuid>_<payment_type>"  → updates StudentFee + sends receipt
        - "ADM_<admission_id>"                    → updates Admission + sends confirmation

    Returns:
        { "success": True, "processed": "SF"|"ADM"|"unknown" }
    """
    from django.utils import timezone

    try:
        link_entity   = payload.get('payload', {}).get('payment_link', {}).get('entity', {})
        pay_entity    = payload.get('payload', {}).get('payment', {}).get('entity', {})
        order_entity  = payload.get('payload', {}).get('order', {}).get('entity', {})
        notes         = link_entity.get('notes') or pay_entity.get('notes') or order_entity.get('notes') or {}
        if not isinstance(notes, dict):
            notes = {}

        reference_id  = (
            link_entity.get('reference_id')
            or notes.get('reference_id')
            or order_entity.get('receipt')
            or ''
        )
        link_id_for_lookup = link_entity.get('id') or ''

        # If reference_id is absent (e.g. payment.captured / order.paid webhooks),
        # check StudentFee/Installment notes FIRST so SF_ payments are never dropped or misrouted to ADM_.
        if not reference_id and (notes.get('student_fee_id') or notes.get('installment_item_id')):
            reference_id = f"SF_{notes.get('student_fee_id') or ''}"
        if not reference_id and link_id_for_lookup:
            try:
                from onboarding.models import Admission as _AdmLookup
                linked_adm = _AdmLookup.objects.filter(razorpay_payment_link_id=link_id_for_lookup).first()
                if linked_adm:
                    matched_hist = next(
                        (
                            e for e in reversed(linked_adm.payment_history or [])
                            if isinstance(e, dict) and e.get('razorpay_payment_link_id') == link_id_for_lookup
                        ),
                        None,
                    )
                    if matched_hist and (
                        matched_hist.get('link_scope') == 'student_fee'
                        or matched_hist.get('student_fee_id')
                        or matched_hist.get('installment_item_id')
                    ):
                        if matched_hist.get('student_fee_id') and not notes.get('student_fee_id'):
                            notes['student_fee_id'] = str(matched_hist['student_fee_id'])
                        if matched_hist.get('installment_item_id') and not notes.get('installment_item_id'):
                            notes['installment_item_id'] = str(matched_hist['installment_item_id'])
                        if matched_hist.get('payment_type') and not notes.get('payment_type'):
                            notes['payment_type'] = str(matched_hist['payment_type'])
                        reference_id = f"SF_{notes.get('student_fee_id') or ''}"
                    else:
                        reference_id = f"ADM_{linked_adm.id}"
            except Exception:
                pass
        if not reference_id and notes.get('admission_id'):
            reference_id = f"ADM_{notes['admission_id']}"

        link_payments = link_entity.get('payments') or []
        latest_link_payment = link_payments[-1] if (isinstance(link_payments, list) and link_payments and isinstance(link_payments[-1], dict)) else {}

        amount_paid_paise = (
            link_entity.get('amount_paid')
            or pay_entity.get('amount')
            or latest_link_payment.get('amount')
            or order_entity.get('amount_paid')
            or 0
        )
        amount_paid   = Decimal(str(amount_paid_paise)) / Decimal('100')
        rp_payment_id = (
            pay_entity.get('id', '')
            or latest_link_payment.get('payment_id', '')
            or latest_link_payment.get('id', '')
            or link_entity.get('id', '')
        )

        # ── Early Global Idempotency Check ────────────────────────────────
        # If this Razorpay transaction reference has already been processed and verified as a Payment,
        # return HTTP 200 immediately so Razorpay does not retry and trigger multiple receipts.
        # If an unverified (approval_pending) Payment exists for this ref, allow processing to auto-approve it.
        if rp_payment_id:
            from .models import Payment
            existing_payment = Payment.objects.filter(transaction_ref=rp_payment_id).first()
            if existing_payment and getattr(existing_payment, 'status', None) not in ('pending', 'approval_pending'):
                logger.info(
                    f"[Razorpay] Duplicate webhook delivery for {rp_payment_id} — Payment "
                    f"{existing_payment.id} already exists, returning success immediately."
                )
                return {
                    "success": True,
                    "processed": "SF" if reference_id.startswith('SF_') else ("ADM" if reference_id.startswith('ADM_') else "unknown"),
                    "duplicate": True,
                    "payment_id": str(existing_payment.id),
                }

        # ── StudentFee flow ───────────────────────────────────────────────
        if reference_id.startswith('SF_') or notes.get('student_fee_id') or notes.get('installment_item_id'):
            merged_notes = {}
            for src_notes in (order_entity.get('notes'), pay_entity.get('notes'), link_entity.get('notes'), notes):
                if isinstance(src_notes, dict):
                    merged_notes.update({k: v for k, v in src_notes.items() if v is not None and v != ''})
            notes = merged_notes

            from .models import StudentFee, Payment, InstallmentItem
            from .utils import update_student_fee_status

            sf = None
            sf_id = notes.get('student_fee_id')
            inst_item_id = notes.get('installment_item_id')

            # 1. Direct lookup via notes.student_fee_id
            if sf_id:
                try:
                    sf = StudentFee.objects.select_related('student', 'student__admission').get(pk=sf_id)
                except (StudentFee.DoesNotExist, ValueError):
                    sf = None

            # 2. Lookup via notes.installment_item_id -> plan.student_fee
            if sf is None and inst_item_id:
                try:
                    inst_obj = InstallmentItem.objects.select_related(
                        'plan__student_fee__student', 'plan__student_fee__student__admission'
                    ).filter(pk=inst_item_id).first()
                    if inst_obj and inst_obj.plan_id:
                        sf = inst_obj.plan.student_fee
                except Exception:
                    sf = None

            # 3. Parse reference_id: supports both SF_<uuid> and SF_<timestamp>_<uuid_hex16>
            if sf is None and reference_id.startswith('SF_'):
                parts = reference_id.split('_')
                if len(parts) > 1 and parts[1]:
                    try:
                        sf = StudentFee.objects.select_related('student', 'student__admission').get(pk=parts[1])
                    except (StudentFee.DoesNotExist, ValueError):
                        sf = None
                if sf is None and len(parts) > 2 and len(parts[2]) >= 8:
                    hex_prefix = parts[2].lower()
                    for cand_sf in StudentFee.objects.select_related('student', 'student__admission').all().iterator():
                        if cand_sf.id.hex.lower().startswith(hex_prefix):
                            sf = cand_sf
                            break

            # 4. Lookup via notes.student_id
            if sf is None and notes.get('student_id'):
                try:
                    sf = (
                        StudentFee.objects.select_related('student', 'student__admission')
                        .filter(student_id=notes['student_id'])
                        .order_by('-created_at')
                        .first()
                    )
                except Exception:
                    sf = None

            # 5. Fallback: recover student_fee_id & installment_item_id from Admission.payment_history by link_id
            if (sf is None or not inst_item_id) and link_entity.get('id'):
                try:
                    from onboarding.models import Admission as _AdmHist
                    lid = link_entity.get('id')
                    cand_adms = list(_AdmHist.objects.filter(razorpay_payment_link_id=lid))
                    if not cand_adms and sf and getattr(sf.student, 'admission', None):
                        cand_adms = [sf.student.admission]
                    for cand_adm in cand_adms:
                        hist_entry = next(
                            (
                                e for e in reversed(cand_adm.payment_history or [])
                                if isinstance(e, dict) and e.get('razorpay_payment_link_id') == lid
                            ),
                            None,
                        )
                        if not hist_entry:
                            continue
                        if not inst_item_id and hist_entry.get('installment_item_id'):
                            inst_item_id = str(hist_entry['installment_item_id'])
                            notes['installment_item_id'] = inst_item_id
                        if not notes.get('payment_type') and hist_entry.get('payment_type'):
                            notes['payment_type'] = str(hist_entry['payment_type'])
                        if sf is None and hist_entry.get('student_fee_id'):
                            sf = StudentFee.objects.select_related(
                                'student', 'student__admission'
                            ).filter(pk=hist_entry['student_fee_id']).first()
                        if sf is not None:
                            break
                except Exception as hist_lookup_err:
                    logger.warning(f"[Razorpay] History lookup fallback error: {hist_lookup_err}")

            if not sf:
                logger.error(f"Razorpay webhook: StudentFee not found (ref={reference_id}, notes={notes}).")
                return {"success": False, "error": f"StudentFee not found for reference_id={reference_id}."}

            sf_id = str(sf.id)

            # ── Idempotency ───────────────────────────────────────────────────
            # Razorpay re-delivers a webhook (with back-off, minutes apart) whenever it does not
            # get a fast 2xx. Without this guard every re-delivery created another Payment row
            # and another receipt (email + WhatsApp) for the SAME Razorpay payment id.
            now_ts = timezone.now()
            with transaction.atomic():
                # Row lock serialises concurrent deliveries of the same event.
                sf = StudentFee.objects.select_for_update().select_related('student', 'student__admission').get(pk=sf.pk)
                duplicate_payment = (
                    Payment.objects.filter(transaction_ref=rp_payment_id).first()
                    if rp_payment_id else None
                )
                if duplicate_payment is not None:
                    logger.info(
                        f"[Razorpay] Duplicate webhook for {rp_payment_id} — Payment "
                        f"{duplicate_payment.id} already exists, skipping."
                    )
                    return {
                        "success": True,
                        "processed": "SF",
                        "duplicate": True,
                        "payment_id": str(duplicate_payment.id),
                    }

                linked_installment_item = None
                inst_item_id = inst_item_id or notes.get('installment_item_id')
                if inst_item_id:
                    try:
                        linked_installment_item = InstallmentItem.objects.filter(
                            pk=inst_item_id,
                            plan__student_fee=sf,
                        ).first()
                    except Exception:
                        linked_installment_item = None
                if linked_installment_item is None and notes.get('payment_type') != 'full_payment':
                    # Auto-link to the next unpaid installment item if paying against an approved/active plan
                    unpaid_items = list(
                        InstallmentItem.objects.filter(
                            plan__student_fee=sf,
                            plan__status__in=('approved', 'active'),
                            is_paid=False,
                        ).order_by('due_date', 'id')
                    )
                    if unpaid_items:
                        matched_item = next(
                            (it for it in unpaid_items if abs(it.amount - amount_paid) <= Decimal('0.01')),
                            None,
                        )
                        if matched_item is not None:
                            linked_installment_item = matched_item
                        elif len(unpaid_items) > 1 or notes.get('payment_type') == 'installment':
                            linked_installment_item = unpaid_items[0]

                sf_admission = getattr(sf.student, 'admission', None) if sf.student else None
                sf_target_bank = _resolve_bank_account_for_webhook(
                    notes=notes,
                    link_id=link_entity.get('id') or '',
                    admission=sf_admission,
                )
                payment = Payment.objects.create(
                    student              = sf.student,
                    admission            = sf_admission,
                    student_fee          = sf,
                    installment_item     = linked_installment_item,
                    deposit_bank_account = sf_target_bank,
                    amount               = amount_paid,
                    payment_mode         = 'online',
                    transaction_ref      = rp_payment_id,
                    status               = 'verified',
                    verified_at          = now_ts,
                    payment_date         = now_ts.date(),
                    note                 = f"Auto-verified via Razorpay webhook. Link: {link_entity.get('id')}",
                )
                if sf_target_bank is not None:
                    _credit_bank_account_for_razorpay_payment(sf_target_bank, amount_paid)
            update_student_fee_status(sf.id)
            logger.info(f"[Razorpay] StudentFee {sf_id} verified. Payment: {payment.id}")

            # ── Update the single history entry of this link (pending -> verified) ──
            try:
                from onboarding.models import Admission as _Adm
                link_id_paid = link_entity.get('id')
                link_adm = getattr(sf.student, 'admission', None) if sf.student else None
                if link_adm is None and link_id_paid:
                    link_adm = _Adm.objects.filter(razorpay_payment_link_id=link_id_paid).first()
                if link_adm:
                    hist = list(link_adm.payment_history or [])
                    matched_entry = False
                    for e in reversed(hist):
                        if not isinstance(e, dict):
                            continue
                        if link_id_paid and e.get('razorpay_payment_link_id') == link_id_paid:
                            e.update({
                                'event': 'payment_approved',
                                'status': 'verified',
                                'level': 'auto',
                                'approver_role': 'system_razorpay',
                                'verified_by': 'Razorpay (Direct to Bank)',
                                'verified_at': now_ts.isoformat(),
                                'timestamp': now_ts.isoformat(),
                                'transaction_id': rp_payment_id,
                                'razorpay_payment_id': rp_payment_id,
                                'amount_paid': float(amount_paid),
                            })
                            matched_entry = True
                            break
                        if (
                            not link_id_paid
                            and inst_item_id
                            and str(e.get('installment_item_id') or '') == str(inst_item_id)
                            and e.get('status') == 'payment_pending'
                        ):
                            e.update({
                                'event': 'payment_approved',
                                'status': 'verified',
                                'level': 'auto',
                                'approver_role': 'system_razorpay',
                                'verified_by': 'Razorpay (Direct to Bank)',
                                'verified_at': now_ts.isoformat(),
                                'timestamp': now_ts.isoformat(),
                                'transaction_id': rp_payment_id,
                                'razorpay_payment_id': rp_payment_id,
                                'amount_paid': float(amount_paid),
                            })
                            matched_entry = True
                            break
                    upd_fields = ['payment_history', 'updated_at']
                    link_adm.payment_history = hist
                    if link_id_paid and link_adm.razorpay_payment_link_id == link_id_paid:
                        link_adm.razorpay_payment_link = None
                        link_adm.razorpay_payment_link_id = None
                        upd_fields.extend(['razorpay_payment_link', 'razorpay_payment_link_id'])
                    elif matched_entry:
                        link_adm.razorpay_payment_link = None
                        upd_fields.append('razorpay_payment_link')
                    link_adm.save(update_fields=list(set(upd_fields)))
            except Exception as hist_err:
                logger.error(f"[Razorpay] Failed to update payment history for link {link_entity.get('id')}: {hist_err}")

            # ── Auto-send receipt (email + WhatsApp) and Route transfer ─────────
            # Must run asynchronously so the Razorpay webhook responds with HTTP 200 within
            # milliseconds (<5s timeout). Heavy PDF generation, Azure Blob upload, SMTP email,
            # and WhatsApp API calls will run in the background.
            student_email = getattr(sf.student, 'email', None) if sf.student else None
            if async_dispatch:
                _dispatch_sf_post_payment_tasks(
                    payment_id=payment.id,
                    sf_id=sf.id,
                    rp_payment_id=rp_payment_id,
                    amount_paid=amount_paid,
                    student_email=student_email,
                )
            else:
                try:
                    from .services import send_payment_receipt
                    send_payment_receipt(payment)
                    logger.info(f"[Razorpay] Receipt sent for Payment {payment.id}")
                except Exception as receipt_err:
                    logger.error(f"[Razorpay] Failed to send receipt for Payment {payment.id}: {receipt_err}")

                try:
                    from onboarding.models import Admission
                    target_bank = getattr(payment, 'deposit_bank_account', None)
                    if target_bank is None:
                        admission = Admission.objects.filter(email=student_email).order_by('-submitted_at').first() if student_email else None
                        target_bank = getattr(admission, 'bank_account', None) if admission else None
                    if (
                        target_bank
                        and target_bank.razorpay_account_id
                        and not (target_bank.razorpay_account_key or '').strip()
                    ):
                        transfer_payment_to_linked_account(rp_payment_id, amount_paid, target_bank.razorpay_account_id)
                except Exception as e:
                    logger.error(f"[Razorpay Route] Transfer failed for SF {sf_id}: {e}")

            return {"success": True, "processed": "SF", "payment_id": str(payment.id)}

        # ── Admission flow ────────────────────────────────────────────────
        elif reference_id.startswith('ADM_'):
            parts = reference_id.split('_', 2)
            if len(parts) < 2 or not parts[1]:
                return {"success": False, "error": f"Invalid admission reference_id: {reference_id}"}
            adm_id = parts[1]

            payment_amount_paise = pay_entity.get('amount') or latest_link_payment.get('amount')
            transaction_amount = (
                Decimal(str(payment_amount_paise)) / Decimal('100')
                if payment_amount_paise is not None
                else amount_paid
            )
            if transaction_amount <= 0 or not rp_payment_id:
                return {
                    "success": False,
                    "error": "Razorpay admission event is missing a valid payment amount or payment ID.",
                }

            from onboarding.models import Admission
            from onboarding.utils import AdmissionService
            from auth_user.models import User as AuthUser
            from students.models import Student
            from students.utils import StudentService
            from .models import Payment, StudentFee, FINAL_APPROVED_PAYMENT_STATUSES
            from .services import send_payment_receipt
            from django.db.models import Sum

            event = payload.get('event')
            is_partial = event == 'payment_link.partially_paid'
            now = timezone.now()
            profile_creation_error = None

            with transaction.atomic():
                adm_lookup = Q(admission_code__iexact=str(adm_id).strip())
                if str(adm_id).strip().isdigit():
                    adm_lookup |= Q(id=int(str(adm_id).strip()))
                elif str(adm_id).strip().upper().startswith('IIPS-'):
                    num_part = str(adm_id).strip().split('-')[-1].lstrip('0')
                    if num_part.isdigit():
                        adm_lookup |= Q(id=int(num_part))
                admission = Admission.objects.select_for_update().filter(adm_lookup).first()
                if not admission:
                    return {"success": False, "error": f"Admission {adm_id} not found."}

                existing_payment = Payment.objects.filter(
                    admission=admission,
                    transaction_ref=rp_payment_id,
                ).first()
                is_new_transaction = existing_payment is None
                was_already_verified = bool(
                    existing_payment is not None
                    and existing_payment.status in FINAL_APPROVED_PAYMENT_STATUSES
                )
                if existing_payment is None:
                    existing_payment = Payment.objects.filter(
                        admission=admission,
                        status='approval_pending',
                        payment_mode='online',
                        transaction_ref='',
                    ).order_by('-created_at').first()
                adm_target_bank = _resolve_bank_account_for_webhook(
                    notes=notes,
                    link_id=link_entity.get('id') or getattr(admission, 'razorpay_payment_link_id', '') or '',
                    admission=admission,
                )
                previous_total = Payment.objects.filter(
                    admission=admission,
                    status__in=FINAL_APPROVED_PAYMENT_STATUSES,
                ).exclude(transaction_ref=rp_payment_id).aggregate(
                    total=Sum('amount'),
                )['total'] or Decimal('0')
                cumulative_paid = max(previous_total + transaction_amount, amount_paid)

                token_note = getattr(admission, 'token_payment_terms_note', None)
                payment_note = f"Paid via Razorpay: {link_entity.get('id')}"
                history_note = (
                    f"Payment auto-verified directly via Razorpay (no approval needed). "
                    f"Txn: {rp_payment_id}"
                )
                if token_note:
                    payment_note += f". {token_note}"
                    history_note += f". {token_note}"

                admission.payment_choice = 'online'
                admission.transaction_id = rp_payment_id
                admission.payment_note = payment_note
                admission.payment_submitted_at = admission.payment_submitted_at or now
                admission.payment_amount = cumulative_paid
                admission.razorpay_payment_id = rp_payment_id
                save_fields = [
                    'payment_choice', 'transaction_id', 'payment_note', 'payment_submitted_at', 'payment_amount',
                    'razorpay_payment_id', 'updated_at',
                ]
                if not is_partial:
                    # NOTE: the real model field is `razorpay_payment_link` (there is no
                    # `razorpay_link`). Using a non-existent name in update_fields raised
                    # ValueError, rolled back the transaction and left no Payment row.
                    admission.razorpay_payment_link = None
                    save_fields.append('razorpay_payment_link')
                admission.save(update_fields=save_fields)

                student = Student.objects.filter(admission=admission).first()
                try:
                    from onboarding.utils import cleanup_unsubmitted_offline_payments
                    cleanup_unsubmitted_offline_payments(admission)
                except Exception as cleanup_err:
                    logger.warning(
                        f"[Razorpay] Failed cleaning stale offline payments for admission {admission.id}: {cleanup_err}"
                    )
                payment = existing_payment
                payment_created_here = payment is None
                if payment_created_here:
                    payment = Payment.objects.create(
                        admission=admission,
                        student=student,
                        deposit_bank_account=adm_target_bank,
                        amount=transaction_amount,
                        payment_mode='online',
                        transaction_ref=rp_payment_id,
                        status='verified',
                        verified_at=now,
                        payment_date=now.date(),
                        note=f"Auto-verified via Razorpay: {rp_payment_id}",
                    )
                else:
                    payment.admission = payment.admission or admission
                    payment.student = student or payment.student
                    if adm_target_bank and not payment.deposit_bank_account_id:
                        payment.deposit_bank_account = adm_target_bank
                    payment.amount = transaction_amount
                    payment.payment_mode = 'online'
                    payment.transaction_ref = rp_payment_id
                    payment.status = 'verified'
                    payment.verified_at = payment.verified_at or now
                    payment.payment_date = now.date()
                    payment.note = f"Auto-verified via Razorpay: {rp_payment_id}"
                    payment.save()

                if not was_already_verified and adm_target_bank is not None:
                    _credit_bank_account_for_razorpay_payment(adm_target_bank, transaction_amount)

                if not is_partial:
                    if admission.status != 'enrolled':
                        AdmissionService.update_status(
                            admission=admission,
                            new_status='enrolled',
                            note=history_note,
                            user=None,
                        )

                    student_user = student.user if student else AuthUser.objects.filter(
                        email__iexact=admission.email,
                        role='student',
                    ).first()
                    if not student_user:
                        try:
                            AdmissionService._create_user_accounts(admission)
                        except Exception as exc:
                            logger.error(
                                f"[Razorpay] Student account creation failed for admission {adm_id}: {exc}"
                            )
                        student_user = AuthUser.objects.filter(
                            email__iexact=admission.email,
                            role='student',
                        ).first()
                    if not student_user:
                        profile_creation_error = (
                            f"Student login account could not be created for admission {adm_id}."
                        )

                    if not student:
                        if student_user:
                            try:
                                student = StudentService.create_from_admission(
                                    admission=admission,
                                    user=student_user,
                                    acting_user=None,
                                )
                            except Exception as exc:
                                logger.error(
                                    f"[Razorpay] Student profile creation failed for admission {adm_id}: {exc}"
                                )
                                profile_creation_error = str(exc)
                        student = Student.objects.filter(admission=admission).first()
                    if not student and not profile_creation_error:
                        profile_creation_error = (
                            f"Student profile was not created for admission {adm_id}."
                        )

                    payment.refresh_from_db()

                if student:
                    link_fields = []
                    if not payment.student_id:
                        payment.student = student
                        link_fields.append('student')
                    if not payment.student_fee_id:
                        student_fee = StudentFee.objects.filter(student=student).order_by('-created_at').first()
                        if student_fee:
                            payment.student_fee = student_fee
                            link_fields.append('student_fee')
                    if link_fields:
                        payment.save(update_fields=link_fields + ['updated_at'])

                total_paid = Payment.objects.filter(
                    admission=admission,
                    status__in=FINAL_APPROVED_PAYMENT_STATUSES,
                ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
                admission.payment_amount = total_paid
                admission.save(update_fields=['payment_amount', 'updated_at'])

                history = list(admission.payment_history or [])
                link_id_to_match = link_entity.get('id') or getattr(admission, 'razorpay_payment_link_id', None)
                link_entry = next(
                    (
                        entry for entry in reversed(history)
                        if entry.get('event') == 'payment_link_created'
                        and (
                            (link_id_to_match and entry.get('razorpay_payment_link_id') == link_id_to_match)
                            or not entry.get('razorpay_payment_link_id')
                        )
                    ),
                    None,
                )
                if not link_entry:
                    # Fallback to the latest payment_link_created entry
                    link_entries = [e for e in history if e.get('event') == 'payment_link_created']
                    if link_entries:
                        link_entry = link_entries[-1]

                payment_event = 'payment_received' if is_partial else 'payment_approved'
                payment_history_entry = {
                    'event': payment_event,
                    'timestamp': now.isoformat(),
                    'payment_choice': 'online',
                    'amount': float(transaction_amount),
                    'amount_paid': float(total_paid),
                    'transaction_id': rp_payment_id,
                    'razorpay_payment_id': rp_payment_id,
                    'status': 'partially_paid' if is_partial else 'verified',
                    'level': 'auto',
                    'approver_role': 'system_razorpay',
                    'verified_by': 'Razorpay (Direct to Bank)',
                    'verified_at': now.isoformat(),
                    'date': now.date().isoformat(),
                    'note': history_note,
                }
                matching_entry = next(
                    (
                        entry for entry in reversed(history)
                        if entry.get('transaction_id') == rp_payment_id
                        or entry.get('razorpay_payment_id') == rp_payment_id
                    ),
                    None,
                )
                # One history entry per payment: the entry created when the link was
                # generated (status payment_pending) is updated in place to 'verified'
                # instead of appending separate "notified" / "approved" rows.
                if matching_entry:
                    matching_entry.update(payment_history_entry)
                elif link_entry is not None:
                    link_entry.update(payment_history_entry)
                    if is_partial:
                        # link stays active for the remaining amount: keep it as the link entry
                        link_entry['event'] = 'payment_link_created'
                else:
                    history.append(payment_history_entry)

                # Ensure deduplication: drop legacy notified entries and any duplicate
                # payment_link_created entries for this link
                cleaned_history = []
                seen_keys = set()
                for e in reversed(history):
                    if e.get('event') == 'payment_link_notified':
                        continue
                    key = e.get('razorpay_payment_link_id') or e.get('transaction_id') or e.get('razorpay_payment_id')
                    if key and not is_partial:
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                    cleaned_history.append(e)
                history = list(reversed(cleaned_history))
                admission.payment_history = history
                admission.save(update_fields=['payment_history', 'updated_at'])

            # ── Always dispatch receipt + notification even if student setup failed ──
            # Payment is verified regardless of profile creation status; the student
            # and parent must still receive their receipt email & WhatsApp.
            if is_new_transaction:
                route_bank = adm_target_bank or getattr(admission, 'bank_account', None)
                bank_account_rp_id = (
                    route_bank.razorpay_account_id
                    if (
                        route_bank
                        and route_bank.razorpay_account_id
                        and not (route_bank.razorpay_account_key or '').strip()
                    )
                    else None
                )
                if async_dispatch:
                    _dispatch_adm_post_payment_tasks(
                        payment_id=payment.id if payment else None,
                        admission_id=admission.id,
                        rp_payment_id=rp_payment_id,
                        transaction_amount=transaction_amount,
                        is_partial=is_partial,
                        bank_account_rp_id=bank_account_rp_id,
                    )
                else:
                    receipt_sent = False
                    has_existing_receipt = bool(
                        payment
                        and (
                            getattr(payment, '_receipt_notified', None) is True
                            or (
                                getattr(payment, 'payment_document', None)
                                and isinstance(getattr(payment.payment_document, 'name', None), str)
                                and payment.payment_document.name.strip()
                            )
                        )
                    )
                    if has_existing_receipt:
                        receipt_sent = True
                        logger.info(f"[Razorpay] Receipt already dispatched for payment {getattr(payment, 'id', 'N/A')} — skipping duplicate.")
                    elif payment and not (getattr(payment, '_receipt_notified', None) is True):
                        try:
                            send_payment_receipt(payment)
                            receipt_sent = True
                        except Exception as exc:
                            logger.error(f"[Razorpay] Receipt dispatch failed for {rp_payment_id}: {exc}")

                    if not receipt_sent or is_partial:
                        try:
                            send_admission_payment_notification(
                                admission,
                                float(transaction_amount),
                                rp_payment_id,
                                is_partial=is_partial,
                            )
                        except Exception as notify_err:
                            logger.error(f"[Razorpay] ADM notification failed for {adm_id}: {notify_err}")

                    try:
                        if bank_account_rp_id:
                            transfer_payment_to_linked_account(
                                rp_payment_id,
                                transaction_amount,
                                bank_account_rp_id,
                            )
                    except Exception as exc:
                        logger.error(f"[Razorpay Route] Transfer failed for ADM {adm_id}: {exc}")

            if profile_creation_error:
                logger.error(
                    f"[Razorpay] Admission {adm_id} payment is verified, but student setup failed: "
                    f"{profile_creation_error}"
                )
                return {
                    "success": True,
                    "warning": profile_creation_error,
                    "receipt_sent": is_new_transaction,
                    "payment_id": str(payment.id) if payment else None,
                }

            logger.info(
                f"[Razorpay] Admission {adm_id} payment {rp_payment_id} "
                f"processed ({'partial' if is_partial else 'paid'})."
            )
            return {"success": True, "processed": "ADM", "payment_id": str(payment.id)}

        return {"success": True, "processed": "unknown", "reference_id": reference_id}

    except Exception as exc:
        logger.error(f"Razorpay process_payment_link_paid_event error: {exc}")
        return {"success": False, "error": str(exc)}


def process_refund_processed_event(payload: dict) -> dict:
    """
    Handle the 'refund.processed' Razorpay webhook event.
    Finds the local Payment by transaction_ref and marks/creates the Refund record.

    Returns:
        { "success": True, "refund_id": <local-refund-id> }
    """
    try:
        refund_entity = payload.get('payload', {}).get('refund', {}).get('entity', {})
        rp_payment_id = refund_entity.get('payment_id', '')
        rp_refund_id  = refund_entity.get('id', '')
        refund_amount = refund_entity.get('amount', 0) / 100

        from .models import Payment, Refund
        from .utils import update_student_fee_status

        local_payment = Payment.objects.filter(transaction_ref=rp_payment_id).first()
        if not local_payment:
            # Check if this was an admission payment that was refunded before enrollment/approval
            try:
                from onboarding.models import Admission, AdmissionStatusHistory
                admission = Admission.objects.filter(transaction_id=rp_payment_id).first()
                if admission:
                    admission.status = 'payment_pending'
                    admission.transaction_id = ''
                    admission.payment_note = f"Razorpay refund {rp_refund_id} processed."
                    admission.save(update_fields=['status', 'transaction_id', 'payment_note', 'updated_at'])
                    
                    AdmissionStatusHistory.objects.create(
                        admission=admission,
                        status='payment_pending',
                        changed_by=None,
                        note=f"Payment refunded via Razorpay. Txn: {rp_payment_id}, Refund: {rp_refund_id}",
                    )
                    logger.info(f"[Razorpay] Refund {rp_refund_id} processed for admission {admission.id}. Status reset to payment_pending.")
                    return {"success": True, "refund_id": "admission_refunded"}
            except Exception as e:
                logger.error(f"[Razorpay] Error processing admission refund: {e}")

            logger.warning(f"[Razorpay] refund.processed: no local payment or admission for {rp_payment_id}")
            return {"success": True, "note": "No matching local payment found — skipped."}

        refund, created = Refund.objects.get_or_create(
            payment = local_payment,
            defaults={
                'amount': refund_amount,
                'reason': f"Razorpay refund {rp_refund_id}",
                'status': 'completed',
            }
        )
        if not created and refund.status != 'completed':
            refund.status = 'completed'
            refund.save(update_fields=['status'])

        update_student_fee_status(local_payment.student_fee_id)
        logger.info(f"[Razorpay] Refund {rp_refund_id} processed for payment {rp_payment_id}.")
        return {"success": True, "refund_id": str(refund.id)}

    except Exception as exc:
        logger.error(f"Razorpay process_refund_processed_event error: {exc}")
        return {"success": False, "error": str(exc)}


def build_admission_form_link(admission) -> str:
    """
    Build the student's admission form URL containing their admission code/ID
    (same format sent after inquiry form submission).
    """
    adm_code = (
        getattr(admission, 'admission_code', None)
        or getattr(admission, 'admission_number', None)
        or f"IIPS-{admission.id:06d}"
    )
    frontend_base = getattr(settings, 'FRONTEND_BASE_URL', 'http://127.0.0.1:5173').rstrip('/')
    return f"{frontend_base}/insight/student/admission-form?id={adm_code}"


def send_payment_link_expired_whatsapp(
    *,
    admission=None,
    student=None,
    amount=None,
    remaining_amount=None,
    is_enrolled_student: bool = False,
) -> bool:
    """
    Notify the student via WhatsApp when their Razorpay payment link expires:
      - If NOT enrolled (admission form link `ADM_`): tells them the link expired and
        includes their admission form link with their admission ID so they can generate a new link.
      - If enrolled student (post-token remaining fee link `SF_`): tells them the link expired
        and asks them to generate a new link from the student portal (My Fees), mentioning
        the updated remaining fee when available.
    """
    phone = None
    name = 'Student'
    if student is not None:
        name = getattr(student, 'full_name', None) or f"{getattr(student, 'first_name', '')} {getattr(student, 'surname', '')}".strip() or 'Student'
        phone = (
            getattr(student, 'phone_student', None)
            or getattr(student, 'phone', None)
            or (getattr(student.user, 'phone', None) if getattr(student, 'user', None) else None)
        )
    if admission is not None:
        if name == 'Student':
            name = f"{getattr(admission, 'first_name', '')} {getattr(admission, 'surname', '')}".strip() or 'Student'
        if not phone:
            phone = getattr(admission, 'phone_student', None)

    if not phone:
        logger.warning("[Razorpay Expiry WA] No student phone number available; skipping WhatsApp alert.")
        return False

    amt_num = f"{float(amount):,.0f}" if amount and float(amount) > 0 else "0"
    amt_str = f"₹{amt_num}" if amount and float(amount) > 0 else "your fee"
    org_name = "Insight Institute of Professional Studies"

    if is_enrolled_student:
        rem_val = remaining_amount if (remaining_amount is not None and float(remaining_amount) > 0) else amount
        rem_num = f"{float(rem_val):,.0f}" if rem_val and float(rem_val) > 0 else amt_num
        rem_clause = (
            f" Your updated remaining fee is ₹{rem_num}."
            if rem_val is not None and float(rem_val) > 0
            else ""
        )
        body = (
            f"Dear {name},\n\n"
            f"Your Razorpay payment link for {amt_str} has expired.{rem_clause}\n\n"
            f"Please log in to your student portal (My Fees) and generate a new payment link to complete your remaining fee payment.\n\n"
            f"Best Regards,\n{org_name}"
        )
        template_name = "student_payment_link_expired"
        components = [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": str(name)},
                    {"type": "text", "text": str(amt_num)},
                    {"type": "text", "text": str(rem_num)},
                ],
            }
        ]
    else:
        adm_code = (
            (
                getattr(admission, 'admission_code', None)
                or getattr(admission, 'admission_number', None)
                or f"IIPS-{admission.id:06d}"
            )
            if admission is not None
            else "N/A"
        )
        admission_link = build_admission_form_link(admission) if admission is not None else ""
        link_section = f"\n\nAdmission Link: {admission_link}" if admission_link else ""
        body = (
            f"Dear {name},\n\n"
            f"Your Razorpay payment link for {amt_str} (Admission Code: {adm_code}) has expired.\n\n"
            f"Please open your admission form using the link below to generate a new payment link and complete your admission:{link_section}\n\n"
            f"Best Regards,\n{org_name}"
        )
        template_name = "admission_payment_link_expired"
        components = [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": str(name)},
                    {"type": "text", "text": str(amt_num)},
                    {"type": "text", "text": str(adm_code)},
                ],
            },
            {
                "type": "button",
                "sub_type": "url",
                "index": 0,
                "parameters": [
                    {"type": "text", "text": str(adm_code)},
                ],
            },
        ]

    try:
        from chat.notifications import send_whatsapp_with_fallback
        send_whatsapp_with_fallback(
            to=phone,
            template_name=template_name,
            language_code="en",
            components=components,
            fallback_body=body,
        )
        logger.info(
            f"[Razorpay Expiry WA] Sent template '{template_name}' to {phone} "
            f"(enrolled={is_enrolled_student}, admission={getattr(admission, 'id', None)})"
        )
        return True
    except Exception as exc:
        logger.error(f"[Razorpay Expiry WA] Failed to send WhatsApp to {phone}: {exc}")
        return False


def process_payment_link_cancelled_event(payload: dict) -> dict:
    """
    Handle 'payment_link.cancelled' and 'payment_link.expired' webhook events for both:
      - `ADM_...` (admission form links — full payment or token, before enrollment)
      - `SF_...`  (enrolled student remaining-fee links generated from My Fees)
    Clears stale link references, marks the `payment_history` entry expired/cancelled,
    triggers 24-hour fee escalation for enrolled students when applicable, and dispatches
    the expiry WhatsApp notification once (idempotent via `expiry_notified`).
    """
    try:
        from django.utils import timezone
        event_name    = str(payload.get('event', '') or '').strip().lower()
        link_entity   = payload.get('payload', {}).get('payment_link', {}).get('entity', {})
        reference_id  = str(link_entity.get('reference_id', '') or '')
        link_id       = str(link_entity.get('id', '') or '')
        entity_status = str(link_entity.get('status', '') or '').strip().lower()
        notes         = link_entity.get('notes') or {}
        if not isinstance(notes, dict):
            notes = {}

        is_expired = (event_name == 'payment_link.expired' or entity_status == 'expired')
        new_status = 'expired' if is_expired else 'cancelled'
        raw_paise = link_entity.get('amount')
        link_amount = (Decimal(str(raw_paise)) / Decimal('100')) if raw_paise else None
        now_iso = timezone.now().isoformat()

        def _mark_history_entry(adm, target_link_id):
            """Update matching payment_history entry; returns (entry_found, already_notified, entry_amount)."""
            history = list(adm.payment_history or [])
            matched_idx = None
            for idx in range(len(history) - 1, -1, -1):
                item = history[idx]
                if not isinstance(item, dict):
                    continue
                if target_link_id and item.get('razorpay_payment_link_id') == target_link_id:
                    matched_idx = idx
                    break
            if matched_idx is None:
                return False, False, None

            entry = history[matched_idx]
            already_notified = bool(entry.get('expiry_notified'))
            entry_amt = entry.get('amount')
            if entry.get('status') not in ('paid', 'verified', 'approved'):
                entry['status'] = new_status
                if is_expired:
                    entry['expired_at'] = now_iso
                    entry['expiry_notified'] = True
                    entry['note'] = entry.get('note') or 'Razorpay payment link expired.'
                else:
                    entry['cancelled_at'] = now_iso
            adm.payment_history = history
            update_fields = ['payment_history', 'updated_at']
            if target_link_id and adm.razorpay_payment_link_id == target_link_id:
                adm.razorpay_payment_link = None
                adm.razorpay_payment_link_id = None
                update_fields.extend(['razorpay_payment_link', 'razorpay_payment_link_id'])
            adm.save(update_fields=list(set(update_fields)))
            return True, already_notified, entry_amt

        # ── 1. Enrolled Student Remaining Fee flow (`SF_...`) ─────────────
        if reference_id.startswith('SF_') or notes.get('student_fee_id'):
            from fees.models import StudentFee
            from fees.utils import sync_student_fee_after_24_hours

            student_fee = None
            sf_id = notes.get('student_fee_id')
            if sf_id:
                student_fee = StudentFee.objects.select_related('student', 'student__admission', 'fee_structure').filter(pk=sf_id).first()

            admission = None
            if student_fee and getattr(student_fee, 'student', None):
                admission = getattr(student_fee.student, 'admission', None)

            if admission is None and link_id:
                from onboarding.models import Admission
                admission = Admission.objects.select_related('student_profile').filter(
                    razorpay_payment_link_id=link_id
                ).first()
                if admission and student_fee is None and hasattr(admission, 'student_profile') and admission.student_profile:
                    student_fee = admission.student_profile.student_fees.select_related('fee_structure').order_by('-created_at').first()

            already_notified = False
            entry_amt = None
            if admission is not None:
                found, already_notified, entry_amt = _mark_history_entry(admission, link_id)
                if not found and admission.razorpay_payment_link_id == link_id:
                    admission.razorpay_payment_link = None
                    admission.razorpay_payment_link_id = None
                    admission.save(update_fields=['razorpay_payment_link', 'razorpay_payment_link_id', 'updated_at'])

            # Escalate fee if 24 hours have passed since token payment
            if is_expired and student_fee is not None:
                sync_student_fee_after_24_hours(student_fee)

            if is_expired and not already_notified:
                student = getattr(student_fee, 'student', None) if student_fee else (
                    getattr(admission, 'student_profile', None) if admission else None
                )
                updated_rem = student_fee.amount_due if student_fee is not None else None
                send_payment_link_expired_whatsapp(
                    admission=admission,
                    student=student,
                    amount=link_amount or entry_amt,
                    remaining_amount=updated_rem,
                    is_enrolled_student=True,
                )

            logger.info(f"[Razorpay] StudentFee link {link_id} ({reference_id}) marked {new_status}.")
            return {"success": True, "processed": "SF", "status": new_status}

        # ── 2. Admission Form flow (`ADM_...`) ────────────────────────────
        if reference_id.startswith('ADM_'):
            adm_id = reference_id.split('_')[1]
            from onboarding.models import Admission

            adm_lookup = Q(admission_code__iexact=str(adm_id).strip())
            if str(adm_id).strip().isdigit():
                adm_lookup |= Q(id=int(str(adm_id).strip()))
            elif str(adm_id).strip().upper().startswith('IIPS-'):
                num_part = str(adm_id).strip().split('-')[-1].lstrip('0')
                if num_part.isdigit():
                    adm_lookup |= Q(id=int(num_part))
            admission = Admission.objects.filter(adm_lookup).first()
            if admission is not None:
                found, already_notified, entry_amt = _mark_history_entry(admission, link_id)
                if not found and admission.razorpay_payment_link_id == link_id:
                    admission.razorpay_payment_link = None
                    admission.razorpay_payment_link_id = None
                    admission.save(update_fields=['razorpay_payment_link', 'razorpay_payment_link_id', 'updated_at'])

                # Send WhatsApp with admission form link (not enrolled -> new link stays original total_fees)
                if is_expired and not already_notified and admission.status != 'enrolled' and not admission.is_paid:
                    send_payment_link_expired_whatsapp(
                        admission=admission,
                        amount=link_amount or entry_amt or admission.payment_amount or admission.total_fees,
                        is_enrolled_student=False,
                    )

                logger.info(f"[Razorpay] Admission {adm_id} payment link {link_id} marked {new_status}, cleared from record.")
                return {"success": True, "processed": "ADM", "status": new_status}

        return {"success": True, "processed": "unknown", "reference_id": reference_id}

    except Exception as exc:
        logger.error(f"Razorpay process_payment_link_cancelled_event error: {exc}")
        return {"success": False, "error": str(exc)}


def sync_payment_link_status(link_id: str, reference_id_fallback: str = "", async_dispatch: bool = True, account_key=None) -> dict:
    """
    Fetch live status of a Razorpay payment link from Razorpay API and, if paid or
    partially_paid, automatically trigger `process_payment_link_paid_event` so the
    local Payment and Admission/StudentFee records are auto-approved even if the
    webhook was missed or delayed.
    """
    res = fetch_payment_link(link_id, account_key=account_key) if account_key else fetch_payment_link(link_id)
    if not res.get("success"):
        return res

    data = res.get("data") or {}
    link_status = str(data.get("status") or "").lower()
    amount_paid_inr = float(data.get("amount_paid") or 0)

    if link_status in ("paid", "partially_paid") and amount_paid_inr > 0:
        amount_paid_paise = _to_paise(amount_paid_inr)
        payments = data.get("payments") or []
        latest_payment = (
            payments[-1]
            if (isinstance(payments, list) and payments and isinstance(payments[-1], dict))
            else {}
        )
        rp_pay_id = latest_payment.get("payment_id") or latest_payment.get("id") or link_id
        pay_amt_paise = latest_payment.get("amount") or amount_paid_paise
        ref_id = data.get("reference_id") or reference_id_fallback
        event_name = (
            "payment_link.partially_paid"
            if link_status == "partially_paid"
            else "payment_link.paid"
        )
        link_notes = data.get("notes") or {}
        if not isinstance(link_notes, dict):
            link_notes = {}
        simulated_payload = {
            "event": event_name,
            "payload": {
                "payment_link": {
                    "entity": {
                        "id": link_id,
                        "reference_id": ref_id,
                        "amount_paid": amount_paid_paise,
                        "status": link_status,
                        "notes": link_notes,
                        "payments": payments,
                    }
                },
                "payment": {
                    "entity": {
                        "id": rp_pay_id,
                        "amount": pay_amt_paise,
                        "status": "captured",
                        "notes": link_notes,
                    }
                },
            },
        }
        proc_res = process_payment_link_paid_event(simulated_payload, async_dispatch=async_dispatch)
        res["auto_processed"] = proc_res
    elif link_status in ("expired", "cancelled"):
        ref_id = data.get("reference_id") or reference_id_fallback
        simulated_payload = {
            "event": f"payment_link.{link_status}",
            "payload": {
                "payment_link": {
                    "entity": {
                        "id": link_id,
                        "reference_id": ref_id,
                        "amount": _to_paise(data.get("amount") or 0),
                        "status": link_status,
                        "notes": data.get("notes") or {},
                    }
                }
            },
        }
        proc_res = process_payment_link_cancelled_event(simulated_payload)
        res["auto_processed"] = proc_res

    return res


def sync_student_fee_razorpay_links(student_fee, async_dispatch: bool = True) -> bool:
    """
    Check any pending StudentFee / Installment Razorpay payment links recorded in
    the linked admission's payment_history (or razorpay_payment_link_id) against
    Razorpay live status, and auto-process any that have been paid or expired.
    Ensures payments made on Razorpay are reflected immediately even if the
    webhook was delayed, missed, or not configured in local dev.
    """
    if not student_fee or not is_razorpay_enabled():
        return False

    student = getattr(student_fee, "student", None)
    admission = getattr(student, "admission", None) if student else None
    if admission is None:
        return False

    sf_id_str = str(student_fee.id)
    pending_links = []
    seen_ids = set()

    for entry in reversed(getattr(admission, "payment_history", None) or []):
        if not isinstance(entry, dict):
            continue
        link_id = entry.get("razorpay_payment_link_id")
        if not link_id or link_id in seen_ids:
            continue
        if entry.get("status") in ("verified", "paid", "approved", "expired", "cancelled"):
            continue
        is_sf_entry = (
            entry.get("link_scope") == "student_fee"
            or str(entry.get("student_fee_id") or "") == sf_id_str
            or bool(entry.get("installment_item_id"))
        )
        if not is_sf_entry:
            continue
        if entry.get("student_fee_id") and str(entry.get("student_fee_id")) != sf_id_str:
            continue
        link_url = entry.get("razorpay_payment_link") or ""
        if "razorpay.test" in link_url and not hasattr(fetch_payment_link, "_mock_name"):
            continue
        seen_ids.add(link_id)
        pending_links.append((link_id, entry))

    if not pending_links:
        return False

    synced_any = False
    for link_id, entry in pending_links:
        try:
            entry_account_key = entry.get("razorpay_account_key")
            sync_kwargs = {
                "reference_id_fallback": f"SF_{sf_id_str}",
                "async_dispatch": async_dispatch,
            }
            if entry_account_key:
                sync_kwargs["account_key"] = entry_account_key
            res = sync_payment_link_status(link_id, **sync_kwargs)
            auto_proc = res.get("auto_processed") or {}
            if auto_proc.get("success") and auto_proc.get("processed") == "SF":
                synced_any = True
        except Exception as exc:
            logger.warning(f"[Razorpay SF Sync] Failed syncing link {link_id} for SF {sf_id_str}: {exc}")

    if synced_any:
        student_fee.refresh_from_db()
    return synced_any


def sync_admission_razorpay_status(admission, async_dispatch: bool = True) -> bool:
    """
    Checks if an Admission has an active/pending Razorpay payment link that has been
    paid on Razorpay, and if so, runs the auto-approval pipeline immediately.
    Returns True if the admission was updated/approved from Razorpay.
    """
    if not admission:
        return False

    # Already enrolled and paid via Razorpay
    if admission.status == "enrolled" and admission.is_razorpay_paid and admission.is_paid:
        return False

    link_id = getattr(admission, "razorpay_payment_link_id", None)
    if not link_id:
        for entry in reversed(getattr(admission, "payment_history", None) or []):
            if isinstance(entry, dict) and entry.get("razorpay_payment_link_id"):
                link_id = entry.get("razorpay_payment_link_id")
                break

    if not link_id or not is_razorpay_enabled():
        return False

    link_url = getattr(admission, "razorpay_payment_link", "") or ""
    if "razorpay.test" in link_url and not hasattr(fetch_payment_link, "_mock_name"):
        return False

    try:
        adm_account_key = None
        for entry in reversed(getattr(admission, "payment_history", None) or []):
            if isinstance(entry, dict) and entry.get("razorpay_payment_link_id") == link_id:
                if entry.get("razorpay_account_key"):
                    adm_account_key = entry.get("razorpay_account_key")
                break
        if not adm_account_key and getattr(admission, "bank_account", None):
            adm_account_key = getattr(admission.bank_account, "razorpay_account_key", None) or None

        sync_kwargs = {
            "reference_id_fallback": f"ADM_{admission.id}",
            "async_dispatch": async_dispatch,
        }
        if adm_account_key:
            sync_kwargs["account_key"] = adm_account_key
        res = sync_payment_link_status(link_id, **sync_kwargs)
        if res.get("auto_processed", {}).get("success"):
            admission.refresh_from_db()
            return True
    except Exception as exc:
        logger.warning(f"[Razorpay Sync] Could not sync payment link {link_id} for admission {admission.id}: {exc}")

    return False
