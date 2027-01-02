"""
batches/services.py
Auto batch creation and assignment logic (E1).
"""
import logging
from datetime import date
from django.db import transaction
from django.db.models import Count, Q
from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# ICSI Exam Registration Deadline Rules
# ═══════════════════════════════════════════════════════════════════════════════
#
# CSEET (3 sessions/year — 4-month gap before exam):
#   June exam      → last registration: 31 January  (same year)
#   October exam   → last registration: 31 May       (same year)
#   February exam  → last registration: 31 October   (PREVIOUS year)
#
# CS Executive / Professional (2 sessions/year):
#   June exam  - Both Modules  → last registration: 30 November (previous year) [6 months]
#   June exam  - Single Module → last registration: 31 January  (same year)     [4 months]
#   Dec  exam  - Both Modules  → last registration: 31 May      (same year)     [6 months]
#   Dec  exam  - Single Module → last registration: 31 July     (same year)     [4 months]
#
# "Single Module" covers module_1 / module_2 / module_3.
# "Both Modules"  covers 'both' / 'full'.
# ═══════════════════════════════════════════════════════════════════════════════

def get_exam_attempt_year(course: str, batch_attempt: str, group_module: str, form_date: date) -> int:
    """
    Return the exam attempt year a student is targeting, based on the
    admission form-fill date and ICSI registration deadline rules.

    Logic:
      1. For each candidate upcoming exam session (current year, next year),
         compute the registration deadline.
      2. Return the year of the FIRST session whose deadline is still in the
         future (i.e. form_date <= deadline).
      3. If all deadlines for the current year have passed, return next year.

    Args:
        course       : 'cseet' | 'cs_executive' | 'cs_professional'
        batch_attempt: 'june' | 'oct' | 'feb' | 'dec'
        group_module : 'both' | 'full' | 'module_1' | 'module_2' | 'module_3'
        form_date    : date the admission form was submitted/filled

    Returns:
        int — the 4-digit exam year the student can realistically target
    """
    is_both = group_module in ('both', 'full', 'all')
    y = form_date.year  # start candidate search from current year

    def _deadline(attempt: str, year: int) -> date:
        """Return the registration deadline for the given attempt and year."""
        if course == 'cseet':
            # CSEET deadlines are the same regardless of module
            if attempt == 'june':
                return date(year, 1, 31)      # 31 Jan (same year)
            elif attempt == 'oct':
                return date(year, 5, 31)      # 31 May (same year)
            elif attempt == 'feb':
                return date(year - 1, 10, 31) # 31 Oct of PREVIOUS year
        else:
            # CS Executive / Professional
            if attempt == 'june':
                if is_both:
                    return date(year - 1, 11, 30)  # 30 Nov previous year
                else:
                    return date(year, 1, 31)        # 31 Jan same year
            elif attempt == 'dec':
                if is_both:
                    return date(year, 5, 31)        # 31 May same year
                else:
                    return date(year, 7, 31)        # 31 Jul same year
        # Fallback — shouldn't reach here with valid data
        return date(year, 1, 31)

    # Check up to 3 upcoming years to handle edge cases
    for candidate_year in [y, y + 1, y + 2]:
        deadline = _deadline(batch_attempt, candidate_year)
        if form_date <= deadline:
            logger.info(
                f"[BatchYear] course={course} attempt={batch_attempt} "
                f"module={group_module} form_date={form_date} → "
                f"exam_year={candidate_year} (deadline={deadline})"
            )
            return candidate_year

    # Ultimate fallback: return year after next
    return y + 2


def get_batch_dates(course: str, batch_attempt: str, group_module: str, attempt_year: int):
    """
    Compute the coaching batch start_date and end_date based on the ICSI
    exam schedule for the given course / attempt / module / year.

    Coaching period = day after registration deadline  →  last day before exam.

    CSEET (registration deadline → coaching starts):
      June   (year Y): coaching Feb 1  – May 31  (exam in June)
      October(year Y): coaching Jun 1  – Sep 30  (exam in Oct)
      February(year Y): coaching Nov 1 (Y-1) – Jan 31 Y (exam in Feb)

    CS Executive / Professional:
      June  – Both   (year Y): coaching Dec 1 (Y-1) – May 31 Y
      June  – Single (year Y): coaching Feb 1 Y     – May 31 Y
      Dec   – Both   (year Y): coaching Jun 1 Y     – Nov 30 Y
      Dec   – Single (year Y): coaching Aug 1 Y     – Nov 30 Y

    Returns:
        (start_date: date, end_date: date)
    """
    from calendar import monthrange

    def _last_day(y: int, m: int) -> date:
        return date(y, m, monthrange(y, m)[1])

    is_both = group_module in ('both', 'full', 'all')
    y = attempt_year

    if course == 'cseet':
        if batch_attempt == 'june':
            return date(y, 2, 1), _last_day(y, 5)      # Feb 1 – May 31
        elif batch_attempt == 'oct':
            return date(y, 6, 1), _last_day(y, 9)      # Jun 1 – Sep 30
        elif batch_attempt == 'feb':
            return date(y - 1, 11, 1), _last_day(y, 1) # Nov 1 (prev) – Jan 31
    else:
        # CS Executive / Professional
        if batch_attempt == 'june':
            if is_both:
                return date(y - 1, 12, 1), _last_day(y, 5) # Dec 1 (prev) – May 31
            else:
                return date(y, 2, 1), _last_day(y, 5)       # Feb 1 – May 31
        elif batch_attempt == 'dec':
            if is_both:
                return date(y, 6, 1), _last_day(y, 11)      # Jun 1 – Nov 30
            else:
                return date(y, 8, 1), _last_day(y, 11)      # Aug 1 – Nov 30

    # Generic fallback — Jan 1 to Dec 31 of attempt year
    return date(y, 1, 1), date(y, 12, 31)

def auto_assign_batch(student):
    """
    Finds or creates an appropriate Batch for `student` (now fully branch-aware).
    This fixes the issue where batches were not created separately per branch
    for each level/course_type, and names were not differentiated.

    Changes:
    - Branch resolved from student or admission and used in all queries/counters.
    - existing_batches now filtered by branch (prevents cross-branch reuse).
    - BatchSequenceCounter now scoped per branch.
    - Batch name includes branch prefix (e.g. "B1 CSEET JUNE'25 101") for clear differentiation.
    - Model.save() batch_code also now uses per-branch sequencing.
    """
    from batches.models import (
        Batch, BatchStudent, BatchSequenceCounter, Course,
    )
    from students.models import BatchHistory
    from django.utils import timezone

    admission = student.admission

    # ── Resolve batch_attempt first (needed for year calculation) ─────────────
    batch_attempt = admission.batch_attempt
    if not batch_attempt:
        batch_attempt = 'june'
        admission.batch_attempt = batch_attempt
        admission.save(update_fields=['batch_attempt'])

    course_type = admission.course or 'cseet'
    group_module = admission.group_module or ''

    # ── Smart attempt_year via ICSI registration deadline rules ───────────────
    attempt_year = admission.attempt_year
    if not attempt_year:
        # Use the admission form submission date (submitted_at) as the reference.
        # Fall back to today if for some reason it's missing.
        form_date = (
            admission.submitted_at.date()
            if getattr(admission, 'submitted_at', None)
            else timezone.now().date()
        )
        attempt_year = get_exam_attempt_year(
            course=course_type,
            batch_attempt=batch_attempt,
            group_module=group_module,
            form_date=form_date,
        )
        admission.attempt_year = attempt_year
        admission.save(update_fields=['attempt_year'])

    # Resolve course first (used for both lookup and creation).
    course_obj = (
        Course.objects.filter(levels__course_type=course_type, is_active=True).first()
        or Course.objects.filter(name__icontains=course_type, is_active=True).first()
        or Course.objects.filter(is_active=True).first()
    )
    if course_obj is None:
        raise ValueError(
            f"No active Course found for course_type='{course_type}'. "
            "Please create a Course (with matching CourseLevel) before enrolling students."
        )

    # ── Branch resolution (core fix for per-branch batch creation) ─────────────
    branch = None
    if getattr(student, 'branch', None):
        branch = student.branch
    elif getattr(student, 'admission', None) and getattr(student.admission, 'branch', None):
        branch = student.admission.branch

    today = timezone.now().date()

    # ── Step 1: find an existing, non-expired batch with room (branch-scoped) ───
    from leads.models import COURSE_TYPE_CHOICES

    def _norm(text):
        return (text or '').upper().replace(' ', '').replace('_', '')

    # Admission course (e.g. 'cseet') compared with the level name (e.g. "CSEET")
    wanted = {_norm(course_type), _norm(dict(COURSE_TYPE_CHOICES).get(course_type))}

    common = Batch.objects.filter(
        batch_attempt=batch_attempt,
        attempt_year=attempt_year,
        group_module=group_module,
        is_active=True,
        end_date__gte=today,      # ← never reuse a batch whose coaching period ended
    )
    if branch:
        common = common.filter(branch=branch)
    else:
        common = common.filter(branch__isnull=True)

    # (a) Batches created from a Fee Structure: match by the fee structure's level
    fs_batches = [
        b for b in common.filter(fee_structure__isnull=False, fee_structure__level__isnull=False)
        .select_related('fee_structure__level')
        if _norm(b.fee_structure.level.name) in wanted
    ]
    fs_ids = [b.id for b in fs_batches]

    # (b) Legacy / auto-created batches matched by course
    legacy_qs = common.filter(course=course_obj, fee_structure__isnull=True)

    existing_batches = (
        Batch.objects.filter(Q(id__in=fs_ids) | Q(id__in=legacy_qs.values('id')))
        .distinct()
        .annotate(enrolled_count=Count('batch_students'))
        .order_by('created_at')
    )

    batch = None
    for candidate in existing_batches:
        if candidate.enrolled_count < candidate.max_students:
            batch = candidate
            logger.info(
                f"Auto-assigning student {getattr(student, 'admission_number', student.id)} to existing batch "
                f"{batch.name} (enrolled: {candidate.enrolled_count}/{batch.max_students})"
            )
            break

    # ── Step 2: create a new batch if none available (branch-aware naming) ─────
    if batch is None:
        # Atomically increment the sequence counter (now per-branch)
        counter_kwargs = {
            'course_type': course_type,
            'batch_attempt': batch_attempt,
            'attempt_year': attempt_year,
        }
        if branch:
            counter_kwargs['branch'] = branch
        counter, _ = BatchSequenceCounter.objects.select_for_update().get_or_create(
            **counter_kwargs,
            defaults={'last_sequence': 100},
        )
        counter.last_sequence += 1
        counter.save(update_fields=['last_sequence'])

        sequence = counter.last_sequence
        year_suffix = str(attempt_year)[-2:]

        # Compute branch prefix for name differentiation (matches updated Batch.save())
        branch_prefix = ''
        if branch and getattr(branch, 'name', None):
            # Try to extract a numeric suffix from branch name (e.g. "BRN-2025-0001" -> "B1")
            try:
                parts = branch.name.split('-')
                if len(parts) >= 2:
                    bseq = parts[-1]  # last segment
                    branch_prefix = f"{bseq.lstrip('0') or '0'}"
                else:
                    branch_prefix = branch.name[:3].upper()
            except Exception:
                branch_prefix = 'BXX'

        if branch_prefix:
            batch_name = f"{branch_prefix}_{course_type.upper()}_{batch_attempt.upper()}_{year_suffix}_{sequence}"
        else:
            batch_name = f"{course_type.upper()}_{batch_attempt.upper()}_{year_suffix}_{sequence}"

        # Compute ICSI-aligned coaching dates for this batch
        batch_start, batch_end = get_batch_dates(
            course=course_type,
            batch_attempt=batch_attempt,
            group_module=group_module,
            attempt_year=attempt_year,
        )
        # If the computed start is in the past, use today so the batch is
        # immediately active (student is joining mid-session).
        if batch_start < today:
            batch_start = today

        # Safe organization resolution
        organization = None
        if branch and getattr(branch, 'organization', None):
            organization = branch.organization
        elif getattr(student.admission, 'branch', None) and getattr(student.admission.branch, 'organization', None):
            organization = student.admission.branch.organization

        batch = Batch.objects.create(
            course=course_obj,
            name=batch_name,
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            group_module=group_module,
            auto_sequence=sequence,
            is_auto_created=True,
            is_active=True,
            start_date=batch_start,
            end_date=batch_end,
            organization=organization,
            branch=branch,
        )
        logger.info(
            f"Created new auto-batch {batch.name} (branch={getattr(branch, 'name', 'None')}) "
            f"for student {getattr(student, 'admission_number', student.id)} "
            f"(course_type={course_type}, attempt={batch_attempt}-{attempt_year})"
        )

    # ── Step 3: enrol student ─────────────────────────────────────────────────
    batch_student, created = BatchStudent.objects.get_or_create(
        batch=batch,
        student=student,
    )
    if not created:
        logger.warning(f"Student {getattr(student, 'admission_number', student.id)} was already enrolled in batch {batch.name}")

    # ── Step 4: update Student.batch FK ──────────────────────────────────────
    from students.models import Student as StudentModel
    StudentModel.objects.filter(pk=student.pk).update(
        batch=batch, 
        current_batch_name=batch.name
    )
    student.batch = batch
    student.current_batch_name = batch.name

    # ── Step 5: log batch history ─────────────────────────────────────────────
    BatchHistory.objects.create(
        student=student,
        batch_name=batch.name,
        reason='Auto-assigned on enrollment',
    )

    return batch_student


# ═══════════════════════════════════════════════════════════════════════════════
# CSEET + CS Executive COMBO offer — second (future) batch
# ═══════════════════════════════════════════════════════════════════════════════
#
#   CSEET June  Y -> CS Executive June Y+1
#   CSEET Oct   Y -> CS Executive Dec  Y+1
#   CSEET Feb   Y -> CS Executive Dec  Y
#
# e.g. June 2027 -> June 2028 | Oct 2027 -> Dec 2028 | Feb 2028 -> Dec 2028
# The first (CSEET) batch is handled by auto_assign_batch() and is NOT touched
# here.  The second batch is found (with free capacity) or created, and the
# student is enrolled into it via BatchStudent.

def _combo_source_year(admission):
    """Exam year of the CSEET (first) batch of a combo admission."""
    from django.utils import timezone
    if admission.attempt_year:
        return admission.attempt_year
    submitted = getattr(admission, 'submitted_at', None)
    form_date = submitted.date() if submitted else timezone.now().date()
    return get_exam_attempt_year(
        course=admission.course or 'cseet',
        batch_attempt=admission.batch_attempt,
        group_module=admission.group_module or '',
        form_date=form_date,
    )


def get_combo_future_attempt(admission):
    """Return (batch_attempt, attempt_year) of the CS Executive combo batch, or None."""
    if not admission.combo_offer or admission.course != 'cseet' or not admission.batch_attempt:
        return None
    source_attempt = admission.batch_attempt.strip().lower()
    source_year = _combo_source_year(admission)
    if source_attempt == 'june':
        return 'june', source_year + 1
    if source_attempt == 'oct':
        return 'dec', source_year + 1
    if source_attempt == 'feb':
        return 'dec', source_year
    if source_attempt == 'dec':
        return 'dec', source_year + 1
    return None


def _branch_prefix(branch):
    if not branch or not getattr(branch, 'name', None):
        return ''
    try:
        parts = branch.name.split('-')
        if len(parts) >= 2:
            return f"{parts[-1].lstrip('0') or '0'}"
        return branch.name[:3].upper()
    except Exception:
        return 'BXX'


def resolve_combo_future_batch(admission):
    """
    Find a CS Executive batch (with free capacity) for the combo's second
    batch, or create a new one.  Returns the Batch (or None when the
    admission is not a combo / no course is configured).
    Does NOT enrol anybody.
    """
    from django.db.models import Count, Q
    from django.utils import timezone
    from batches.models import Batch, BatchSequenceCounter, Course
    from leads.models import COURSE_TYPE_CHOICES

    target = get_combo_future_attempt(admission)
    if not target:
        return None
    batch_attempt, attempt_year = target

    course_type = 'cs_executive'
    group_module = 'both'          # combo CS Executive = full (both modules)
    branch = admission.branch
    today = timezone.now().date()

    course_obj = (
        Course.objects.filter(levels__course_type=course_type, is_active=True).first()
        or Course.objects.filter(name__icontains='executive', is_active=True).first()
        or Course.objects.filter(is_active=True).first()
    )
    if course_obj is None:
        logger.warning(f"No active Course found for combo CS Executive batch (admission {admission.id})")
        return None

    def _norm(text):
        return (text or '').upper().replace(' ', '').replace('_', '')

    wanted = {_norm(course_type), _norm(dict(COURSE_TYPE_CHOICES).get(course_type))}

    common = Batch.objects.filter(
        batch_attempt=batch_attempt,
        attempt_year=attempt_year,
        group_module=group_module,
        end_date__gte=today,
    ).filter(Q(is_active=True) | Q(is_auto_created=True))   # combo batches stay inactive, still reusable
    common = common.filter(branch=branch) if branch else common.filter(branch__isnull=True)

    fs_ids = [
        b.id for b in common.filter(fee_structure__isnull=False, fee_structure__level__isnull=False)
        .select_related('fee_structure__level')
        if _norm(b.fee_structure.level.name) in wanted
    ]
    legacy_ids = common.filter(course=course_obj, fee_structure__isnull=True).values('id')

    candidates = (
        Batch.objects.filter(Q(id__in=fs_ids) | Q(id__in=legacy_ids))
        .distinct()
        .annotate(enrolled_count=Count('batch_students'))
        .order_by('created_at')
    )

    # Prefer the batch already linked to this admission if it still has room.
    current = admission.combo_future_batch if admission.combo_future_batch_id else None
    if current is not None:
        enrolled = current.batch_students.count()
        if (enrolled < current.max_students) \
                and current.batch_attempt == batch_attempt and current.attempt_year == attempt_year:
            return current

    for candidate in candidates:
        if candidate.enrolled_count < candidate.max_students:
            return candidate

    # ── No batch / all full → create a new one ───────────────────────────────
    with transaction.atomic():
        counter, _ = BatchSequenceCounter.objects.select_for_update().get_or_create(
            course_type=course_type,
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            branch=branch if branch else None,
            defaults={'last_sequence': 100},
        )
        counter.last_sequence += 1
        counter.save(update_fields=['last_sequence'])
        sequence = counter.last_sequence

        year_suffix = str(attempt_year)[-2:]
        prefix = _branch_prefix(branch)
        base = f"CS_EXECUTIVE_{batch_attempt.upper()}_{year_suffix}_{group_module.upper()}_{sequence}"
        batch_name = f"{prefix}_{base}" if prefix else base

        batch_start, batch_end = get_batch_dates(
            course=course_type,
            batch_attempt=batch_attempt,
            group_module=group_module,
            attempt_year=attempt_year,
        )
        if batch_start < today:
            batch_start = today

        batch = Batch.objects.create(
            course=course_obj,
            name=batch_name,
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            group_module=group_module,
            auto_sequence=sequence,
            is_auto_created=True,
            is_active=False,   # future combo batch stays inactive until it is activated manually
            start_date=batch_start,
            end_date=batch_end,
            organization=getattr(branch, 'organization', None) if branch else None,
            branch=branch,
        )
    logger.info(
        f"Created combo CS Executive batch {batch.name} "
        f"({batch_attempt}-{attempt_year}) for admission {admission.id}"
    )
    return batch


def assign_combo_future_batch(student):
    """
    Enrol a combo student into the second (CS Executive) batch, creating the
    batch when none is available or all are full.  Leaves Student.batch (the
    first batch) untouched.  Returns the BatchStudent or None.
    """
    from batches.models import BatchStudent

    admission = getattr(student, 'admission', None)
    if admission is None or not admission.combo_offer or admission.course != 'cseet':
        return None

    batch = resolve_combo_future_batch(admission)
    if batch is None:
        return None

    batch_student, created = BatchStudent.objects.get_or_create(batch=batch, student=student)
    if admission.combo_future_batch_id != batch.id:
        admission.combo_future_batch = batch
        admission.save(update_fields=['combo_future_batch'])
    logger.info(
        f"Combo student {getattr(student, 'admission_number', student.id)} "
        f"{'enrolled in' if created else 'already in'} CS Executive batch {batch.name}"
    )
    return batch_student


# ═══════════════════════════════════════════════════════════════════════════════
# Syllabus Deep Copy (Modules, Subjects, Chapters)
# ═══════════════════════════════════════════════════════════════════════════════

@transaction.atomic
def copy_syllabus_data(source_syllabus, target_syllabus) -> dict:
    """
    Copy active modules, subjects, and chapters from `source_syllabus` into
    `target_syllabus` inside a single atomic transaction.

    - Preserves module ordering and metadata.
    - Maps module-linked subjects and standalone subjects onto `target_syllabus`
      (and `target_syllabus.level`), generating fresh unique subject codes.
    - Maps chapters under subjects, under modules, and directly under the
      syllabus (preserving `order`, `description`, `duration_hours`, `is_active`).

    Returns a summary dict with counts of copied objects.
    """
    from batches.models import SyllabusModule, Subject, Chapter

    if not source_syllabus or not target_syllabus or source_syllabus.pk == target_syllabus.pk:
        return {
            'modules_copied': 0,
            'subjects_copied': 0,
            'chapters_copied': 0,
        }

    target_org = target_syllabus.organization or source_syllabus.organization

    # 1. Copy active modules
    module_map = {}
    source_modules = (
        SyllabusModule.objects.filter(syllabus=source_syllabus, is_active=True)
        .order_by('order', 'name')
    )
    for src_mod in source_modules:
        new_mod = SyllabusModule.objects.create(
            organization=target_org or src_mod.organization,
            syllabus=target_syllabus,
            name=src_mod.name,
            order=src_mod.order,
            description=src_mod.description,
            is_active=src_mod.is_active,
        )
        module_map[src_mod.id] = new_mod

    # 2. Copy active subjects belonging to the source syllabus (or its modules)
    subject_map = {}
    source_subjects = (
        Subject.objects.filter(is_active=True)
        .filter(Q(syllabus=source_syllabus) | Q(module__syllabus=source_syllabus))
        .distinct()
        .order_by('name')
    )
    for src_subj in source_subjects:
        if src_subj.module_id and src_subj.module_id not in module_map:
            # Skip subjects attached to an inactive module
            continue
        new_mod = module_map.get(src_subj.module_id) if src_subj.module_id else None
        new_subj = Subject.objects.create(
            organization=target_org or src_subj.organization,
            level=target_syllabus.level,
            syllabus=target_syllabus,
            module=new_mod,
            name=src_subj.name,
            code='',  # auto-generated unique SUB-XXXX code via Subject.save()
            total_hours=src_subj.total_hours,
            is_active=src_subj.is_active,
        )
        subject_map[src_subj.id] = new_subj

    # 3. Copy active chapters (under copied subjects, under copied modules, or directly under syllabus)
    chapter_filter = Q(syllabus=source_syllabus)
    if subject_map:
        chapter_filter |= Q(subject_id__in=subject_map.keys())
    if module_map:
        chapter_filter |= Q(module_id__in=module_map.keys())

    source_chapters = (
        Chapter.objects.filter(is_active=True)
        .filter(chapter_filter)
        .distinct()
        .order_by('order', 'name')
    )

    chapters_copied = 0
    for src_ch in source_chapters:
        if src_ch.subject_id and src_ch.subject_id not in subject_map:
            continue
        if src_ch.module_id and src_ch.module_id not in module_map:
            continue

        new_subj = subject_map.get(src_ch.subject_id) if src_ch.subject_id else None
        new_mod = module_map.get(src_ch.module_id) if src_ch.module_id else None
        new_syl = (
            target_syllabus
            if (src_ch.syllabus_id is not None or (new_subj is None and new_mod is None))
            else None
        )

        Chapter.objects.create(
            subject=new_subj,
            syllabus=new_syl,
            module=new_mod,
            name=src_ch.name,
            order=src_ch.order,
            description=src_ch.description,
            is_active=src_ch.is_active,
            duration_hours=src_ch.duration_hours,
        )
        chapters_copied += 1

    summary = {
        'modules_copied': len(module_map),
        'subjects_copied': len(subject_map),
        'chapters_copied': chapters_copied,
    }
    logger.info(
        f"Copied syllabus '{source_syllabus.name}' ({source_syllabus.id}) -> "
        f"'{target_syllabus.name}' ({target_syllabus.id}): {summary}"
    )
    return summary
