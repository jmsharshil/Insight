import calendar
import math
from datetime import date, datetime, timedelta

from django.db.models import Avg, Count, Q, F
from django.db.models.functions import ExtractHour, ExtractMinute

from .models import AttendanceRecord, ViolationRecord


def compute_attendance_percentage(student_id, month=None, batch_id=None):
    """
    Compute attendance percentage for a student.

    Returns (present_count, total_count, percentage: float).
    present_count = records where status in [present, late, half_day].
    total_count   = all records for the period (excluding on_leave).
    """
    qs = AttendanceRecord.objects.filter(student_id=student_id)

    if batch_id:
        qs = qs.filter(batch_id=batch_id)

    if month:
        try:
            year, mon = map(int, month.split('-'))
            qs = qs.filter(date__year=year, date__month=mon)
        except (ValueError, AttributeError):
            pass  # Ignore malformed month strings

    # Use distinct dates to correctly handle multiple sessions/check-ins per day
    # Exclude dates that are purely 'on_leave'
    total_qs = qs.exclude(status='on_leave')
    total_count = total_qs.values('date').distinct().count()

    present_count = total_qs.filter(
        status__in=['present', 'late', 'half_day']
    ).values('date').distinct().count()

    percentage = round((present_count / total_count) * 100, 2) if total_count > 0 else 0.0

    return present_count, total_count, percentage


def get_batch_attendance_sheet(batch_id=None, month=None, branch_id=None, is_topper=None):
    """
    Build an attendance pivot sheet for a batch (or all), supporting MULTIPLE
    records/sessions per student per date via timetable_slot.

    Returns:
        dict: {
            student_id (str): {
                'name': str,
                'roll_number': str,
                'branch_name': str,
                'batch_name': str,
                'dates': {
                    'YYYY-MM-DD': {                     # single session
                        'timetable_slot_id': str|None,
                        'slot_code': str|None,
                        'status': str,
                        'checked_in_at': str|None,
                        'checked_out_at': str|None,
                    },
                    OR
                    'YYYY-MM-DD': [                     # multiple sessions
                        { ... }, { ... }
                    ],
                    ...
                }
            },
            ...
        }
    """
    try:
        year, mon = map(int, month.split('-'))
    except (ValueError, AttributeError):
        return {}

    from students.models import Student

    student_qs = Student.objects.filter(is_active=True)
    if batch_id:
        student_qs = student_qs.filter(
            Q(batch_id=batch_id) | Q(batch_enrollments__batch_id=batch_id)
        ).distinct()
    if branch_id:
        student_qs = student_qs.filter(branch_id=branch_id)
    if is_topper is not None:
        student_qs = student_qs.filter(is_topper=is_topper)

    sheet = {}
    for st in student_qs:
        sid = str(st.id)
        sheet[sid] = {
            'name': f"{st.first_name} {st.surname}",
            'roll_number': st.roll_number or '',
            'branch_name': st.branch.name if st.branch else '',
            'batch_name': st.batch.name if st.batch else '',
            'is_topper': st.is_topper,
            'dates': {},
        }

    records = AttendanceRecord.objects.filter(
        date__year=year,
        date__month=mon,
    ).select_related(
        'student', 'student__user', 'student__branch', 'student__batch',
        'timetable_slot'
    )

    if batch_id:
        records = records.filter(
            Q(batch_id=batch_id) | Q(student__batch_id=batch_id) | Q(student__batch_enrollments__batch_id=batch_id)
        ).distinct()
    if branch_id:
        records = records.filter(student__branch_id=branch_id)
    if is_topper is not None:
        records = records.filter(student__is_topper=is_topper)

    records = records.order_by('student', 'date', 'checked_in_at')

    for record in records:
        sid = str(record.student_id)

        # If student isn't in sheet (e.g., inactive but has records, or we didn't filter strictly above)
        if sid not in sheet:
            try:
                student_name = record.student.user.name if hasattr(record.student, 'user') and record.student.user else str(record.student)
                roll_number = record.student.roll_number if hasattr(record.student, 'roll_number') else ''
                branch_name = record.student.branch.name if hasattr(record.student, 'branch') and record.student.branch else ''
                batch_name = record.student.batch.name if hasattr(record.student, 'batch') and record.student.batch else ''
            except Exception:
                student_name = str(record.student_id)
                roll_number = ''
                branch_name = ''
                batch_name = ''

            sheet[sid] = {
                'name': student_name,
                'roll_number': roll_number,
                'branch_name': branch_name,
                'batch_name': batch_name,
                'dates': {},
            }

        date_key = record.date.strftime('%Y-%m-%d')
        checked_in = record.checked_in_at.isoformat() if record.checked_in_at else None
        checked_out = record.checked_out_at.isoformat() if record.checked_out_at else None
        slot_id = str(record.timetable_slot_id) if record.timetable_slot_id else None
        slot_code = record.timetable_slot.slot_code if record.timetable_slot and hasattr(record.timetable_slot, 'slot_code') else None

        session_info = {
            'timetable_slot_id': slot_id,
            'slot_code': slot_code,
            'status': record.status,
            'checked_in_at': checked_in,
            'checked_out_at': checked_out,
        }

        # If multiple sessions on same day (now supported), combine them into a list.
        # Normalize legacy dicts (had 'session' key) to new structure for consistency.
        existing = sheet[sid]['dates'].get(date_key)
        if existing:
            if isinstance(existing, dict):
                # Convert previous single-entry dict (possibly legacy 'session' key)
                if 'session' in existing and 'timetable_slot_id' not in existing:
                    legacy_session = existing.pop('session', None)
                    existing['timetable_slot_id'] = legacy_session
                    existing['slot_code'] = None
                existing = [existing]
            existing.append(session_info)
            sheet[sid]['dates'][date_key] = existing
        else:
            sheet[sid]['dates'][date_key] = session_info

    return sheet


def resolve_qr_data(qr_data):
    """
    Accepts roll_number (str) or student UUID.
    Returns Student instance or None.
    """
    from uuid import UUID

    try:
        from students.models import Student
    except Exception:
        return None

    # Try UUID first
    try:
        UUID(str(qr_data))
        return Student.objects.filter(id=qr_data).first()
    except (ValueError, AttributeError):
        pass

    # Try roll_number
    return Student.objects.filter(roll_number=qr_data).first()


def get_active_violations_count(student_id):
    """
    Returns count of unresolved ViolationRecord rows for a student.
    """
    return ViolationRecord.objects.filter(
        student_id=student_id,
        is_resolved=False,
    ).count()


def should_block_qr(student_id):
    """Returns True if QR/attendance check-in should be blocked (violations or overdue fees)."""
    return get_qr_block_reason(student_id) is not None


def get_qr_block_reason(student_id):
    """
    Returns reason string ('overdue_fees') or None if not blocked.
    Used by QRScanView to give specific user messages.
    """
    # Check for fee overdue (>15 days past installment due_date)
    try:
        from fees.utils import has_overdue_installment
        if has_overdue_installment(student_id):
            return 'overdue_fees'
    except Exception:
        # Graceful fallback (fees app unavailable)
        pass

    return None


def get_all_dates_in_month(month_str):
    """
    Return a list of date strings for every day in the given month.

    Args:
        month_str: 'YYYY-MM'

    Returns:
        list[str]: ['2026-01-01', '2026-01-02', ...]
    """
    try:
        year, mon = map(int, month_str.split('-'))
        _, num_days = calendar.monthrange(year, mon)
        return [
            date(year, mon, day).strftime('%Y-%m-%d')
            for day in range(1, num_days + 1)
        ]
    except (ValueError, AttributeError):
        return []


def compute_avg_times(student_id, month=None, batch_id=None):
    """
    Compute average check-in and check-out times for a student.

    Returns:
        tuple: (avg_checkin_time: str|None, avg_checkout_time: str|None)
               Times formatted as 'HH:MM' or None if no data.
    """
    qs = AttendanceRecord.objects.filter(student_id=student_id)

    if batch_id:
        qs = qs.filter(batch_id=batch_id)
    if month:
        try:
            year, mon = map(int, month.split('-'))
            qs = qs.filter(date__year=year, date__month=mon)
        except (ValueError, AttributeError):
            pass

    # Average check-in time
    checkin_qs = qs.filter(checked_in_at__isnull=False).annotate(
        hour=ExtractHour('checked_in_at'),
        minute=ExtractMinute('checked_in_at'),
    ).aggregate(
        avg_hour=Avg('hour'),
        avg_minute=Avg('minute'),
    )

    avg_checkin = None
    if checkin_qs['avg_hour'] is not None:
        h = int(round(checkin_qs['avg_hour']))
        m = int(round(checkin_qs['avg_minute'] or 0))
        avg_checkin = f"{h:02d}:{m:02d}"

    # Average check-out time
    checkout_qs = qs.filter(checked_out_at__isnull=False).annotate(
        hour=ExtractHour('checked_out_at'),
        minute=ExtractMinute('checked_out_at'),
    ).aggregate(
        avg_hour=Avg('hour'),
        avg_minute=Avg('minute'),
    )

    avg_checkout = None
    if checkout_qs['avg_hour'] is not None:
        h = int(round(checkout_qs['avg_hour']))
        m = int(round(checkout_qs['avg_minute'] or 0))
        avg_checkout = f"{h:02d}:{m:02d}"

    return avg_checkin, avg_checkout


def get_violations_breakdown(student_id):
    """
    FRD §4.4.3: Return count per violation type for unresolved violations.
    Returns dict: { violation_type: count }
    """
    from django.db.models import Count
    rows = ViolationRecord.objects.filter(
        student_id=student_id, is_resolved=False,
    ).values('violation_type').annotate(count=Count('id'))

    # Initialize all types to 0
    breakdown = {
        'missing_checkout': 0,
        'no_show': 0,
        'late_entry': 0,
        'missing_checkin_scan': 0,
        'unauthorised_absence': 0,
        'repeated_delay': 0,
    }
    for row in rows:
        breakdown[row['violation_type']] = row['count']
    return breakdown


def haversine_distance(lat1, lon1, lat2, lon2):
    """
    Calculate the great circle distance between two points 
    on the earth (specified in decimal degrees) in meters.
    """
    # convert decimal degrees to radians 
    lon1, lat1, lon2, lat2 = map(math.radians, [lon1, lat1, lon2, lat2])

    # haversine formula 
    dlon = lon2 - lon1 
    dlat = lat2 - lat1 
    a = math.sin(dlat/2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon/2)**2
    c = 2 * math.asin(math.sqrt(a)) 
    r = 6371 # Radius of earth in kilometers
    return c * r * 1000 # Convert to meters


# E3 ── Location & timing validation ────────────────────────────────────────────

def haversine_distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Pure-Python haversine formula. Returns distance in metres.
    Uses R = 6,371,000 m (mean Earth radius).
    """
    R = 6_371_000  # metres
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = (math.sin(dphi / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2)
    c = 2 * math.asin(math.sqrt(a))
    return R * c


def get_attendance_buffer_minutes(timetable_slot, scan_time, is_first_class_of_day=False):
    """Return the allowed grace window in minutes for a check-in scan."""
    if is_first_class_of_day:
        return 15
    return 5


def get_attendance_entry_status(timetable_slot, scan_time, is_first_class_of_day=False):
    """Return 'on_time' or 'late_entry' based on the configured grace buffer."""
    if timetable_slot is None:
        return 'on_time'

    start_time = getattr(timetable_slot, 'start_time', None)
    if start_time is None:
        return 'on_time'

    buffer_minutes = get_attendance_buffer_minutes(timetable_slot, scan_time, is_first_class_of_day=is_first_class_of_day)
    scan_dt = scan_time
    if hasattr(scan_dt, 'date'):
        scan_dt = datetime.combine(scan_dt.date(), scan_dt.time())

    slot_dt = datetime.combine(scan_dt.date(), start_time)
    if scan_dt <= slot_dt + timedelta(minutes=buffer_minutes):
        return 'on_time'
    return 'late_entry'


def validate_qr_scan(scan_lat, scan_lng, branch, timetable_slot, scan_time) -> dict:
    """
    Validate a QR scan against branch location and timetable slot window.

    Args:
        scan_lat:      float | None  — student device latitude
        scan_lng:      float | None  — student device longitude
        branch:        branch.Branch instance (must have latitude/longitude/allowed_radius_meters)
        timetable_slot: batches.TimetableSlot | None
        scan_time:     datetime (timezone-aware recommended)

    Returns:
        dict with keys:
            'location_verified': bool | None  (None if coordinates missing)
            'time_verified':     bool | None  (None if slot missing)
            'reason':            str

    Never raises — always returns a dict.
    """
    from datetime import datetime, timedelta
    import pytz

    reasons = []
    location_verified = None
    time_verified = None

    # ─ Location check ─────────────────────────────────────────────────
    if scan_lat is not None and scan_lng is not None:
        branch_lat = branch.latitude
        branch_lng = branch.longitude
        if branch_lat is not None and branch_lng is not None:
            try:
                distance = haversine_distance_meters(
                    float(scan_lat), float(scan_lng),
                    float(branch_lat), float(branch_lng),
                )
                radius = branch.allowed_radius_meters or 20
                if distance <= radius:
                    location_verified = True
                    reasons.append(f"Within {int(distance)}m of branch (radius={radius}m).")
                else:
                    location_verified = False
                    reasons.append(
                        f"Outside radius: {int(distance)}m away (allowed={radius}m)."
                    )
            except Exception as exc:
                reasons.append(f"Location check error: {exc}")
        else:
            reasons.append("Branch has no coordinates configured.")
    else:
        reasons.append("No GPS coordinates provided.")

    # ─ Time check ───────────────────────────────────────────────────
    if timetable_slot is not None:
        try:
            slot_start = timetable_slot.start_time
            slot_end   = timetable_slot.end_time
            if slot_start is not None and slot_end is not None:
                BUFFER = timedelta(minutes=45)

                # Combine scan_time date with slot times
                scan_date = scan_time.date()
                tz = getattr(scan_time, 'tzinfo', None)

                def _combine(t):
                    """Combine date + time(naive), then apply tz if needed."""
                    dt = datetime.combine(scan_date, t)
                    if tz is not None:
                        try:
                            dt = dt.replace(tzinfo=tz)
                        except Exception:
                            pass
                    return dt

                window_start = _combine(slot_start) - timedelta(minutes=15)
                window_end   = _combine(slot_end) + BUFFER

                # Make scan_time offset-naive for comparison if needed
                cmp_scan = scan_time
                if tz is None and hasattr(cmp_scan, 'replace'):
                    cmp_scan = cmp_scan.replace(tzinfo=None)

                if window_start <= cmp_scan <= window_end:
                    time_verified = True
                    reasons.append(
                        f"Scan within window ({slot_start}⊢10min – {slot_end}+10min)."
                    )
                else:
                    time_verified = False
                    reasons.append(
                        f"Outside slot window: scan={scan_time}, "
                        f"window=[{window_start}, {window_end}]."
                    )
            else:
                reasons.append("Slot has no start/end time.")
        except Exception as exc:
            reasons.append(f"Time check error: {exc}")
    else:
        reasons.append("No timetable slot provided.")

    return {
        'location_verified': location_verified,
        'time_verified':     time_verified,
        'reason':            ' | '.join(reasons),
    }


def get_next_session_details(student, current_slot=None):
    """
    Returns details of the student's next scheduled class/session.
    Used when a student attempts a second check-in for the same timeslot.
    """
    from django.utils import timezone
    from batches.models import TimetableSlot, BatchStudent

    now = timezone.localtime()
    dow = now.weekday()
    current_time = now.time()

    # Get student's enrolled batches
    batch_ids = list(
        BatchStudent.objects.filter(
            student=student,
            batch__is_active=True
        ).values_list('batch_id', flat=True)
    )
    if not batch_ids:
        return {'message': 'No scheduled sessions found.'}

    # Look for next slot today (after current slot/time)
    next_slots_qs = TimetableSlot.objects.filter(
        Q(day_of_week=dow) | Q(session_date=now.date()),
        batch_id__in=batch_ids,
    )
    if current_slot and hasattr(current_slot, 'end_time') and current_slot.end_time:
        next_slots_qs = next_slots_qs.filter(start_time__gt=current_slot.end_time)
    else:
        next_slots_qs = next_slots_qs.filter(start_time__gt=current_time)

    next_slot = next_slots_qs.order_by('start_time').first()
    if next_slot:
        subject_name = getattr(next_slot.subject, 'name', 'Class') if next_slot.subject else 'Class'
        session_type = next_slot.session_type
        if hasattr(next_slot, 'get_session_type_display'):
            display = next_slot.get_session_type_display()
            if display and display != session_type:
                session_type = display
        return {
            'next_session': f"{subject_name} ({session_type})",
            'slot_code': next_slot.slot_code,
            'start_time': next_slot.start_time.strftime('%I:%M %p'),
            'day': 'today',
        }

    # Tomorrow's first slot
    tomorrow_dow = (dow % 7) + 1
    tomorrow = now.date() + timedelta(days=1)
    tomorrow_slot = TimetableSlot.objects.filter(
        Q(day_of_week=tomorrow_dow) | Q(session_date=tomorrow),
        batch_id__in=batch_ids,
    ).order_by('start_time').first()
    if tomorrow_slot:
        subject_name = getattr(tomorrow_slot.subject, 'name', 'Class') if tomorrow_slot.subject else 'Class'
        session_type = tomorrow_slot.session_type
        if hasattr(tomorrow_slot, 'get_session_type_display'):
            display = tomorrow_slot.get_session_type_display()
            if display and display != session_type:
                session_type = display
        return {
            'next_session': f"{subject_name} ({session_type})",
            'slot_code': tomorrow_slot.slot_code,
            'start_time': tomorrow_slot.start_time.strftime('%I:%M %p'),
            'day': 'tomorrow',
        }

    return {'message': 'No upcoming sessions scheduled.'}


def get_active_timetable_slot_for_scan(student, slot_id=None):
    """
    If `slot_id` (timetable_slot UUID) is passed via the QR scan API, return
    that TimetableSlot *directly* (no time-based query across all enrolled
    batches/slots). This fulfills the optimization request.

    Otherwise falls back to original auto-detection (current time window,
    day_of_week, unattended slots first, primary batch fallback).

    Returns (timetable_slot: TimetableSlot|None, batch: Batch|None)
    """
    from batches.models import TimetableSlot, Batch, BatchStudent
    from django.utils import timezone
    from .models import AttendanceRecord

    now = timezone.localtime()

    if slot_id is not None:
        try:
            slot = TimetableSlot.objects.select_related('batch', 'subject').get(id=slot_id)
            return slot, getattr(slot, 'batch', None)
        except (TimetableSlot.DoesNotExist, ValueError, TypeError, AttributeError):
            # Graceful fallback to auto-detect if bad slot_id
            pass

    # ── Original time-based search (only reached if no valid slot_id) ──
    current_dow = now.weekday()
    current_time = now.time()
    enrolled_batch_ids = list(
        BatchStudent.objects.filter(
            student=student,
            batch__is_active=True
        ).values_list('batch_id', flat=True)
    )
    primary_batch_id = getattr(student, 'current_batch_id', None) or getattr(student, 'batch_id', None)
    if primary_batch_id and primary_batch_id not in enrolled_batch_ids:
        enrolled_batch_ids.append(primary_batch_id)

    buffered_time = (now + timedelta(minutes=15)).time()

    matching_slots = TimetableSlot.objects.filter(
        Q(day_of_week=current_dow) | Q(session_date=now.date()),
        batch_id__in=enrolled_batch_ids,
        start_time__lte=buffered_time,
        end_time__gte=current_time
    ).select_related('batch', 'subject').order_by('start_time')

    attended_slot_ids = set(
        AttendanceRecord.objects.filter(
            student=student, date=now.date(), timetable_slot__isnull=False
        ).values_list('timetable_slot_id', flat=True)
    )

    active_slot = None
    for slot in matching_slots:
        if slot.id not in attended_slot_ids:
            active_slot = slot
            break

    if not active_slot and matching_slots.exists():
        active_slot = matching_slots.last()

    batch = None
    if active_slot and getattr(active_slot, 'batch', None):
        batch = active_slot.batch
    else:
        if primary_batch_id:
            batch = Batch.objects.filter(id=primary_batch_id).first()
        if not batch and enrolled_batch_ids:
            batch = Batch.objects.filter(id=enrolled_batch_ids[0]).first()

    return active_slot, batch


def evaluate_daily_slots_attendance(
    student, date_obj, check_in_time, check_out_time,
    marked_by=None, branch_id=None,
    latitude=None, longitude=None, location_verified=False,
):
    """
    Session-wise attendance evaluator.

    Creates or updates one AttendanceRecord per TimetableSlot scheduled for the
    student on `date_obj`.  The student's check-in / check-out window determines
    which sessions are present, absent, or pending checkout.

    ── At CHECK-IN (check_out_time is None) ──────────────────────────────────
    • Slots whose end_time <= check_in_time  →  absent   (already over)
    • Slots whose start_time is within 30-min tolerance of check_in_time,
      or start after check_in_time  →  checkout_pending  (student is here)
    • Location is stored on every checkout_pending record.

    ── At CHECK-OUT (check_out_time is provided) ─────────────────────────────
    • Slots whose end_time <= check_in_time  →  absent   (ended before arrival)
    • Slots whose start_time >= check_out_time  →  absent (start after departure)
    • Slots overlapping [check_in, check_out] window  →  present
    • Location is stored on every present record.

    Unique key: student + date + timetable_slot  (via get_or_create).
    """
    from batches.models import TimetableSlot, BatchStudent, Batch
    from .models import AttendanceRecord
    from django.utils import timezone
    import datetime as dt_mod

    # ── Enrolled batches ────────────────────────────────────────────────────
    enrolled_batch_ids = list(
        BatchStudent.objects.filter(
            student=student,
            batch__is_active=True,
        ).values_list('batch_id', flat=True)
    )
    primary_batch_id = (
        getattr(student, 'current_batch_id', None)
        or getattr(student, 'batch_id', None)
    )
    if primary_batch_id and primary_batch_id not in enrolled_batch_ids:
        enrolled_batch_ids.append(primary_batch_id)

    day_of_week = date_obj.weekday()  # Monday=0 … Sunday=6

    # ── All scheduled slots for the day ─────────────────────────────────────
    daily_slots = TimetableSlot.objects.filter(
        Q(day_of_week=day_of_week) | Q(session_date=date_obj),
        batch_id__in=enrolled_batch_ids,
    ).order_by('start_time')

    current_tz = timezone.get_current_timezone()
    created_or_updated = []

    for slot in daily_slots:
        if not slot.start_time or not slot.end_time:
            continue  # skip malformed slots

        slot_start_dt = timezone.make_aware(
            dt_mod.datetime.combine(date_obj, slot.start_time), current_tz,
        )
        slot_end_dt = timezone.make_aware(
            dt_mod.datetime.combine(date_obj, slot.end_time), current_tz,
        )

        # 30-minute tolerance for late check-in / early check-out
        allowed_checkin_limit = slot_start_dt + dt_mod.timedelta(minutes=30)

        if check_out_time and slot_start_dt >= check_out_time:
            # A slot that has not started by checkout must be evaluated later,
            # not marked absent as a side effect of leaving early.
            AttendanceRecord.objects.filter(
                student=student,
                date=date_obj,
                timetable_slot=slot,
                status='checkout_pending',
                checked_out_at__isnull=True,
            ).delete()
            continue

        # ── Determine status ────────────────────────────────────────────────
        if check_out_time:  # ← CHECK-OUT path (final evaluation)
            if slot_end_dt <= check_in_time:
                # Session ended before the student arrived
                att_status = 'absent'
            else:
                # Session overlaps the student's attendance window
                # Apply 30-min late-entry tolerance
                if check_in_time <= allowed_checkin_limit:
                    att_status = 'present'
                else:
                    att_status = 'absent'
        else:  # ← CHECK-IN path (no checkout yet)
            if slot_end_dt <= check_in_time:
                # Session already finished before check-in
                att_status = 'absent'
            else:
                # Session is ongoing or upcoming — student is checked in
                if check_in_time <= allowed_checkin_limit:
                    att_status = 'checkout_pending'
                else:
                    # Late beyond tolerance for this specific slot
                    if slot_start_dt >= check_in_time:
                        # Slot hasn't started yet; student arrived in time
                        att_status = 'checkout_pending'
                    else:
                        att_status = 'absent'

        # ── Resolve batch_id ────────────────────────────────────────────────
        b_id = slot.batch_id or primary_batch_id

        # ── Location: store on present / checkout_pending records ───────────
        rec_lat = latitude if att_status in ('present', 'checkout_pending') else None
        rec_lng = longitude if att_status in ('present', 'checkout_pending') else None
        rec_loc_verified = location_verified if att_status in ('present', 'checkout_pending') else False

        # ── Upsert attendance record (student + date + slot = unique) ───────
        record, created = AttendanceRecord.objects.get_or_create(
            student=student,
            date=date_obj,
            timetable_slot=slot,
            defaults={
                'batch_id': b_id,
                'branch_id': branch_id or getattr(student, 'branch_id', None),
                'status': att_status,
                'checked_in_at': check_in_time,
                'checked_out_at': check_out_time,
                'marked_by': marked_by,
                'latitude': rec_lat,
                'longitude': rec_lng,
                'location_verified': rec_loc_verified,
            },
        )

        if not created:
            # Protect already 'present' sessions from being overwritten to 'absent'
            # by subsequent disjoint check-ins.
            if record.status == 'present' and att_status == 'absent':
                continue

            record.status = att_status
            record.checked_in_at = check_in_time
            record.checked_out_at = check_out_time
            record.latitude = rec_lat
            record.longitude = rec_lng
            record.location_verified = rec_loc_verified
            if marked_by:
                record.marked_by = marked_by
            record.save(update_fields=[
                'status', 'checked_in_at', 'checked_out_at',
                'marked_by', 'latitude', 'longitude', 'location_verified',
            ])

        created_or_updated.append(record)

    return created_or_updated


def apply_half_day_rule(record, user, checkout_time=None):
    """
    Evaluates attendance status upon checkout:
      - If user applied for a half-day leave for this date (morning or afternoon session):
          * If check-in to check-out working hours is less than 5 hours:
              it is NOT considered as half day, it should be marked as 'absent' for that day.
          * If working hours is 5 hours or more:
              it is considered as 'half_day'.
      - Otherwise (no half-day leave applied):
          * If hours worked is less than 5 hours: mark as 'absent'.
          * If worked is 5 hours or more, but employee checks out >= 1 hour before their
            required working_hours (shortfall >= 1 hour): mark as 'half_day'.
          * Otherwise: remains as 'present' (full day worked).
    Returns a message to append to the checkout response.
    """
    from decimal import Decimal
    from auth_user.utils import calculate_working_hours

    checkout_time = checkout_time or record.checked_out_at
    if not record.checked_in_at or not checkout_time:
        return ''

    # Class-specific faculty slot sessions are exempt from general 5h/daily shift rules
    if getattr(record, 'timetable_slot', None):
        return ''

    target_date = getattr(record, 'date', None) or checkout_time.date()

    # If employee attended work on their off day (Sunday / week-off / holiday),
    # their attendance is voluntary / overtime: keep as 'present' and never mark 'absent'!
    is_off_day = (
        (hasattr(user, 'is_day_off') and user.is_day_off(target_date)) or
        (target_date and target_date.weekday() == 6)
    )
    if is_off_day:
        record.status = 'present'
        record.save(update_fields=['status'])
        return f" You attended work on your week off ({target_date.strftime('%A')}), marked as present."

    if hasattr(user, 'get_working_hours_for_date') and target_date:
        required = user.get_working_hours_for_date(target_date)
    else:
        required = Decimal(str(getattr(user, 'working_hours', 0) or 0))

    if required <= 0:
        if hasattr(user, 'get_shift_timings_for_date') and target_date:
            st, et = user.get_shift_timings_for_date(target_date)
        else:
            st, et = getattr(user, 'work_start_time', None), getattr(user, 'work_end_time', None)
        required = calculate_working_hours(st, et)

    if required <= 0:
        required = Decimal('9.00')

    worked = Decimal(str((checkout_time - record.checked_in_at).total_seconds())) / Decimal(3600)

    # Accumulate any other completed records for this user on the same date
    try:
        from attendance.models import EmployeeAttendanceRecord
        other_records = EmployeeAttendanceRecord.objects.filter(
            user=user, date=target_date, checked_in_at__isnull=False, checked_out_at__isnull=False
        ).exclude(id=record.id)
        for other in other_records:
            worked += Decimal(str((other.checked_out_at - other.checked_in_at).total_seconds())) / Decimal(3600)
    except Exception:
        pass

    # Check if user applied for half-day leave for target_date
    half_day_leave = getattr(user, 'active_half_day_leave', None)
    if half_day_leave is None:
        try:
            from leave.models import LeaveApplication
            if hasattr(user, 'id') or hasattr(user, '_meta'):
                half_day_leave = LeaveApplication.objects.filter(
                    applied_by=user,
                    from_date__lte=target_date,
                    to_date__gte=target_date,
                    is_half_day=True,
                    status__in=['approved', 'approval_pending'],
                ).first()
        except Exception:
            half_day_leave = None

    if half_day_leave:
        session_name = getattr(half_day_leave, 'half_day_session', '') or ''
        if session_name == 'morning':
            session_display = 'Morning'
        elif session_name == 'afternoon':
            session_display = 'Afternoon'
        else:
            session_display = getattr(half_day_leave, 'get_half_day_session_display', lambda: '')() or 'Half Day'

        session_str = f" ({session_display} session)" if session_display else ""

        # If working hour on check in check out is less than 5 hours -> absent
        if worked < Decimal('5'):
            record.status = 'absent'
            record.save(update_fields=['status'])
            return (
                f" You applied for half day leave{session_str} and worked {worked.quantize(Decimal('0.01'))} hours today, "
                f"which is less than 5 hours, so this day is considered as absent."
            )

        # Working hour is 5 hours or more -> consider as half day
        record.status = 'half_day'
        record.save(update_fields=['status'])
        return (
            f" You worked {worked.quantize(Decimal('0.01'))} hours today with half day leave{session_str}, "
            f"so this day is considered as a half day."
        )

    # Standard rules when no half-day leave was applied:
    # 1. Less than 5 hours -> Absent
    if worked < Decimal('5'):
        record.status = 'absent'
        record.save(update_fields=['status'])
        return (
            f" You worked {worked.quantize(Decimal('0.01'))} hours today, which is less than 5 hours, "
            f"so this day is considered as absent."
        )

    # 2. 5 hours or more, but shortfall >= 1 hour from required working hours -> Half Day
    shortfall = required - worked
    if shortfall >= Decimal('1'):
        record.status = 'half_day'
        record.save(update_fields=['status'])
        return (
            f" You checked out {shortfall.quantize(Decimal('0.01'))} hours before your required "
            f"{required.quantize(Decimal('0.01'))} working hours, so this day is considered as a half day."
        )
    return ''


# ═══════════════════════════════════════════════════════════════════════════════
# Employee Attendance Status & Working Day Helpers
# ═══════════════════════════════════════════════════════════════════════════════

LEAVE_STATUS_CHOICES = [
    'on_leave', 'paid_leave', 'sick_leave', 'casual_leave', 'sandwich_leave',
    'paid', 'sick', 'casual', 'sandwich'
]
OFF_DAY_STATUS_CHOICES = [
    'holiday', 'public_holiday', 'week_off', 'week_of'
]
NON_WORKING_STATUS_CHOICES = LEAVE_STATUS_CHOICES + OFF_DAY_STATUS_CHOICES


def get_leave_type_status(leave_type):
    """
    Normalizes a leave type string into an EmployeeAttendanceRecord status string.
    e.g. 'sick' -> 'sick_leave', 'paid' -> 'paid_leave', 'casual' -> 'casual_leave',
    'sandwich' -> 'sandwich_leave'
    """
    if not leave_type:
        return 'on_leave'
    lt = str(leave_type).strip().lower()
    mapping = {
        'sick': 'sick_leave',
        'paid': 'paid_leave',
        'casual': 'casual_leave',
        'sandwich': 'sandwich_leave',
        'sick_leave': 'sick_leave',
        'paid_leave': 'paid_leave',
        'casual_leave': 'casual_leave',
        'sandwich_leave': 'sandwich_leave',
    }
    return mapping.get(lt, f"{lt}_leave" if not lt.endswith('_leave') else lt)


def determine_employee_day_status(user, target_date):
    """
    Determines what an employee's non-present attendance status should be for target_date:
    1. If date is a PublicHoliday (for user's org or branch) -> 'public_holiday'
    2. If user has an approved LeaveApplication for date -> leave type status ('sick_leave', 'paid_leave', 'casual_leave', etc.)
    3. If Sunday (weekday 6) -> 'week_off' (per user requirement: instead of sunday it arrive week_off also for the sunday)
    4. If Saturday (weekday 5) and user.is_day_off(date) is True -> 'week_off'
    5. If any other day is user's off day (user.is_day_off(date) is True) -> 'week_off'
    6. Otherwise -> 'absent'
    """
    from datetime import date, datetime
    from django.db.models import Q
    if isinstance(target_date, datetime):
        target_date = target_date.date()

    # 1. Check Public Holiday
    try:
        from leave.models import PublicHoliday
        h_filter = Q(date=target_date)
        user_branch = getattr(user, 'branch', None)
        user_org = getattr(user, 'organization', None)
        if user_branch or user_org:
            h_filter &= (
                Q(branch=user_branch) |
                Q(organization=user_org) |
                Q(branch__isnull=True, organization__isnull=True)
            )
        if PublicHoliday.objects.filter(h_filter).exists():
            return 'public_holiday'
    except Exception:
        pass

    # 2. Check approved LeaveApplication
    try:
        from leave.models import LeaveApplication
        approved_leave = LeaveApplication.objects.filter(
            applied_by=user,
            from_date__lte=target_date,
            to_date__gte=target_date,
            status='approved',
        ).first()
        if approved_leave:
            return get_leave_type_status(approved_leave.leave_type)
    except Exception:
        pass

    # 3. Check Sunday (returns 'week_off' per user requirement)
    dow = target_date.weekday()
    if dow == 6:
        return 'week_off'

    # 4. Check Saturday / other off days
    if hasattr(user, 'is_day_off') and user.is_day_off(target_date):
        return 'week_off'

    # 5. Default is absent
    return 'absent'


def sync_stale_absent_records_for_user(user, target_date=None, date_from=None, date_to=None):
    """
    Finds existing 'absent' records for a user that fall on a Sunday, week off,
    public holiday, or approved leave, and updates their status accordingly.
    Also migrates any Sunday records with status 'holiday' to 'week_off'.
    """
    from attendance.models import EmployeeAttendanceRecord
    qs = EmployeeAttendanceRecord.objects.filter(user=user)
    if target_date:
        qs = qs.filter(date=target_date)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)

    updated_count = 0
    for rec in qs.filter(status='absent'):
        correct_status = determine_employee_day_status(user, rec.date)
        if correct_status != 'absent':
            rec.status = correct_status
            rec.save(update_fields=['status'])
            updated_count += 1

    for rec in qs.filter(status='holiday'):
        if rec.date.weekday() == 6 and determine_employee_day_status(user, rec.date) == 'week_off':
            rec.status = 'week_off'
            rec.save(update_fields=['status'])
            updated_count += 1

    return updated_count


def resolve_attendance_checkin_location(record):
    """
    Resolves check-in latitude, longitude, and location_verified for an EmployeeAttendanceRecord.
    1. Returns stored latitude / longitude if present.
    2. If checked_in_at is present but latitude is None:
       - Checks FacultyQRScanLog
       - Checks SalesAttendanceApproval
       - Checks SalesActivityPhoto (start_selfie)
       - Falls back to branch coordinates
    Returns (checkin_lat, checkin_lng, checkin_loc_verified) or (None, None, False).
    """
    checkin_lat = getattr(record, 'latitude', None)
    checkin_lng = getattr(record, 'longitude', None)
    checkin_loc_verified = getattr(record, 'location_verified', False)

    if checkin_lat is not None and checkin_lng is not None:
        return checkin_lat, checkin_lng, checkin_loc_verified

    if not record.checked_in_at:
        return None, None, False

    try:
        from faculty.models import FacultyQRScanLog
        f_in = FacultyQRScanLog.objects.filter(
            faculty__user_id=record.user_id,
            scan_type='check_in',
            scanned_at__date=record.date,
            latitude__isnull=False,
            longitude__isnull=False
        ).order_by('scanned_at').first()
        if f_in:
            return f_in.latitude, f_in.longitude, True
    except Exception:
        pass

    try:
        from leads.models import SalesAttendanceApproval
        appr = SalesAttendanceApproval.objects.filter(
            user_id=record.user_id,
            date=record.date,
            approval_type='check_in',
            latitude__isnull=False,
            longitude__isnull=False
        ).order_by('captured_at').first()
        if appr:
            return appr.latitude, appr.longitude, False
    except Exception:
        pass

    try:
        from leads.models import SalesActivityPhoto
        photo = SalesActivityPhoto.objects.filter(
            activity__user_id=record.user_id,
            captured_at__date=record.date,
            photo_type='start_selfie',
            latitude__isnull=False,
            longitude__isnull=False
        ).order_by('captured_at').first()
        if photo:
            return photo.latitude, photo.longitude, False
    except Exception:
        pass

    # Branch fallback
    branch_obj = getattr(record, 'branch', None)
    if not branch_obj and getattr(record, 'branch_id', None):
        try:
            from branch.models import Branch
            branch_obj = Branch.objects.filter(id=record.branch_id).first()
        except Exception:
            pass
    if not branch_obj and getattr(record, 'user', None):
        try:
            from attendance.views import get_user_branch_id
            from branch.models import Branch
            ubid = get_user_branch_id(record.user)
            if ubid:
                branch_obj = Branch.objects.filter(id=ubid).first()
        except Exception:
            pass
    if branch_obj and branch_obj.latitude is not None and branch_obj.longitude is not None:
        return branch_obj.latitude, branch_obj.longitude, True

    return None, None, False


def resolve_attendance_checkout_location(record):
    """
    Resolves checkout latitude, longitude, and location_verified for an EmployeeAttendanceRecord.
    1. Returns stored checkout_latitude / checkout_longitude if present.
    2. If checked_out_at is present but checkout_latitude is None (e.g. historical records):
       - Checks FacultyQRScanLog (scan_type='check_out')
       - Checks SalesAttendanceApproval (approval_type='check_out')
       - Checks SalesActivityPhoto (photo_type='end_selfie')
       - Falls back to resolved check-in coordinates (same premise / branch check-in)
       - Falls back to branch coordinates
    Returns (checkout_lat, checkout_lng, checkout_loc_verified) or (None, None, False).
    """
    checkout_lat = getattr(record, 'checkout_latitude', None)
    checkout_lng = getattr(record, 'checkout_longitude', None)
    checkout_loc_verified = getattr(record, 'checkout_location_verified', False)

    if checkout_lat is not None and checkout_lng is not None:
        return checkout_lat, checkout_lng, checkout_loc_verified

    # Only resolve checkout location if check-out actually occurred
    if not record.checked_out_at:
        return None, None, False

    # 1. FacultyQRScanLog
    try:
        from faculty.models import FacultyQRScanLog
        f_out = FacultyQRScanLog.objects.filter(
            Q(faculty__user_id=record.user_id) | Q(faculty__user=getattr(record, 'user', None)),
            scan_type='check_out',
            scanned_at__date=record.date,
            latitude__isnull=False,
            longitude__isnull=False
        ).order_by('-scanned_at').first()
        if f_out:
            return f_out.latitude, f_out.longitude, True
    except Exception:
        pass

    # 2. SalesAttendanceApproval
    try:
        from leads.models import SalesAttendanceApproval
        appr = SalesAttendanceApproval.objects.filter(
            user_id=record.user_id,
            date=record.date,
            approval_type='check_out',
            latitude__isnull=False,
            longitude__isnull=False
        ).order_by('-captured_at').first()
        if appr:
            return appr.latitude, appr.longitude, False
    except Exception:
        pass

    # 3. SalesActivityPhoto
    try:
        from leads.models import SalesActivityPhoto
        photo = SalesActivityPhoto.objects.filter(
            activity__user_id=record.user_id,
            captured_at__date=record.date,
            photo_type='end_selfie',
            latitude__isnull=False,
            longitude__isnull=False
        ).order_by('-captured_at').first()
        if photo:
            return photo.latitude, photo.longitude, False
    except Exception:
        pass

    # 4. Fallback to resolved check-in coordinates (same premise / branch check-in)
    checkin_lat, checkin_lng, checkin_loc_verified = resolve_attendance_checkin_location(record)
    if checkin_lat is not None and checkin_lng is not None:
        return checkin_lat, checkin_lng, checkin_loc_verified

    # 5. Fallback to branch coordinates
    branch_obj = getattr(record, 'branch', None)
    if not branch_obj and getattr(record, 'branch_id', None):
        try:
            from branch.models import Branch
            branch_obj = Branch.objects.filter(id=record.branch_id).first()
        except Exception:
            pass
    if not branch_obj and getattr(record, 'user', None):
        try:
            from attendance.views import get_user_branch_id
            from branch.models import Branch
            ubid = get_user_branch_id(record.user)
            if ubid:
                branch_obj = Branch.objects.filter(id=ubid).first()
        except Exception:
            pass
    if branch_obj and branch_obj.latitude is not None and branch_obj.longitude is not None:
        return branch_obj.latitude, branch_obj.longitude, True

    return None, None, False


def build_attendance_location_details(record):
    """
    Constructs the clean 'location_details' dictionary with 'check_in' and 'check_out' objects.
    Returns None if neither check_in nor check_out location exists.
    """
    checkin_lat, checkin_lng, checkin_verified = resolve_attendance_checkin_location(record)
    checkout_lat, checkout_lng, checkout_verified = resolve_attendance_checkout_location(record)

    has_in = checkin_lat is not None and checkin_lng is not None
    has_out = checkout_lat is not None and checkout_lng is not None

    if not has_in and not has_out:
        return None

    return {
        'check_in': {
            'latitude': float(checkin_lat),
            'longitude': float(checkin_lng),
            'location_verified': bool(checkin_verified),
        } if has_in else None,
        'check_out': {
            'latitude': float(checkout_lat),
            'longitude': float(checkout_lng),
            'location_verified': bool(checkout_verified),
        } if has_out else None,
    }




def is_retroactive_holiday_date_allowed(target_date, today=None):
    """
    Returns True if `target_date` is allowed for past holiday declaration and
    retrospective attendance/payslip fixing:
      - Any date in the current calendar year, OR
      - December of the previous year when today is in January
        (so a missed December holiday can still be added and regenerated in early January).
    """
    from django.utils import timezone
    if today is None:
        today = timezone.localtime(timezone.now()).date()

    if target_date.year == today.year:
        return True
    if today.month == 1 and target_date.year == today.year - 1 and target_date.month == 12:
        return True
    return False


def fix_attendance_for_holiday(holiday, sync_payslips=True):
    """
    Fixes attendance records when a PublicHoliday is created or updated:
    Works for past dates ("date is gone") that were declared afterwards,
    for the current year OR previous year's December during January.

    1. Checks if holiday.date is in the current year (or prev Dec when in Jan). Otherwise skips.
    2. Updates EmployeeAttendanceRecord with status='absent' on holiday.date to 'public_holiday'.
    3. For staff who had no record at all on this date (past date), creates an EmployeeAttendanceRecord with status='public_holiday'.
    4. Updates AttendanceRecord (student attendance) with status='absent' on holiday.date to 'public_holiday'.
    5. Removes auto-generated ViolationRecords on holiday.date (e.g. no_show, missing_checkin_scan).
    6. Unblocks QR code for students whose violations have been cleared.
    Returns a dict with the counts of updated/created/deleted records.
    """
    from .models import AttendanceRecord, EmployeeAttendanceRecord, ViolationRecord
    from django.db.models import Q
    from django.utils import timezone
    import logging
    logger = logging.getLogger(__name__)

    target_date = holiday.date
    today = timezone.localtime(timezone.now()).date()
    current_year = today.year

    # Allow current year, plus previous year's December during January rollover
    if not is_retroactive_holiday_date_allowed(target_date, today=today):
        logger.info(
            f"[HOLIDAY FIX] Holiday on {target_date} ({holiday.name}) is in year {target_date.year}, "
            f"which is outside the allowed window for {today}. Retrospective fix skipped."
        )
        return {
            'employee_updated': 0,
            'employee_created': 0,
            'student_updated': 0,
            'violations_removed': 0,
            'skipped_reason': 'not_current_year',
        }

    branch = getattr(holiday, 'branch', None)
    organization = getattr(holiday, 'organization', None)

    # 1. Update existing EmployeeAttendanceRecord with status='absent'
    emp_filter = Q(date=target_date, status='absent')
    if branch:
        emp_filter &= Q(branch=branch)
    elif organization:
        emp_filter &= (Q(user__organization=organization) | Q(branch__organization=organization))

    emp_updated = EmployeeAttendanceRecord.objects.filter(emp_filter).update(status='public_holiday')

    # Also for past dates: create public_holiday records for active staff who had no record at all on this date
    emp_created = 0
    try:
        from django.contrib.auth import get_user_model
        User = get_user_model()
        staff_filter = Q(is_active=True)
        if branch:
            staff_filter &= Q(branch=branch)
        elif organization:
            staff_filter &= (Q(organization=organization) | Q(branch__organization=organization))

        staff_users = list(
            User.objects.filter(staff_filter)
            .exclude(role__in=['student', 'parents', 'faculty', 'super_admin'])
            .select_related('branch')
        )
        existing_user_ids = set(
            EmployeeAttendanceRecord.objects.filter(
                date=target_date,
                user__in=staff_users
            ).values_list('user_id', flat=True)
        )
        new_records = [
            EmployeeAttendanceRecord(
                user=u,
                branch=u.branch or branch,
                date=target_date,
                status='public_holiday'
            )
            for u in staff_users if u.id not in existing_user_ids and (u.branch or branch)
        ]
        if new_records:
            created_objs = EmployeeAttendanceRecord.objects.bulk_create(new_records, ignore_conflicts=True)
            emp_created = len(created_objs)
    except Exception as staff_err:
        logger.warning(f"Failed creating missing staff holiday records: {staff_err}")

    # 2. Update AttendanceRecord (student attendance) with status='absent'
    std_filter = Q(date=target_date, status='absent')
    if branch:
        std_filter &= Q(branch=branch)
    elif organization:
        std_filter &= (Q(branch__organization=organization) | Q(student__branch__organization=organization))

    std_updated = AttendanceRecord.objects.filter(std_filter).update(status='public_holiday')

    # 3. Clean up auto-generated violations on the holiday date
    v_filter = Q(date=target_date, logged_by_admin=False)
    if branch:
        v_filter &= (Q(student__branch=branch) | Q(user__branch=branch))
    elif organization:
        v_filter &= (
            Q(student__branch__organization=organization) |
            Q(user__organization=organization) |
            Q(user__branch__organization=organization)
        )

    affected_student_ids = list(
        ViolationRecord.objects.filter(v_filter)
        .exclude(student__isnull=True)
        .values_list('student_id', flat=True)
        .distinct()
    )
    v_deleted, _ = ViolationRecord.objects.filter(v_filter).delete()

    # Re-evaluate QR block for any affected students
    if affected_student_ids:
        try:
            from students.models import Student
            for sid in affected_student_ids:
                if not should_block_qr(sid):
                    Student.objects.filter(id=sid).update(qr_blocked=False)
        except Exception as e:
            logger.warning(f"Failed to recheck QR blocks after holiday fix: {e}")

    logger.info(
        f"[HOLIDAY FIX] Holiday on {target_date} ({holiday.name}): "
        f"fixed {emp_updated} absent employee records, created {emp_created} missing employee holiday records, "
        f"{std_updated} student records, removed {v_deleted} automatic violations."
    )

    if sync_payslips:
        try:
            from payroll.utils import sync_payslips_for_attendance_change
            sync_payslips_for_attendance_change(
                target_date=target_date,
                branch=getattr(holiday, 'branch', None),
                organization=getattr(holiday, 'organization', None),
                include_approved=True,
            )
        except Exception as ps_err:
            logger.error(f"[HOLIDAY FIX] Failed to sync payslips after holiday fix: {ps_err}")

    return {
        'employee_updated': emp_updated,
        'employee_created': emp_created,
        'student_updated': std_updated,
        'violations_removed': v_deleted,
    }
