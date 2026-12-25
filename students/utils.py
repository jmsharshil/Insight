"""
─────────────────────
All business-logic for the Student module.
Views stay thin — they only validate input and delegate here.
"""

import io
import logging
import qrcode

from django.db import transaction
from django.utils import timezone

from .models import (
    Student,
    ParentLink,
    BatchHistory,
    DigitalIDCard,
    StudentStatusHistory,
    CourseUpgrade,
)

logger = logging.getLogger(__name__)


class StudentService:

    # ── Create Student from Admission ─────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def create_from_admission(admission, user, acting_user=None) -> Student:
        """
        Called when an admission is set to 'enrolled'.
        Creates the Student master profile, links it to the login user account,
        and generates the digital ID card if a photo is available.
        """
        if Student.objects.filter(admission=admission).exists():
            existing = Student.objects.get(admission=admission)
            logger.warning(
                f"Attempted to create duplicate student for admission {admission.id}"
            )
            return existing

        if admission.dob is None:
            raise ValueError(
                f"Cannot create student profile for admission {admission.id}: date of birth is required."
            )

        from onboarding.utils import ensure_admission_branch, resolve_admission_organization
        resolved_branch = ensure_admission_branch(admission, user=acting_user)
        resolved_org = resolve_admission_organization(admission, branch=resolved_branch, user=acting_user)

        # Keep student login user's branch/organization in sync if either was missing
        user_update_fields = []
        if resolved_branch is not None and getattr(user, 'branch_id', None) is None:
            user.branch = resolved_branch
            user_update_fields.append('branch')
        if resolved_org is not None and getattr(user, 'organization_id', None) is None:
            user.organization = resolved_org
            user_update_fields.append('organization')
        if user_update_fields:
            user.save(update_fields=user_update_fields)
        if resolved_branch is not None and hasattr(user, 'branches') and not user.branches.filter(id=resolved_branch.id).exists():
            user.branches.add(resolved_branch)

        student = Student(
            admission           = admission,
            user                = user,
            branch              = resolved_branch or admission.branch,
            assigned_counsellor = admission.assigned_counsellor or getattr(admission, 'counsellor', None),

            # Personal
            first_name  = admission.first_name or user.name or '',
            surname     = admission.surname or '',
            father_name = admission.father_name or '',
            mother_name = admission.mother_name or '',
            dob         = admission.dob,
            gender      = admission.gender or '',
            category    = admission.category or '',

            # Contact
            email           = admission.email or user.email or '',
            email_parent    = admission.email_parent or '',
            phone_student   = admission.phone_student or user.phone or '',
            phone_student_2 = admission.phone_student_2 or '',
            phone_father    = (
                admission.phone_father
                or admission.phone_father_2
                or admission.phone_student_2
                or admission.phone_student
                or ''
            ),
            phone_father_2  = admission.phone_father_2 or '',

            # Address
            street    = admission.street or '',
            apartment = admission.apartment or '',
            city      = admission.city or '',
            state     = admission.state or '',
            pincode   = admission.pincode or '',
            country   = admission.country or 'India',

            # Academic
            course        = admission.course or '',
            group_module  = admission.group_module or '',
            batch_attempt = admission.batch_attempt or '',
            qualification = admission.qualification or '',
            location      = admission.location or '',

            status      = 'active',
            enrolled_at = timezone.now(),
        )
        student.save()   # triggers admission_number generation

        # Copy documents across
        doc_mapping = {
            'doc_signature': 'doc_signature',
            'doc_photo': 'photo',
            'doc_dob_certificate': 'doc_dob_certificate',
            'doc_id_card': 'doc_id_proof',
            'doc_twelfth_marksheet': 'doc_twelfth_marksheet',
            'doc_category_cert': 'doc_category_cert',
        }
        for adm_field, std_field in doc_mapping.items():
            src = getattr(admission, adm_field, None)
            if src:
                setattr(student, std_field, src)
        student.save()

        # Link parent user(s) to this student profile
        parent_users = list(user.linked_parents.all())
        if not parent_users and admission.email_parent:
            from django.contrib.auth import get_user_model
            User = get_user_model()
            parent_user = User.objects.filter(
                email__iexact=admission.email_parent,
                role='parents',
            ).first()
            if parent_user:
                parent_users.append(parent_user)

        for parent_user in parent_users:
            parent_update_fields = []
            if resolved_branch is not None and getattr(parent_user, 'branch_id', None) is None:
                parent_user.branch = resolved_branch
                parent_update_fields.append('branch')
            if resolved_org is not None and getattr(parent_user, 'organization_id', None) is None:
                parent_user.organization = resolved_org
                parent_update_fields.append('organization')
            if parent_update_fields:
                parent_user.save(update_fields=parent_update_fields)
            if resolved_branch is not None and hasattr(parent_user, 'branches') and not parent_user.branches.filter(id=resolved_branch.id).exists():
                parent_user.branches.add(resolved_branch)

            ParentLink.objects.get_or_create(
                student=student,
                parent=parent_user,
                defaults={
                    'relationship': 'father',
                    'is_primary': True,
                }
            )

        # Record initial status history
        StudentStatusHistory.objects.create(
            student    = student,
            old_status = 'active',
            new_status = 'active',
            reason     = 'Student enrolled via admission approval.',
            changed_by = acting_user,
        )

        # Auto-generate digital ID card
        try:
            StudentService.generate_id_card(student)
        except Exception as exc:
            logger.error(f"ID card generation failed for student {student.id}: {exc}")

        # Auto-assign batch BEFORE creating student fee/receipt so the generated
        # payment receipt immediately includes the student's assigned batch name.
        try:
            from batches.services import auto_assign_batch
            auto_assign_batch(student)
        except Exception as exc:
            logger.error(
                f"Auto-assign batch failed for student {student.admission_number} "
                f"(admission {admission.id}): {exc}. Student profile created successfully; "
                "batch can be assigned manually."
            )

        # Combo offer: second batch (CS Executive) — created if missing/full
        try:
            from batches.services import assign_combo_future_batch
            assign_combo_future_batch(student)
        except Exception as exc:
            logger.error(
                f"Combo future batch assignment failed for student {student.admission_number} "
                f"(admission {admission.id}): {exc}"
            )

        # Delegate fee logic (StudentFee + InstallmentPlan + verified Payment if applicable)
        # to fees.services to avoid duplication with admission approval flow.
        try:
            from fees.services import create_student_fee
            create_student_fee(student, acting_user)
        except Exception as exc:
            logger.error(
                f"Fee creation failed for student {student.admission_number} "
                f"(admission {admission.id}): {exc}. Student profile created successfully; "
                "fees can be assigned manually."
            )

        # Trigger Incentive Calculation Engine (Stage 4)
        try:
            from incentives.services import calculate_incentives_for_student
            calculate_incentives_for_student(student, acting_user=acting_user)
        except Exception as exc:
            logger.error(
                f"Incentive calculation failed for student {student.admission_number} "
                f"(admission {admission.id}): {exc}. Student profile created successfully."
            )

        # Notify staff and admins about new admission completed / student created
        try:
            from onboarding.notifications import send_new_admission_completed_notification
            transaction.on_commit(
                lambda: send_new_admission_completed_notification(admission=admission, student=student)
            )
        except Exception as exc:
            logger.error(
                f"Failed to schedule new admission completed notification for student {student.admission_number}: {exc}"
            )

        logger.info(f"Student created: {student.admission_number} from admission {admission.id}")
        return student

    # ── Update Student Status ─────────────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def update_status(student: Student, new_status: str, reason: str = '', acting_user=None):
        old_status     = student.status
        student.status = new_status
        student.save(update_fields=['status', 'updated_at'])

        StudentStatusHistory.objects.create(
            student    = student,
            old_status = old_status,
            new_status = new_status,
            reason     = reason,
            changed_by = acting_user,
        )

        # Deactivate ID card if student is no longer active
        if new_status != 'active':
            DigitalIDCard.objects.filter(student=student).update(is_active=False)

        logger.info(
            f"Student {student.admission_number} status: {old_status} → {new_status}"
        )
        return student

    # ── Allocate Batch ────────────────────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def allocate_batch(student: Student, batch_name: str, reason: str = '', acting_user=None):
        """Assign or change a student's batch; always logs the change."""
        student.current_batch_name = batch_name
        student.save(update_fields=['current_batch_name', 'updated_at'])

        BatchHistory.objects.create(
            student    = student,
            batch_name = batch_name,
            reason     = reason,
            changed_by = acting_user,
        )

        logger.info(
            f"Student {student.admission_number} allocated to batch '{batch_name}'"
        )
        return student

    # ── Upload / Replace Document ─────────────────────────────────────────────

    @staticmethod
    def upload_document(record, field_name: str, file):
        """
        Generic document upload for both Admission and Student records.
        Replaces any existing file for that field.
        """
        if not hasattr(record, field_name):
            raise ValueError(f"Field '{field_name}' does not exist on {type(record).__name__}.")
        setattr(record, field_name, file)
        record.save(update_fields=[field_name, 'updated_at'])
        return record

    # ── Generate / Regenerate Digital ID Card ─────────────────────────────────

    @staticmethod
    def generate_id_card(student: Student) -> DigitalIDCard:
        """
        Creates (or regenerates) a DigitalIDCard for the student.
        Requires student.photo to be present.
        QR payload = str(student.id)  — scanned at attendance check-in.
        """
        # if not student.has_photo:
        #     raise ValueError(
        #         f"Cannot generate ID card for {student.admission_number}: "
        #         "profile photo is required."
        #     )

        from django.conf import settings
        frontend_url = getattr(settings, 'FRONTEND_BASE_URL', 'http://localhost:5173')
        qr_payload = f"{frontend_url}/students/{student.id}"

        # Generate QR image in-memory
        qr = qrcode.QRCode(
            version            = 1,
            error_correction   = qrcode.constants.ERROR_CORRECT_M,
            box_size           = 10,
            border             = 4,
        )
        qr.add_data(qr_payload)
        qr.make(fit=True)
        qr_img = qr.make_image(fill_color="black", back_color="white")

        # Save QR image to an in-memory buffer
        buffer = io.BytesIO()
        qr_img.save(buffer, format='PNG')
        buffer.seek(0)

        from django.core.files.base import ContentFile

        id_card, created = DigitalIDCard.objects.get_or_create(
            student  = student,
            defaults = {'qr_data': qr_payload, 'is_active': True},
        )

        if not created:
            id_card.regenerated_at = timezone.now()
            id_card.is_active      = True

        id_card.qr_data = qr_payload
        id_card.qr_image.save(
            f"{student.admission_number}_qr.png",
            ContentFile(buffer.read()),
            save=False,
        )

        # ── Generate Full Visual ID Card ──
        try:
            from PIL import Image, ImageDraw, ImageFont
            import os

            # Canvas dimensions (portrait)
            card = Image.new('RGB', (400, 600), color='white')
            draw = ImageDraw.Draw(card)

            # Header
            draw.rectangle([(0, 0), (400, 80)], fill=(30, 64, 175))
            
            try:
                # Attempt to use basic fonts on Windows
                title_font = ImageFont.truetype("arial.ttf", 22)
                label_font = ImageFont.truetype("arial.ttf", 14)
                value_font = ImageFont.truetype("arialbd.ttf", 16)
            except IOError:
                # Fallback to default
                title_font = ImageFont.load_default()
                label_font = ImageFont.load_default()
                value_font = ImageFont.load_default()

            # Header Text
            draw.text((200, 40), "STUDENT ID CARD", font=title_font, fill='white', anchor="mm")

            if student.photo:
                try:
                    student.photo.open('rb')
                    photo_data = io.BytesIO(student.photo.read())
                    photo_img = Image.open(photo_data).convert("RGBA")
                    # Crop center and resize to 120x120
                    w, h = photo_img.size
                    min_dim = min(w, h)
                    left = (w - min_dim) / 2
                    top = (h - min_dim) / 2
                    photo_img = photo_img.crop((left, top, left + min_dim, top + min_dim))
                    photo_img = photo_img.resize((120, 120), Image.Resampling.LANCZOS)
                    # Paste onto white background to drop alpha
                    bg = Image.new("RGB", photo_img.size, (255, 255, 255))
                    bg.paste(photo_img, mask=photo_img.split()[3])
                    card.paste(bg, (140, 100))
                except Exception as e:
                    logger.error(f"Failed to process photo for ID card: {e}")

            # Draw Student Info
            start_y = 250
            line_height = 40
            info = [
                ("Name:", student.full_name),
                ("Admission No:", student.admission_number),
                ("Course:", student.course),
                ("Batch:", student.current_batch_name or "Not Assigned"),
            ]
            for i, (label, value) in enumerate(info):
                y = start_y + (i * line_height)
                draw.text((40, y), label, font=label_font, fill=(107, 114, 128))  # gray-500
                draw.text((150, y), str(value), font=value_font, fill=(17, 24, 39))  # gray-900

            # Paste QR Code
            qr_display = qr_img.resize((120, 120), Image.Resampling.LANCZOS)
            card.paste(qr_display, (140, 420))

            # Footer
            draw.rectangle([(0, 560), (400, 600)], fill=(243, 244, 246))
            draw.text((200, 580), "Insight Institute", font=label_font, fill=(107, 114, 128), anchor="mm")

            # Save full card to buffer
            card_buffer = io.BytesIO()
            card.save(card_buffer, format='PNG')
            card_buffer.seek(0)
            
            id_card.card_image.save(
                f"{student.admission_number}_card.png",
                ContentFile(card_buffer.read()),
                save=False,
            )
        except Exception as e:
            logger.error(f"Failed to generate full visual ID card: {e}")

        id_card.save()

        logger.info(f"ID card {'created' if created else 'regenerated'} for {student.admission_number}")
        return id_card

    # ── Course Upgrade: CSEET → CS Executive ─────────────────────────────────

    COURSE_UPGRADE_TRANSITIONS = {
        'cseet': 'cs_executive',
        'cs_executive': 'cs_professional',
    }
    COURSE_DISPLAY_NAMES = {
        'cseet': 'CSEET',
        'cs_executive': 'CS Executive',
        'cs_professional': 'CS Professional',
    }
    COURSE_SEARCH_KEYWORDS = {
        'cseet': ('CSEET', 'cseet'),
        'cs_executive': ('CS Executive', 'executive', 'CS_EXECUTIVE'),
        'cs_professional': ('CS Professional', 'professional', 'CS_PROFESSIONAL'),
    }

    @staticmethod
    def _resolve_upgrade_course(target_course: str, organization=None):
        """Resolve the active Course object for target_course (org-scoped when available)."""
        from batches.models import Course

        qs = Course.objects.filter(is_active=True)
        if organization:
            org_qs = qs.filter(organization=organization)
            if org_qs.exists():
                qs = org_qs

        keywords = StudentService.COURSE_SEARCH_KEYWORDS.get(target_course, (target_course,))
        course = qs.filter(levels__course_type=target_course).first()
        if course:
            return course
        for kw in keywords:
            course = qs.filter(levels__name__icontains=kw).first()
            if course:
                return course
        for kw in keywords:
            course = qs.filter(name__icontains=kw).first()
            if course:
                return course
        return qs.first()

    @staticmethod
    def _resolve_cs_exec_course(organization=None):
        """Backwards-compatible wrapper for resolving the active CS Executive Course."""
        return StudentService._resolve_upgrade_course('cs_executive', organization=organization)

    @staticmethod
    def _resolve_or_create_upgrade_batch(
        student: 'Student',
        target_course: str,
        group_module: str,
        batch_attempt: str,
        attempt_year: int,
        create_if_missing: bool = True,
        preferred_batch=None,
    ):
        """
        Find an active batch for `target_course` with free capacity for the student's
        branch/attempt/module/year, or auto-create one when create_if_missing=True.
        """
        from batches.models import Batch, BatchSequenceCounter
        from batches.services import get_batch_dates
        from django.db.models import Count, Q
        from django.utils import timezone
        from leads.models import COURSE_TYPE_CHOICES

        course_type = target_course
        target_display = StudentService.COURSE_DISPLAY_NAMES.get(course_type, course_type)
        branch = student.branch
        organization = getattr(branch, 'organization', None) if branch else None
        today = timezone.now().date()

        if preferred_batch is not None:
            enrolled = preferred_batch.batch_students.count()
            if (
                (preferred_batch.is_active or preferred_batch.is_auto_created)
                and (preferred_batch.end_date is None or preferred_batch.end_date >= today)
                and enrolled < preferred_batch.max_students
            ):
                return preferred_batch

        course_obj = StudentService._resolve_upgrade_course(course_type, organization=organization)
        if course_obj is None:
            raise ValueError(f"No active Course found for {target_display}. Please create one first.")

        def _norm(text):
            return (text or '').upper().replace(' ', '').replace('_', '')

        wanted = {_norm(course_type), _norm(dict(COURSE_TYPE_CHOICES).get(course_type, ''))}
        other_tokens = {
            _norm(other_c)
            for other_c in StudentService.COURSE_DISPLAY_NAMES
            if other_c != course_type
        } | {
            _norm(dict(COURSE_TYPE_CHOICES).get(other_c, ''))
            for other_c in StudentService.COURSE_DISPLAY_NAMES
            if other_c != course_type
        }
        other_tokens.discard('')

        common_qs = Batch.objects.filter(
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            group_module=group_module,
            end_date__gte=today,
        ).filter(Q(is_active=True) | Q(is_auto_created=True))
        if branch:
            common_qs = common_qs.filter(branch=branch)
        else:
            common_qs = common_qs.filter(branch__isnull=True)

        fs_batches = [
            b for b in common_qs.filter(
                fee_structure__isnull=False, fee_structure__level__isnull=False
            ).select_related('fee_structure__level')
            if (
                _norm(b.fee_structure.level.course_type) in wanted
                or _norm(b.fee_structure.level.name) in wanted
            )
        ]
        fs_ids = [b.id for b in fs_batches]

        # For legacy/auto-created batches without a fee_structure, guard against matching
        # batches belonging to another course level under the same parent Course.
        has_other_levels = course_obj.levels.exclude(course_type=course_type).exists()
        legacy_ids = []
        for b in common_qs.filter(course=course_obj, fee_structure__isnull=True):
            norm_name = _norm(b.name)
            if any(tok in norm_name for tok in other_tokens):
                continue
            if has_other_levels and not any(tok in norm_name for tok in wanted if tok):
                continue
            legacy_ids.append(b.id)

        candidates = (
            Batch.objects.filter(Q(id__in=fs_ids) | Q(id__in=legacy_ids))
            .distinct()
            .annotate(enrolled_count=Count('batch_students'))
            .order_by('created_at')
        )

        for candidate in candidates:
            if candidate.enrolled_count < candidate.max_students:
                return candidate

        if not create_if_missing:
            return None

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

        branch_prefix = ''
        if branch and getattr(branch, 'name', None):
            try:
                parts = branch.name.split('-')
                branch_prefix = (
                    f"{parts[-1].lstrip('0') or '0'}" if len(parts) >= 2
                    else branch.name[:3].upper()
                )
            except Exception:
                branch_prefix = 'BXX'

        gm_part = group_module.upper() if group_module else ''
        base = f"{course_type.upper()}_{batch_attempt.upper()}_{year_suffix}_{gm_part}_{sequence}"
        batch_name = f"{branch_prefix}_{base}" if branch_prefix else base

        batch_start, batch_end = get_batch_dates(
            course=course_type,
            batch_attempt=batch_attempt,
            group_module=group_module,
            attempt_year=attempt_year,
        )
        if batch_start < today:
            batch_start = today

        new_batch = Batch.objects.create(
            course=course_obj,
            name=batch_name,
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            group_module=group_module,
            auto_sequence=sequence,
            is_auto_created=True,
            is_active=False,  # stays inactive until start_date auto-activation or manual activation
            start_date=batch_start,
            end_date=batch_end,
            organization=organization,
            branch=branch,
        )
        logger.info(
            f"[CourseUpgrade] Created new {target_display} batch {new_batch.name} "
            f"for student {student.admission_number}"
        )
        return new_batch

    @staticmethod
    def _resolve_or_create_cs_exec_batch(
        student: 'Student',
        group_module: str,
        batch_attempt: str,
        attempt_year: int,
        create_if_missing: bool = True,
        preferred_batch=None,
    ):
        """Backwards-compatible wrapper for CS Executive batch resolution."""
        return StudentService._resolve_or_create_upgrade_batch(
            student=student,
            target_course='cs_executive',
            group_module=group_module,
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            create_if_missing=create_if_missing,
            preferred_batch=preferred_batch,
        )

    @staticmethod
    @transaction.atomic
    def initiate_upgrade(
        student: 'Student',
        group_module: str,
        batch_attempt: str,
        acting_user=None,
        fee_structure_id=None,
        batch_id=None,
        notes: str = '',
        to_course: str = None,
        result_document=None,
        attempt_year: int = None,
    ) -> 'CourseUpgrade':
        """
        Initiates a course upgrade along the supported progression path
        (CSEET → CS Executive, CS Executive → CS Professional):
          1. Validates student is on an upgradeable course and has no pending upgrade.
          2. Finds matching FeeStructure and creates StudentFee + default InstallmentPlan.
          3. Pre-links an existing target-course batch if available (or leaves None to
             auto-create upon payment confirmation).
          4. Creates and returns a CourseUpgrade record (`status='payment_pending'`).
        The student is NOT transferred until payment is verified/confirmed.
        """
        from datetime import timedelta
        from decimal import Decimal
        from django.db.models import Q
        from django.utils import timezone
        from fees.models import FeeStructure, InstallmentItem, InstallmentPlan, StudentFee
        from fees.utils import get_installment_plan_status
        from batches.models import Batch
        from batches.services import get_exam_attempt_year

        from_course = student.course
        expected_target = StudentService.COURSE_UPGRADE_TRANSITIONS.get(from_course)
        if not expected_target:
            raise ValueError(
                f"Student {student.admission_number} is on course '{from_course}', "
                "which cannot be upgraded further. Supported upgrades: "
                "CSEET → CS Executive, CS Executive → CS Professional."
            )

        if to_course and to_course != expected_target:
            from_label = StudentService.COURSE_DISPLAY_NAMES.get(from_course, from_course)
            expected_label = StudentService.COURSE_DISPLAY_NAMES.get(expected_target, expected_target)
            requested_label = StudentService.COURSE_DISPLAY_NAMES.get(to_course, to_course)
            raise ValueError(
                f"Invalid upgrade target '{requested_label}' for a {from_label} student. "
                f"Allowed next course is '{expected_label}' ({expected_target})."
            )

        pending = CourseUpgrade.objects.filter(
            student=student,
            status__in=['payment_pending', 'payment_submitted'],
        ).first()
        if pending:
            raise ValueError(
                f"Student {student.admission_number} already has a pending upgrade "
                f"(id={pending.id}, status={pending.status})."
            )

        already_completed = CourseUpgrade.objects.filter(
            student=student,
            from_course=from_course,
            to_course=expected_target,
            status='completed',
        ).first()
        if already_completed:
            from_label = StudentService.COURSE_DISPLAY_NAMES.get(from_course, from_course)
            expected_label = StudentService.COURSE_DISPLAY_NAMES.get(expected_target, expected_target)
            raise ValueError(
                f"Student {student.admission_number} has already completed an upgrade from "
                f"{from_label} to {expected_label} (id={already_completed.id}). "
                "Their new batch is assigned and will become primary once the current batch completes."
            )

        course_type = expected_target
        target_display = StudentService.COURSE_DISPLAY_NAMES.get(course_type, course_type)
        branch = student.branch
        organization = getattr(branch, 'organization', None) if branch else None
        today = timezone.now().date()

        if attempt_year is None:
            attempt_year = get_exam_attempt_year(
                course=course_type,
                batch_attempt=batch_attempt,
                group_module=group_module,
                form_date=today,
            )

        course_obj = StudentService._resolve_upgrade_course(course_type, organization=organization)
        if course_obj is None:
            raise ValueError(f"No active Course found for {target_display}. Please create one first.")

        # ── Resolve FeeStructure (required because StudentFee.fee_structure is NOT NULL) ──
        fs = None
        if fee_structure_id:
            try:
                fs = FeeStructure.objects.get(id=fee_structure_id, is_active=True)
            except FeeStructure.DoesNotExist:
                raise ValueError(f"FeeStructure {fee_structure_id} not found or inactive.")
        else:
            base_fs = FeeStructure.objects.filter(is_active=True, is_combo=False)
            if organization:
                org_fs = base_fs.filter(
                    Q(course__organization=organization) | Q(course__organization__isnull=True)
                )
                if org_fs.exists():
                    base_fs = org_fs

            target_q = Q(level__course_type=course_type)
            for kw in StudentService.COURSE_SEARCH_KEYWORDS.get(course_type, ()):
                target_q |= Q(level__name__icontains=kw) | Q(name__icontains=kw)

            target_fs = base_fs.filter(target_q)
            if not target_fs.exists():
                other_q = Q()
                for other_course in StudentService.COURSE_DISPLAY_NAMES:
                    if other_course == course_type:
                        continue
                    other_q |= Q(level__course_type=other_course)
                    for kw in StudentService.COURSE_SEARCH_KEYWORDS.get(other_course, ()):
                        other_q |= Q(level__name__icontains=kw) | Q(name__icontains=kw)
                target_fs = base_fs.filter(course=course_obj).exclude(other_q)

            fs = (
                target_fs.filter(attempt=batch_attempt, group_module=group_module, year=attempt_year).first()
                or target_fs.filter(attempt=batch_attempt, group_module=group_module).first()
                or target_fs.filter(group_module=group_module, year=attempt_year).first()
                or target_fs.filter(group_module=group_module).first()
                or target_fs.filter(attempt=batch_attempt, year=attempt_year).first()
                or target_fs.filter(attempt=batch_attempt).first()
                or target_fs.filter(year=attempt_year).first()
                or target_fs.first()
            )

        if fs is None:
            raise ValueError(
                f"No active {target_display} FeeStructure found. "
                f"Please create a {target_display} FeeStructure or pass fee_structure_id."
            )

        # Create StudentFee + default InstallmentPlan/Item (mirrors fees.services.create_student_fee)
        due_date = today + timedelta(days=30)
        student_fee = StudentFee.objects.create(
            student=student,
            fee_structure=fs,
            total_amount=fs.total_amount,
            discount=Decimal('0'),
            amount_paid=Decimal('0'),
            status='approval_pending',
            due_date=due_date,
        )
        level_name = (
            (fs.level.name if fs.level_id else '')
            or (fs.course.name if fs.course_id else '')
            or target_display
        )
        plan_status = get_installment_plan_status(level_name, 1)
        plan = InstallmentPlan.objects.create(
            student_fee=student_fee,
            created_by=acting_user,
            status=plan_status,
        )
        InstallmentItem.objects.create(
            plan=plan,
            amount=student_fee.total_amount,
            due_date=due_date,
            is_paid=False,
        )

        # Resolve optional explicit batch or existing matching batch (do NOT create a new
        # batch prematurely before payment is confirmed; complete_upgrade creates it if missing)
        preferred_batch = None
        if batch_id:
            try:
                preferred_batch = Batch.objects.filter(
                    Q(is_active=True) | Q(is_auto_created=True)
                ).get(id=batch_id)
            except Batch.DoesNotExist:
                raise ValueError(f"Batch {batch_id} not found or inactive.")
        else:
            preferred_batch = StudentService._resolve_or_create_upgrade_batch(
                student=student,
                target_course=course_type,
                group_module=group_module,
                batch_attempt=batch_attempt,
                attempt_year=attempt_year,
                create_if_missing=False,
            )

        upgrade = CourseUpgrade.objects.create(
            student=student,
            from_course=from_course,
            to_course=course_type,
            group_module=group_module,
            batch_attempt=batch_attempt,
            attempt_year=attempt_year,
            new_batch=preferred_batch,
            student_fee=student_fee,
            status='payment_pending',
            initiated_by=acting_user,
            result_document=result_document,
            notes=notes,
        )
        logger.info(
            f"[CourseUpgrade] Initiated upgrade {upgrade.id} for student "
            f"{student.admission_number} ({from_course} → {course_type}, fee=₹{fs.total_amount}, "
            f"pre_batch={preferred_batch.name if preferred_batch else 'will auto-create on payment'})"
        )
        return upgrade

    @staticmethod
    @transaction.atomic
    def complete_upgrade(
        upgrade: 'CourseUpgrade',
        acting_user=None,
        require_verified_payment: bool = True,
    ) -> 'CourseUpgrade':
        """
        Completes the course upgrade ONLY after payment is verified:
          - Verifies that the linked StudentFee has at least one verified/approved/credited Payment
          - Finds or auto-creates a target-course batch with room
          - Updates Student.course, group_module, batch_attempt, batch, current_batch_name
          - Enrols in BatchStudent & logs BatchHistory
          - Marks upgrade.status = 'completed'
        """
        from batches.models import BatchStudent
        from django.utils import timezone
        from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES

        upgrade = CourseUpgrade.objects.select_for_update(of=('self',)).select_related(
            'student', 'new_batch', 'student_fee'
        ).get(pk=upgrade.pk)

        if upgrade.status == 'completed':
            return upgrade
        if upgrade.status == 'cancelled':
            raise ValueError(f"Upgrade {upgrade.id} is cancelled and cannot be completed.")

        if require_verified_payment and upgrade.student_fee_id:
            has_verified_payment = Payment.objects.filter(
                student_fee_id=upgrade.student_fee_id,
                status__in=FINAL_APPROVED_PAYMENT_STATUSES,
            ).exists()
            if not has_verified_payment:
                raise ValueError(
                    "Cannot complete course upgrade: payment for the upgrade fee "
                    "has not been verified yet."
                )

        student = upgrade.student
        target_course = upgrade.to_course or 'cs_executive'
        from_display = StudentService.COURSE_DISPLAY_NAMES.get(upgrade.from_course, upgrade.from_course)
        to_display = StudentService.COURSE_DISPLAY_NAMES.get(target_course, target_course)

        today = timezone.now().date()
        attempt_year = upgrade.attempt_year or today.year
        new_batch = StudentService._resolve_or_create_upgrade_batch(
            student=student,
            target_course=target_course,
            group_module=upgrade.group_module,
            batch_attempt=upgrade.batch_attempt,
            attempt_year=attempt_year,
            create_if_missing=True,
            preferred_batch=upgrade.new_batch,
        )

        # Ensure the student's current running batch (if any) stays in BatchStudent
        old_batch = student.batch
        if old_batch:
            BatchStudent.objects.get_or_create(batch=old_batch, student=student)

        if new_batch:
            BatchStudent.objects.get_or_create(batch=new_batch, student=student)

        old_batch_is_running = bool(
            old_batch is not None
            and old_batch.is_active
            and (old_batch.end_date is None or old_batch.end_date >= today)
            and (new_batch is None or old_batch.id != new_batch.id)
        )

        if old_batch_is_running:
            # Dual-batch mode (Option A): keep student's primary course & batch on the
            # currently running batch while assigning the new upgraded batch in BatchStudent.
            BatchHistory.objects.create(
                student=student,
                batch_name=new_batch.name if new_batch else f'{to_display} (no batch)',
                reason=(
                    f'Course upgrade from {from_display} to {to_display}: '
                    f'assigned new batch while current batch {old_batch.name} remains active '
                    f'(upgrade id={upgrade.id})'
                ),
                changed_by=acting_user,
            )
        else:
            Student.objects.filter(pk=student.pk).update(
                course=target_course,
                group_module=upgrade.group_module,
                batch_attempt=upgrade.batch_attempt,
                batch=new_batch,
                current_batch_name=new_batch.name if new_batch else '',
            )
            student.course = target_course
            student.group_module = upgrade.group_module
            student.batch_attempt = upgrade.batch_attempt
            student.batch = new_batch
            student.current_batch_name = new_batch.name if new_batch else ''

            BatchHistory.objects.create(
                student=student,
                batch_name=new_batch.name if new_batch else f'{to_display} (no batch)',
                reason=f'Course upgrade from {from_display} to {to_display} (upgrade id={upgrade.id})',
                changed_by=acting_user,
            )

        upgrade.new_batch = new_batch
        upgrade.status = 'completed'
        upgrade.completed_at = timezone.now()
        upgrade.completed_by = acting_user
        upgrade.save(update_fields=['new_batch', 'status', 'completed_at', 'completed_by'])

        logger.info(
            f"[CourseUpgrade] Completed upgrade {upgrade.id}: "
            f"student {student.admission_number} → {to_display} "
            f"batch={new_batch.name if new_batch else 'N/A'} "
            f"(dual_batch_mode={old_batch_is_running})"
        )
        return upgrade

    @staticmethod
    @transaction.atomic
    def sync_completed_upgrade_promotions(today=None) -> int:
        """
        Promotes students whose CourseUpgrade is already completed (dual-batch mode)
        once their previous running batch has ended (end_date < today) or been
        deactivated (is_active=False).
        Returns the number of students promoted.
        """
        from django.utils import timezone

        if today is None:
            today = timezone.now().date()

        promoted = 0
        completed_upgrades = (
            CourseUpgrade.objects
            .filter(status='completed')
            .select_related('student', 'student__batch', 'new_batch')
            .order_by('completed_at')
        )
        for upgrade in completed_upgrades:
            student = upgrade.student
            # Skip if already promoted to target course (or further)
            if student.course != upgrade.from_course:
                continue

            current_batch = student.batch
            old_still_running = bool(
                current_batch is not None
                and current_batch.is_active
                and (current_batch.end_date is None or current_batch.end_date >= today)
                and (upgrade.new_batch_id is None or current_batch.id != upgrade.new_batch_id)
            )
            if old_still_running:
                continue

            target_course = upgrade.to_course
            new_batch = upgrade.new_batch
            from_display = StudentService.COURSE_DISPLAY_NAMES.get(upgrade.from_course, upgrade.from_course)
            to_display = StudentService.COURSE_DISPLAY_NAMES.get(target_course, target_course)

            Student.objects.filter(pk=student.pk).update(
                course=target_course,
                group_module=upgrade.group_module,
                batch_attempt=upgrade.batch_attempt,
                batch=new_batch,
                current_batch_name=new_batch.name if new_batch else '',
            )
            BatchHistory.objects.create(
                student=student,
                batch_name=new_batch.name if new_batch else f'{to_display} (no batch)',
                reason=(
                    f'Primary course promoted from {from_display} to {to_display} '
                    f'after previous batch completed (upgrade id={upgrade.id})'
                ),
                changed_by=None,
            )
            promoted += 1
            logger.info(
                f"[CourseUpgrade] Promoted student {student.admission_number} "
                f"from {upgrade.from_course} → {target_course} (batch={new_batch.name if new_batch else 'N/A'})"
            )
        return promoted

    @staticmethod
    @transaction.atomic
    def cancel_upgrade(upgrade: 'CourseUpgrade', acting_user=None, reason: str = '') -> 'CourseUpgrade':
        """Cancel a pending upgrade and clean up unpaid fee if no payments exist."""
        from fees.models import FINAL_APPROVED_PAYMENT_STATUSES

        if upgrade.status in ('completed', 'cancelled'):
            raise ValueError(f"Upgrade {upgrade.id} is already {upgrade.status}.")
        if upgrade.student_fee_id and upgrade.student_fee.payments.filter(status__in=FINAL_APPROVED_PAYMENT_STATUSES).exists():
            raise ValueError(
                f"Cannot cancel upgrade {upgrade.id}: a verified payment already exists on its fee."
            )

        fee_to_delete = None
        if upgrade.student_fee_id and not upgrade.student_fee.payments.exists():
            fee_to_delete = upgrade.student_fee

        upgrade.status = 'cancelled'
        if fee_to_delete:
            upgrade.student_fee = None
        if reason:
            upgrade.notes = (upgrade.notes + f'\nCancelled: {reason}').strip()
        upgrade.save(update_fields=['status', 'student_fee', 'notes'])

        if fee_to_delete:
            fee_to_delete.delete()

        logger.info(
            f"[CourseUpgrade] Cancelled upgrade {upgrade.id} for {upgrade.student.admission_number}"
        )
        return upgrade

    @staticmethod
    def get_qr_identity_data(student: Student, request=None) -> dict:
        """
        Returns the dict consumed by QRIdentitySerializer.
        Generates the ID card on-the-fly if missing and photo is available.
        """
        def abs_url(field):
            if field and request:
                return request.build_absolute_uri(field.url)
            return None

        id_card = None
        if not hasattr(student, 'id_card') or student.id_card is None:
            # if student.has_photo:
            try:
                id_card = StudentService.generate_id_card(student)
            except Exception as exc:
                logger.error(f"On-demand ID card generation failed: {exc}")
        else:
            id_card = student.id_card

        return {
            'student_id'       : student.id,
            'admission_number' : student.admission_number,
            'full_name'        : student.full_name,
            'course'           : student.course,
            'batch_name': student.current_batch_name or None,
            'branch_name'      : student.branch.name if student.branch else None,
            'photo_url'        : abs_url(student.photo),
            'qr_payload'       : str(student.id),
            'qr_image_url'     : abs_url(id_card.qr_image) if id_card else None,
            'card_image_url'   : abs_url(id_card.card_image) if id_card else None,
            'generated_at'     : id_card.generated_at if id_card else None,
            'is_active'        : id_card.is_active if id_card else False,
        }