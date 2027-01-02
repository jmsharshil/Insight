import logging
import re

from django.db import transaction

from auth_user.models import User
from auth_user.utils import (
    generate_temporary_password,
    send_student_login_credentials,
    send_parent_login_credentials,
)
from .models import Admission, AdmissionStatusHistory

logger = logging.getLogger(__name__)


def _first_user_branch(user):
    """Return a user's primary branch or first active multi-branch, if any."""
    if not user or not getattr(user, 'is_authenticated', True):
        return None
    if getattr(user, 'branch_id', None):
        return user.branch
    branches_mgr = getattr(user, 'branches', None)
    if branches_mgr is not None:
        return branches_mgr.filter(is_deleted=False, is_active=True).first() or branches_mgr.filter(is_deleted=False).first()
    return None


def resolve_admission_branch(admission, user=None):
    """
    Resolve the best Branch for an Admission when admission.branch is missing:
      1. admission.branch (if already set)
      2. admission.lead.branch
      3. assigned_counsellor / counsellor / lead.assigned_to / lead.counsellor branch
      4. acting user's branch
      5. active branch within any resolved user/counsellor organization
      6. active non-deleted fallback branch
    """
    if getattr(admission, 'branch_id', None):
        return admission.branch

    lead = getattr(admission, 'lead', None)
    if lead is not None and getattr(lead, 'branch_id', None):
        return lead.branch

    candidate_users = [
        getattr(admission, 'assigned_counsellor', None),
        getattr(admission, 'counsellor', None),
        getattr(lead, 'assigned_to', None) if lead is not None else None,
        getattr(lead, 'counsellor', None) if lead is not None else None,
        user if (user is not None and getattr(user, 'is_authenticated', False)) else None,
    ]
    for candidate in candidate_users:
        branch = _first_user_branch(candidate)
        if branch is not None:
            return branch

    from branch.models import Branch
    for candidate in candidate_users:
        org = getattr(candidate, 'organization', None) if candidate is not None else None
        if org is not None:
            org_branch = (
                Branch.objects.filter(organization=org, is_deleted=False, is_active=True).first()
                or Branch.objects.filter(organization=org, is_deleted=False).first()
            )
            if org_branch is not None:
                return org_branch

    return (
        Branch.objects.filter(is_deleted=False, is_active=True).first()
        or Branch.objects.filter(is_deleted=False).first()
    )


def ensure_admission_branch(admission, user=None):
    """Resolve and persist admission.branch (and lead.branch if missing)."""
    branch = resolve_admission_branch(admission, user=user)
    if branch is not None and admission.branch_id != branch.id:
        admission.branch = branch
        admission.save(update_fields=['branch', 'updated_at'])
    lead = getattr(admission, 'lead', None)
    if lead is not None and getattr(lead, 'branch_id', None) is None and branch is not None:
        lead.branch = branch
        lead.save(update_fields=['branch', 'updated_at'])
    return branch


def sync_admission_branch_to_related(admission, force_lead_sync=False):
    """
    Keep linked Lead, Student, Student User, and Parent User(s) aligned with
    the Admission's selected branch (and its organization).
    """
    branch = getattr(admission, 'branch', None)
    if branch is None:
        return None
    org = getattr(branch, 'organization', None)

    lead = getattr(admission, 'lead', None)
    if lead is not None and (force_lead_sync or getattr(lead, 'branch_id', None) is None):
        if lead.branch_id != branch.id:
            lead.branch = branch
            lead.save(update_fields=['branch', 'updated_at'])

    student = getattr(admission, 'student_profile', None)
    if student is not None:
        if student.branch_id != branch.id:
            student.branch = branch
            student.save(update_fields=['branch', 'updated_at'])

        stu_user = getattr(student, 'user', None)
        if stu_user is not None:
            u_fields = []
            if stu_user.branch_id != branch.id:
                stu_user.branch = branch
                u_fields.append('branch')
            if org is not None and stu_user.organization_id != org.id:
                stu_user.organization = org
                u_fields.append('organization')
            if u_fields:
                stu_user.save(update_fields=u_fields)
            if hasattr(stu_user, 'branches'):
                stu_user.branches.set([branch])

        for pl in student.parent_links.select_related('parent').all():
            p_user = pl.parent
            if p_user is not None:
                p_fields = []
                if p_user.branch_id != branch.id:
                    p_user.branch = branch
                    p_fields.append('branch')
                if org is not None and p_user.organization_id != org.id:
                    p_user.organization = org
                    p_fields.append('organization')
                if p_fields:
                    p_user.save(update_fields=p_fields)
                if hasattr(p_user, 'branches'):
                    p_user.branches.add(branch)

    return branch


def resolve_admission_organization(admission, branch=None, user=None):
    """Resolve the Organization for an Admission from its branch or related users."""
    target_branch = branch or getattr(admission, 'branch', None)
    if target_branch is not None and getattr(target_branch, 'organization_id', None):
        return target_branch.organization

    lead = getattr(admission, 'lead', None)
    candidate_users = [
        getattr(admission, 'assigned_counsellor', None),
        getattr(admission, 'counsellor', None),
        getattr(lead, 'assigned_to', None) if lead is not None else None,
        getattr(lead, 'counsellor', None) if lead is not None else None,
        user if (user is not None and getattr(user, 'is_authenticated', False)) else None,
    ]
    for candidate in candidate_users:
        org = getattr(candidate, 'organization', None) if candidate is not None else None
        if org is not None:
            return org
    return None


class AdmissionService:

    # ── Counsellor Assignment ─────────────────────────────────────

    @staticmethod
    def get_next_counsellor():
        from core.utils import get_role_filter_q
        counsellors = list(
            User.objects.filter(get_role_filter_q('counsellor'), is_active=True).order_by('id')
        )

        if not counsellors:
            logger.warning("No active counsellors found for auto-assignment.")
            return None

        if len(counsellors) == 1:
            return counsellors[0]

        # Find the last assigned counsellor from the most recent admission
        last_admission = (
            Admission.objects
            .filter(assigned_counsellor__isnull=False)
            .order_by('-submitted_at')
            .values_list('assigned_counsellor_id', flat=True)
            .first()
        )

        if last_admission is None:
            # No previous assignment — start with the first counsellor
            return counsellors[0]

        # Find the index of the last assigned counsellor
        counsellor_ids = [c.id for c in counsellors]
        try:
            last_index = counsellor_ids.index(last_admission)
            # Rotate to the next counsellor
            next_index = (last_index + 1) % len(counsellors)
        except ValueError:
            # Last assigned counsellor no longer active/exists — start from first
            next_index = 0

        return counsellors[next_index]

    # ── Create Admission ──────────────────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def create_admission(validated_data: dict, user=None) -> Admission:
        """
        Creates an Admission record with status='form_pending'.
        Auto-assigns a counsellor via round-robin if none is provided.
        No login credentials are created at this stage —
        credentials are only issued when the counsellor sets status to 'enrolled'.
        """
        lead_id = validated_data.pop('lead_id', None)
        lead = None

        if lead_id:
            from leads.models import Lead
            lead = Lead.objects.filter(id=lead_id).first()

        # Inherit incentive source, school, and staff role attributions from linked Lead if not explicitly passed
        if lead is not None:
            if not validated_data.get('incentive_source') and getattr(lead, 'incentive_source_id', None):
                validated_data['incentive_source'] = lead.incentive_source
            if not validated_data.get('school') and getattr(lead, 'school_id', None):
                validated_data['school'] = lead.school
            if not validated_data.get('school_name_manual') and getattr(lead, 'school_name_manual', ''):
                validated_data['school_name_manual'] = lead.school_name_manual
            for role_field in ('tele_caller', 'counsellor', 'sales_person', 'front_desk'):
                if not validated_data.get(role_field) and getattr(lead, f'{role_field}_id', None):
                    validated_data[role_field] = getattr(lead, role_field)
            if getattr(lead, 'role_attributions', None):
                merged_attr = dict(lead.role_attributions)
                merged_attr.update(validated_data.get('role_attributions') or {})
                validated_data['role_attributions'] = merged_attr

        # Build document fields separately (FileField objects)
        DOC_FIELDS = [
            'doc_signature', 'doc_photo', 'doc_dob_certificate', 'doc_id_card',
            'doc_twelfth_receipt', 'doc_twelfth_marksheet', 'doc_category_cert',
        ]
        doc_data = {k: validated_data.pop(k) for k in DOC_FIELDS if k in validated_data}

        # Auto-assign counsellor if not already provided
        if 'assigned_counsellor' not in validated_data or validated_data.get('assigned_counsellor') is None:
            validated_data['assigned_counsellor'] = AdmissionService.get_next_counsellor()

        admission = Admission(lead=lead, **validated_data)

        # Save once to get a PK (needed for the upload path)
        admission.save()

        # Attach documents now that we have an ID
        for field, file in doc_data.items():
            setattr(admission, field, file)
        admission.save()

        # Record initial status history
        counsellor_name = (
            admission.assigned_counsellor.name
            if admission.assigned_counsellor else 'Unassigned'
        )
        AdmissionStatusHistory.objects.create(
            admission=admission,
            status=admission.status,
            changed_by=user,
            note=f'Admission submitted — assigned to {counsellor_name} for review.',
        )

        return admission

    # ── Update Admission Status ───────────────────────────────────────────────

    @staticmethod
    @transaction.atomic
    def update_status(admission: Admission, new_status: str, note: str = '', user=None):
        """
        Updates admission status. When status changes to 'enrolled',
        automatically creates student + parent login accounts and sends credentials.
        """
        old_status = admission.status

        admission.status = new_status
        admission.note = note
        admission.save(update_fields=['status', 'note', 'updated_at'])

        AdmissionStatusHistory.objects.create(
            admission=admission,
            status=new_status,
            changed_by=user,
            note=note,
        )

        # Trigger credential creation + payment receipt (especially for online payments)
        # when status becomes 'enrolled'. This ensures receipts and credentials
        # are sent even if WhatsApp Level-2 approval uses update_status().
        from auth_user.models import User as AuthUser
        from django.utils import timezone
        from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
        from fees.services import send_payment_receipt

        student_user_exists = (
            AuthUser.objects.filter(email__iexact=admission.email, role='student').exists()
            if admission.email else False
        )
        if new_status == 'enrolled' and (old_status != 'enrolled' or not student_user_exists):
            try:
                AdmissionService._create_user_accounts(admission, acting_user=user)

                # Ensure active (non-bounced, non-rejected) Payment record exists and send receipt.
                # Never mutate terminal failed payments (bounced cheques / rejected payments) into verified.
                payment = (
                    Payment.objects.filter(admission=admission)
                    .exclude(status__in=('bounced', 'rejected'))
                    .order_by('-created_at')
                    .first()
                )
                if not payment:
                    pc = str(getattr(admission, 'payment_choice', '') or '').strip().lower()
                    if getattr(admission, 'razorpay_payment_id', None) or pc in ('online', 'razorpay', 'upi', 'link'):
                        mapped_mode = 'online'
                    elif pc == 'cash':
                        mapped_mode = 'cash'
                    elif pc in ('cheque', 'check'):
                        mapped_mode = 'cheque'
                    else:
                        mapped_mode = 'online'
                    payment = Payment.objects.create(
                        admission=admission,
                        amount=admission.payment_amount or admission.total_fees or 0,
                        payment_mode=mapped_mode,
                        transaction_ref=admission.transaction_id or '',
                        payment_proof=getattr(admission, 'payment_screenshot', None),
                        status='verified',
                        recorded_by=user,
                        verified_by=user,
                        verified_at=timezone.now(),
                        payment_date=timezone.now().date(),
                        note='Auto-created on enrollment via WhatsApp/Status update.',
                    )
                else:
                    if payment.status not in FINAL_APPROVED_PAYMENT_STATUSES:
                        payment.status = 'verified'
                        if not payment.verified_at:
                            payment.verified_at = timezone.now()
                        if not payment.verified_by and user:
                            payment.verified_by = user
                        payment.save(update_fields=['status', 'verified_at', 'verified_by', 'updated_at'])

                # Only dispatch receipt if payment is final-approved, linked to a student, and not yet generated.
                # Full enrollment pipelines (complete_admission_enrollment, PaymentVerifyView, Razorpay)
                # dispatch the official receipt after creating and linking the Student profile.
                if (
                    payment
                    and payment.status in FINAL_APPROVED_PAYMENT_STATUSES
                    and getattr(payment, 'student_id', None)
                    and not payment.payment_document
                ):
                    send_payment_receipt(payment)
                    logger.info(f"Payment receipt dispatched for admission {admission.id}")

                logger.info(
                    f"Student enrolled — credentials created for admission {admission.id}"
                )
            except Exception as e:
                logger.error(
                    f"Failed to create user accounts or send receipt for admission {admission.id}: {e}",
                    exc_info=True,
                )
                # Don't re-raise — status is already saved.

        return admission

    # ── Complete Admission Enrollment (Level 2 / Full Pipeline) ───────────────

    @staticmethod
    def complete_enrollment(admission: Admission, acting_user=None, note=''):
        """
        Unified Level 2 enrollment handler:
        1. Sets status to 'enrolled' & updates status history
        2. Ensures student and parent user accounts exist & dispatches login credentials
        3. Creates Student master profile linked to admission and student user
        4. Updates payment history entry to 'payment_approved' / 'verified'
        5. Synchronizes or creates Payment record, marks status='verified', student=student
        6. Updates student fee status if student_fee is linked
        7. Sends payment receipt email & WhatsApp with PDF
        8. Marks approval notifications as read
        """
        from django.utils import timezone
        from auth_user.models import User as AuthUser
        from .models import AdmissionStatusHistory

        # 0. Ensure branch is resolved before creating users/student/batch
        resolved_branch = ensure_admission_branch(admission, user=acting_user)
        resolved_org = resolve_admission_organization(admission, branch=resolved_branch, user=acting_user)

        # 1. Update status to 'enrolled'
        if admission.status != 'enrolled':
            admission.status = 'enrolled'
            if note:
                admission.note = note
            admission.save(update_fields=['status', 'note', 'updated_at'])
            AdmissionStatusHistory.objects.create(
                admission=admission,
                status='enrolled',
                changed_by=acting_user,
                note=note or 'Admission enrolled.',
            )

        # 2. Ensure Student & Parent User Accounts & Credentials
        student_user = AuthUser.objects.filter(
            email__iexact=admission.email, role='student'
        ).first() if admission.email else None

        try:
            AdmissionService._create_user_accounts(admission, acting_user=acting_user)
            student_user = AuthUser.objects.filter(
                email__iexact=admission.email, role='student'
            ).first()
        except Exception as exc:
            logger.error(f"Error creating user accounts for admission {admission.id}: {exc}", exc_info=True)

        if not student_user and admission.email:
            try:
                from auth_user.utils import generate_username
                student_username, _ = generate_username(
                    role='student',
                    branch=admission.branch,
                    course=admission.course,
                    batch_attempt=admission.batch_attempt,
                    attempt_year=admission.attempt_year,
                )
                student_user, _ = AdmissionService._create_or_update_user(
                    email=admission.email,
                    phone=admission.phone_student or admission.phone_father or '0000000000',
                    name=f"{admission.first_name} {admission.surname}".strip(),
                    role='student',
                    organization=resolved_org,
                    branch=admission.branch,
                    username=student_username,
                )
                if admission.branch:
                    student_user.branches.set([admission.branch])
            except Exception as e_create:
                logger.error(f"Fallback student user creation failed for admission {admission.id}: {e_create}")

        # 3. Create or retrieve Student master profile
        student = None
        if student_user:
            try:
                from students.utils import StudentService
                student = StudentService.create_from_admission(
                    admission=admission,
                    user=student_user,
                    acting_user=acting_user,
                )
            except Exception as exc:
                logger.error(
                    f"StudentService.create_from_admission failed for admission {admission.id}: {exc}",
                    exc_info=True,
                )
                from students.models import Student
                student = Student.objects.filter(admission=admission).first()
        else:
            from students.models import Student
            student = Student.objects.filter(admission=admission).first()

        # 4. Update payment history entry
        actor_name = getattr(acting_user, 'name', None) or getattr(acting_user, 'username', 'Super Admin')
        role_label = getattr(acting_user, 'role', 'super_admin') if acting_user else 'super_admin'
        admission.update_current_payment_history_entry('payment_approved', {
            'payment_choice': admission.payment_choice,
            'amount': float(admission.payment_amount or admission.total_fees or 0),
            'transaction_id': admission.transaction_id,
            'status': 'verified',
            'level': 2,
            'approver_role': role_label,
            'verified_by': actor_name,
            'verified_at': timezone.now().isoformat(),
            'date': timezone.now().date().isoformat(),
            'note': note or 'Final enrollment approval completed.',
        })

        # 5. Synchronize or create active Payment record (never mutate bounced/rejected attempts)
        from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
        from fees.services import send_payment_receipt
        from fees.utils import update_student_fee_status

        student_fee = None
        if student and hasattr(student, 'student_fees'):
            student_fee = student.student_fees.first()

        payment = (
            Payment.objects.filter(admission=admission)
            .exclude(status__in=('bounced', 'rejected'))
            .order_by('-created_at')
            .first()
        )
        if payment:
            payment.status = 'verified'
            if student and not payment.student:
                payment.student = student
            if student_fee and not payment.student_fee:
                payment.student_fee = student_fee
            payment.verified_by = acting_user
            payment.verified_at = timezone.now()
            if note:
                payment.note = note
            payment.save(update_fields=['status', 'student', 'student_fee', 'verified_by', 'verified_at', 'note', 'updated_at'])
        else:
            mapped_mode = 'cheque' if str(admission.payment_choice).lower() in ('cheque', 'check') else ('cash' if str(admission.payment_choice).lower() == 'cash' else 'online')
            payment = Payment.objects.create(
                admission=admission,
                student=student,
                student_fee=student_fee,
                amount=admission.payment_amount or admission.total_fees or 0,
                payment_mode=mapped_mode,
                transaction_ref=admission.transaction_id or '',
                payment_proof=admission.payment_screenshot,
                status='verified',
                recorded_by=acting_user,
                verified_by=acting_user,
                verified_at=timezone.now(),
                payment_date=timezone.now().date(),
                note=note or 'Auto-created upon enrollment approval.',
            )

        # 6. Update student fee status if fee record exists
        if payment and payment.student_fee_id:
            try:
                update_student_fee_status(payment.student_fee_id)
            except Exception as fee_err:
                logger.error(f"Failed to update student fee status: {fee_err}")

        # 7. Send payment receipt (Email + WhatsApp — includes admission form & document upload link)
        if payment and payment.status in FINAL_APPROVED_PAYMENT_STATUSES:
            try:
                send_payment_receipt(payment)
                logger.info(f"Payment receipt dispatched for admission {admission.id}")
            except Exception as exc:
                logger.error(f"Failed to dispatch payment receipt for admission {admission.id}: {exc}")

        # 8. Mark approval notifications as read
        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='admission',
                record_id=admission.id,
                is_final=True,
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error(f"Failed to mark level 2 notification as read: {notif_e}")

        return student, payment

    # ── Create Student + Parent Accounts (called only on enrollment) ─────────

    @staticmethod
    def _create_user_accounts(admission: Admission, acting_user=None):
        resolved_branch = ensure_admission_branch(admission, user=acting_user)
        resolved_org = resolve_admission_organization(admission, branch=resolved_branch, user=acting_user)

        student_name = f"{admission.first_name} {admission.surname}".strip()

        from auth_user.utils import generate_username
        student_username, _ = generate_username(
            role='student',
            branch=resolved_branch,
            course=admission.course,
            batch_attempt=admission.batch_attempt,
            attempt_year=admission.attempt_year
        )

        raw_phone = (
            admission.phone_student
            or admission.phone_student_2
            or admission.phone_father
            or admission.phone_father_2
            or ''
        )
        student_phone = re.sub(r'\D', '', raw_phone) or '0000000000'

        student_user, student_password = AdmissionService._create_or_update_user(
            email=admission.email,
            phone=student_phone,
            name=student_name,
            role='student',
            linked_student=None,
            organization=resolved_org,
            branch=resolved_branch,
            username=student_username,
        )
        student_user.branches.set([resolved_branch]) if resolved_branch else None

        try:
            if student_password:
                send_student_login_credentials(student_user, student_password)
                logger.info(f"Student credentials sent for admission {admission.id}")
            else:
                logger.warning(
                    f"Student password was None/empty for admission {admission.id} — "
                    f"credential email NOT sent. User may already exist."
                )
        except Exception as e:
            logger.error(
                f"Student credential email/WhatsApp FAILED for admission {admission.id}: {e}",
                exc_info=True,
            )

        # ── Parent User Account Creation ──────────────────────────────────────
        raw_father = admission.father_name.strip() if admission.father_name else ''
        raw_mother = admission.mother_name.strip() if admission.mother_name else ''
        parent_name = raw_father or raw_mother or f"Parent of {student_name}"

        # Safely determine parent phone (with fallbacks to student phone numbers)
        parent_phone = re.sub(
            r'\D', '',
            admission.phone_father or admission.phone_father_2 or admission.phone_student_2 or admission.phone_student or ''
        )

        # Safely determine parent email (fallback to student email if not separately provided)
        parent_email = (admission.email_parent or '').strip()
        if not parent_email:
            parent_email = (admission.email or '').strip()

        if parent_email and parent_phone:
            # Generate guaranteed-unique username for parent
            try:
                parent_username, _ = generate_username(
                    role='parents',
                    branch=admission.branch,
                    course=admission.course,
                    batch_attempt=admission.batch_attempt,
                    attempt_year=admission.attempt_year,
                )
            except Exception:
                parent_username = student_username.replace('_S_', '_P_', 1) if '_S_' in student_username else f"{student_username}_P"

            counter = 1
            base_p_username = parent_username
            while User.objects.filter(username=parent_username).exists():
                parent_username = f"{base_p_username}_{counter}"
                counter += 1

            parent_user, parent_password = AdmissionService._create_or_update_user(
                email=parent_email,
                phone=parent_phone,
                name=parent_name,
                role='parents',
                linked_student=student_user,
                organization=resolved_org,
                branch=resolved_branch,
                username=parent_username,
            )
            if resolved_branch:
                parent_user.branches.set([resolved_branch])

            # Ensure ParentLink is established if Student master profile exists
            if hasattr(admission, 'student_profile') and admission.student_profile:
                try:
                    from students.models import ParentLink
                    ParentLink.objects.get_or_create(
                        student=admission.student_profile,
                        parent=parent_user,
                        defaults={
                            'relationship': 'father' if raw_father else ('mother' if raw_mother else 'parent'),
                            'is_primary': True,
                        }
                    )
                except Exception as link_err:
                    logger.error(f"Error creating ParentLink for admission {admission.id}: {link_err}")

            try:
                if parent_password:
                    send_parent_login_credentials(
                        parent_user,
                        student_user,
                        parent_password,
                        student_password=student_password,
                    )
                    logger.info(f"Parent credentials sent for admission {admission.id}")
                else:
                    # Parent account already existed: re-send or notify with student link
                    send_parent_login_credentials(
                        parent_user,
                        student_user,
                        "Use your existing password or reset if forgotten",
                        student_password=student_password,
                    )
                    logger.info(f"Parent account already existed, added student link for admission {admission.id}.")
            except Exception as e:
                logger.error(
                    f"Parent credential email/WhatsApp FAILED for admission {admission.id}: {e}",
                    exc_info=True,
                )
        else:
            logger.warning(f"Skipping parent account creation for admission {admission.id} (missing email and phone).")

    # ── User Create / Update Helper ───────────────────────────────────────────

    @staticmethod
    def _build_unique_username(email: str) -> str:
        base = email.split('@')[0].strip() or 'student'
        username = base
        counter = 1
        while User.objects.filter(username=username).exists():
            username = f"{base}{counter}"
            counter += 1
        return username

    @staticmethod
    def _create_or_update_user(*, email, phone, name, role, linked_student=None, organization=None, branch=None, username=None):
        if not email and not username:
            raise ValueError("Email or username is required to create login credentials.")
        if not phone:
            phone = '0000000000'
        if not email:
            email = f"{username or 'student'}@insightinstitute.local"

        # Look up by username first, or by (email, role) so parent and student don't collide if sharing an email
        user = None
        if username:
            user = User.objects.filter(username=username).first()
        if not user and email:
            user = User.objects.filter(email__iexact=email, role=role).first()

        if user:
            password = generate_temporary_password()
            user.set_password(password)
            if not user.username:
                user.username = username or AdmissionService._build_unique_username(email)
            user.phone          = phone
            user.name           = name or user.name
            user.role           = role
            user.is_active      = True
            if organization:
                user.organization = organization
            if branch:
                user.branch = branch
            user.save()
            if linked_student:
                user.linked_students.add(linked_student)
            return user, password
        else:
            password = generate_temporary_password()
            user = User.objects.create_user(
                username=username or AdmissionService._build_unique_username(email),
                email=email,
                password=password,
                role=role,
                phone=phone,
                name=name,
                is_active=True,
                organization=organization,
                branch=branch,
            )
            if linked_student:
                user.linked_students.add(linked_student)
            return user, password

import requests
from requests.auth import HTTPBasicAuth
from django.conf import settings

def create_razorpay_payment_link(amount, reference_id, customer_name, customer_email, customer_contact, description="Fee Payment"):
    url = "https://api.razorpay.com/v1/payment_links"
    payload = {
        "amount": int(amount * 100), # amount in paise
        "currency": "INR",
        "accept_partial": False,
        "reference_id": str(reference_id),
        "description": description,
        "customer": {
            "name": customer_name,
            "email": customer_email,
            "contact": customer_contact
        },
        "notify": {
            "sms": False,
            "email": False 
        },
        "reminder_enable": True,
    }
    
    # # Route payment to specific bank account via Razorpay Route (linked accounts)
    # if razorpay_account_id:
    #     payload["transfers"] = [
    #         {
    #             "account": razorpay_account_id,
    #             "amount": int(amount * 100),
    #             "currency": "INR",
    #             "on_hold": 0,
    #         }
    #     ]
    
    if hasattr(settings, 'RAZORPAY_KEY_ID') and settings.RAZORPAY_KEY_ID:
        try:
            response = requests.post(
                url,
                json=payload,
                auth=HTTPBasicAuth(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
            )
            if response.status_code == 200:
                return response.json()
            else:
                logger.error(f"Razorpay Payment Link error: {response.text}")
                return None
        except Exception as e:
            logger.error(f"Razorpay request exception: {e}")
            return None
    return None

def create_razorpay_refund(payment_id, amount, reason=""):
    url = f"https://api.razorpay.com/v1/payments/{payment_id}/refund"
    payload = {
        "amount": int(amount * 100),
        "notes": {
            "reason": reason
        }
    }
    if hasattr(settings, 'RAZORPAY_KEY_ID') and settings.RAZORPAY_KEY_ID:
        try:
            response = requests.post(
                url,
                json=payload,
                auth=HTTPBasicAuth(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
            )
            if response.status_code == 200:
                return response.json()
            else:
                import logging
                logger = logging.getLogger(__name__)
                logger.error(f"Razorpay Refund error: {response.text}")
                return None
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Razorpay refund request exception: {e}")
            return None
    return None


def get_icsi_fee(fee_structure):
    """
    Returns the total ICSI fee components (registration, exam, cseet/direct registration)
    defined on the fee structure.
    """
    from decimal import Decimal
    if not fee_structure:
        return Decimal('0')
    icsi = Decimal('0')
    for attr in (
        'icsi_registration_fees',
        'icsi_exam_fees',
        'icsi_registration_fees_via_cseet',
        'icsi_registration_fees_direct',
    ):
        val = getattr(fee_structure, attr, None)
        if val:
            icsi += Decimal(str(val))
    return icsi


def is_icsi_pay_by_self(choice):
    """
    Returns True if the student's ICSI fee payment choice indicates they pay by self.
    Matches 'pay_yourself', 'by_self', 'self', 'pay_by_self', 'yourself'.
    """
    if not choice:
        return False
    c = str(choice).strip().lower().replace('-', '_').replace(' ', '_')
    return c in ('pay_yourself', 'by_self', 'self', 'pay_by_self', 'yourself')


def is_icsi_pay_through_institute(choice):
    """
    Returns True if the student's ICSI fee payment choice indicates they pay through the institute.
    Matches 'pay_through_institute', 'through_institute', 'institute'.
    """
    if not choice:
        return False
    c = str(choice).strip().lower().replace('-', '_').replace(' ', '_')
    return c in ('pay_through_institute', 'through_institute', 'institute')


def get_module_fee(fee_structure, group_module, icsi_fees_payment=None):
    """
    Resolves the fee component from the fee structure matching the student's group_module selection.
    Falls back to total_amount or institute_fees_all_modules when no per-module fee applies.
    ICSI fees are never added to or deducted from the fee structure amount regardless of icsi_fees_payment.
    """
    from decimal import Decimal
    if not fee_structure:
        return Decimal('0')

    gm = (group_module or '').strip().lower()
    if gm == 'module_1' and getattr(fee_structure, 'institute_fees_module_1', None):
        return Decimal(str(fee_structure.institute_fees_module_1))
    if gm == 'module_2' and getattr(fee_structure, 'institute_fees_module_2', None):
        return Decimal(str(fee_structure.institute_fees_module_2))
    if gm == 'module_3' and getattr(fee_structure, 'institute_fees_module_3', None):
        return Decimal(str(fee_structure.institute_fees_module_3))
    if gm == 'module_4' and getattr(fee_structure, 'institute_fees_module_4', None):
        return Decimal(str(fee_structure.institute_fees_module_4))
    if gm == 'module_5' and getattr(fee_structure, 'institute_fees_module_5', None):
        return Decimal(str(fee_structure.institute_fees_module_5))

    total_amount = Decimal(str(getattr(fee_structure, 'total_amount', 0) or 0))
    inst_all = Decimal(str(getattr(fee_structure, 'institute_fees_all_modules', 0) or 0))

    if gm in ('all', 'both', 'full') or not gm:
        if total_amount > Decimal('0'):
            return total_amount
        return inst_all

    if inst_all > Decimal('0'):
        return inst_all
    return total_amount


def sync_admission_payment(admission, request=None, force=False, new_payment=False):
    """
    Creates or updates an approval-pending Payment only after proof, transaction details,
    or an offline payment choice is submitted; a generated online link alone is not a payment.
    """
    from decimal import Decimal
    from django.utils import timezone
    from fees.models import Payment
    from .models import AdmissionStatusHistory

    # Determine payment mode
    pc = str(admission.payment_choice or '').strip().lower()
    if pc in ('cheque', 'check'):
        mapped_mode = 'cheque'
    elif pc == 'cash':
        mapped_mode = 'cash'
    else:
        mapped_mode = 'online'

    # Determine amount
    pay_amount = admission.payment_amount
    fee_structure = getattr(admission, 'fee_structure', None)
    if admission.payment_type in ('token', 'full_payment'):
        if not fee_structure:
            logger.error(
                f"Cannot sync {admission.payment_type} payment for admission {admission.id}: "
                "fee structure is missing."
            )
            return None
        configured_amount = admission.get_effective_payment_amount()
        pay_amount = Decimal(str(configured_amount or 0))
        if pay_amount <= 0:
            logger.error(
                f"Cannot sync {admission.payment_type} payment for admission {admission.id}: "
                "the configured fee amount must be positive."
            )
            return None
    elif not pay_amount or Decimal(str(pay_amount)) <= 0:
        if fee_structure:
            pay_amount = Decimal(str(admission.total_fees or 0))
        else:
            pay_amount = Decimal(str(admission.total_fees or 0))

    if (not fee_structure or admission.payment_type not in ('token', 'full_payment')) and (
        not pay_amount or Decimal(str(pay_amount)) <= 0
    ):
        default_course_fees = {
            'cseet': Decimal('1000'),
            'cs_executive': Decimal('2000'),
            'cs_professional': Decimal('5000'),
        }
        pay_amount = default_course_fees.get(admission.course, Decimal('0'))

    # Keep the admission amount in sync even when the proof form omits it.
    # Avoid writing fallback course defaults (e.g. 1000) into payment_amount before
    # a fee_structure or payment details are actually selected.
    configured_payment_amount = fee_structure and admission.payment_type in ('token', 'full_payment')
    has_any_payment_context = bool(
        fee_structure
        or admission.payment_type
        or admission.payment_choice
        or admission.payment_screenshot
        or admission.transaction_id
    )
    if configured_payment_amount and Decimal(str(admission.payment_amount or 0)) != Decimal(str(pay_amount)):
        admission.payment_amount = pay_amount
        admission.save(update_fields=['payment_amount', 'updated_at'])
    elif has_any_payment_context and pay_amount and Decimal(str(pay_amount)) > 0 and (
        not admission.payment_amount or Decimal(str(admission.payment_amount)) <= 0
    ):
        admission.payment_amount = pay_amount
        admission.save(update_fields=['payment_amount', 'updated_at'])

    # If this admission has a Razorpay link and online payment choice, sync live status from Razorpay first
    if mapped_mode == 'online' and not getattr(admission, 'is_razorpay_paid', False):
        try:
            from fees.razorpay_service import sync_admission_razorpay_status
            if sync_admission_razorpay_status(admission):
                return Payment.objects.filter(admission=admission, status='verified').order_by('-created_at').first()
        except Exception as rp_sync_err:
            logger.warning(f"Razorpay status sync check in sync_admission_payment failed for admission {admission.id}: {rp_sync_err}")

    # Never downgrade an already Razorpay-paid or verified admission back to approval_pending
    if getattr(admission, 'is_razorpay_paid', False):
        verified_payment = Payment.objects.filter(admission=admission, status='verified').order_by('-created_at').first()
        if verified_payment:
            return verified_payment

    # Has payment details?
    has_payment_data = bool(
        admission.payment_screenshot or admission.transaction_id or pc in ('cash', 'cheque')
    )

    if not has_payment_data and not force:
        return None

    has_failed_prior = Payment.objects.filter(
        admission=admission, status__in=('bounced', 'rejected')
    ).exists()

    # After a bounced/rejected payment, do NOT auto-create a fresh approval_pending
    # Payment from payment_choice alone (e.g. a form PATCH or setup before uploading proof
    # or switching to Online). Only create a new retry Payment when proof/transaction
    # details are actually submitted or force=True (and never for online retries without force).
    if has_failed_prior and not force:
        if mapped_mode == 'online':
            return None
        if not (admission.payment_screenshot or admission.transaction_id):
            return None

    # Find an active (non-bounced, non-rejected) Payment so failed attempts remain preserved in history
    payment = (
        Payment.objects.filter(admission=admission)
        .exclude(status__in=('bounced', 'rejected'))
        .order_by('-created_at')
        .first()
    )
    created = False
    if not payment:
        payment = Payment.objects.create(
            admission=admission,
            amount=pay_amount or Decimal('0'),
            payment_mode=mapped_mode,
            transaction_ref=admission.transaction_id or '',
            payment_proof=admission.payment_screenshot if admission.payment_screenshot else None,
            status='approval_pending',
            payment_date=timezone.now().date(),
            note=f"Payment submitted for admission #{admission.id}. Tx: {admission.transaction_id or 'N/A'}",
        )
        created = True
        logger.info(f"Created pending Payment {payment.receipt_number} for admission #{admission.id}")
    else:
        if payment.status in ('pending', 'approval_pending', 'level_1_approved'):
            if pay_amount and Decimal(str(pay_amount)) > 0:
                payment.amount = pay_amount
            payment.payment_mode = mapped_mode
            if admission.transaction_id:
                payment.transaction_ref = admission.transaction_id
            if admission.payment_screenshot:
                payment.payment_proof = admission.payment_screenshot
            if payment.status == 'pending':
                payment.status = 'approval_pending'
            payment.payment_date = timezone.now().date()
            payment.note = f"Payment updated for admission #{admission.id}. Tx: {admission.transaction_id or 'N/A'}"
            payment.save()
            logger.info(f"Updated pending Payment {payment.receipt_number} for admission #{admission.id}")

    # Resolve payment proof URL for history
    proof_field = (payment.payment_proof if payment and payment.payment_proof else None) or admission.payment_screenshot
    proof_url = None
    if proof_field:
        try:
            raw_url = proof_field.url
            proof_url = request.build_absolute_uri(raw_url) if request else raw_url
        except Exception:
            proof_url = str(proof_field)

    # Synchronize admission status to 'approval_pending' if proof / transaction ref is provided or offline payment
    status_changed = False
    has_proof_or_offline = bool(
        admission.payment_screenshot or
        admission.transaction_id or
        pc in ('cash', 'cheque')
    )

    payment_history_data = {
        'payment_choice': admission.payment_choice or mapped_mode,
        'amount': float(pay_amount or 0),
        'transaction_id': admission.transaction_id or '',
        'receipt_number': payment.receipt_number if payment else None,
        'payment_screenshot': proof_url,
        'payment_proof': proof_url,
        'status': 'approval_pending',
        'date': timezone.now().date().isoformat(),
    }

    latest_hist = (admission.payment_history or [])[-1] if admission.payment_history else None
    same_active_receipt = bool(
        latest_hist
        and latest_hist.get('status') not in ('bounced', 'rejected', 'verified', 'approved', 'credited')
        and (
            (
                payment
                and payment.receipt_number
                and latest_hist.get('receipt_number') == payment.receipt_number
            )
            or (
                latest_hist.get('event') == 'offline_payment_selected'
                and not latest_hist.get('receipt_number')
            )
        )
    )

    if has_proof_or_offline and (
        admission.status in ('payment_pending', 'form_pending')
        or (created and has_failed_prior and admission.status != 'enrolled')
    ):
        admission.status = 'approval_pending'
        if not admission.payment_submitted_at:
            admission.payment_submitted_at = timezone.now()
        admission.save(update_fields=['status', 'payment_submitted_at', 'updated_at'])
        status_changed = True

        AdmissionStatusHistory.objects.create(
            admission=admission,
            status='approval_pending',
            changed_by=getattr(request, 'user', None) if request and getattr(request, 'user', None) and request.user.is_authenticated else None,
            note=f"Payment details recorded. Transaction ID: {admission.transaction_id or 'N/A'}",
        )

        if new_payment and not same_active_receipt:
            admission.add_payment_history_entry('payment_submitted', payment_history_data)
        else:
            admission.update_current_payment_history_entry('payment_submitted', payment_history_data)
    elif force and has_proof_or_offline:
        if not admission.payment_submitted_at:
            admission.payment_submitted_at = timezone.now()
            admission.save(update_fields=['payment_submitted_at', 'updated_at'])

        AdmissionStatusHistory.objects.create(
            admission=admission,
            status='approval_pending',
            changed_by=getattr(request, 'user', None) if request and getattr(request, 'user', None) and request.user.is_authenticated else None,
            note=f"Payment proof submitted. Transaction ID: {admission.transaction_id or 'N/A'}",
        )

        if new_payment and not same_active_receipt:
            admission.add_payment_history_entry('payment_submitted', payment_history_data)
        else:
            admission.update_current_payment_history_entry('payment_submitted', payment_history_data)

    # Dispatch Level 1 WhatsApp approval notification if newly created with proof, status changed, or forced submission
    should_dispatch_l1 = (
        status_changed or
        (force and has_proof_or_offline) or
        (created and (admission.payment_screenshot or admission.transaction_id))
    )

    if should_dispatch_l1:
        try:
            from .notifications import send_payment_verification_whatsapp
            send_payment_verification_whatsapp(admission, level=1)
        except Exception as exc:
            logger.error(f"Failed to dispatch Level 1 WhatsApp payment notification for admission {admission.id}: {exc}")

        try:
            from core.utils import notify_users_by_role
            notify_users_by_role(
                roles=['accountant'],
                title='Admission Payment Proof Submitted',
                body=f"Payment details submitted for admission #{admission.id} ({admission.first_name} {admission.surname}). Level 1 approval required.",
                organization=admission.branch.organization if getattr(admission, 'branch', None) else None,
                branch=admission.branch if getattr(admission, 'branch', None) else None,
                metadata={
                    'admission_id': str(admission.id),
                    'step': 'level_1_approval',
                    'skip_whatsapp': True,
                },
                notification_type='admission',
                action_required=True,
            )
        except Exception as exc:
            logger.error(f"Failed to dispatch Level 1 system notification for admission {admission.id}: {exc}")

    return payment


def cleanup_unsubmitted_offline_payments(admission):
    """Remove stale unsubmitted approval_pending offline (cash/cheque) payments
    that have no proof, no transaction ref, and were never collected/deposited —
    for example when a student switches from cash/cheque to online/Razorpay payment.
    """
    if not admission:
        return 0

    from django.db.models import Q
    from fees.models import Payment

    stale_qs = Payment.objects.filter(
        admission=admission,
        status='approval_pending',
        payment_mode__in=('cash', 'cheque'),
        collected_at__isnull=True,
        deposited_at__isnull=True,
    ).filter(
        Q(payment_proof='') | Q(payment_proof__isnull=True),
        Q(transaction_ref='') | Q(transaction_ref__isnull=True),
    )
    stale_receipts = set(stale_qs.values_list('receipt_number', flat=True))
    deleted_count, _ = stale_qs.delete()

    has_active_offline = Payment.objects.filter(
        admission=admission,
        payment_mode__in=('cash', 'cheque'),
    ).exclude(status__in=('bounced', 'rejected')).exists()

    history = list(admission.payment_history or [])
    cleaned_history = [
        entry for entry in history
        if not (
            entry.get('status') in ('approval_pending', 'payment_pending')
            and entry.get('event') in ('payment_submitted', 'offline_payment_selected', 'payment_approval_pending')
            and (
                (entry.get('receipt_number') and entry.get('receipt_number') in stale_receipts)
                or (
                    not has_active_offline
                    and (entry.get('payment_choice') or '').lower() in ('cash', 'cheque', 'check')
                    and not entry.get('payment_proof')
                    and not entry.get('payment_screenshot')
                    and not entry.get('transaction_id')
                )
            )
        )
    ]
    update_fields = []
    if len(cleaned_history) != len(history):
        admission.payment_history = cleaned_history
        update_fields.append('payment_history')

    if (
        deleted_count
        and admission.status == 'approval_pending'
        and not Payment.objects.filter(admission=admission)
        .exclude(status__in=('bounced', 'rejected'))
        .exists()
    ):
        admission.status = 'payment_pending'
        admission.payment_submitted_at = None
        update_fields.extend(['status', 'payment_submitted_at'])

    if update_fields:
        admission.save(update_fields=update_fields + ['updated_at'])

    if deleted_count:
        logger.info(
            f"Cleaned up {deleted_count} stale unsubmitted offline payment(s) for admission #{admission.id}"
        )
    return deleted_count


complete_admission_enrollment = AdmissionService.complete_enrollment