import logging
import uuid
from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)


def generate_employee_id(branch):
    """Auto-generate: EMP-{BRANCH_CODE}-{seq}"""
    from .models import FacultyProfile
    code = getattr(branch, 'code', None) or str(branch.id)[:4].upper()
    count = FacultyProfile.objects.filter(branch=branch).count() + 1
    return f"EMP-{code}-{str(count).zfill(4)}"


def generate_faculty_qr_code(employee_id):
    """Generate QR code PNG and return ContentFile."""
    try:
        import qrcode
        from io import BytesIO
        qr = qrcode.make(employee_id)
        buf = BytesIO()
        qr.save(buf, format='PNG')
        buf.seek(0)
        return ContentFile(buf.read(), name=f'{employee_id}.png')
    except ImportError:
        logger.warning("qrcode library not installed — skipping QR generation.")
        return None


def resolve_chapters_for_subject(subject_id, chapter_ids=None, chapter_covered=None):
    """
    Resolve Chapter instances for a subject from explicit chapter_ids or fallback
    comma-separated chapter names / UUIDs in chapter_covered.
    """
    from batches.models import Chapter

    if chapter_ids:
        valid_ids = []
        for cid in chapter_ids:
            try:
                valid_ids.append(uuid.UUID(str(cid)))
            except (ValueError, TypeError, AttributeError):
                continue
        if valid_ids:
            qs = Chapter.objects.filter(id__in=valid_ids)
            if subject_id:
                subject_qs = qs.filter(subject_id=subject_id)
                if subject_qs.exists():
                    return list(subject_qs)
            return list(qs)

    if not chapter_covered or not subject_id:
        return []

    tokens = [t.strip() for t in str(chapter_covered).split(',') if t.strip()]
    if not tokens:
        return []

    token_uuids = []
    token_names = []
    for tok in tokens:
        try:
            token_uuids.append(uuid.UUID(tok))
        except (ValueError, TypeError):
            token_names.append(tok.lower())

    matched = []
    seen_ids = set()

    if token_uuids:
        for ch in Chapter.objects.filter(id__in=token_uuids):
            if ch.id not in seen_ids:
                seen_ids.add(ch.id)
                matched.append(ch)

    if token_names:
        for ch in Chapter.objects.filter(subject_id=subject_id):
            if ch.name and ch.name.strip().lower() in token_names and ch.id not in seen_ids:
                seen_ids.add(ch.id)
                matched.append(ch)

    return matched


def resolve_session_report_chapters(session_report):
    """Return linked Chapter objects for a SessionReport, with text fallback."""
    linked = list(session_report.chapters.all())
    if linked:
        return linked
    return resolve_chapters_for_subject(
        subject_id=session_report.subject_id,
        chapter_covered=session_report.chapter_covered,
    )


def get_session_report_chapter_metrics(session_report):
    """
    Calculate chapter completion duration (in hours) and completion delay (in hours)
    for the chapter(s) covered by a SessionReport, scoped to (batch, faculty, chapter).

    - planned_duration_hours: Chapter.duration_hours
    - completion_duration_hours: total logged SessionReport duration in hours for that
      (batch, faculty, chapter). When a single session covers N chapters, its duration
      is split evenly across the N chapters to avoid double-counting.
    - delay_hours: max(0.0, completion_duration_hours - planned_duration_hours)
      when planned_duration_hours > 0, else 0.0.
    """
    cached = getattr(session_report, '_cached_chapter_metrics', None)
    if cached is not None:
        return cached

    from .models import SessionReport

    chapters = resolve_session_report_chapters(session_report)
    if not chapters:
        result = {
            'chapter_ids': [],
            'chapter_planned_duration_hours': 0.0,
            'chapter_completion_duration_hours': round((session_report.duration_minutes or 0) / 60.0, 2),
            'chapter_completion_delay_hours': 0.0,
            'is_delayed': False,
            'chapter_progress': [],
        }
        session_report._cached_chapter_metrics = result
        return result

    chapter_ids = [ch.id for ch in chapters]

    # Fetch all SessionReports for this (batch, faculty) linked to any of these chapters
    related_reports = list(
        SessionReport.objects.filter(
            batch_id=session_report.batch_id,
            faculty_id=session_report.faculty_id,
            chapters__id__in=chapter_ids,
        )
        .distinct()
        .prefetch_related('chapters')
    )

    # Map chapter_id -> total minutes across matching session reports
    chapter_minutes = {ch.id: 0.0 for ch in chapters}
    seen_report_ids = set()

    for sr in related_reports:
        seen_report_ids.add(sr.id)
        sr_chapters = list(sr.chapters.all())
        sr_ch_count = max(1, len(sr_chapters))
        per_ch_minutes = (sr.duration_minutes or 0) / sr_ch_count
        for sr_ch in sr_chapters:
            if sr_ch.id in chapter_minutes:
                chapter_minutes[sr_ch.id] += per_ch_minutes

    # Fallback: if current report wasn't M2M-linked yet (matched via chapter_covered text),
    # include its own duration split across resolved chapters.
    if session_report.id not in seen_report_ids:
        per_ch_minutes = (session_report.duration_minutes or 0) / len(chapters)
        for ch in chapters:
            chapter_minutes[ch.id] += per_ch_minutes

    chapter_progress = []
    for ch in chapters:
        planned_hours = round(float(ch.duration_hours or 0), 2)
        completion_hours = round(chapter_minutes[ch.id] / 60.0, 2)
        delay_hours = (
            round(max(0.0, completion_hours - planned_hours), 2)
            if planned_hours > 0
            else 0.0
        )
        chapter_progress.append({
            'chapter_id': str(ch.id),
            'chapter_name': ch.name,
            'planned_duration_hours': planned_hours,
            'completion_duration_hours': completion_hours,
            'delay_hours': delay_hours,
            'is_delayed': delay_hours > 0,
        })

    total_planned = round(sum(item['planned_duration_hours'] for item in chapter_progress), 2)
    total_completion = round(sum(item['completion_duration_hours'] for item in chapter_progress), 2)
    total_delay = round(sum(item['delay_hours'] for item in chapter_progress), 2)

    result = {
        'chapter_ids': [str(ch.id) for ch in chapters],
        'chapter_planned_duration_hours': total_planned,
        'chapter_completion_duration_hours': total_completion,
        'chapter_completion_delay_hours': total_delay,
        'is_delayed': total_delay > 0,
        'chapter_progress': chapter_progress,
    }
    session_report._cached_chapter_metrics = result
    return result


def parse_nullable_bool(value):
    """
    Parse boolean-like input into True, False, or None.
    Accepts bool, 1/0, yes/no, true/false, and blank/null strings.
    Raises ValueError for unrecognized values.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        raise ValueError(f"Invalid boolean value: {value}")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {'', 'null', 'none', 'undefined'}:
            return None
        if normalized in {'true', 'yes', 'y', '1'}:
            return True
        if normalized in {'false', 'no', 'n', '0'}:
            return False
    raise ValueError(f"Invalid boolean value: {value}")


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


def notify_super_admin_chapter_completed(session_report) -> int:
    """
    Notify active super_admin user(s) when a faculty marks a session/chapter
    report as completed, including whether PYQ was discussed (Yes/No).
    Returns the number of super_admin recipients notified.
    """
    if not session_report or session_report.status != 'completed':
        return 0

    try:
        from chat.notifications import send_system_notification

        faculty = getattr(session_report, 'faculty', None)
        faculty_user = getattr(faculty, 'user', None)
        faculty_name = (
            getattr(faculty_user, 'name', None)
            or getattr(faculty_user, 'username', None)
            or getattr(faculty_user, 'email', None)
            or getattr(faculty, 'employee_id', None)
            or 'Faculty'
        )

        chapter_names = [ch.name for ch in session_report.chapters.all() if getattr(ch, 'name', None)]
        chapter_name = session_report.chapter_covered or ", ".join(chapter_names) or "General"
        subject_name = session_report.subject.name if getattr(session_report, 'subject', None) else ''
        batch_name = session_report.batch.name if getattr(session_report, 'batch', None) else ''

        if session_report.pyq_discussed is True:
            pyq_label = 'Yes'
        elif session_report.pyq_discussed is False:
            pyq_label = 'No'
        else:
            pyq_label = 'Not specified'

        context_parts = [p for p in [subject_name, batch_name] if p]
        context_suffix = f" ({' - '.join(context_parts)})" if context_parts else ""

        title = f"Chapter Completed: {chapter_name}"
        body = (
            f"{faculty_name} completed chapter '{chapter_name}'{context_suffix}. "
            f"PYQ discussed: {pyq_label}."
        )

        branch = getattr(session_report, 'branch', None)
        org = (
            getattr(branch, 'organization', None)
            or getattr(faculty_user, 'organization', None)
        )
        recipients = _get_super_admin_recipients(
            organization=org,
            exclude_user_id=getattr(faculty_user, 'id', None),
        )
        if not recipients:
            return 0

        metadata = {
            'module': 'faculty',
            'type': 'session_report_completed',
            'session_report_id': str(session_report.id),
            'faculty_id': str(session_report.faculty_id) if session_report.faculty_id else None,
            'faculty_name': faculty_name,
            'batch_id': str(session_report.batch_id) if session_report.batch_id else None,
            'batch_name': batch_name,
            'subject_id': str(session_report.subject_id) if session_report.subject_id else None,
            'subject_name': subject_name,
            'chapter_covered': chapter_name,
            'status': session_report.status,
            'pyq_discussed': session_report.pyq_discussed,
            'pyq_discussed_display': pyq_label,
            'session_date': str(session_report.session_date),
            'route': '/faculty/sessions',
        }

        for sa in recipients:
            send_system_notification(
                user_id=str(sa.id),
                title=title,
                body=body,
                metadata=metadata,
                route='/faculty/sessions',
                notification_type='system',
            )
        return len(recipients)
    except Exception as exc:
        logger.error(
            "Failed to notify super_admin for completed session report %s: %s",
            getattr(session_report, 'id', None),
            exc,
            exc_info=True,
        )
        return 0
