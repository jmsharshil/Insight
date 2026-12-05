"""
Attendance background tasks — v3 FRD §4.4 aligned.

Changes from v2:
- detect_missing_scans: CASE 1 (missing OUT) + CASE 2 (missing IN)
  with correct alert types: missing_checkout_scan / missing_checkin_scan
- check_no_checkout_eod: uses missing_checkout_scan alert type
- All stub notify() calls replaced with real notification helpers
- detect_missing_scans and check_no_checkout_eod wired to scheduler
"""

import logging
from django.utils import timezone
from django.db.models import Q

logger = logging.getLogger(__name__)


# ── Notification helper ───────────────────────────────────────────────────────

def notify(recipient_user_id, title, body, metadata=None, email_template=None, email_context=None, email_subject=None):
    from chat.notifications import send_system_notification
    if recipient_user_id:
        send_system_notification(
            user_id=str(recipient_user_id),
            title=title,
            body=body,
            metadata=metadata,
            email_template=email_template,
            email_context=email_context,
            email_subject=email_subject,
        )

# ═══════════════════════════════════════════════════════════════════════════════
# 1. check_checkin_delay_15  (FRD §4.4.2: 15-min delay → Parent only)
# ═══════════════════════════════════════════════════════════════════════════════

def check_checkin_delay_15(student_id, date_str, session=None):
    """
    Scheduled at (slot start + 15 min). If still not checked in → alert Parent.
    Updated for multiple sessions per day (no longer filters on legacy 'session' field).
    """
    from .models import AttendanceRecord, AlertLog

    try:
        record = AttendanceRecord.objects.filter(
            student_id=student_id, date=date_str
        ).order_by('-checked_in_at').first()

        if record and record.checked_in_at:
            return f"Student {student_id} already checked in."

        # Fetch student for notification
        student = None
        try:
            from django.apps import apps
            SP = apps.get_model('students', 'Student')
            student = SP.objects.select_related('user').get(id=student_id)
        except Exception:
            pass

        alert = AlertLog.objects.create(
            student_id=student_id,
            alert_type='checkin_delay_15',
            message='15-minute delay alert: Student has not checked in for today\'s session.',
            notified_parent=True,
            notified_admin=False,
        )
        logger.info(f"15-min delay alert for student {student_id} on {date_str}")

        # Notify parent about missing check-in at 15-min mark
        if student:
            try:
                from .notifications import notify_student_missing_scan
                import datetime
                date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d').date() if isinstance(date_str, str) else date_str
                notify_student_missing_scan(student, 'no_checkin', date_obj)
            except Exception as ne:
                logger.warning(f"15-min delay notification failed for {student_id}: {ne}")

        return f"15-min alert created for {student_id}"

    except Exception as exc:
        logger.error(f"check_checkin_delay_15 error: {exc}")
        raise exc


# ═══════════════════════════════════════════════════════════════════════════════
# 2. check_checkin_delay_30  (FRD §4.4.2: 30-min delay → Parent AND Admin)
# ═══════════════════════════════════════════════════════════════════════════════

def check_checkin_delay_30(student_id, date_str, branch_id=None, session=None):
    """
    Escalation at slot start + 30 min.
    Alert both Parent AND branch Admin.
    Updated to not rely on legacy 'session' field.
    """
    from .models import AttendanceRecord, AlertLog

    try:
        record = AttendanceRecord.objects.filter(
            student_id=student_id, date=date_str
        ).order_by('-checked_in_at').first()

        if record and record.checked_in_at:
            return f"Student {student_id} checked in (late)."

        # Fetch student for notification
        student = None
        try:
            from django.apps import apps
            SP = apps.get_model('students', 'Student')
            student = SP.objects.select_related('user').get(id=student_id)
        except Exception:
            pass

        AlertLog.objects.create(
            student_id=student_id,
            alert_type='checkin_delay_30',
            message='ESCALATION: Student has not checked in within 30 minutes of session.',
            notified_parent=True,
            notified_admin=True,
        )
        logger.info(f"30-min escalation alert for student {student_id} on {date_str}")

        # Notify parent (30-min escalation)
        if student:
            try:
                from .notifications import notify_student_missing_scan
                import datetime
                date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d').date() if isinstance(date_str, str) else date_str
                notify_student_missing_scan(student, 'no_checkin', date_obj)
            except Exception as ne:
                logger.warning(f"30-min escalation notification failed for {student_id}: {ne}")

        # Notify branch admin via system notification
        if branch_id:
            try:
                from django.contrib.auth import get_user_model
                User = get_user_model()
                admins = User.objects.filter(
                    branch_id=branch_id,
                    role__in=['branch_manager', 'admin_senior_executive', 'admin_executive'],
                    is_active=True,
                )
                student_name = getattr(student, 'first_name', str(student_id)) if student else str(student_id)
                for admin in admins:
                    notify(
                        admin.id,
                        'Student Not Checked In — 30 Min',
                        f"{student_name} has not checked in 30 minutes after session start on {date_str}.",
                        {'module': 'attendance', 'student_id': str(student_id), 'type': 'checkin_delay_30'}
                    )
            except Exception as ne:
                logger.warning(f"Admin escalation notification failed: {ne}")

        return f"30-min escalation alert created for {student_id}"

    except Exception as exc:
        logger.error(f"check_checkin_delay_30 error: {exc}")
        raise exc


# ═══════════════════════════════════════════════════════════════════════════════
# 3. check_no_checkout_eod  (fires at batch.session_end)
#    v3: uses 'missing_checkout_scan' alert type, notifies Parent only
# ═══════════════════════════════════════════════════════════════════════════════

def check_no_checkout_eod(student_id, date_str, session=None):
    """
    Fired at session end time.
    If student checked in but never checked out → violation + alert.
    Updated for new multiple-record model (uses most recent open record).
    """
    from .models import AttendanceRecord, AlertLog, ViolationRecord

    try:
        record = AttendanceRecord.objects.filter(
            student_id=student_id,
            date=date_str,
            checked_in_at__isnull=False,
            checked_out_at__isnull=True,
        ).order_by('-checked_in_at').first()

        if not record:
            return "No open check-in found — skip."

        if record.checked_out_at:
            return "Already checked out."

        # Fetch student for notification
        student = None
        try:
            from django.apps import apps
            SP = apps.get_model('students', 'Student')
            student = SP.objects.select_related('user').get(id=student_id)
        except Exception:
            pass

        # v3: use missing_checkout_scan alert type
        AlertLog.objects.create(
            student_id=student_id,
            alert_type='missing_checkout_scan',
            message=f'Missing check-out scan: Student checked in at {record.checked_in_at:%H:%M} but did not check out.',
            notified_parent=True,
            notified_admin=False,
        )

        ViolationRecord.objects.create(
            student_id=student_id,
            violation_type='missing_checkout',
            date=date_str,
            description='No check-out recorded for session.',
            logged_by_admin=False,
            created_by=None,
        )
        logger.info(f"No-checkout violation for student {student_id} on {date_str}")

        # Notify parent about missing check-out
        if student:
            try:
                from .notifications import notify_student_missing_scan
                import datetime
                date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d').date() if isinstance(date_str, str) else date_str
                notify_student_missing_scan(
                    student, 'no_checkout', date_obj, checkin_time=record.checked_in_at
                )
            except Exception as ne:
                logger.warning(f"No-checkout notification failed for {student_id}: {ne}")

        # Check violation threshold
        check_violation_threshold(student_id)

        return f"No-checkout violation created for {student_id}"

    except Exception as exc:
        logger.error(f"check_no_checkout_eod error: {exc}")
        raise exc


# ═══════════════════════════════════════════════════════════════════════════════
# 4. detect_missing_scans  (v3: rewritten per FRD §4.4.2)
#    Nightly at 23:00 for each branch.
#    CASE 1 — missing OUT (IN exists, OUT does not) → missing_checkout_scan
#    CASE 2 — missing IN (no IN for scheduled session) → missing_checkin_scan
# ═══════════════════════════════════════════════════════════════════════════════

def detect_missing_scans(branch_id, date_str=None):
    """
    Run at end of each day (23:00).
    For every student with a scheduled batch session today:
      CASE 1 - Missing OUT scan: IN exists, OUT does not → missing_checkout_scan (Parent) + violation
      CASE 2 - Missing IN scan: no IN scan at all → missing_checkin_scan (Parent) + no_show violation
    A student missing both triggers Case 2 only.
    Uses AttendanceRecord for accuracy with multi-session support.
    """
    from .models import AttendanceRecord, AlertLog, ViolationRecord
    from .notifications import notify_student_missing_scan
    from django.apps import apps

    if date_str is None:
        date_str = timezone.localtime(timezone.now()).date().strftime('%Y-%m-%d')

    import datetime
    date_obj = datetime.datetime.strptime(date_str, '%Y-%m-%d').date() if isinstance(date_str, str) else date_str

    try:
        from leave.models import PublicHoliday
        h_q = Q(date=date_obj)
        if branch_id:
            h_q &= (Q(branch_id=branch_id) | Q(branch__isnull=True))
        if PublicHoliday.objects.filter(h_q).exists():
            logger.info(f"[detect_missing_scans] Date {date_obj} is a public holiday for branch {branch_id}. Skipping.")
            return

        SP = apps.get_model('students', 'Student')
        students = SP.objects.filter(
            branch_id=branch_id, is_active=True
        ).select_related('user')

        processed = 0
        from batches.models import TimetableSlot
        now_local = timezone.localtime(timezone.now())
        # Use the actual date being processed for DOW — allows correct backfilling of past dates.
        processing_dow = date_obj.weekday()
        # For time gating: if we're processing today, only consider slots that have already started.
        # For past dates, all slots on that day are "past" by definition.
        is_today = (date_obj == now_local.date())
        current_time = now_local.time()

        for student in students:
            # Get all attendance records for the day (supports multiple sessions)
            day_records = list(AttendanceRecord.objects.filter(
                student=student,
                date=date_str
            ))

            has_any_checkin = any(r.checked_in_at for r in day_records)
            open_sessions = [r for r in day_records if r.checked_in_at and not r.checked_out_at]

            # Check if student has a scheduled class on the processed date that has started
            enrolled_batch_ids = list(student.batch_enrollments.values_list('batch_id', flat=True))
            primary_batch_id = getattr(student, 'current_batch_id', None) or getattr(student, 'batch_id', None)
            if primary_batch_id and primary_batch_id not in enrolled_batch_ids:
                enrolled_batch_ids.append(primary_batch_id)

            day_slots = TimetableSlot.objects.filter(
                Q(day_of_week=processing_dow) | Q(session_date=date_obj),
                batch_id__in=enrolled_batch_ids,
            ).select_related('batch', 'batch__branch')

            # For today: only slots whose start_time has already passed.
            # For past dates: all scheduled slots count as past.
            if is_today:
                past_slots = [s for s in day_slots if s.start_time and s.start_time <= current_time]
            else:
                past_slots = [s for s in day_slots if s.start_time]

            if not has_any_checkin:
                # CASE 2: Missing check-in scan (no_show)
                if not past_slots:
                    # Student had no scheduled classes that have started yet today, so skip
                    continue

                # ── STEP 1: Always backfill absent AttendanceRecords for missed slots.
                # This MUST happen before the AlertLog deduplication guard so that
                # absent records are created even when the violation was already logged
                # in a previous run (e.g. on live before a code update was deployed).
                batch_branch = getattr(student, 'branch', None)
                batch_branch_id = batch_branch.id if batch_branch else None
                absent_records = []
                for slot in past_slots:
                    slot_batch = slot.batch
                    slot_branch_id = (
                        slot_batch.branch_id if slot_batch and slot_batch.branch_id
                        else batch_branch_id
                    )
                    already_exists = AttendanceRecord.objects.filter(
                        student=student,
                        date=date_obj,
                        timetable_slot=slot,
                    ).exists()
                    if not already_exists:
                        absent_records.append(
                            AttendanceRecord(
                                student=student,
                                date=date_obj,
                                timetable_slot=slot,
                                batch=slot_batch,
                                branch_id=slot_branch_id,
                                status='absent',
                                checked_in_at=None,
                                checked_out_at=None,
                                marked_by=None,
                            )
                        )
                if absent_records:
                    AttendanceRecord.objects.bulk_create(absent_records, ignore_conflicts=True)
                    logger.info(
                        f"[detect_missing_scans] Created {len(absent_records)} absent record(s) "
                        f"for student {student.id} on {date_str}."
                    )

                # ── STEP 2: Skip alert + violation if already logged for this date.
                if AlertLog.objects.filter(
                    student=student,
                    alert_type='missing_checkin_scan',
                    sent_at__date=date_obj,
                ).exists():
                    continue

                AlertLog.objects.create(
                    student=student,
                    alert_type='missing_checkin_scan',
                    message=f'Missing check-in scan / no-show on {date_str}.',
                    notified_parent=True,
                    notified_admin=False,
                )
                ViolationRecord.objects.create(
                    student=student,
                    violation_type='no_show',
                    date=date_str,
                    description='No check-in recorded for scheduled class.',
                    logged_by_admin=False,
                )
                try:
                    notify_student_missing_scan(student, 'no_checkin', date_obj)
                except Exception as ne:
                    logger.warning(f"Notification failed for no_show {student.id}: {ne}")
                check_violation_threshold(student.id)
                processed += 1

            elif open_sessions:
                # CASE 1: Has check-in but missing checkout
                for open_rec in open_sessions:
                    # Skip if the class is still ongoing
                    if open_rec.timetable_slot and open_rec.timetable_slot.end_time:
                        if current_time <= open_rec.timetable_slot.end_time:
                            continue
                    else:
                        # If no slot is mapped, assume ongoing if checked in within the last 8 hours
                        import datetime
                        now = timezone.now()
                        if open_rec.checked_in_at and (now - open_rec.checked_in_at) < datetime.timedelta(hours=8):
                            continue

                    if AlertLog.objects.filter(
                        student=student,
                        alert_type='missing_checkout_scan',
                        sent_at__date=date_obj,
                    ).exists():
                        continue

                    AlertLog.objects.create(
                        student=student,
                        alert_type='missing_checkout_scan',
                        message=f'Missing check-out scan. Checked in at {open_rec.checked_in_at} but no checkout.',
                        notified_parent=True,
                        notified_admin=False,
                    )
                    ViolationRecord.objects.create(
                        student=student,
                        violation_type='missing_checkout',
                        date=date_str,
                        description=f'Missing checkout for session starting at {open_rec.checked_in_at}.',
                        logged_by_admin=False,
                    )
                    try:
                        notify_student_missing_scan(
                            student, 'no_checkout', date_obj, checkin_time=open_rec.checked_in_at
                        )
                    except Exception as ne:
                        logger.warning(f"Notification failed for missing_checkout {student.id}: {ne}")
                    check_violation_threshold(student.id)
                    processed += 1

        logger.info(f"Missing scan detection complete for branch {branch_id} on {date_str}: {processed} issues found")
        return f"Detection completed: {processed} issues found."

    except Exception as exc:
        logger.error(f"detect_missing_scans error for branch {branch_id}: {exc}")
        return f"Error: {exc}"


# ═══════════════════════════════════════════════════════════════════════════════
# 4b. detect_missing_scans_all_branches  (scheduler entry point)
#     Runs detect_missing_scans for every active branch.
# ═══════════════════════════════════════════════════════════════════════════════

def detect_missing_scans_all_branches():
    """
    Nightly task: runs detect_missing_scans for all active branches.
    Registered as 'detect_missing_scans_all_branches' in the scheduler.
    """
    try:
        from branch.models import Branch
        from datetime import timedelta
        branches = Branch.objects.filter(is_active=True)
        now_local = timezone.localtime(timezone.now())
        # Nightly task: if running before 20:00 (e.g. morning/afternoon), target yesterday
        if now_local.hour < 20:
            target_date = now_local.date() - timedelta(days=1)
        else:
            target_date = now_local.date()
        date_str = target_date.strftime('%Y-%m-%d')
        results = []
        for branch in branches:
            result = detect_missing_scans(str(branch.id), date_str)
            results.append(f"Branch {branch.name}: {result}")
        logger.info(f"Nightly missing scan detection done for {len(results)} branches for date {date_str}.")
        
        # Also run EOD staff absentees check for target_date
        auto_mark_staff_absentees_eod(target_date=target_date)

        # Also notify any pending dynamic employee/sales violations
        notify_pending_employee_violations(lookback_days=2)
        
        return "\n".join(results)
    except Exception as exc:
        logger.error(f"detect_missing_scans_all_branches error: {exc}")
        return f"Error: {exc}"

def auto_mark_staff_absentees_eod(target_date=None):
    """
    Nightly task: Auto-marks non-faculty staff for the day.
    - If user has approved leave: records with their leave type (sick_leave, paid_leave, etc.)
    - If public holiday: records as public_holiday
    - If Sunday: records as holiday (not absent)
    - If Saturday (or off day) with week off: records as week_of
    - Otherwise (normal working day with no check-in): records as absent
    """
    try:
        from django.contrib.auth import get_user_model
        from .models import EmployeeAttendanceRecord
        from .utils import determine_employee_day_status
        from leave.models import LeaveApplication, PublicHoliday
        from datetime import timedelta
        User = get_user_model()
        
        now_local = timezone.localtime(timezone.now())
        if target_date is None:
            # If called before 20:00 (8 PM), target yesterday so we don't prematurely mark staff absent for today
            if now_local.hour < 20:
                target_date = now_local.date() - timedelta(days=1)
            else:
                target_date = now_local.date()
                
        today = target_date
        
        staff_users = User.objects.filter(
            is_active=True
        ).exclude(role__in=['student', 'parents', 'faculty', 'super_admin']).select_related('branch', 'organization')
        
        # Existing records for today (indexed by user_id)
        existing_records = {
            rec.user_id: rec
            for rec in EmployeeAttendanceRecord.objects.filter(date=today)
        }
        
        records_to_create = []
        for user in staff_users:
            if user.id in existing_records:
                rec = existing_records[user.id]
                # If an existing record was marked absent, verify if it should be corrected
                # (e.g. if it fell on Sunday, week off, public holiday, or approved leave)
                if rec.status == 'absent':
                    correct_status = determine_employee_day_status(user, today)
                    if correct_status != 'absent':
                        rec.status = correct_status
                        rec.save(update_fields=['status'])
                continue
            
            # Staff has no record for today - determine proper status
            status_to_assign = determine_employee_day_status(user, today)
            records_to_create.append(
                EmployeeAttendanceRecord(
                    user=user,
                    branch=getattr(user, 'branch', None),
                    date=today,
                    status=status_to_assign,
                )
            )
            
        if records_to_create:
            EmployeeAttendanceRecord.objects.bulk_create(records_to_create, ignore_conflicts=True)
            logger.info(f"Auto-marked {len(records_to_create)} staff members for {today}.")
            absent_user_ids = [r.user_id for r in records_to_create if r.status == 'absent']
            if absent_user_ids:
                from .notifications import notify_employee_attendance_violation
                absent_recs = EmployeeAttendanceRecord.objects.filter(
                    date=today,
                    user_id__in=absent_user_ids,
                    status='absent',
                ).select_related('user', 'branch', 'branch__organization')
                for rec in absent_recs:
                    try:
                        notify_employee_attendance_violation(rec, today=today)
                    except Exception as ne:
                        logger.error(f"Failed to notify absent violation for user {rec.user_id}: {ne}")
            
        # For staff who applied for half-day leave but never checked out:
        # they did not complete 5 hours of check-in check-out, so mark as absent
        half_day_leave_user_ids = set(
            LeaveApplication.objects.filter(
                from_date__lte=today,
                to_date__gte=today,
                status__in=['approved', 'approval_pending'],
                is_half_day=True,
            ).values_list('applied_by_id', flat=True)
        )
        if half_day_leave_user_ids:
            half_day_absent_ids = list(
                EmployeeAttendanceRecord.objects.filter(
                    date=today,
                    user_id__in=half_day_leave_user_ids,
                    checked_in_at__isnull=False,
                    checked_out_at__isnull=True,
                ).values_list('id', flat=True)
            )
            if half_day_absent_ids:
                EmployeeAttendanceRecord.objects.filter(id__in=half_day_absent_ids).update(status='absent')
                from .notifications import notify_employee_attendance_violation
                for rec in EmployeeAttendanceRecord.objects.filter(
                    id__in=half_day_absent_ids
                ).select_related('user', 'branch', 'branch__organization'):
                    try:
                        notify_employee_attendance_violation(
                            rec, today=today, allow_today_missing_checkout=True
                        )
                    except Exception as ne:
                        logger.error(f"Failed to notify half-day missing-checkout violation for user {rec.user_id}: {ne}")

        # Mark other missing checkouts as half-day
        missing_checkout_ids = list(
            EmployeeAttendanceRecord.objects.filter(
                date=today,
                checked_in_at__isnull=False,
                checked_out_at__isnull=True,
            ).exclude(user_id__in=half_day_leave_user_ids).values_list('id', flat=True)
        )
        updated_count = 0
        if missing_checkout_ids:
            updated_count = EmployeeAttendanceRecord.objects.filter(
                id__in=missing_checkout_ids
            ).update(status='half_day')
            from .notifications import notify_employee_attendance_violation
            for rec in EmployeeAttendanceRecord.objects.filter(
                id__in=missing_checkout_ids
            ).select_related('user', 'branch', 'branch__organization'):
                try:
                    notify_employee_attendance_violation(
                        rec, today=today, allow_today_missing_checkout=True
                    )
                except Exception as ne:
                    logger.error(f"Failed to notify missing_checkout violation for user {rec.user_id}: {ne}")
        if updated_count > 0:
            logger.info(f"Auto-marked {updated_count} staff members as half_day for missing checkout on {today}.")
            
    except Exception as exc:
        logger.error(f"auto_mark_staff_absentees_eod error: {exc}")


def notify_pending_employee_violations(lookback_days=2):
    """
    Periodic task to detect and notify any recent unnotified employee violations
    matching GET /api/v1/attendance/employee/violations/:
      1. EmployeeAttendanceRecord violations: late, absent (working days), and
         past-date missing check-outs (date < today).
      2. SalesDailyActivity violations (sales_check_in_selfie, sales_missing_photo)
         whose 30-minute grace period after end_time has elapsed.

    Deduplication is handled inside notify_employee_violation() via violation_key
    in NotificationHistory.data.
    """
    try:
        from datetime import timedelta
        from django.db.models import Q
        from .models import EmployeeAttendanceRecord
        from .notifications import (
            notify_employee_attendance_violation,
            notify_sales_activity_violations,
        )
        from leads.models import SalesDailyActivity
        from leads.serializers import SalesDailyActivitySerializer

        today = timezone.localtime(timezone.now()).date()
        cutoff_date = today - timedelta(days=max(0, int(lookback_days)))

        attendance_notifs = 0
        sales_notifs = 0

        # 1. Recent EmployeeAttendanceRecord violations
        att_qs = EmployeeAttendanceRecord.objects.filter(
            date__gte=cutoff_date,
        ).filter(
            Q(status__in=['late', 'absent'])
            | (Q(status='checkout_pending') & Q(date__lt=today))
            | (Q(checked_out_at__isnull=True, checked_in_at__isnull=False) & Q(date__lt=today))
        ).select_related('user', 'branch', 'branch__organization')

        for rec in att_qs:
            try:
                attendance_notifs += notify_employee_attendance_violation(rec, today=today)
            except Exception as ne:
                logger.error(f"[notify_pending_employee_violations] Attendance rec {rec.id} failed: {ne}")

        # 2. Recent SalesDailyActivity violations (grace period elapsed)
        sales_qs = SalesDailyActivity.objects.filter(
            Q(activity_date__gte=cutoff_date) | Q(to_date__gte=cutoff_date)
        ).select_related('user', 'user__branch', 'user__organization', 'plan').prefetch_related('photos', 'timings')

        sales_serializer = SalesDailyActivitySerializer()
        for act in sales_qs:
            try:
                act_violations = sales_serializer.get_violations(act)
                if act_violations:
                    sales_notifs += notify_sales_activity_violations(act, violations=act_violations)
            except Exception as se:
                logger.error(f"[notify_pending_employee_violations] Sales activity {act.id} failed: {se}")

        if attendance_notifs or sales_notifs:
            logger.info(
                f"[notify_pending_employee_violations] Created {attendance_notifs} attendance "
                f"and {sales_notifs} sales violation notifications."
            )
        return {
            'attendance_notifications': attendance_notifs,
            'sales_notifications': sales_notifs,
        }
    except Exception as exc:
        logger.error(f"notify_pending_employee_violations error: {exc}", exc_info=True)
        return {'error': str(exc)}


# ═══════════════════════════════════════════════════════════════════════════════
# 5. check_violation_threshold  (v3: actually updates qr_blocked on StudentProfile)
# ═══════════════════════════════════════════════════════════════════════════════

def check_violation_threshold(student_id):
    """
    Called after any ViolationRecord is created or resolved.
    If unresolved violations >= 3 → block QR + alert admin.
    Else → re-enable QR if it was blocked.
    """
    from .models import AlertLog
    from .utils import get_active_violations_count, should_block_qr

    count = get_active_violations_count(student_id)

    try:
        from django.apps import apps
        SP = apps.get_model('students', 'Student')
    except Exception:
        SP = None

    if should_block_qr(student_id):
        # Block QR due to fees
        if SP:
            SP.objects.filter(id=student_id).update(qr_blocked=True)
    else:
        # Re-enable QR if was blocked
        if SP:
            SP.objects.filter(id=student_id).update(qr_blocked=False)

    return f"Violations for {student_id}: {count}"


# ═══════════════════════════════════════════════════════════════════════════════
# 6. send_low_attendance_alerts  (weekly periodic or on-demand)
# ═══════════════════════════════════════════════════════════════════════════════

def send_low_attendance_alerts(branch_id, threshold=75.0):
    """
    Periodic task (weekly or on-demand).
    Computes attendance % for each active student and creates alerts.
    """
    from .models import AlertLog
    from .utils import compute_attendance_percentage
    from .notifications import notify_student_low_attendance

    try:
        from django.apps import apps
        SP = apps.get_model('students', 'Student')
        students = SP.objects.filter(branch_id=branch_id)
        if hasattr(SP, 'is_active'):
            students = students.filter(is_active=True)
    except Exception as e:
        logger.error(f"Cannot load Student model: {e}")
        return "Student model unavailable"

    alerts = 0
    for s in students:
        present, total, pct = compute_attendance_percentage(s.id)
        if total == 0:
            continue
        if pct < threshold:
            if AlertLog.objects.filter(
                student=s, alert_type='low_attendance',
                sent_at__date=timezone.now().date(),
            ).exists():
                continue
            AlertLog.objects.create(
                student=s, alert_type='low_attendance',
                message=f'Weekly alert: {pct}% attendance below {threshold}% threshold.',
                threshold=threshold, current_pct=pct,
                notified_parent=True,
            )
            try:
                notify_student_low_attendance(s, pct, threshold)
            except Exception as ne:
                logger.warning(f"Low attendance notification failed for {s.id}: {ne}")
            alerts += 1

    logger.info(f"Low attendance alerts: {alerts} for branch {branch_id}")
    return f"{alerts} alerts created"


# ═══════════════════════════════════════════════════════════════════════════════
# 7. auto_mark_student_absentees  (every 10 minutes)
#    For every TimetableSlot that started 30+ minutes ago today,
#    auto-creates an AttendanceRecord(status='absent') for any enrolled
#    student who has NO record yet for that slot.
#    This fills the gap where a student never scans at all.
#    Records created here are updated (not overwritten) by evaluate_daily_slots_attendance()
#    if the student scans later (via get_or_create in that function).
# ═══════════════════════════════════════════════════════════════════════════════

def auto_mark_student_absentees():
    """
    Periodic task (every 10 minutes).
    For each TimetableSlot that started 30+ minutes ago today,
    auto-fills 'absent' AttendanceRecords for any enrolled student
    who hasn't checked in yet.

    Rules:
    - Only processes slots whose start_time was 30+ minutes ago.
    - Skips students who already have ANY AttendanceRecord for that slot today.
    - Skips students on approved leave today.
    - Does NOT modify any existing records.
    """
    import datetime
    from django.utils import timezone
    from .models import AttendanceRecord

    now = timezone.localtime(timezone.now())
    today = now.date()
    day_of_week = today.weekday()  # Monday=0, Sunday=6

    # Cutoff: only slots that started 30+ minutes ago
    cutoff_dt = now - datetime.timedelta(minutes=30)
    cutoff_time = cutoff_dt.time()

    logger.info(f"[auto_mark_absentees] Running for {today}, DOW={day_of_week}, cutoff={cutoff_time}")

    try:
        from batches.models import TimetableSlot, BatchStudent
        from students.models import Student
        from leave.models import StudentLeaveApplication

        # Get ALL past slots for today from ALL active batches (no branch filter).
        # Branch is derived from each slot's batch to avoid skipping batches with branch=NULL.
        past_slots = TimetableSlot.objects.filter(
            Q(day_of_week=day_of_week) | Q(session_date=today),
            batch__is_active=True,
            start_time__lte=cutoff_time,
            start_time__isnull=False,
        ).select_related('batch', 'batch__branch', 'subject')

        total_slots = past_slots.count()
        logger.info(f"[auto_mark_absentees] Found {total_slots} past slots to process.")

        if not past_slots.exists():
            return f"auto_mark_student_absentees: no past slots for {today}"

        # Build set of students on approved leave today (global — branch-independent)
        leave_student_ids = set(
            StudentLeaveApplication.objects.filter(
                from_date__lte=today,
                to_date__gte=today,
                status='approved',
            ).values_list('student_id', flat=True)
        )

        from leave.models import PublicHoliday
        today_holidays = list(PublicHoliday.objects.filter(date=today))

        total_marked = 0

        for slot in past_slots:
            batch = slot.batch
            if not batch:
                continue

            batch_branch = getattr(batch, 'branch', None)
            batch_branch_id = batch_branch.id if batch_branch else None
            batch_org_id = getattr(batch_branch, 'organization_id', None)

            # Skip slot if today is a public holiday for this branch / organization
            if today_holidays:
                is_holiday_slot = any(
                    (h.branch_id == batch_branch_id if h.branch_id else True) and
                    (h.organization_id == batch_org_id if h.organization_id else True)
                    for h in today_holidays
                )
                if is_holiday_slot:
                    continue

            # Collect enrolled student IDs for this batch
            enrolled_student_ids = set(
                BatchStudent.objects.filter(
                    batch=batch
                ).values_list('student_id', flat=True)
            )

            # Also include students whose primary batch FK matches
            primary_batch_students = set(
                Student.objects.filter(
                    batch=batch,
                    is_active=True,
                ).values_list('id', flat=True)
            )
            enrolled_student_ids |= primary_batch_students

            if not enrolled_student_ids:
                continue

            # Find students who already have a record for this slot today
            already_recorded_ids = set(
                AttendanceRecord.objects.filter(
                    date=today,
                    timetable_slot=slot,
                    student_id__in=enrolled_student_ids,
                ).values_list('student_id', flat=True)
            )

            # Students to mark absent = enrolled - already recorded - on leave
            to_mark_absent = enrolled_student_ids - already_recorded_ids - leave_student_ids

            if not to_mark_absent:
                continue

            new_absent_ids = to_mark_absent

            # Resolve branch — prefer batch.branch, else student's branch
            batch_branch = getattr(batch, 'branch', None)
            batch_branch_id = batch_branch.id if batch_branch else None

            # Batch-create absent records
            records_to_create = []
            for student_id in new_absent_ids:
                # Try to get branch from student if batch has no branch
                branch_id = batch_branch_id
                if not branch_id:
                    try:
                        branch_id = Student.objects.filter(id=student_id).values_list('branch_id', flat=True).first()
                    except Exception:
                        pass

                records_to_create.append(
                    AttendanceRecord(
                        student_id=student_id,
                        date=today,
                        timetable_slot=slot,
                        batch=batch,
                        branch_id=branch_id,
                        status='absent',
                        checked_in_at=None,
                        checked_out_at=None,
                        marked_by=None,
                    )
                )

            if records_to_create:
                created = AttendanceRecord.objects.bulk_create(
                    records_to_create, ignore_conflicts=True
                )
                total_marked += len(created)
                logger.info(
                    f"[auto_mark_absentees] Slot {slot.id} "
                    f"({slot.start_time} batch={batch.batch_code}): "
                    f"auto-marked {len(created)} absent."
                )

            # ----- FACULTY AUTO-ABSENT LOGIC -----
            faculty_profile = getattr(slot, 'faculty', None)
            if faculty_profile and faculty_profile.user:
                faculty_user = faculty_profile.user
                from .utils import determine_employee_day_status
                faculty_status = determine_employee_day_status(faculty_user, today)
                
                if faculty_status == 'absent':
                    from .models import EmployeeAttendanceRecord
                    faculty_recorded = EmployeeAttendanceRecord.objects.filter(
                        user=faculty_user, date=today
                    ).exists()
                    
                    if not faculty_recorded:
                        EmployeeAttendanceRecord.objects.create(
                            user=faculty_user,
                            branch=faculty_profile.branch,
                            timetable_slot=slot,
                            date=today,
                            status='absent'
                        )
                        logger.info(f"[auto_mark_absentees] Faculty {faculty_user.id} auto-marked absent for slot {slot.id}")

        logger.info(f"[auto_mark_absentees] Done. Total auto-absent records created: {total_marked}")
        return f"auto_mark_student_absentees: {total_marked} absent records created for {today}"

    except Exception as exc:
        logger.error(f"[auto_mark_absentees] Error: {exc}", exc_info=True)
        return f"Error: {exc}"

