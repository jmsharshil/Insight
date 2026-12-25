"""
Centralized attendance notification helpers for students, parents, and staff.
"""
import logging
from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone
from chat.notifications import send_system_notification

logger = logging.getLogger(__name__)


def _get_parent_email(student):
    """Try to get parent email from the student profile."""
    if hasattr(student, 'parent_email') and student.parent_email:
        return student.parent_email
    return None


def _get_parent_user(student):
    """Try to get linked parent User from ParentLink."""
    try:
        from students.models import ParentLink
        link = ParentLink.objects.filter(student=student).select_related('parent').first()
        if link and link.parent:
            return link.parent
    except Exception:
        pass
    return None


def notify_student_attendance_marked(student, date, status_val, batch_name=None):
    """
    Notify student and parent when attendance is marked (batch marking).
    """
    if not student or not hasattr(student, 'user') or not student.user:
        return

    status_display = status_val.replace('_', ' ').title()
    batch_info = f" for batch {batch_name}" if batch_name else ""

    # Notify student
    send_system_notification(
        user_id=str(student.user.id),
        title='Attendance Marked',
        body=f"Your attendance for {date.strftime('%d %b %Y')}{batch_info} has been marked as {status_display}.",
        metadata={'module': 'attendance', 'date': str(date), 'status': status_val}
    )

    # Notify parent via system notification (if linked) and email
    parent_user = _get_parent_user(student)
    if parent_user:
        send_system_notification(
            user_id=str(parent_user.id),
            title='Attendance Update',
            body=f"{student.first_name}'s attendance for {date.strftime('%d %b %Y')}{batch_info} is marked as {status_display}.",
            metadata={'module': 'attendance', 'student_id': str(student.id), 'date': str(date)}
        )

    parent_email = _get_parent_email(student)
    if parent_email:
        try:
            email = EmailMessage(
                f"Attendance Update: {student.first_name}",
                f"Dear Parent,\n\n{student.first_name}'s attendance for {date.strftime('%d %b %Y')}{batch_info} has been marked as {status_display}.\n\nInsight Institute",
                settings.DEFAULT_FROM_EMAIL,
                [parent_email]
            )
            email.send(fail_silently=True)
        except Exception as e:
            logger.error(f"Failed to send attendance email to parent {parent_email}: {e}")


def notify_student_qr_scan(student, scan_type, scan_time, attendance_status='On Time'):
    """
    Notify parent when student checks in or out via QR.
    attendance_status: 'On Time', 'Late', 'Pending', 'Present', etc.
    """
    if not student:
        return

    action = 'checked in' if scan_type == 'check_in' else 'checked out'
    local_scan_time = timezone.localtime(scan_time) if timezone.is_aware(scan_time) else scan_time
    time_str = local_scan_time.strftime('%I:%M %p')
    date_str = local_scan_time.strftime('%d %b %Y')
    student_name = getattr(student, 'first_name', str(student))
    status_label = attendance_status or ('On Time' if scan_type == 'check_in' else 'Present')

    body = f"{student_name} has {action} at {time_str} on {date_str}. Status: {status_label}."

    # Notify parent via system notification
    parent_user = _get_parent_user(student)
    if parent_user:
        send_system_notification(
            user_id=str(parent_user.id),
            title=f'Student {action.title()}',
            body=body,
            metadata={
                'module': 'attendance',
                'student_id': str(student.id),
                'scan_type': scan_type,
                'status': status_label,
                'time': time_str,
            }
        )

    # Notify parent via email
    parent_email = _get_parent_email(student)
    if parent_email:
        try:
            email = EmailMessage(
                f"{student_name} has {action}",
                f"Dear Parent,\n\n{body}\n\nInsight Institute",
                settings.DEFAULT_FROM_EMAIL,
                [parent_email]
            )
            email.send(fail_silently=True)
        except Exception as e:
            logger.error(f"Failed to send QR scan email to parent {parent_email}: {e}")


def notify_student_missing_scan(student, event_type, date, checkin_time=None):
    """
    Notify parent (and student) about a missing check-in or check-out.
    event_type: 'no_checkin' | 'no_checkout'
    checkin_time: datetime of check-in (used only for no_checkout)
    """
    if not student:
        return

    student_name = getattr(student, 'first_name', str(student))
    date_str = date.strftime('%d %b %Y') if hasattr(date, 'strftime') else str(date)

    if event_type == 'no_checkin':
        title = f'Absent Alert: {student_name}'
        body = (
            f"{student_name} did not check in for class on {date_str}. "
            f"Status: Absent. Please contact the institute if this is unexpected."
        )
        student_body = f"You did not check in for class on {date_str}. Status: Absent."
    else:  # no_checkout
        checkin_str = ''
        if checkin_time:
            local_time = timezone.localtime(checkin_time) if timezone.is_aware(checkin_time) else checkin_time
            checkin_str = f" (checked in at {local_time.strftime('%I:%M %p')})"
        title = f'Missing Check-Out: {student_name}'
        body = (
            f"{student_name}{checkin_str} did not check out from class on {date_str}. "
            f"Status: Pending."
        )
        student_body = f"You did not check out from class on {date_str}. Status: Pending."

    # Notify student (if profile has user)
    if hasattr(student, 'user') and student.user:
        send_system_notification(
            user_id=str(student.user.id),
            title=title,
            body=student_body,
            metadata={'module': 'attendance', 'event': event_type, 'date': date_str}
        )

    # Notify parent via system notification
    parent_user = _get_parent_user(student)
    if parent_user:
        send_system_notification(
            user_id=str(parent_user.id),
            title=title,
            body=body,
            metadata={
                'module': 'attendance',
                'student_id': str(student.id),
                'event': event_type,
                'date': date_str,
            }
        )

    # Notify parent via email
    parent_email = _get_parent_email(student)
    if parent_email:
        try:
            email = EmailMessage(
                title,
                f"Dear Parent,\n\n{body}\n\nInsight Institute",
                settings.DEFAULT_FROM_EMAIL,
                [parent_email]
            )
            email.send(fail_silently=True)
        except Exception as e:
            logger.error(f"Failed to send missing scan email to parent {parent_email}: {e}")


def notify_student_low_attendance(student, pct, threshold):
    """
    Notify student and parent about low attendance alert.
    """
    if not student or not hasattr(student, 'user') or not student.user:
        return

    student_name = getattr(student, 'first_name', str(student))

    # Notify student
    send_system_notification(
        user_id=str(student.user.id),
        title='Low Attendance Warning',
        body=f"Your attendance is at {pct}%, which is below the {threshold}% threshold. Please improve your attendance.",
        metadata={'module': 'attendance', 'percentage': pct, 'threshold': threshold}
    )

    # Notify parent
    parent_user = _get_parent_user(student)
    if parent_user:
        send_system_notification(
            user_id=str(parent_user.id),
            title='Low Attendance Alert',
            body=f"{student_name}'s attendance is at {pct}%, below the {threshold}% threshold.",
            metadata={'module': 'attendance', 'student_id': str(student.id)}
        )

    parent_email = _get_parent_email(student)
    if parent_email:
        try:
            email = EmailMessage(
                f"Low Attendance Alert: {student_name}",
                f"Dear Parent,\n\n{student_name}'s attendance is currently at {pct}%, which is below the required {threshold}% threshold.\n\nPlease ensure regular attendance.\n\nInsight Institute",
                settings.DEFAULT_FROM_EMAIL,
                [parent_email]
            )
            email.send(fail_silently=True)
        except Exception as e:
            logger.error(f"Failed to send low attendance email to parent {parent_email}: {e}")


def notify_student_violation(student, violation_type, date, description=''):
    """
    Notify student and parent about an attendance violation.
    """
    if not student or not hasattr(student, 'user') or not student.user:
        return

    student_name = getattr(student, 'first_name', str(student))
    v_type = violation_type.replace('_', ' ').title()

    send_system_notification(
        user_id=str(student.user.id),
        title=f'Attendance Violation: {v_type}',
        body=f"An attendance violation ({v_type}) has been recorded for {date.strftime('%d %b %Y')}. {description}",
        metadata={'module': 'attendance', 'violation_type': violation_type}
    )

    parent_user = _get_parent_user(student)
    if parent_user:
        send_system_notification(
            user_id=str(parent_user.id),
            title=f'Attendance Violation: {student_name}',
            body=f"A violation ({v_type}) has been recorded for {student_name} on {date.strftime('%d %b %Y')}.",
            metadata={'module': 'attendance', 'student_id': str(student.id)}
        )

    parent_email = _get_parent_email(student)
    if parent_email:
        try:
            email = EmailMessage(
                f"Attendance Violation: {student_name}",
                f"Dear Parent,\n\nAn attendance violation ({v_type}) has been recorded for {student_name} on {date.strftime('%d %b %Y')}.\n\n{description}\n\nInsight Institute",
                settings.DEFAULT_FROM_EMAIL,
                [parent_email]
            )
            email.send(fail_silently=True)
        except Exception as e:
            logger.error(f"Failed to send violation email to parent {parent_email}: {e}")


def notify_attendance_correction(student, date, new_status):
    """
    Notify student when their attendance is corrected by admin.
    """
    if not student or not hasattr(student, 'user') or not student.user:
        return

    status_display = new_status.replace('_', ' ').title()
    send_system_notification(
        user_id=str(student.user.id),
        title='Attendance Corrected',
        body=f"Your attendance for {date.strftime('%d %b %Y')} has been corrected to {status_display}.",
        metadata={'module': 'attendance', 'date': str(date), 'status': new_status}
    )


def _get_super_admin_recipients(organization=None, exclude_user_id=None):
    """Resolve active super_admin recipients scoped by organization."""
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    from core.utils import get_role_filter_q

    User = get_user_model()
    qs = User.objects.filter(get_role_filter_q(['super_admin']), is_active=True)
    if organization is not None:
        qs = qs.filter(Q(organization=organization) | Q(organization__isnull=True))
    if exclude_user_id is not None:
        qs = qs.exclude(id=exclude_user_id)
    return list(qs.distinct())


def notify_employee_attendance_marked(emp_user, date, status_val):
    """
    Notify staff member when their attendance is marked by admin.
    For faculty members, also notify super_admin users.
    (No check-in/check-out event notifications for non-faculty staff per user request.)
    """
    if not emp_user:
        return

    status_display = status_val.replace('_', ' ').title()
    is_faculty = getattr(emp_user, 'role', None) == 'faculty'
    emp_metadata = {'module': 'attendance', 'date': str(date), 'status': status_val}
    if is_faculty:
        emp_metadata['type'] = 'faculty_attendance'
        emp_metadata['faculty_id'] = str(emp_user.id)

    send_system_notification(
        user_id=str(emp_user.id),
        title='Attendance Marked',
        body=f"Your attendance for {date.strftime('%d %b %Y')} has been marked as {status_display}.",
        metadata=emp_metadata,
        notification_type='attendance',
    )

    if is_faculty:
        faculty_name = (
            getattr(emp_user, 'name', None)
            or getattr(emp_user, 'username', None)
            or getattr(emp_user, 'email', None)
            or str(emp_user)
        )
        org = getattr(emp_user, 'organization', None) or getattr(getattr(emp_user, 'branch', None), 'organization', None)
        admin_metadata = {
            'module': 'attendance',
            'type': 'faculty_attendance',
            'faculty_id': str(emp_user.id),
            'faculty_name': faculty_name,
            'date': str(date),
            'status': status_val,
            'route': '/attendance/faculty',
        }
        for sa in _get_super_admin_recipients(organization=org, exclude_user_id=emp_user.id):
            send_system_notification(
                user_id=str(sa.id),
                title=f'Faculty Attendance: {faculty_name}',
                body=f"{faculty_name}'s attendance for {date.strftime('%d %b %Y')} was marked as {status_display}.",
                metadata=admin_metadata,
                route='/attendance/faculty',
                notification_type='attendance',
            )


def notify_faculty_checkin(faculty_user, scan_type, scan_time, is_late=False, late_minutes=0):
    """
    Notify faculty member AND super_admin users on faculty check-in / check-out event.
    """
    if not faculty_user:
        return

    action = 'checked in' if scan_type == 'check_in' else 'checked out'
    local_scan_time = timezone.localtime(scan_time) if timezone.is_aware(scan_time) else scan_time
    time_str = local_scan_time.strftime('%I:%M %p')

    if scan_type == 'check_in' and is_late:
        status_label = f'Late ({late_minutes} min late)'
    elif scan_type == 'check_in':
        status_label = 'On Time'
    else:
        status_label = 'Checked Out'

    faculty_name = (
        getattr(faculty_user, 'name', None)
        or getattr(faculty_user, 'username', None)
        or getattr(faculty_user, 'email', None)
        or str(faculty_user)
    )
    event_type = 'faculty_checkin' if scan_type == 'check_in' else 'faculty_checkout'

    base_metadata = {
        'module': 'attendance',
        'type': event_type,
        'faculty_id': str(faculty_user.id),
        'faculty_name': faculty_name,
        'scan_type': scan_type,
        'status': status_label,
        'is_late': is_late,
        'late_minutes': late_minutes,
    }

    send_system_notification(
        user_id=str(faculty_user.id),
        title=f'Attendance: {action.title()}',
        body=f"You have {action} at {time_str}. Status: {status_label}.",
        metadata=base_metadata,
        notification_type='attendance',
    )

    org = getattr(faculty_user, 'organization', None) or getattr(getattr(faculty_user, 'branch', None), 'organization', None)
    admin_metadata = {
        **base_metadata,
        'route': '/attendance/faculty',
    }
    for sa in _get_super_admin_recipients(organization=org, exclude_user_id=faculty_user.id):
        send_system_notification(
            user_id=str(sa.id),
            title=f'Faculty Attendance: {faculty_name} ({action.title()})',
            body=f"{faculty_name} {action} at {time_str}. Status: {status_label}.",
            metadata=admin_metadata,
            route='/attendance/faculty',
            notification_type='attendance',
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Employee Attendance & Sales Violation Notifications (In-app + FCM push only)
# ═══════════════════════════════════════════════════════════════════════════════

EMPLOYEE_VIOLATION_TYPE_LABELS = {
    'late_entry': 'Late Entry',
    'no_show': 'Absent',
    'missing_checkout': 'Missing Check-Out',
    'sales_check_in_selfie': 'Sales Check-In Selfie Violation',
    'sales_missing_photo': 'Missing Sales Activity Photo',
}

EMPLOYEE_VIOLATION_ADMIN_ROLES = [
    'branch_manager',
    'admin_senior_executive',
    'admin_executive',
]


def build_attendance_violation_key(record_id, violation_type: str) -> str:
    """Deterministic deduplication key for an EmployeeAttendanceRecord violation."""
    return f"emp_att:{record_id}:{violation_type}"


def build_sales_violation_key(activity_id, violation_type: str, description: str) -> str:
    """Deterministic deduplication key for a SalesDailyActivity violation."""
    import hashlib
    desc_hash = hashlib.sha1((description or '').strip().encode('utf-8')).hexdigest()[:12]
    return f"sales_viol:{activity_id}:{violation_type}:{desc_hash}"


def _send_inapp_and_fcm_only(
    *,
    user,
    title: str,
    body: str,
    metadata: dict = None,
    route: str = '/attendance/violations',
    notification_type: str = 'attendance',
):
    """
    Create a NotificationHistory record synchronously (for in-app list & popup)
    and dispatch an FCM push notification in a background thread if the user has
    a device token. Does NOT send WhatsApp or Email.
    """
    import threading
    from auth_user.models import NotificationHistory
    from chat.notifications import send_fcm_notification, should_block_super_admin_notification

    data_payload = dict(metadata or {})
    if route:
        data_payload['route'] = route
    data_payload['skip_whatsapp'] = True

    if should_block_super_admin_notification(
        user=user,
        notification_type=notification_type,
        data=data_payload,
    ):
        return

    NotificationHistory.objects.create(
        user=user,
        title=title,
        body=body,
        data=data_payload,
        notification_type=notification_type,
    )

    from auth_user.models import WebFCMToken

    fcm_token = (getattr(user, 'fcm_token', None) or '').strip()
    web_tokens = list(
        WebFCMToken.objects.filter(user_id=user.id, is_active=True)
        .values_list('token', flat=True)
    )
    all_tokens = list(dict.fromkeys([t.strip() for t in [fcm_token, *web_tokens] if t and str(t).strip()]))

    if all_tokens:
        def _push():
            for push_token in all_tokens:
                try:
                    send_fcm_notification(
                        token=push_token,
                        title=title,
                        body=body,
                        data=data_payload,
                        route=route,
                        user_id=None,  # Already persisted in NotificationHistory above
                        notification_type=notification_type,
                    )
                except Exception as exc:
                    logger.error("Failed to send violation FCM push to user %s: %s", user.id, exc)

        thread = threading.Thread(target=_push, daemon=True)
        thread.start()


def _get_employee_violation_admin_recipients(employee, branch=None):
    """
    Resolve active super_admin and branch-scoped admin/branch_manager recipients
    for an employee violation, excluding the employee themselves.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    from core.utils import get_role_filter_q

    User = get_user_model()
    org = getattr(branch, 'organization', None) or getattr(employee, 'organization', None)
    branch_id = getattr(branch, 'id', None) or getattr(employee, 'branch_id', None)

    super_admin_q = get_role_filter_q(['super_admin'])
    if org:
        super_admin_q &= Q(organization=org)

    branch_admin_q = get_role_filter_q(EMPLOYEE_VIOLATION_ADMIN_ROLES)
    if branch_id:
        branch_admin_q &= (Q(branch_id=branch_id) | Q(branches__id=branch_id))
    if org:
        branch_admin_q &= Q(organization=org)

    return list(
        User.objects.filter(super_admin_q | branch_admin_q, is_active=True)
        .exclude(id=employee.id)
        .distinct()
    )


def notify_employee_violation(
    *,
    employee,
    violation_type: str,
    violation_date,
    description: str,
    violation_key: str,
    violation_id=None,
    branch=None,
    is_sales_violation: bool = False,
    sales_activity_id=None,
) -> int:
    """
    Send an in-app + FCM push notification for an employee violation to BOTH:
      1. The employee themselves
      2. Relevant admins / branch managers (super_admin, branch_manager,
         admin_senior_executive, admin_executive)

    Deduplicates per (recipient, violation_key) using NotificationHistory so
    repeated saves, EOD re-runs, or periodic scans never create duplicates.

    Returns the number of NotificationHistory entries created.
    """
    if not employee or not violation_key:
        return 0

    from auth_user.models import NotificationHistory

    type_label = EMPLOYEE_VIOLATION_TYPE_LABELS.get(
        violation_type,
        violation_type.replace('_', ' ').title(),
    )
    employee_name = (
        getattr(employee, 'name', None)
        or getattr(employee, 'username', None)
        or getattr(employee, 'email', None)
        or str(employee)
    )
    if hasattr(violation_date, 'strftime'):
        date_str = violation_date.strftime('%d %b %Y')
        date_iso = violation_date.isoformat()
    else:
        date_str = str(violation_date or '')
        date_iso = date_str

    desc_clean = (description or '').strip()
    desc_suffix = f" {desc_clean}" if desc_clean else ""

    admin_recipients = _get_employee_violation_admin_recipients(employee, branch=branch)
    all_recipients = [employee] + admin_recipients
    all_recipient_ids = [u.id for u in all_recipients]

    already_notified_ids = set(
        NotificationHistory.objects.filter(
            user_id__in=all_recipient_ids,
            data__violation_key=violation_key,
        ).values_list('user_id', flat=True)
    )

    base_metadata = {
        'module': 'attendance',
        'type': 'employee_violation',
        'violation_key': violation_key,
        'violation_id': str(violation_id) if violation_id else violation_key,
        'violation_type': violation_type,
        'employee_id': str(employee.id),
        'employee_name': employee_name,
        'date': date_iso,
        'skip_whatsapp': True,
    }
    if branch is not None and getattr(branch, 'id', None):
        base_metadata['branch_id'] = str(branch.id)
    if sales_activity_id is not None:
        base_metadata['sales_activity_id'] = str(sales_activity_id)

    category_prefix = 'Sales Violation' if is_sales_violation else 'Attendance Violation'
    created_count = 0

    # 1. Notify the employee
    if employee.id not in already_notified_ids:
        emp_title = f"{category_prefix}: {type_label}"
        emp_body = (
            f"A {'sales' if is_sales_violation else 'attendance'} violation "
            f"({type_label}) has been recorded for you on {date_str}.{desc_suffix}"
        )
        # Grammar fix for "an attendance"
        if not is_sales_violation:
            emp_body = (
                f"An attendance violation ({type_label}) has been recorded for you "
                f"on {date_str}.{desc_suffix}"
            )
        try:
            _send_inapp_and_fcm_only(
                user=employee,
                title=emp_title,
                body=emp_body,
                metadata={**base_metadata, 'audience': 'employee'},
                route='/attendance/violations',
                notification_type='attendance',
            )
            created_count += 1
        except Exception as exc:
            logger.error(
                "Failed to notify employee %s of violation %s: %s",
                employee.id, violation_key, exc,
            )

    # 2. Notify admins & branch managers
    admin_title = (
        f"Sales Violation: {employee_name} ({type_label})"
        if is_sales_violation
        else f"Employee Violation: {employee_name} ({type_label})"
    )
    admin_body = f"{employee_name} has a {type_label} violation on {date_str}.{desc_suffix}"

    for admin_user in admin_recipients:
        if admin_user.id in already_notified_ids:
            continue
        try:
            _send_inapp_and_fcm_only(
                user=admin_user,
                title=admin_title,
                body=admin_body,
                metadata={**base_metadata, 'audience': 'admin'},
                route='/attendance/violations',
                notification_type='attendance',
            )
            created_count += 1
        except Exception as exc:
            logger.error(
                "Failed to notify admin %s of employee violation %s: %s",
                admin_user.id, violation_key, exc,
            )

    return created_count


def classify_employee_attendance_violation(record, today=None, allow_today_missing_checkout: bool = False):
    """
    Determine whether an EmployeeAttendanceRecord represents a violation
    matching EmployeeViolationsAPIView logic.

    Returns `(violation_type, description)` or `None` if the record is not a violation.
    """
    if not record or not getattr(record, 'user', None) or not getattr(record, 'date', None):
        return None

    if today is None:
        today = timezone.localtime(timezone.now()).date()

    status_val = record.status
    if status_val == 'late':
        violation_type = 'late_entry'
    elif status_val == 'absent':
        from attendance.utils import determine_employee_day_status
        if determine_employee_day_status(record.user, record.date) == 'absent':
            violation_type = 'no_show'
        elif (
            record.checked_in_at is not None
            and record.checked_out_at is None
            and (record.date < today or allow_today_missing_checkout)
        ):
            violation_type = 'missing_checkout'
        else:
            return None
    elif (
        status_val == 'checkout_pending'
        or (record.checked_in_at is not None and record.checked_out_at is None)
    ):
        if record.date >= today and not allow_today_missing_checkout:
            return None
        violation_type = 'missing_checkout'
    else:
        return None

    description = record.correction_note or f"{record.get_status_display()} on this date."
    if not record.checked_out_at and record.checked_in_at:
        description += " (Missing check-out scan)"

    return violation_type, description


def notify_employee_attendance_violation(
    record,
    today=None,
    allow_today_missing_checkout: bool = False,
) -> int:
    """
    Inspect an EmployeeAttendanceRecord and, if it constitutes a violation,
    notify the employee and relevant admins/branch managers (deduplicated).
    """
    classified = classify_employee_attendance_violation(
        record,
        today=today,
        allow_today_missing_checkout=allow_today_missing_checkout,
    )
    if not classified:
        return 0

    violation_type, description = classified
    violation_key = build_attendance_violation_key(record.id, violation_type)
    return notify_employee_violation(
        employee=record.user,
        violation_type=violation_type,
        violation_date=record.date,
        description=description,
        violation_key=violation_key,
        violation_id=str(record.id),
        branch=getattr(record, 'branch', None),
        is_sales_violation=False,
    )


def notify_sales_activity_violations(activity, violations=None) -> int:
    """
    Evaluate a SalesDailyActivity for violations (via SalesDailyActivitySerializer.get_violations)
    and send deduplicated notifications to the employee and relevant admins/branch managers.
    """
    if not activity or not getattr(activity, 'user', None):
        return 0

    if violations is None:
        from leads.serializers import SalesDailyActivitySerializer
        violations = SalesDailyActivitySerializer().get_violations(activity)

    if not violations:
        return 0

    total_created = 0
    for idx, v in enumerate(violations):
        v_type = v.get('type')
        v_desc_raw = v.get('description', '')
        if not v_type:
            continue
        desc_display = f"[{activity.name}] {v_desc_raw}" if getattr(activity, 'name', '') else v_desc_raw
        violation_key = build_sales_violation_key(activity.id, v_type, v_desc_raw)
        total_created += notify_employee_violation(
            employee=activity.user,
            violation_type=v_type,
            violation_date=activity.activity_date,
            description=desc_display,
            violation_key=violation_key,
            violation_id=f"sales_viol_{activity.id}_{idx}",
            branch=getattr(activity.user, 'branch', None),
            is_sales_violation=True,
            sales_activity_id=activity.id,
        )

    return total_created
