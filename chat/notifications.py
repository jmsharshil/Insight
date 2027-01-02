"""
chat/notifications.py

Push notification helper using Firebase Cloud Messaging (FCM) HTTP v1 API.
Uses a Service Account JSON file for authentication (no legacy server key needed).

Setup:
1. Firebase Console → Project Settings → Service accounts tab
2. Click "Generate new private key" → download the JSON file
3. Save the file as `firebase_service_account.json` inside the Insight/ project folder
   (same folder as manage.py)
4. Add to your .env:
       FIREBASE_SERVICE_ACCOUNT_PATH=/absolute/path/to/firebase_service_account.json
   OR just place it as Insight/firebase_service_account.json (auto-detected)
"""
import json
import logging
import os
import threading
from typing import Optional

import requests
from django.conf import settings
from django.db.models import Q

logger = logging.getLogger(__name__)

_FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


def _get_access_token() -> Optional[str]:
    """
    Obtain a short-lived OAuth2 access token from the service account credentials.
    Uses google-auth library (pip install google-auth).
    """
    try:
        from google.oauth2 import service_account
        import google.auth.transport.requests as google_requests

        import requests
        import json
        
        # 1. Check if raw JSON string (or dict) is provided via env
        raw_json = getattr(settings, 'FIREBASE_CREDENTIALS_JSON', None) or \
                   os.environ.get('FIREBASE_CREDENTIALS_JSON', '')
        if raw_json:
            if isinstance(raw_json, str):
                # Production servers (like Azure) sometimes include the surrounding quotes
                # in the environment variable. We must strip them before parsing.
                clean_json_str = raw_json.strip().strip('\'"').strip()
                info = json.loads(clean_json_str)
            else:
                info = raw_json
                
            # Fix potentially escaped newlines in private_key (common issue with ENV vars)
            if 'private_key' in info and isinstance(info['private_key'], str):
                info['private_key'] = info['private_key'].replace('\\n', '\n')
                
            credentials = service_account.Credentials.from_service_account_info(
                info, scopes=[_FCM_SCOPE]
            )
            credentials.refresh(google_requests.Request())
            return credentials.token

        # 2. Otherwise, resolve the service account JSON path
        sa_path = getattr(settings, 'FIREBASE_SERVICE_ACCOUNT_PATH', None) or \
                  os.environ.get('FIREBASE_SERVICE_ACCOUNT_PATH', '')

        # Auto-detect: look for the file next to manage.py
        if not sa_path:
            base_dir = getattr(settings, 'BASE_DIR', None)
            if base_dir:
                auto_path = os.path.join(str(base_dir), 'insightServicesSdk.json')
                if os.path.exists(auto_path):
                    sa_path = auto_path

        if not sa_path:
            logger.warning("FCM: firebase_service_account.json not found.")
            return None

        # If it's a URL, fetch it and load from info dict
        if sa_path.startswith('http://') or sa_path.startswith('https://'):
            try:
                resp = requests.get(sa_path, timeout=10)
                resp.raise_for_status()
                info = resp.json()
                
                # Fix potentially escaped newlines in private_key
                if 'private_key' in info and isinstance(info['private_key'], str):
                    info['private_key'] = info['private_key'].replace('\\n', '\n')
                    
                credentials = service_account.Credentials.from_service_account_info(
                    info, scopes=[_FCM_SCOPE]
                )
            except Exception as e:
                logger.error("FCM: Failed to fetch service account from URL: %s", e)
                return None
        elif os.path.exists(sa_path):
            credentials = service_account.Credentials.from_service_account_file(
                sa_path,
                scopes=[_FCM_SCOPE],
            )
        else:
            logger.warning("FCM: firebase_service_account.json not found at %s", sa_path)
            return None

        credentials.refresh(google_requests.Request())
        return credentials.token

    except Exception as exc:
        logger.error("FCM: Failed to obtain access token: %s", exc)
        return None


def _get_project_id() -> Optional[str]:
    """Read project_id from the service account JSON file."""
    import requests
    import json
    
    # 1. Check if raw JSON string (or dict) is provided via env
    raw_json = getattr(settings, 'FIREBASE_CREDENTIALS_JSON', None) or \
               os.environ.get('FIREBASE_CREDENTIALS_JSON', '')
    if raw_json:
        try:
            if isinstance(raw_json, str):
                clean_json_str = raw_json.strip().strip('\'"').strip()
                info = json.loads(clean_json_str)
            else:
                info = raw_json
            return info.get('project_id')
        except Exception as e:
            logger.error("FCM: Failed to parse FIREBASE_CREDENTIALS_JSON: %s", e)

    # 2. Otherwise fallback to path/URL
    sa_path = getattr(settings, 'FIREBASE_SERVICE_ACCOUNT_PATH', None) or \
              os.environ.get('FIREBASE_SERVICE_ACCOUNT_PATH', '')

    if not sa_path:
        base_dir = getattr(settings, 'BASE_DIR', None)
        if base_dir:
            auto_path = os.path.join(str(base_dir), 'insightServicesSdk.json')
            if os.path.exists(auto_path):
                sa_path = auto_path

    if sa_path:
        try:
            if sa_path.startswith('http://') or sa_path.startswith('https://'):
                resp = requests.get(sa_path, timeout=5)
                resp.raise_for_status()
                data = resp.json()
            elif os.path.exists(sa_path):
                with open(sa_path) as f:
                    data = json.load(f)
            else:
                return None
            return data.get('project_id')
        except Exception:
            pass
    return None


NOTIFICATION_TYPES = {
    'system', 'authentication', 'admission', 'attendance', 'timetable',
    'chat', 'exam', 'fees', 'inventory', 'leads', 'leave', 'payroll',
    'results', 'sales', 'support',
}

# ── Super Admin Notification Restriction Policy ──────────────────────────────
# Super admins only receive notifications for these 8 business categories
# (+ essential authentication messages such as Login OTP & Set/Reset Password):
#   1. Violation of employee and sales
#   2. Faculty attendance
#   3. Reimbursement
#   4. Leave of employees (excluding student leave & public holidays)
#   5. Chat
#   6. Inventory
#   7. Support
#   8. Event creation and changes by employees in the sales module
# All other notifications are blocked across ALL channels (in-app, FCM, email, WhatsApp).

EMPLOYEE_VIOLATION_TYPES = frozenset({
    'late_entry',
    'no_show',
    'missing_checkout',
    'sales_check_in_selfie',
    'sales_missing_photo',
})

FACULTY_ATTENDANCE_EVENT_TYPES = frozenset({
    'faculty_attendance',
    'faculty_checkin',
    'faculty_checkout',
})

FACULTY_SESSION_EVENT_TYPES = frozenset({
    'session_report_completed',
})

SALES_EVENT_TYPES = frozenset({
    'sales_event_created',
    'sales_event_updated',
    'sales_event_cancelled',
})

EMPLOYEE_LEAVE_EVENT_TYPES = frozenset({
    'employee_leave',
    'leave_request',
    'leave_approved',
    'leave_rejected',
    'leave_pending_approval',
})

AUTH_EVENT_TYPES = frozenset({
    'otp',
    'login_otp',
    'password_set',
    'password_reset',
})

SUPER_ADMIN_ALLOWED_WHATSAPP_TEMPLATES = frozenset({
    # Authentication
    'password_set_',
    'otp_verification',
    'login_otp',
    'resend_login_otp',
    # Reimbursement
    'reimbursement_claim_',
    'reimbursement_claim_update_',
    'reimbursement_status_update_',
    # Employee leave
    'leave_applied_',
    'leave_status_update_',
    'leave_auto_deducted_',
    # Sales attendance approval (check-in / check-out selfie)
    'sales_attendance_approval_',
})


def is_super_admin_user(user) -> bool:
    """Return True if the user has the super_admin role (primary, additional, or is_superuser)."""
    if not user:
        return False
    if getattr(user, 'is_superuser', False):
        return True
    if getattr(user, 'role', None) == 'super_admin':
        return True
    add_roles = getattr(user, 'additional_roles', None)
    if isinstance(add_roles, (list, tuple, set)) and 'super_admin' in add_roles:
        return True
    return False


def is_super_admin_user_id(user_id) -> bool:
    """Resolve user_id and check whether that user is a super_admin."""
    if not user_id:
        return False
    try:
        from django.contrib.auth import get_user_model
        User = get_user_model()
        user = User.objects.filter(id=user_id).only('id', 'role', 'additional_roles', 'is_superuser').first()
        return is_super_admin_user(user)
    except Exception as exc:
        logger.warning("Failed checking super_admin status for user_id=%s: %s", user_id, exc)
        return False


def is_notification_allowed_for_super_admin(
    notification_type: str = None,
    data: dict = None,
    template_name: str = None,
) -> bool:
    """
    Strict allowlist determining whether a notification is permitted for super_admin.
    Returns True ONLY for the 8 allowed business notification types + authentication.
    """
    data = data if isinstance(data, dict) else {}
    raw_type = str(notification_type or '').strip().lower()
    resolved_type = _resolve_notification_type(notification_type, data)
    event_type = str(data.get('type') or '').strip().lower()
    tmpl = str(template_name or '').strip()

    # Authentication (Login OTP, Set/Reset Password)
    if resolved_type == 'authentication' or raw_type == 'authentication' or event_type in AUTH_EVENT_TYPES:
        return True

    # Allowed WhatsApp templates (auth, reimbursement, employee leave, sales attendance approval)
    sales_att_tmpl = str(getattr(settings, 'WHATSAPP_SALES_ATTENDANCE_APPROVAL_TEMPLATE', 'sales_attendance_approval_') or '').strip()
    if tmpl and (tmpl in SUPER_ADMIN_ALLOWED_WHATSAPP_TEMPLATES or (sales_att_tmpl and tmpl == sales_att_tmpl)):
        # Guard against student leave reusing leave_status_update_
        if 'student_leave_id' not in data:
            return True

    # 1. Violation of employee and sales (exclude student violations)
    if event_type == 'employee_violation' or 'violation_key' in data:
        return True
    if (
        'violation_type' in data
        and 'student_id' not in data
        and str(data.get('violation_type') or '').strip().lower() in EMPLOYEE_VIOLATION_TYPES
    ):
        return True

    # 2. Faculty attendance
    if event_type in FACULTY_ATTENDANCE_EVENT_TYPES:
        return True
    if resolved_type == 'attendance' and 'faculty_id' in data and 'student_id' not in data:
        return True

    # 3. Reimbursement (exclude general payroll/payslip notifications)
    if (
        'reimbursement_id' in data
        or event_type.startswith('reimbursement')
        or raw_type in {'reimbursement', 'reimbursements'}
    ):
        return True

    # 4. Leave of employees (strictly exclude student leave and public holidays)
    if 'student_leave_id' in data or 'holiday_id' in data or event_type == 'public_holiday':
        return False
    if 'leave_id' in data or event_type in EMPLOYEE_LEAVE_EVENT_TYPES or raw_type == 'employee_leave':
        return True

    # 5. Chat
    if (
        resolved_type == 'chat'
        or raw_type == 'chat'
        or event_type.startswith('chat.')
        or event_type in {'new_message', 'typing', 'read_receipt'}
        or 'room_id' in data
        or 'message_id' in data
    ):
        return True

    # 6. Inventory
    if (
        resolved_type == 'inventory'
        or raw_type == 'inventory'
        or 'allocation_id' in data
        or 'item_id' in data
        or str(data.get('module') or '').strip().lower() == 'inventory'
    ):
        return True

    # 7. Support
    if (
        resolved_type == 'support'
        or raw_type == 'support'
        or event_type.startswith('support_')
        or 'query_id' in data
    ):
        return True

    # 8. Event creation/changes and selfie attendance approvals in sales module
    if event_type in SALES_EVENT_TYPES or event_type == 'sales_attendance_approval' or 'sales_attendance_id' in data:
        return True
    if 'approval_id' in data and resolved_type in {'sales', 'attendance', 'system'}:
        return True

    # 9. Faculty chapter / session completion (with PYQ discussion status)
    if event_type in FACULTY_SESSION_EVENT_TYPES or 'session_report_id' in data:
        return True

    # 10. Lead scholarship approval requests
    if 'scholarship_id' in data or event_type.startswith('scholarship_'):
        return True

    return False


def should_block_super_admin_notification(
    *,
    user=None,
    user_id=None,
    notification_type: str = None,
    data: dict = None,
    template_name: str = None,
) -> bool:
    """
    Return True when the target recipient is a super_admin AND the notification
    is NOT in the super_admin allowlist.
    """
    if user is not None:
        is_sa = is_super_admin_user(user)
    elif user_id is not None:
        is_sa = is_super_admin_user_id(user_id)
    else:
        return False

    if not is_sa:
        return False

    return not is_notification_allowed_for_super_admin(
        notification_type=notification_type,
        data=data,
        template_name=template_name,
    )


def filter_notifications_for_user(qs, user):
    """
    Filter a NotificationHistory queryset for the given user.
    Non-super_admin users see all their notifications; super_admin users
    only see the 8 allowed categories (+ authentication).
    """
    if not is_super_admin_user(user):
        return qs

    allowed_q = (
        # Authentication
        Q(notification_type='authentication')
        | Q(data__type__in=list(AUTH_EVENT_TYPES))
        # 1. Employee & sales violations (exclude student violations)
        | Q(data__type='employee_violation')
        | Q(data__has_key='violation_key')
        | (Q(data__violation_type__in=list(EMPLOYEE_VIOLATION_TYPES)) & ~Q(data__has_key='student_id'))
        # 2. Faculty attendance
        | Q(data__type__in=list(FACULTY_ATTENDANCE_EVENT_TYPES))
        | (Q(notification_type='attendance') & Q(data__has_key='faculty_id') & ~Q(data__has_key='student_id'))
        # 3. Reimbursements
        | Q(data__has_key='reimbursement_id')
        | Q(data__type__startswith='reimbursement')
        # 4. Employee leave (strictly exclude student leave & public holidays, PostgreSQL JSONB NULL-safe)
        | (
            (Q(data__has_key='leave_id') | Q(data__type__in=list(EMPLOYEE_LEAVE_EVENT_TYPES)))
            & ~Q(data__has_key='student_leave_id')
            & ~Q(data__has_key='holiday_id')
            & ~(Q(data__has_key='type') & Q(data__type='public_holiday'))
        )
        # 5. Chat
        | Q(notification_type='chat')
        | Q(data__type__in=['new_message', 'typing', 'read_receipt'])
        | Q(data__type__startswith='chat.')
        | Q(data__has_key='room_id')
        | Q(data__has_key='message_id')
        # 6. Inventory
        | Q(notification_type='inventory')
        | Q(data__has_key='allocation_id')
        | Q(data__has_key='item_id')
        | Q(data__module='inventory')
        # 7. Support
        | Q(notification_type='support')
        | Q(data__type__startswith='support_')
        | Q(data__has_key='query_id')
        # 8. Sales event creation/changes & sales attendance selfie approvals
        | Q(data__type__in=list(SALES_EVENT_TYPES))
        | Q(data__type='sales_attendance_approval')
        | Q(data__has_key='approval_id')
        | Q(data__has_key='sales_attendance_id')
        # 9. Faculty chapter / session completion (with PYQ discussion status)
        | Q(data__type__in=list(FACULTY_SESSION_EVENT_TYPES))
        | Q(data__has_key='session_report_id')
    )
    return qs.filter(allowed_q)


def _resolve_notification_type(notification_type=None, data=None):
    """Resolve a history category without changing the push payload contract."""
    data = data if isinstance(data, dict) else {}
    candidate = notification_type or data.get('module')
    if candidate == 'exams':
        candidate = 'exam'
    if candidate in {'reimbursement', 'reimbursements'}:
        return 'payroll'
    if candidate == 'employee_leave':
        return 'leave'
    if candidate in NOTIFICATION_TYPES:
        return candidate

    event_type = data.get('type', '')
    if event_type == 'timetable_publish':
        return 'timetable'
    if event_type.startswith('chat.') or event_type in {'new_message', 'typing', 'read_receipt'}:
        return 'chat'
    if event_type.startswith('support_'):
        return 'support'
    if event_type == 'exam_result':
        return 'results'
    if event_type.startswith('reimbursement'):
        return 'payroll'
    if event_type.startswith('odometer') or event_type in SALES_EVENT_TYPES:
        return 'sales'
    if event_type in FACULTY_ATTENDANCE_EVENT_TYPES or event_type == 'employee_violation':
        return 'attendance'

    metadata_keys = set(data)
    for category, keys in {
        'admission': {'admission_id'},
        'attendance': {'student_id', 'violation_type', 'violation_key', 'faculty_id'},
        'exam': {'exam_id', 'marksheet_id'},
        'fees': {'payment_id', 'receipt_id'},
        'inventory': {'allocation_id', 'item_id'},
        'leads': {'lead_id'},
        'leave': {'leave_id', 'student_leave_id'},
        'payroll': {'payroll_id', 'payslip_id', 'reimbursement_id'},
        'results': {'recheck_id'},
        'sales': {'odometer_reading_id', 'sales_activity_id', 'plan_id'},
    }.items():
        if metadata_keys & keys:
            return category
    return 'system'


NOTIFICATION_EVENT_ROUTES = {
    'checkin_delay_30': '/attendance',
    'timetable_publish': '/timetable',
    'lead_assigned': '/crm',
    'lead_transferred': '/crm',
    'sales_plan_reminder': '/crm?tab=field-activities',
    'sales_plan_custom_reminder': '/crm?tab=field-activities',
    'sales_attendance_approval': '/crm?tab=field-activities',
    'sales_event_created': '/crm?tab=field-activities',
    'sales_event_updated': '/crm?tab=field-activities',
    'sales_event_cancelled': '/crm?tab=field-activities',
    'monthly_odometer_approved': '/payroll?tab=odometer',
    'monthly_odometer_rejected': '/payroll?tab=odometer',
    'public_holiday': '/leave',
    'exam_result': '/results',
    'test_notification': '',
}

NOTIFICATION_TYPE_ROUTES = {
    'admission': '/students',
    'attendance': '/attendance',
    'timetable': '/timetable',
    'chat': '/chat',
    'exam': '/exams',
    'fees': '/fees',
    'inventory': '/inventory',
    'leads': '/crm',
    'leave': '/leave',
    'payroll': '/payroll',
    'results': '/results',
    'sales': '/crm?tab=field-activities',
    'support': '/support',
    'system': '',
    'authentication': '',
}


def resolve_notification_route(route: str = None, notification_type: str = None, data: dict = None) -> str:
    """
    Resolve a notification's relative frontend route (no frontend base URL).

    Resolution order:
      1. Explicit relative path starting with '/' (from `route` or `data['route']`).
      2. Known event/route string mapping (`NOTIFICATION_EVENT_ROUTES`), checking
         `route`, `data['route']`, and `data['type']`.
      3. Fallback to `notification_type` mapping (`NOTIFICATION_TYPE_ROUTES`).
      4. Empty string `""` for informational / non-navigable notifications
         (`test_notification`, `system`, `authentication`).
    """
    data = data if isinstance(data, dict) else {}

    raw_route = (route if route is not None else data.get('route')) or ''
    raw_route = str(raw_route).strip()

    if raw_route.startswith('/'):
        return raw_route

    event_key = raw_route.lower() if raw_route else str(data.get('type') or '').strip().lower()
    if event_key in NOTIFICATION_EVENT_ROUTES:
        return NOTIFICATION_EVENT_ROUTES[event_key]

    resolved_type = _resolve_notification_type(notification_type, data)
    return NOTIFICATION_TYPE_ROUTES.get(resolved_type, '')


def _is_unregistered_fcm_error(status_code: Optional[int], response_body) -> bool:
    """Detect permanently invalid/unregistered FCM tokens from HTTP v1 error responses."""
    if status_code == 404:
        return True
    if isinstance(response_body, dict):
        err = response_body.get("error") or {}
        for detail in err.get("details") or []:
            if isinstance(detail, dict) and detail.get("errorCode") == "UNREGISTERED":
                return True
        if status_code == 400:
            msg = str(err.get("message") or "").lower()
            if "not a valid fcm registration token" in msg or "requested entity was not found" in msg:
                return True
    return False


def _build_webpush_config(*, title: str, body: str, resolved_route: str = "") -> dict:
    """
    Build the FCM HTTP v1 `webpush` payload block for desktop/laptop browsers.
    FCM requires `webpush.fcm_options.link` to be HTTPS; for non-HTTPS local dev origins
    (e.g. http://localhost:5173), omit `fcm_options.link` so FCM accepts the message while
    the service worker reads `data.route` to open/focus the right page.
    """
    frontend_base_url = (getattr(settings, 'FRONTEND_BASE_URL', '') or '').strip().rstrip('/')
    webpush_icon = (getattr(settings, 'FIREBASE_WEB_ICON_URL', '') or '').strip()
    webpush_badge = (getattr(settings, 'FIREBASE_WEB_BADGE_URL', '') or '').strip()

    webpush_notification = {
        "title": title,
        "body": body,
    }
    if webpush_icon:
        webpush_notification["icon"] = webpush_icon
    if webpush_badge:
        webpush_notification["badge"] = webpush_badge

    webpush_config = {
        "headers": {
            "Urgency": "high",
        },
        "notification": webpush_notification,
    }

    if frontend_base_url.startswith("https://"):
        target_path = resolved_route if resolved_route.startswith("/") else "/"
        webpush_config["fcm_options"] = {
            "link": f"{frontend_base_url}{target_path}",
        }

    return webpush_config


def _send_single_fcm_message(
    *,
    url: str,
    access_token: str,
    token: str,
    title: str,
    body: str,
    stringified_data: dict,
    webpush_config: dict,
) -> dict:
    """Dispatch a single FCM HTTP v1 message supporting Android, APNs, and Web Push."""
    payload = {
        "message": {
            "token": token,
            "notification": {
                "title": title,
                "body": body,
            },
            "data": stringified_data,
            "android": {
                "priority": "HIGH",
                "notification": {
                    "sound": "default",
                    "channel_id": "insight_default"
                }
            },
            "apns": {
                "payload": {
                    "aps": {
                        "sound": "default",
                        "content-available": 1
                    }
                }
            },
            "webpush": webpush_config,
        }
    }

    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            timeout=5,
        )
        if response.status_code == 200:
            logger.info("FCM: Notification sent to token %s...", token[:20])
        else:
            logger.warning("FCM: Send failed (%s): %s", response.status_code, response.text[:200])

        try:
            return {"status_code": response.status_code, "response": response.json()}
        except Exception:
            return {"status_code": response.status_code, "response": response.text}

    except requests.RequestException as exc:
        logger.error("FCM: Request error: %s", exc)
        return {"error": str(exc)}


def send_fcm_notification(
    *,
    token: str = None,
    title: str,
    body: str,
    data: dict = None,
    route: str = None,
    user_id=None,
    notification_type: str = None,
    action_required: bool = None,
    include_web_tokens: bool = True,
    save_history: bool = True,
):
    """
    Send a push notification via FCM HTTP v1 API to the provided device token
    (mobile/manual) and, when `user_id` is given and `include_web_tokens=True`,
    to all active browser WebFCMToken records for that user.
    Saves at most ONE NotificationHistory record regardless of how many devices
    (mobile + desktop browsers) receive the push.
    """
    data_payload = dict(data or {})
    resolved_type = _resolve_notification_type(notification_type, data_payload)
    resolved_route = resolve_notification_route(
        route=route,
        notification_type=resolved_type,
        data=data_payload,
    )
    if resolved_route:
        data_payload["route"] = resolved_route
    elif "route" in data_payload and not str(data_payload.get("route") or "").startswith("/"):
        data_payload["route"] = ""

    if action_required is not None:
        is_action_required = bool(action_required)
    else:
        raw_ar = data_payload.get("action_required")
        if isinstance(raw_ar, str):
            is_action_required = raw_ar.strip().lower() in ("true", "1", "yes")
        else:
            is_action_required = bool(raw_ar)

    if user_id and should_block_super_admin_notification(
        user_id=user_id,
        notification_type=notification_type,
        data=data_payload,
    ):
        logger.debug(
            "FCM/In-app notification blocked for super_admin user %s (type=%s, event=%s)",
            user_id, notification_type, data_payload.get('type'),
        )
        return None

    if user_id and save_history:
        try:
            from auth_user.models import NotificationHistory
            NotificationHistory.objects.create(
                user_id=user_id,
                title=title,
                body=body,
                data=data_payload,
                notification_type=resolved_type,
                action_required=is_action_required,
                action_status='pending' if is_action_required else 'none',
            )
        except Exception as e:
            logger.error("FCM: Failed to save notification history: %s", e)

    # Collect target tokens: explicit token (mobile/manual) + active web browser tokens
    tokens_to_send = []
    seen_tokens = set()

    clean_token = str(token).strip() if token else ""
    if clean_token:
        tokens_to_send.append(clean_token)
        seen_tokens.add(clean_token)

    web_token_set = set()
    if user_id and include_web_tokens:
        try:
            from auth_user.models import WebFCMToken
            web_tokens = list(
                WebFCMToken.objects.filter(user_id=user_id, is_active=True)
                .values_list("token", flat=True)
            )
            for wt in web_tokens:
                clean_wt = str(wt).strip() if wt else ""
                if clean_wt:
                    web_token_set.add(clean_wt)
                    if clean_wt not in seen_tokens:
                        tokens_to_send.append(clean_wt)
                        seen_tokens.add(clean_wt)
        except Exception as e:
            logger.error("FCM: Failed to load WebFCMToken records for user %s: %s", user_id, e)

    # Guard: skip FCM push if no mobile or web tokens are registered
    if not tokens_to_send:
        logger.debug("FCM: Skipping push — no mobile or web device token for user %s", user_id)
        return

    access_token = _get_access_token()
    if not access_token:
        return  # Warning already logged inside _get_access_token

    project_id = _get_project_id()
    if not project_id:
        logger.warning("FCM: Could not determine Firebase project_id.")
        return

    url = f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
    stringified_data = {str(k): str(v) for k, v in data_payload.items()}
    webpush_config = _build_webpush_config(
        title=title,
        body=body,
        resolved_route=resolved_route,
    )

    results = []
    succeeded_web_tokens = []
    stale_web_tokens = []

    for target_token in tokens_to_send:
        res = _send_single_fcm_message(
            url=url,
            access_token=access_token,
            token=target_token,
            title=title,
            body=body,
            stringified_data=stringified_data,
            webpush_config=webpush_config,
        )
        results.append(res)

        if target_token in web_token_set:
            if res.get("status_code") == 200:
                succeeded_web_tokens.append(target_token)
            elif _is_unregistered_fcm_error(res.get("status_code"), res.get("response")):
                stale_web_tokens.append(target_token)

    if succeeded_web_tokens or stale_web_tokens:
        try:
            from django.utils import timezone
            from auth_user.models import WebFCMToken
            if succeeded_web_tokens:
                WebFCMToken.objects.filter(token__in=succeeded_web_tokens).update(last_used_at=timezone.now())
            if stale_web_tokens:
                WebFCMToken.objects.filter(token__in=stale_web_tokens, is_active=True).update(is_active=False)
                logger.info("FCM: Deactivated %d unregistered web token(s).", len(stale_web_tokens))
        except Exception as e:
            logger.error("FCM: Failed to update WebFCMToken delivery status: %s", e)

    if len(results) == 1:
        return results[0]

    any_success = any(r.get("status_code") == 200 for r in results)
    return {
        "status_code": 200 if any_success else results[0].get("status_code"),
        "total_tokens": len(results),
        "sent_count": sum(1 for r in results if r.get("status_code") == 200),
        "results": results,
    }


def notify_new_message(*, room_id: str, message_id: str, sender_name: str, content: str, participant_ids: list, target_user_ids: list = None, sender_id: str = None):
    """
    Send push notifications to relevant users. If target_user_ids are provided
    (multiple targets supported via m2m), only notify the targets + any super_admin
    (excluding the sender to avoid self-notifications). Otherwise notify all
    participants (except sender). Runs in background thread.
    Called from consumers.py and views.py after a message is saved.
    """
    def _send():
        from django.contrib.auth import get_user_model
        User = get_user_model()
        has_push_token_q = ~Q(fcm_token='') | Q(web_fcm_tokens__is_active=True)

        if target_user_ids and len([tid for tid in target_user_ids if tid]) > 0:
            # Targeted message: only notify the specific targets (exclude sender)
            target_ids = [tid for tid in target_user_ids if tid]
            q = Q(id__in=target_ids)
            if sender_id:
                q &= ~Q(id=sender_id)
            recipients = (
                User.objects.filter(q)
                .filter(has_push_token_q)
                .distinct()
                .values('id', 'name', 'fcm_token', 'role')
            )
        else:
            # Normal group message: notify all participants except sender AND faculty.
            # Faculty are in the room but only receive notifications when explicitly tagged (@mentioned).
            qs = User.objects.filter(id__in=participant_ids)
            if sender_id:
                qs = qs.exclude(id=sender_id)
            qs = qs.exclude(role='faculty')  # Faculty ignore untagged group messages
            recipients = (
                qs.filter(has_push_token_q)
                .distinct()
                .values('id', 'name', 'fcm_token', 'role')
            )

        # Truncate long message previews
        preview = content[:100] + '...' if len(content) > 100 else content

        for user in recipients:
            send_fcm_notification(
                token=user['fcm_token'],
                title=sender_name,
                body=preview,
                data={
                    "type": "new_message",
                    "room_id": str(room_id),
                    "message_id": str(message_id),
                    "is_targeted": bool(target_user_ids),
                    "route": f"/chat/{str(room_id)}",
                },
                user_id=user['id']
            )

    thread = threading.Thread(target=_send, daemon=True)
    thread.start()


def _exclude_json_values(qs, key: str, values):
    """
    Safely exclude NotificationHistory rows where data[key] is in `values`,
    WITHOUT dropping rows where `key` is absent or NULL in PostgreSQL JSONB
    (where `NOT ((data -> key) IN (...))` evaluates to NULL/false).
    """
    from django.db.models import Q

    vals = list(values or [])
    if not vals:
        return qs
    return qs.exclude(Q(data__has_key=key) & Q(**{f"data__{key}__in": vals}))


def mark_approval_notification_as_read(
    *,
    approval_type: str,
    record_id,
    user=None,
    step=None,
    is_final: bool = False,
    exclude_user=None,
    action_status: str = None,
) -> int:
    """
    Marks the corresponding approval request notification(s) in NotificationHistory
    as read AND clears `action_required=False` (with `action_status` & `action_taken_at`)
    when an approval request is acted on / approved / rejected / cancelled (via WhatsApp or API).

    Parameters:
    - approval_type: 'leave' | 'student_leave' | 'reimbursement' | 'admission' |
                     'sales_attendance' | 'lead_reassigned' | 'payment' |
                     'installment_plan' | 'refund' | 'odometer' | 'payroll' |
                     'recheck' | 'support_query'
    - record_id: Primary key / ID of the approval item (leave, reimbursement, etc.)
    - user: Optional specific approver User instance or ID whose notification to mark read/resolved
    - step: Optional step (e.g. 1, 2, 'parent_approval', 'level_1', 'level_1_approval')
    - is_final: If True, marks all approvers' pending notifications for this record as read/resolved
    - exclude_user: Optional User instance or ID to exclude (e.g. the applicant, so their status notifications stay unread)
    - action_status: Optional outcome status: 'approved' | 'rejected' | 'cancelled' | 'completed' (defaults to 'completed')

    Returns the number of notifications updated.
    """
    try:
        from auth_user.models import NotificationHistory
        from django.db.models import Q
        from django.utils import timezone

        str_id = str(record_id or "").strip()
        if not str_id:
            return 0

        valid_action_statuses = {'approved', 'rejected', 'cancelled', 'completed'}
        resolved_action_status = (
            str(action_status).strip().lower()
            if action_status and str(action_status).strip().lower() in valid_action_statuses
            else 'completed'
        )

        qs = NotificationHistory.objects.filter(Q(is_read=False) | Q(action_required=True))

        if exclude_user:
            ex_id = getattr(exclude_user, 'id', exclude_user)
            if ex_id:
                qs = qs.exclude(user_id=ex_id)

        if approval_type == 'leave':
            leave_q = Q(data__leave_id=str_id)
            if str_id.isdigit():
                leave_q |= Q(data__leave_id=int(str_id))
            qs = qs.filter(leave_q)

            if not is_final:
                if step:
                    step_val = int(step) if str(step).isdigit() else step
                    qs = qs.filter(Q(data__approval_step=step_val) | Q(data__approval_step=str(step)))
                if user:
                    uid = getattr(user, 'id', user)
                    user_role = getattr(user, 'role', None)
                    add_roles = getattr(user, 'additional_roles', None)
                    user_roles = set()
                    if user_role:
                        user_roles.add(user_role)
                    if isinstance(add_roles, (list, tuple, set)):
                        user_roles.update(add_roles)
                    # On non-final step 1 approvals (e.g. CMO / Head Coordinator / Branch Manager),
                    # Super Admin also receives approval_step=1 initially and must keep their
                    # notification unread/action_required until final approval. Mark only the acting
                    # approver (and peer approvers of the same step role) as resolved.
                    if user_roles and not is_super_admin_user(user):
                        peer_roles = set(user_roles)
                        if peer_roles & {'branch_manager', 'admin_senior_executive'}:
                            peer_roles.update({'branch_manager', 'admin_senior_executive'})
                        qs = qs.filter(Q(user_id=uid) | Q(user__role__in=list(peer_roles)))
                    else:
                        qs = qs.filter(user_id=uid)

            # Exclude final status outcome notifications to ensure applicant updates are untouched
            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'student_leave':
            sl_q = Q(data__student_leave_id=str_id)
            if str_id.isdigit():
                sl_q |= Q(data__student_leave_id=int(str_id))
            qs = qs.filter(sl_q)

            if not is_final and step:
                qs = qs.filter(Q(data__step=str(step)) | Q(data__step=f"{step}_approval"))
            elif user and not is_final:
                uid = getattr(user, 'id', user)
                qs = qs.filter(user_id=uid)

            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'reimbursement':
            reimb_q = Q(data__reimbursement_id=str_id)
            if str_id.isdigit():
                reimb_q |= Q(data__reimbursement_id=int(str_id))
            qs = qs.filter(reimb_q)

            if not is_final:
                if step in (1, '1'):
                    qs = qs.filter(
                        Q(data__type='reimbursement_created') |
                        Q(data__type='reimbursement_claim') |
                        Q(title__icontains='Reimbursement Claim')
                    )
                    qs = _exclude_json_values(qs, 'status', ['approved_by_accountant', 'approved', 'rejected'])
                elif user:
                    uid = getattr(user, 'id', user)
                    qs = qs.filter(user_id=uid)

            qs = _exclude_json_values(
                qs,
                'type',
                ['reimbursement_approved', 'reimbursement_rejected', 'reimbursement_accountant_approved'],
            )
            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'admission':
            possible_ids = set()
            if str_id:
                possible_ids.add(str_id)
                if str_id.isdigit():
                    possible_ids.add(int(str_id))

            try:
                from onboarding.models import Admission as _Adm
                _adm_obj = None
                if str_id.isdigit():
                    _adm_obj = _Adm.objects.filter(id=int(str_id)).first()
                else:
                    _adm_obj = _Adm.objects.filter(admission_code__iexact=str_id).first()
                    if not _adm_obj and str_id.startswith('IIPS-'):
                        _num = str_id.replace('IIPS-', '').lstrip('0')
                        if _num.isdigit():
                            _adm_obj = _Adm.objects.filter(id=int(_num)).first()

                if _adm_obj:
                    possible_ids.add(str(_adm_obj.id))
                    possible_ids.add(_adm_obj.id)
                    if _adm_obj.admission_code:
                        possible_ids.add(_adm_obj.admission_code)
            except Exception as _adm_err:
                logger.debug("Could not resolve extra admission codes for notification read: %s", _adm_err)

            adm_q = Q()
            for pid in possible_ids:
                adm_q |= (
                    Q(data__admission_id=pid) |
                    Q(data__admission_id=str(pid)) |
                    Q(data__admission_code=str(pid)) |
                    Q(body__icontains=str(pid)) |
                    Q(title__icontains=str(pid)) |
                    Q(data__route__icontains=f"/admissions/{pid}")
                )
            qs = qs.filter(adm_q)

            if not is_final:
                if step in (1, '1', 'level_1', 'level_1_approval'):
                    step_filter = (
                        Q(data__step='level_1_approval') |
                        Q(title__icontains='Level 1') |
                        Q(title__icontains='Admission Payment Proof Submitted') |
                        Q(body__icontains='Level 1') |
                        Q(body__icontains='Payment details submitted')
                    )
                    if user:
                        uid = getattr(user, 'id', user)
                        # Match level 1 notifications, especially prioritizing/including the acting user
                        qs = qs.filter(step_filter | Q(user_id=uid))
                    else:
                        qs = qs.filter(step_filter)
                    qs = _exclude_json_values(qs, 'step', ['level_2_approval'])
                elif step in (2, '2', 'level_2', 'level_2_approval'):
                    step_filter = (
                        Q(data__step='level_2_approval') |
                        Q(title__icontains='Final Approval') |
                        Q(body__icontains='Final Approval') |
                        Q(body__icontains='Level 2')
                    )
                    if user:
                        uid = getattr(user, 'id', user)
                        qs = qs.filter(step_filter | Q(user_id=uid))
                    else:
                        qs = qs.filter(step_filter)
                elif user:
                    uid = getattr(user, 'id', user)
                    qs = qs.filter(user_id=uid)

            # Exclude completion / enrolled status notification so student's own record stays intact
            qs = _exclude_json_values(qs, 'type', ['new_admission_completed', 'admission_enrolled'])

        elif approval_type == 'sales_attendance':
            sales_q = (
                Q(data__approval_id=str_id) |
                Q(data__sales_attendance_id=str_id) |
                Q(data__attendance_id=str_id)
            )
            if str_id.isdigit():
                sales_q |= (
                    Q(data__approval_id=int(str_id)) |
                    Q(data__sales_attendance_id=int(str_id)) |
                    Q(data__attendance_id=int(str_id))
                )
            qs = qs.filter(sales_q)

            if not is_final:
                if step in (1, '1'):
                    qs = _exclude_json_values(qs, 'step', ['super_admin_final'])
                elif user:
                    uid = getattr(user, 'id', user)
                    qs = qs.filter(user_id=uid)

            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'lead_reassigned':
            lead_q = Q(data__lead_id=str_id)
            if str_id.isdigit():
                lead_q |= Q(data__lead_id=int(str_id))
            qs = qs.filter(lead_q)
            if user:
                uid = getattr(user, 'id', user)
                qs = qs.filter(user_id=uid)

        elif approval_type == 'payment':
            pay_q = Q(data__payment_id=str_id)
            if str_id.isdigit():
                pay_q |= Q(data__payment_id=int(str_id))
            qs = qs.filter(pay_q)

            if not is_final:
                if step in (1, '1', 'level_1', 'level_1_approval'):
                    qs = _exclude_json_values(qs, 'step', ['level_2_approval'])
                elif user:
                    uid = getattr(user, 'id', user)
                    qs = qs.filter(user_id=uid)

            qs = _exclude_json_values(qs, 'status', ['verified', 'approved', 'credited', 'rejected', 'bounced'])

        elif approval_type == 'installment_plan':
            plan_q = Q(data__installment_plan_id=str_id) | Q(data__plan_id=str_id)
            if str_id.isdigit():
                plan_q |= Q(data__installment_plan_id=int(str_id)) | Q(data__plan_id=int(str_id))
            qs = qs.filter(plan_q)
            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'refund':
            ref_q = Q(data__refund_id=str_id)
            if str_id.isdigit():
                ref_q |= Q(data__refund_id=int(str_id))
            qs = qs.filter(ref_q)
            qs = _exclude_json_values(qs, 'status', ['completed', 'rejected'])

        elif approval_type == 'odometer':
            odo_q = Q(data__odometer_reading_id=str_id)
            if str_id.isdigit():
                odo_q |= Q(data__odometer_reading_id=int(str_id))
            qs = qs.filter(odo_q)
            qs = _exclude_json_values(
                qs,
                'type',
                ['odometer_approved', 'odometer_rejected', 'monthly_odometer_approved', 'monthly_odometer_rejected'],
            )

        elif approval_type == 'payroll':
            pr_q = Q(data__payroll_run_id=str_id) | Q(data__payroll_id=str_id)
            if str_id.isdigit():
                pr_q |= Q(data__payroll_run_id=int(str_id)) | Q(data__payroll_id=int(str_id))
            qs = qs.filter(pr_q)
            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'recheck':
            rc_q = Q(data__recheck_id=str_id) | Q(data__recheck_request_id=str_id)
            if str_id.isdigit():
                rc_q |= Q(data__recheck_id=int(str_id)) | Q(data__recheck_request_id=int(str_id))
            qs = qs.filter(rc_q)
            qs = _exclude_json_values(qs, 'status', ['approved', 'rejected'])

        elif approval_type == 'support_query':
            sq_q = Q(data__query_id=str_id)
            if str_id.isdigit():
                sq_q |= Q(data__query_id=int(str_id))
            qs = qs.filter(sq_q)
            qs = _exclude_json_values(qs, 'type', ['support_query_resolved'])

        else:
            logger.warning("[WA APPROVAL] Unknown approval_type '%s'", approval_type)
            return 0

        now = timezone.now()
        action_updated = qs.filter(Q(action_required=True) | Q(action_status='pending')).update(
            is_read=True,
            action_required=False,
            action_status=resolved_action_status,
            action_taken_at=now,
        )
        read_only_updated = qs.filter(is_read=False).update(
            is_read=True,
            action_required=False,
        )
        count = action_updated + read_only_updated
        logger.info(
            "[WA APPROVAL] Resolved %d notification(s) (action=%d, read_only=%d, status=%s) for type=%s, id=%s (is_final=%s)",
            count, action_updated, read_only_updated, resolved_action_status, approval_type, str_id, is_final,
        )
        return count

    except Exception as e:
        logger.error("[WA APPROVAL] Error marking notifications as read: %s", e)
        return 0


#whatapp notifiation 
from core.utils import queue_whatsapp_media, queue_whatsapp_template, queue_whatsapp_text 

def send_whatsapp_text(*, to: str, body: str, delay_seconds: int = 0, user_id=None,
                       notification_type: str = None, metadata: dict = None) -> Optional[str]:
    """Schedule a plain text WhatsApp message. Returns the ScheduledTask id
    (as a string) or None if `to` is empty. Mirrors send_fcm_notification's
    signature style."""
    if not to:
        return None

    if user_id and should_block_super_admin_notification(
        user_id=user_id,
        notification_type=notification_type,
        data=metadata,
    ):
        logger.debug("WhatsApp text blocked for super_admin user %s", user_id)
        return None
 
    task = queue_whatsapp_text(to=to, body=body, delay_seconds=delay_seconds)
    task_id = str(task.id) if task else None
 
    return task_id
 
 
def send_whatsapp_template(*, to: str, template_name: str, language_code: str = "en_US",
                            components: list = None, delay_seconds: int = 0,
                            user_id=None, fallback_body: str = None,
                            notification_type: str = None, metadata: dict = None) -> Optional[str]:
    """Schedule a template WhatsApp message (works outside the 24h session
    window, unlike send_whatsapp_text).
    Pass `fallback_body` to automatically queue a plain-text message if the
    template send fails permanently in the scheduler."""
    if not to:
        return None

    if user_id and should_block_super_admin_notification(
        user_id=user_id,
        notification_type=notification_type,
        data=metadata,
        template_name=template_name,
    ):
        logger.debug(
            "WhatsApp template '%s' blocked for super_admin user %s",
            template_name, user_id,
        )
        return None
 
    task = queue_whatsapp_template(
        to=to, template_name=template_name, language_code=language_code,
        components=components, delay_seconds=delay_seconds,
        fallback_body=fallback_body,
    )
    task_id = str(task.id) if task else None
 
    return task_id
 
 
def send_whatsapp_media(*, to: str, media_type: str, link: str = None, media_id: str = None,
                         caption: str = None, filename: str = None,
                         delay_seconds: int = 0, user_id=None,
                         notification_type: str = None, metadata: dict = None) -> Optional[str]:
    if not to:
        return None

    if user_id and should_block_super_admin_notification(
        user_id=user_id,
        notification_type=notification_type,
        data=metadata,
    ):
        logger.debug("WhatsApp media blocked for super_admin user %s", user_id)
        return None
 
    task = queue_whatsapp_media(
        to=to, media_type=media_type, link=link, media_id=media_id,
        caption=caption, filename=filename, delay_seconds=delay_seconds,
    )
    task_id = str(task.id) if task else None
 
    return task_id
 
 
def send_whatsapp_with_fallback(
    *,
    to: str,
    fallback_body: str,
    template_name: str = None,
    language_code: str = "en_US",
    components: list = None,
    delay_seconds: int = 0,
    user_id=None,
    notification_type: str = None,
    metadata: dict = None,
) -> Optional[str]:
    """
    Send a WhatsApp message preferring a named template.
    Falls back to plain-text (`fallback_body`) if:
      - no template_name is provided, OR
      - the template send raises any exception.

    Returns the ScheduledTask id string, or None.

    Usage:
        send_whatsapp_with_fallback(
            to=user.phone,
            template_name="admission_process_",
            components=[{"type": "body", "parameters": [{"type": "text", "text": student_name}]}],
            fallback_body=text_content,
            user_id=str(user.id),
        )
    """
    if not to:
        return None

    if user_id and should_block_super_admin_notification(
        user_id=user_id,
        notification_type=notification_type,
        data=metadata,
        template_name=template_name,
    ):
        logger.debug(
            "WhatsApp fallback (template=%s) blocked for super_admin user %s",
            template_name, user_id,
        )
        return None

    if template_name:
        try:
            task_id = send_whatsapp_template(
                to=to,
                template_name=template_name,
                language_code=language_code,
                components=components or [],
                delay_seconds=delay_seconds,
                user_id=user_id,
                fallback_body=fallback_body,  # persisted in task_kwargs for scheduler-level fallback
                notification_type=notification_type,
                metadata=metadata,
            )
            logger.info(
                "[WA] Template '%s' queued for %s (task=%s)",
                template_name, to, task_id,
            )
            return task_id
        except Exception as exc:
            logger.warning(
                "[WA] Template '%s' failed for %s (%s) — falling back to plain text.",
                template_name, to, exc,
            )

    # Fallback: plain text
    return send_whatsapp_text(
        to=to,
        body=fallback_body,
        delay_seconds=delay_seconds,
        user_id=user_id,
        notification_type=notification_type,
        metadata=metadata,
    )
 
 
def notify_new_message_whatsapp(*, room_id: str, sender_name: str, content: str,
                                 recipient_phone: str, recipient_user_id=None):
    """
    WhatsApp equivalent of notify_new_message() in notifications.py — call this
    alongside the FCM one, e.g. as a fallback channel for users without an
    fcm_token, or for users opted into WhatsApp alerts.
    """
    if not recipient_phone:
        return
 
    preview = content[:100] + "..." if len(content) > 100 else content
    send_whatsapp_text(
        to=recipient_phone,
        body=f"{sender_name}: {preview}",
        user_id=recipient_user_id,
        notification_type='chat',
        metadata={'type': 'new_message', 'room_id': str(room_id)},
    )
 
 
def _record_history(*, user_id, title: str, body: str, task_id: str):
    """Optional: log queued WhatsApp sends the same way NotificationHistory does
    for FCM, so you have one place to look up what was sent/attempted."""
    try:
        from auth_user.models import NotificationHistory
        NotificationHistory.objects.create(
            user_id=user_id,
            title=title,
            body=body,
            data={"channel": "whatsapp", "scheduled_task_id": task_id},
        )
    except Exception as e:
        logger.error("WhatsApp: failed to save notification history: %s", e)

def send_system_notification(
    user_id: str,
    title: str,
    body: str,
    metadata: dict = None,
    route: str = None,
    email_template: str = None,
    email_context: dict = None,
    email_subject: str = None,
    whatsapp_template: str = None,
    whatsapp_context: dict = None,
    whatsapp_template_lang_code: str = "en_US",
    delay_seconds: int = 0,
    whatsapp_media: dict = None,
    notification_type: str = None,
    action_required: bool = None,
):
    """
    Centralized helper to send a push notification (FCM) and/or an email.
    If email_template is provided, it will send an email.
    If the user has an FCM token, it will send a push notification.
    """
    def _send_task():
        try:
            from django.contrib.auth import get_user_model
            from core.sender import send_email
            User = get_user_model()
            try:
                user = User.objects.get(id=user_id)
            except User.DoesNotExist:
                logger.warning("Notification failed: User %s not found.", user_id)
                return

            # Enforce super_admin allowlist across ALL channels (in-app, FCM, email, WhatsApp)
            if should_block_super_admin_notification(
                user=user,
                notification_type=notification_type,
                data=metadata,
                template_name=whatsapp_template,
            ):
                logger.debug(
                    "System notification blocked for super_admin user %s (type=%s, event=%s)",
                    user.id, notification_type, (metadata or {}).get('type'),
                )
                return

            # 1. Send FCM Push Notification (and save NotificationHistory)
            send_fcm_notification(
                token=getattr(user, 'fcm_token', None),
                title=title,
                body=body,
                data=metadata or {},
                route=route,
                user_id=str(user.id),
                notification_type=notification_type,
                action_required=action_required,
            )

            # 2. Send Email Notification
            if email_template and getattr(user, 'email', None):
                subject = email_subject or title
                ctx = email_context or {}
                # Fallbacks for some basic context if not provided
                if 'user_name' not in ctx:
                    ctx['user_name'] = user.name

                org = getattr(user, 'organization', None)

                try:
                    send_email(
                        to=user.email,
                        subject=subject,
                        text=body,
                        template=email_template,
                        template_context=ctx,
                        organization=org,
                    )
                except Exception as e:
                    logger.error("Failed to send system email to %s: %s", user.email, e)

            # 3. Send WhatsApp Notification (only when explicitly configured)
            try:
                if whatsapp_template and getattr(user, 'phone', None):
                    send_whatsapp_template(
                        to=user.phone,
                        template_name=whatsapp_template,
                        language_code=whatsapp_template_lang_code or 'en',
                        components=([{"type": "body", "parameters": [{"type": "text", "text": str(whatsapp_context.get(k, ''))} for k in whatsapp_context]}] if whatsapp_context else []),
                        user_id=str(user.id),
                        delay_seconds=delay_seconds or 0,
                        notification_type=notification_type,
                        metadata=metadata,
                    )
                elif whatsapp_media and getattr(user, 'phone', None):
                    send_whatsapp_media(
                        to=user.phone,
                        media_type=whatsapp_media.get('media_type'),
                        link=whatsapp_media.get('link'),
                        media_id=whatsapp_media.get('media_id'),
                        caption=whatsapp_media.get('caption'),
                        filename=whatsapp_media.get('filename'),
                        user_id=str(user.id),
                        delay_seconds=delay_seconds or 0,
                        notification_type=notification_type,
                        metadata=metadata,
                    )
                elif getattr(user, 'phone', None) and not (metadata and metadata.get('skip_whatsapp')):
                    # Fallback: send plain text WhatsApp if no template is specified and not skipped
                    send_whatsapp_text(
                        to=user.phone,
                        body=body,
                        user_id=str(user.id),
                        notification_type=notification_type,
                        metadata=metadata,
                    )
            except Exception as e:
                logger.error("Failed to send WhatsApp notification to %s: %s", user.id, e)

        except Exception as e:
            logger.error("send_system_notification thread crashed for user %s: %s", user_id, e, exc_info=True)

    thread = threading.Thread(target=_send_task, daemon=True)
    thread.start()
