"""
core/utils.py — Shared helper functions used across all apps.

Centralises the repeated _user_role / _user_branch_id helpers that were
previously copy-pasted in attendance, exams, leave, and payroll views.
"""

import logging
from django.db.models import Q

logger = logging.getLogger(__name__)


def get_user_role(user):
    """Return the role string of the authenticated user."""
    return getattr(user, 'role', None)


def get_user_branch_id(user):
    """
    Resolve the default branch_id for the given user.

    Priority:
      1. user.branch_id   (User model FK)
      2. first branch from user.branches M2M
      3. faculty_profile.branch_id  (FacultyProfile)
    """
    branch_id = getattr(user, 'branch_id', None)
    if branch_id:
        return branch_id

    if hasattr(user, 'branches'):
        try:
            branch_ids = list(user.branches.values_list('id', flat=True))
            if branch_ids:
                return branch_ids[0]
        except Exception:
            pass

    try:
        from faculty.models import FacultyProfile
        fp = FacultyProfile.objects.only('branch_id').get(user=user)
        return fp.branch_id
    except Exception:
        pass

    try:
        from students.models import Student
        student = Student.objects.only('branch_id').filter(user=user).first()
        if getattr(student, 'branch_id', None):
            return student.branch_id
    except Exception:
        pass

    try:
        if getattr(user, 'role', None) in ['parent', 'parents'] and hasattr(user, 'linked_students'):
            from students.models import Student
            student = Student.objects.filter(user__in=user.linked_students.all()).only('branch_id').first()
            if student and getattr(student, 'branch_id', None):
                return student.branch_id
    except Exception:
        pass

    return None


def get_user_branch_ids(user):
    """Return the accessible branch IDs for a user, or None for super_admin."""
    if not user:
        return []
    if getattr(user, 'role', None) == 'super_admin':
        return None

    branch_ids = []
    if hasattr(user, 'branches'):
        try:
            branch_ids = list(user.branches.values_list('id', flat=True))
        except Exception:
            branch_ids = []

    branch_id = getattr(user, 'branch_id', None)
    if branch_id and branch_id not in branch_ids:
        branch_ids.insert(0, branch_id)

    return branch_ids


def has_user_branch_access(user, branch_id):
    """Return True if the user can access the given branch."""
    if getattr(user, 'role', None) == 'super_admin':
        return True
    if not branch_id:
        return False
    if str(getattr(user, 'branch_id', None)) == str(branch_id):
        return True
    if hasattr(user, 'branches'):
        try:
            return user.branches.filter(id=branch_id).exists()
        except Exception:
            pass
    return False


def get_user_branch_filter(user, model=None):
    """Return a Q object for branch scoping a queryset.

    If user is super_admin, returns an empty Q() for no branch restriction.
    If the user has an organization, it is added to the result if the model does not already presuppose it.
    Otherwise, filters by accessible branches.
    """
    q = Q()
    org = getattr(user, 'organization', None)
    if org and model is not None:
        # If the model has an organization relation, scope by it too.
        if hasattr(model, 'organization'):
            q &= Q(organization=org)
        else:
            q &= Q(branch__organization=org)

    if getattr(user, 'role', None) == 'super_admin':
        return q

    branch_ids = get_user_branch_ids(user)
    if branch_ids is None:
        return q
    if branch_ids:
        if model is not None and hasattr(model, 'branch'):
            q &= Q(branch_id__in=branch_ids)
        else:
            q &= Q(branch_id__in=branch_ids)
    return q


def get_student_profile(user):
    """
    Return the Student/StudentProfile for a user with role='student'.
    Returns None if not found.
    """
    try:
        from students.models import Student
        return Student.objects.select_related('branch', 'batch').filter(user=user).order_by('-created_at').first()
    except Exception:
        return None


class RoleChecker(str):
    """
    A string-like object representing a user's role that also matches any of their additional_roles.
    Enables `role in ROLE_LIST`, `role == 'some_role'`, etc. to match both primary role and additional_roles.
    """
    def __new__(cls, primary_role, all_roles=None):
        obj = str.__new__(cls, primary_role or '')
        all_set = {primary_role} if primary_role else set()
        if all_roles:
            all_set.update(all_roles)
        obj.all_roles = all_set
        return obj

    def __eq__(self, other):
        return other in self.all_roles or super().__eq__(other)

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return super().__hash__()


def get_user_role(user):
    """
    Return a RoleChecker instance for the user's role that checks both
    user.role and user.additional_roles.
    """
    if not user:
        return None
    primary = getattr(user, 'role', None)
    if not primary:
        return None
    all_roles = {primary}
    add_roles = getattr(user, 'additional_roles', None)
    if add_roles and isinstance(add_roles, (list, tuple, set)):
        all_roles.update(add_roles)
    return RoleChecker(primary, all_roles)


def get_role_filter_q(roles, prefix=''):
    """
    Build a Q object matching users who have any of the given roles
    either as their primary role or within their additional_roles list.
    Supports a relation prefix such as 'user__' or 'assigned_to__'.
    """
    from django.db import connection
    from django.db.models import Q

    if not roles:
        return Q()

    if isinstance(roles, str):
        if ',' in roles:
            roles = [r.strip() for r in roles.split(',')]
        else:
            roles = [roles.strip()]
    else:
        flat_roles = []
        for r in roles:
            if isinstance(r, str) and ',' in r:
                flat_roles.extend([x.strip() for x in r.split(',')])
            elif r:
                flat_roles.append(r.strip() if isinstance(r, str) else str(r))
        roles = flat_roles

    roles = [r for r in roles if r]
    if not roles:
        return Q()

    role_field = f"{prefix}role"
    add_field = f"{prefix}additional_roles"

    q = Q(**{f"{role_field}__in": roles})
    for r in roles:
        if connection.vendor == 'postgresql':
            q |= Q(**{f"{add_field}__contains": [r]})
        else:
            q |= Q(**{f"{add_field}__icontains": f'"{r}"'})
    return q


# Role groups for consistent scoping (used by leads report, dashboard, list views)
RESTRICTED_ROLES = frozenset({'sales_executive', 'tele_caller', 'counsellor'})
FULL_LEAD_ACCESS_ROLES = frozenset({
    'super_admin', 'branch_manager', 'front_desk', 'receptionist',
    'sales_senior_executive', 'admin_senior_executive', 'admin_executive'
})


def get_lead_filter_q(user):
    """
    Centralized Q-object for Lead scoping. Ensures get_lead_report(), 
    _get_sales_dashboard() / _get_management_dashboard() and LeadListView 
    produce identical counts (including unassigned for full-access roles).

    New permission: front_desk now sees *all* leads in organization 
    (org leads + unassigned leads with branch__isnull=True). 

    Restricted roles see only their personally assigned leads.
    Uses additional_roles JSONField support via RoleChecker logic.
    """
    from django.db.models import Q

    q = Q()
    if not user or not getattr(user, 'is_authenticated', False):
        return q & Q(pk__in=[])

    org = getattr(user, 'organization', None)
    primary_role = getattr(user, 'role', None)
    additional = getattr(user, 'additional_roles', None) or []
    if isinstance(additional, (str, dict)):
        additional = [additional] if isinstance(additional, str) else []
    all_roles = {primary_role} | set(additional) if primary_role else set()

    if org:
        if all_roles & FULL_LEAD_ACCESS_ROLES:
            q &= Q(branch__organization=org) | Q(branch__isnull=True)
        else:
            q &= Q(branch__organization=org)

    if all_roles & RESTRICTED_ROLES:
        q &= Q(assigned_to=user)
    elif not (all_roles & FULL_LEAD_ACCESS_ROLES):
        # non-full-access, non-restricted roles get strict branch filter (no unassigned)
        bid = get_user_branch_id(user)
        if bid:
            q &= Q(branch_id=bid)

    return q


def apply_filters(view_instance, request, queryset):
    """
    Helper to apply DRF filter backends manually to an APIView.
    Uses view_instance.filter_backends to determine which filters to apply.
    """
    backends = getattr(view_instance, 'filter_backends', [])
    for backend_class in backends:
        backend = backend_class()
        queryset = backend.filter_queryset(request, queryset, view_instance)
    return queryset


def notify_users_by_role(
    roles,
    title,
    body,
    organization=None,
    branch=None,
    metadata=None,
    email_template=None,
    email_context=None,
    email_subject=None,
    notification_type=None,
    exclude_user_ids=None,
    action_required=None,
):
    """
    Find users with the given roles (optionally scoped by organization or branch)
    and send them a system notification.
    """
    from django.contrib.auth import get_user_model
    from chat.notifications import (
        is_notification_allowed_for_super_admin,
        send_system_notification,
    )

    roles_list = [roles] if isinstance(roles, str) else list(roles or [])
    allow_super_admin = is_notification_allowed_for_super_admin(
        notification_type=notification_type,
        data=metadata,
    )
    if not allow_super_admin:
        roles_list = [r for r in roles_list if r != 'super_admin']
        if not roles_list:
            return

    User = get_user_model()
    qs = User.objects.filter(get_role_filter_q(roles_list), is_active=True)

    if not allow_super_admin:
        qs = qs.exclude(get_role_filter_q(['super_admin'])).exclude(is_superuser=True)

    if exclude_user_ids:
        qs = qs.exclude(id__in=exclude_user_ids)

    if branch:
        from django.db.models import Q
        if 'super_admin' in roles_list:
            sa_q = get_role_filter_q(['super_admin'])
            if organization:
                sa_q &= (Q(organization=organization) | Q(organization__isnull=True))
            qs = qs.filter(Q(branch=branch) | sa_q)
        else:
            qs = qs.filter(branch=branch)
    elif organization:
        from django.db.models import Q
        if 'super_admin' in roles_list:
            sa_q = get_role_filter_q(['super_admin']) & (Q(organization=organization) | Q(organization__isnull=True))
            qs = qs.filter(Q(organization=organization) | sa_q)
        else:
            qs = qs.filter(organization=organization)

    for user in qs.distinct():
        send_system_notification(
            user_id=str(user.id),
            title=title,
            body=body,
            metadata=metadata,
            email_template=email_template,
            email_context=email_context,
            email_subject=email_subject,
            notification_type=notification_type,
            action_required=action_required,
        )

def mark_approval_notification_as_read(*args, **kwargs):
    from chat.notifications import mark_approval_notification_as_read as _fn
    return _fn(*args, **kwargs)


def normalize_wa_phone(phone):
    """
    Normalize a WhatsApp ID / phone string into `(digits, phone_10)`.
    Strips leading '+', spaces, hyphens, and handles Indian '91' / leading '0'.
    """
    import re
    raw = str(phone or '').strip()
    digits = re.sub(r'\D', '', raw)
    if not digits:
        return '', ''
    if len(digits) == 12 and digits.startswith('91'):
        phone_10 = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        phone_10 = digits[1:]
    elif len(digits) > 10:
        phone_10 = digits[-10:]
    else:
        phone_10 = digits
    return digits, phone_10


def find_users_by_wa_phone(sender_wa_id, *, active_only=True):
    """
    Find User records matching an incoming WhatsApp sender ID (e.g. '+917490021566' or '917490021566').
    Handles DB phone numbers with or without '+', '91', leading '0', spaces, or hyphens.
    """
    from django.contrib.auth import get_user_model

    raw = str(sender_wa_id or '').strip()
    digits, phone_10 = normalize_wa_phone(raw)
    if not digits:
        return []

    def _matches(user_phone):
        u_digits, u_phone_10 = normalize_wa_phone(user_phone)
        if not u_digits:
            return False
        if u_digits == digits:
            return True
        if len(phone_10) == 10 and u_phone_10 == phone_10 and (
            u_digits in (phone_10, f'0{phone_10}', f'91{phone_10}')
            or digits in (phone_10, f'0{phone_10}', f'91{phone_10}')
        ):
            return True
        return False

    User = get_user_model()
    phone_filter = (
        Q(phone=raw) |
        Q(phone=digits) |
        Q(phone=f'+{digits}') |
        Q(phone=phone_10) |
        Q(phone=f'0{phone_10}') |
        Q(phone=f'91{phone_10}') |
        Q(phone=f'+91{phone_10}')
    )
    if len(phone_10) == 10:
        phone_filter |= Q(phone__endswith=phone_10)

    qs = User.objects.filter(phone_filter)
    if active_only:
        qs = qs.filter(is_active=True)

    candidates = [u for u in qs if _matches(u.phone)]
    if candidates or len(phone_10) < 10:
        return candidates

    # Fallback for DB numbers containing internal spaces/hyphens (e.g. "+91 74900-21566")
    fallback_qs = User.objects.exclude(phone__isnull=True).exclude(phone='')
    if active_only:
        fallback_qs = fallback_qs.filter(is_active=True)
    return [u for u in fallback_qs if _matches(u.phone)]


#whatsapp task
"""
Wires WhatsApp sending into your existing scheduler.services.TaskScheduler
instead of a separate worker process. TaskScheduler already gives you DB
persistence, exponential backoff, retry, and reconciliation after restart —
this file just registers "whatsapp_send" as a task_type it knows how to run.

Nothing new to deploy: whatever process already calls TaskScheduler.reconcile()
/ reschedule_future_pending() on startup (and whatever already drains
core.task_queue.TASK_QUEUE) now also drains WhatsApp sends. No dedicated
run_whatsapp_worker process, no second sqlite file.

Setup:
    1. Import this module somewhere that runs at process startup, before
       TaskScheduler.reconcile() is called — e.g. your AppConfig.ready(),
       right next to wherever you already call TaskScheduler.register(...)
       for your other task types (interview_feedback_reminder, bgv_status_poll).

           # apps.py
           def ready(self):
               from chat import whatsapp_tasks  # noqa: registers "whatsapp_send"
               ...

    2. Call queue_whatsapp_text / queue_whatsapp_template / queue_whatsapp_media
       from views.py / consumers.py instead of touching TaskScheduler directly.
"""
from typing import Any, Dict, List, Optional

from django.conf import settings
from typing import Optional

from scheduler.services import TaskScheduler

from .sender import WhatsAppAPIError, WhatsAppConfig, WhatsAppSender

# Same list as before: Meta error codes that will never succeed on retry.
# https://developers.facebook.com/docs/whatsapp/cloud-api/support/error-codes
PERMANENT_ERROR_CODES = {
    100,     # invalid object ID / no permission / unsupported operation (e.g. wrong phone_number_id)
    131008,  # required parameter missing (e.g. template component not supplied)
    131026,  # undeliverable / invalid number
    131047,  # outside 24h window, needs a template
    131051,  # unsupported message type
    131053,  # media upload / download error (e.g. invalid media format or unreachable link)
    132000,  # template param count mismatch
    132001,  # template missing / not approved
    132005,  # template param format mismatch
    131009,  # invalid parameter value
    132018,  # issue with template parameters (e.g. newline or format mismatch)
    133010,  # phone_number_id wrong / not registered
    190,     # bad/expired access token
}

_sender_instance: Optional[WhatsAppSender] = None


def _get_sender() -> WhatsAppSender:
    """One pooled WhatsAppSender per process, reused across every task run —
    same reasoning as before, just without a dedicated worker process to own it."""
    global _sender_instance
    if _sender_instance is None:
        config = WhatsAppConfig(
            phone_number_id=settings.WHATSAPP_PHONE_NUMBER_ID,
            access_token=settings.WHATSAPP_ACCESS_TOKEN,
            base_url=getattr(settings, 'WHATSAPP_API_BASE_URL', 'https://graph.facebook.com'),
            app_secret=getattr(settings, 'WHATSAPP_APP_SECRET', ''),
            appsecret_proof=getattr(settings, 'WHATSAPP_APPSECRET_PROOF', ''),
        )
        _sender_instance = WhatsAppSender(config)
    return _sender_instance

import requests

def log_template_to_crm(phone_number: str, template_text: str, message_id: str = None):
    """
    Sends a log of the outbound template to the CRM so it appears in the chat history.
    Includes the wamid (message_id) from Meta API and an IST timestamp.
    """
    import pytz
    from django.utils import timezone as _tz
    IST = pytz.timezone("Asia/Kolkata")
    now_ist = _tz.now().astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    # Our CRM Webhook URL
    crm_webhook_url = "https://whatsappcrmsaas-emdke9dnb4f8bne6.centralindia-01.azurewebsites.net/webhook/"
    payload = {
        "is_insight_log": True,
        "phone": phone_number,
        "content": template_text,
        "bot_name": "Insights",
        "phone_number_id": "1168578376348442",
        "timestamp": now_ist,
    }
    if message_id:
        payload["message_id"] = message_id
    try:
        # Fire-and-forget request with a short timeout to prevent blocking your logic
        requests.post(crm_webhook_url, json=payload, timeout=5)
        logger.info(f"[CRM LOG] Forwarded outbound template for {phone_number} to CRM (wamid={message_id})")
    except Exception as e:
        logger.error(f"[CRM LOG] Failed to forward outbound template to CRM: {e}")


def _run_whatsapp_send(*, method: str, **send_kwargs):
    """
    The task_type callable registered with TaskScheduler. Signature matches
    how _execute calls it: ``fn(**task.task_kwargs)``.

    Transient errors (network, 429, 5xx) -> re-raise, so TaskScheduler's own
    retry_count/backoff/max_retries logic in _execute handles it exactly like
    any other task type.

    Permanent errors (bad number, template not approved, expired token, etc.)
    -> logged and swallowed (not re-raised), because retrying can't fix them
    and TaskScheduler has no separate "don't retry this" signal — raising
    would just burn retries for nothing. See note at the bottom of this file
    if you want these to show as status="failed" instead of "completed".
    """
    sender = _get_sender()
    fn = getattr(sender, method, None)
    if fn is None:
        # Programmer/config error, not a transient API issue - don't retry silently,
        # surface it loudly.
        raise ValueError(f"WhatsAppSender has no method '{method}'")

    fallback_body = send_kwargs.pop("fallback_body", None)
    language_retry_attempted = send_kwargs.pop("_language_retry_attempted", False)
    
    try:
        result = fn(**send_kwargs)
        
        # Log to CRM: extract wamid from Meta API response and include IST timestamp
        if method == "send_template" and send_kwargs.get("to"):
            to = send_kwargs.get("to")
            template_name = send_kwargs.get("template_name", "unknown")
            template_text = fallback_body if fallback_body else f"Sent WhatsApp template: {template_name}"
            wamid = None
            if isinstance(result, dict):
                messages = result.get("messages", [])
                if messages:
                    wamid = messages[0].get("id")
            log_template_to_crm(to, template_text, message_id=wamid)
            
        return result
    except WhatsAppAPIError as exc:
        if exc.error_code in PERMANENT_ERROR_CODES:
            logger.error(
                "[WHATSAPP] Permanent failure (code=%s), not retrying: %s",
                exc.error_code, exc,
            )
            # queue it now so the recipient still gets the message.
            to = send_kwargs.get("to")
            if fallback_body and to and method == "send_template":
                current_language = send_kwargs.get("language_code", "en_US")
                alternate_language = "en_US" if current_language == "en" else ("en" if current_language == "en_US" else None)
                if alternate_language and not language_retry_attempted:
                    try:
                        queue_whatsapp_template(
                            to=to,
                            template_name=send_kwargs.get("template_name"),
                            language_code=alternate_language,
                            components=send_kwargs.get("components"),
                            fallback_body=fallback_body,
                            language_retry_attempted=True,
                        )
                        logger.info(
                            "[WHATSAPP] Template language %s rejected; retrying approved-language variant %s",
                            current_language, alternate_language,
                        )
                        return
                    except Exception as retry_err:
                        logger.error("[WHATSAPP] Failed to queue alternate template language: %s", retry_err)
                try:
                    queue_whatsapp_text(to=to, body=fallback_body)
                    logger.info(
                        "[WHATSAPP] Fallback plain-text queued for %s after template failure (code=%s)",
                        to, exc.error_code,
                    )
                except Exception as fallback_err:
                    logger.error("[WHATSAPP] Failed to queue text fallback: %s", fallback_err)
            return  # swallow -> TaskScheduler marks the task 'completed'
        logger.warning("[WHATSAPP] Transient failure (code=%s): %s", exc.error_code, exc)
        raise  # let TaskScheduler's retry/backoff handle it


TaskScheduler.register("whatsapp_send", _run_whatsapp_send)


# ---------------- convenience wrappers for call sites ----------------

def queue_whatsapp_text(*, to: str, body: str, delay_seconds: int = 0, max_retries: int = 3):
    return TaskScheduler.schedule(
        task_type="whatsapp_send",
        task_kwargs={"method": "send_text", "to": to, "body": body},
        delay_seconds=delay_seconds,
        max_retries=max_retries,
    )


def queue_whatsapp_template(*, to: str, template_name: str, language_code: str = "en_US",
                             components: Optional[List[Dict[str, Any]]] = None,
                             delay_seconds: int = 0, max_retries: int = 3,
                             fallback_body: Optional[str] = None,
                             language_retry_attempted: bool = False):
    """
    Queue a WhatsApp template message.
    If `fallback_body` is provided and the template send fails with a permanent
    API error (e.g. 131008 missing param, 132001 not approved), the scheduler
    will automatically queue a plain-text message with that content instead.
    """
    task_kwargs = {
        "method": "send_template",
        "to": to,
        "template_name": template_name,
        "language_code": language_code,
        "components": components or [],
    }
    if fallback_body:
        task_kwargs["fallback_body"] = fallback_body
    if language_retry_attempted:
        task_kwargs["_language_retry_attempted"] = True
    return TaskScheduler.schedule(
        task_type="whatsapp_send",
        task_kwargs=task_kwargs,
        delay_seconds=delay_seconds,
        max_retries=max_retries,
    )


def queue_whatsapp_media(*, to: str, media_type: str, link: Optional[str] = None,
                          media_id: Optional[str] = None, caption: Optional[str] = None,
                          filename: Optional[str] = None,
                          delay_seconds: int = 0, max_retries: int = 3):
    kwargs = {"method": "send_media", "to": to, "media_type": media_type}
    if link:
        kwargs["link"] = link
    if media_id:
        kwargs["media_id"] = media_id
    if caption:
        kwargs["caption"] = caption
    if filename:
        kwargs["filename"] = filename
    return TaskScheduler.schedule(
        task_type="whatsapp_send",
        task_kwargs=kwargs,
        delay_seconds=delay_seconds,
        max_retries=max_retries,
    )


# ---------------- optional: accurate "failed" status for permanent errors ----------------
#
# As written, a permanent WhatsApp error results in the ScheduledTask row ending up
# status="completed" (since _run_whatsapp_send returns normally instead of raising).
# That's a deliberate simplification to avoid touching your TaskScheduler class. If you
# want permanent failures to actually show status="failed" in the DB (e.g. for an admin
# dashboard), the smallest change is: pass the task_id through to the task function and
# update the row directly on permanent failure. That needs a one-line change in
# TaskScheduler.schedule() to inject the task's own id into task_kwargs after creation:
#
#     task = ScheduledTask.objects.create(...)
#     if task_type == "whatsapp_send":
#         task.task_kwargs = {**task.task_kwargs, "_task_id": str(task.id)}
#         task.save(update_fields=["task_kwargs"])
#
# and then in _run_whatsapp_send, pop `_task_id` out of send_kwargs before calling fn(),
# and on permanent failure do:
#     ScheduledTask.objects.filter(id=_task_id).update(
#         status="failed", error_message=str(exc), updated_at=timezone.now()
#     )
# Skip this unless you actually need the dashboard-visible distinction — the logger.error
# call already gives you a searchable record either way.