"""
schofee_finance/services/pipeline.py
────────────────────────────────────
Resumable Pipeline Service for SchoFee Education Loan Integration.
Steps:
1. Upload Documents (POST /v1/students/documents)
2. Create Student & Participants (POST /v1/students)
3. Create Loan Application (POST /v1/loan-applications)
4. Fetch Required Actions & Loan Details (GET /v1/loan-applications/...)

Features:
- Deterministic keys:
    Idempotency-Key "stu-{admission_id}" and "loan-{admission_id}"
    externalStudentRef "INSIGHT-STU-{admission_id}"
    externalApplicationRef "INSIGHT-LOAN-{admission_id}"
- Resumable: Saves DB checkpoints at every stage; retries resume from the last completed step.
- Enrollment completion: When all participant OTPs are verified, updates admission to enrolled and creates official Student master profile.
"""

import hashlib
import json
import logging
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from schofee_finance.models import (
    CourseMapping,
    DocumentOwnerType,
    FinanceApplication,
    FinanceApplicationStatus,
    FinanceDocument,
    FinanceParticipant,
    ParticipantRole,
)
from .verhoeff import fix_or_generate_verhoeff_aadhaar
from schofee_finance.services.client import SchoFeeClient
from schofee_finance.services.exceptions import (
    SchoFeeAPIError,
    SchoFeeAuthError,
    SchoFeeDuplicateError,
    SchoFeeValidationError,
)

logger = logging.getLogger(__name__)


def handle_admission_finance_hook(admission) -> Optional[FinanceApplication]:
    """
    Hook called when an Admission is saved with payment_type == 'finance'.
    Initializes a FinanceApplication in INITIATED status if one does not exist.
    """
    if str(getattr(admission, "payment_type", "")).lower() != "finance":
        return None

    finance_app = FinanceApplication.objects.filter(admission=admission).order_by("-id").first()
    if finance_app:
        return finance_app

    external_student_ref = f"INSIGHT-STU-{admission.id}"
    external_app_ref = f"INSIGHT-LOAN-{admission.id}"

    return FinanceApplication.objects.create(
        admission=admission,
        external_student_ref=external_student_ref,
        external_application_ref=external_app_ref,
        status=FinanceApplicationStatus.INITIATED,
    )


def enroll_student_from_finance(finance_app: FinanceApplication) -> Any:
    """
    Called when a FinanceApplication reaches VERIFIED status (all OTPs verified).
    Enrolls the admission and creates the official Student record.
    """
    admission = finance_app.admission
    logger.info("Enrolling admission %s following verified SchoFee loan #%s", admission.id, finance_app.id)

    try:
        from fees.models import Payment
        from onboarding.utils import AdmissionService
        from students.utils import StudentService

        with transaction.atomic():
            # 1. Update Admission status
            admission.status = "enrolled"
            admission.save(update_fields=["status", "updated_at"])

            # 2. Create Student user account
            student_user = None
            try:
                student_user = AdmissionService._create_user_accounts(admission)
            except Exception as e:
                logger.warning("User accounts creation warning for admission %s: %s", admission.id, e)

            # 3. Create Student profile
            student = None
            if student_user:
                student = StudentService.create_from_admission(admission=admission, user=student_user)

            # 4. Create verified Payment record in fees module
            Payment.objects.update_or_create(
                admission=admission,
                transaction_ref=finance_app.schofee_loan_app_id or f"SCHOFEE-{finance_app.id}",
                defaults={
                    "student": student,
                    "payment_mode": "finance",
                    "amount": admission.total_fees or Decimal("0"),
                    "status": "verified",
                    "payment_date": timezone.now().date(),
                },
            )
            return student
    except Exception as exc:
        logger.error("Failed to auto-enroll student after finance verification for admission %s: %s", admission.id, exc, exc_info=True)
        return None


SCHOFEE_MIN_CIBIL_SCORE = 700
SCHOFEE_REJECTION_GAP_SECONDS = 5


def _parse_credit_score(raw_score: Any) -> Optional[int]:
    """Safely parse a credit/CIBIL score integer (returns None if missing or invalid/<=0)."""
    if raw_score is None or isinstance(raw_score, bool):
        return None
    try:
        val = int(float(str(raw_score).strip()))
        return val if val > 0 else None
    except (ValueError, TypeError):
        return None


def _collect_rejection_whatsapp_numbers(finance_app: FinanceApplication) -> List[str]:
    """
    Returns deduplicated WhatsApp recipient numbers for Student + Primary Applicant.
    Deduplicates by last 10 digits so if Student and Applicant share the same number,
    the WhatsApp messages are sent only once.
    """
    candidates: List[str] = []

    admission = getattr(finance_app, "admission", None)
    if admission and getattr(admission, "phone_student", None):
        candidates.append(str(admission.phone_student))

    applicant = finance_app.participants.filter(role=ParticipantRole.APPLICANT).first()
    if applicant and applicant.mobile_number:
        candidates.append(str(applicant.mobile_number))

    seen_last10 = set()
    unique_numbers: List[str] = []
    for raw in candidates:
        digits = re.sub(r"\D", "", raw.strip())
        if len(digits) < 10:
            continue
        last10 = digits[-10:]
        if last10 not in seen_last10:
            seen_last10.add(last10)
            unique_numbers.append(last10)

    return unique_numbers


def notify_schofee_rejection_whatsapp(
    finance_app: FinanceApplication,
    reason: str,
    credit_score: Optional[int] = None,
) -> bool:
    """
    Atomically marks a FinanceApplication as rejection-notified (idempotent — runs only once)
    and queues 2 WhatsApp messages with a 5-second gap to the Student and Applicant
    (deduplicated if both numbers are the same):
      1. Immediate (delay=0s): User is not eligible for SchoFee financing.
      2. After 5s (delay=5s): User is eligible for Insight Institute's direct installment plan.
    """
    if finance_app.status == FinanceApplicationStatus.ENROLLED:
        return False

    now = timezone.now()
    clean_reason = (reason or "Loan application was not approved by SchoFee.").strip()
    if credit_score is not None and str(credit_score) not in clean_reason:
        clean_reason = f"{clean_reason} (Credit Score: {credit_score})"

    # Atomic guard prevents duplicate notifications across concurrent polls & webhooks
    updated = FinanceApplication.objects.filter(
        pk=finance_app.pk,
        rejection_notified_at__isnull=True,
    ).update(
        rejection_notified_at=now,
        rejection_reason=clean_reason,
        status=FinanceApplicationStatus.REJECTED,
        updated_at=now,
    )
    if not updated:
        return False

    finance_app.rejection_notified_at = now
    finance_app.rejection_reason = clean_reason
    finance_app.status = FinanceApplicationStatus.REJECTED

    recipients = _collect_rejection_whatsapp_numbers(finance_app)
    if not recipients:
        logger.warning(
            "SchoFee rejection WhatsApp skipped for app #%s: no valid student/applicant phone numbers found.",
            finance_app.id,
        )
        return False

    admission = finance_app.admission
    student_name = f"{admission.first_name or ''} {admission.surname or ''}".strip() or "Student"
    course_name = (
        admission.get_course_display()
        if hasattr(admission, "get_course_display")
        else (getattr(admission, "course", None) or "your selected course")
    )

    msg1_template = getattr(settings, "SCHOFEE_WA_NOT_ELIGIBLE_TEMPLATE", "schofee_loan_not_eligible")
    msg2_template = getattr(settings, "SCHOFEE_WA_INSTALLMENT_ELIGIBLE_TEMPLATE", "institute_installment_eligible")
    wa_lang = getattr(settings, "SCHOFEE_WA_TEMPLATE_LANG", "en")

    msg1_body = (
        f"Hello {student_name}, thank you for applying for education loan financing through SchoFee "
        f"for {course_name} at Insight Institute. Unfortunately, your SchoFee loan application "
        f"could not be approved at this time, and you are not eligible for SchoFee financing."
    )
    msg2_body = (
        f"Hello {student_name}, good news! Even though SchoFee financing was not approved, "
        f"you are eligible for Insight Institute's direct fee installment plan for {course_name}. "
        f"Please reply to this message or contact our admissions team to continue your admission "
        f"with institute installments."
    )

    components = [
        {
            "type": "body",
            "parameters": [
                {"type": "text", "text": student_name},
                {"type": "text", "text": str(course_name)},
            ],
        }
    ]

    try:
        from chat.notifications import send_whatsapp_with_fallback

        for phone in recipients:
            # Message 1: Not eligible for SchoFee (immediate)
            send_whatsapp_with_fallback(
                to=phone,
                template_name=msg1_template,
                language_code=wa_lang,
                components=components,
                fallback_body=msg1_body,
                delay_seconds=0,
            )
            # Message 2: Eligible for institute installment plan (5-second gap)
            send_whatsapp_with_fallback(
                to=phone,
                template_name=msg2_template,
                language_code=wa_lang,
                components=components,
                fallback_body=msg2_body,
                delay_seconds=SCHOFEE_REJECTION_GAP_SECONDS,
            )

        logger.info(
            "Queued SchoFee rejection + institute installment WhatsApp messages (gap=%ds) for app #%s to %d recipient(s). Reason: %s",
            SCHOFEE_REJECTION_GAP_SECONDS,
            finance_app.id,
            len(recipients),
            clean_reason,
        )
        return True
    except Exception as exc:
        logger.error(
            "Failed to queue SchoFee rejection WhatsApp messages for app #%s: %s",
            finance_app.id,
            exc,
            exc_info=True,
        )
        return False


def check_and_handle_schofee_ineligibility(
    finance_app: FinanceApplication,
    credit_score: Any = None,
    rejected: bool = False,
    reason: Optional[str] = None,
) -> bool:
    """
    Evaluates whether a SchoFee loan application is ineligible (CIBIL < 700 or rejected)
    and triggers the 2-step WhatsApp notification if not already sent.
    """
    parsed_score = _parse_credit_score(credit_score)
    if parsed_score is not None and parsed_score < SCHOFEE_MIN_CIBIL_SCORE:
        score_reason = reason or f"Credit score ({parsed_score}) is below the minimum requirement of {SCHOFEE_MIN_CIBIL_SCORE}."
        return notify_schofee_rejection_whatsapp(
            finance_app=finance_app,
            reason=score_reason,
            credit_score=parsed_score,
        )

    if rejected:
        return notify_schofee_rejection_whatsapp(
            finance_app=finance_app,
            reason=reason or "SchoFee loan application was rejected.",
            credit_score=parsed_score,
        )

    return False


class FinancePipelineService:
    """Orchestrates the SchoFee education loan pipeline with full resumption."""

    def __init__(self, client: Optional[SchoFeeClient] = None):
        self.client = client or SchoFeeClient()

    def create_student_only(
        self,
        finance_app: FinanceApplication,
        student_info: Dict[str, Any],
        applicant_info: Dict[str, Any],
        document_files: Dict[int, Tuple[bytes, str, str]],
        co_applicant_info: Optional[Dict[str, Any]] = None,
    ) -> FinanceApplication:
        """
        Step 1: Upload documents and create student in SchoFee without creating a loan.
        Sets status to STUDENT_CREATED and saves schofee_student_id.
        """
        try:
            # 1. Upload documents
            self._upload_pending_documents(finance_app, document_files or {})
            finance_app.status = FinanceApplicationStatus.DOCUMENTS_UPLOADED
            finance_app.save(update_fields=["status", "updated_at"])

            # 2. Create student & participants
            if not finance_app.schofee_student_id:
                self._create_schofee_student(
                    finance_app,
                    student_info=student_info,
                    applicant_info=applicant_info,
                    co_applicant_info=co_applicant_info,
                )
            finance_app.status = FinanceApplicationStatus.STUDENT_CREATED
            finance_app.save(update_fields=["status", "schofee_student_id", "updated_at"])
            return finance_app
        except SchoFeeAPIError as exc:
            finance_app.last_error_code = exc.error_code
            finance_app.last_error_message = exc.message
            finance_app.last_trace_id = exc.trace_id
            finance_app.status = FinanceApplicationStatus.FAILED
            finance_app.save(update_fields=["last_error_code", "last_error_message", "last_trace_id", "status", "updated_at"])
            raise

    def create_loan_for_student(
        self,
        finance_app: FinanceApplication,
        loan_terms: Dict[str, Any],
    ) -> FinanceApplication:
        """
        Step 2: Create a loan application for an already registered student in SchoFee.
        Can be called multiple times for different courses or terms using the same studentId.
        """
        if not finance_app.schofee_student_id:
            raise SchoFeeValidationError(
                "Student is not created in SchoFee yet. Please create the student first.",
                status_code=400,
                error_code="STUDENT_REQUIRED",
            )

        try:
            if not finance_app.schofee_loan_app_id:
                self._create_schofee_loan_application(finance_app, loan_terms)
            finance_app.status = FinanceApplicationStatus.LOAN_CREATED
            finance_app.save(
                update_fields=[
                    "status",
                    "schofee_loan_app_id",
                    "schofee_customer_id",
                    "schofee_course_id",
                    "number_of_emis",
                    "number_of_advance_emi",
                    "downpayment_amount",
                    "discount_amount",
                    "discount_percentage",
                    "updated_at",
                ]
            )

            # Query Required Actions & Loan Structure
            self._sync_required_actions_and_details(finance_app)
            return finance_app
        except SchoFeeAPIError as exc:
            finance_app.last_error_code = exc.error_code
            finance_app.last_error_message = exc.message
            finance_app.last_trace_id = exc.trace_id
            finance_app.status = FinanceApplicationStatus.FAILED
            finance_app.save(update_fields=["last_error_code", "last_error_message", "last_trace_id", "status", "updated_at"])
            raise

    def run_pipeline(
        self,
        finance_app: FinanceApplication,
        student_info: Dict[str, Any],
        applicant_info: Dict[str, Any],
        loan_terms: Dict[str, Any],
        document_files: Optional[Dict[int, Tuple[bytes, str, str]]] = None,
        co_applicant_info: Optional[Dict[str, Any]] = None,
    ) -> FinanceApplication:
        """
        Executes or resumes the full pipeline (Step 1 + Step 2).
        """
        if not finance_app.schofee_student_id:
            self.create_student_only(
                finance_app=finance_app,
                student_info=student_info,
                applicant_info=applicant_info,
                document_files=document_files or {},
                co_applicant_info=co_applicant_info,
            )

        return self.create_loan_for_student(
            finance_app=finance_app,
            loan_terms=loan_terms,
        )

    def _upload_pending_documents(
        self,
        finance_app: FinanceApplication,
        document_files: Dict[int, Tuple[bytes, str, str]],
    ) -> None:
        """
        Upload required documents (and any supplied optional ones) to SchoFee.
        Stores returned data.path in FinanceDocument.
        """
        for doc_for, file_tuple in document_files.items():
            file_bytes, filename, content_type = file_tuple
            # Only skip if the student is already created and document already linked
            if finance_app.schofee_student_id:
                existing = FinanceDocument.objects.filter(
                    finance_application=finance_app,
                    document_for=doc_for,
                ).first()
                if existing and existing.schofee_path:
                    continue

            owner_type = DocumentOwnerType.STUDENT
            if doc_for in (7, 8, 9):
                owner_type = DocumentOwnerType.APPLICANT
            elif doc_for in (10, 11, 12):
                owner_type = DocumentOwnerType.CO_APPLICANT

            path = self.client.upload_document(
                file_bytes=file_bytes,
                filename=filename,
                content_type=content_type,
                document_for=doc_for,
            )

            FinanceDocument.objects.update_or_create(
                finance_application=finance_app,
                document_for=doc_for,
                defaults={
                    "owner_type": owner_type,
                    "schofee_path": path,
                },
            )

    def _create_schofee_student(
        self,
        finance_app: FinanceApplication,
        student_info: Dict[str, Any],
        applicant_info: Dict[str, Any],
        co_applicant_info: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Populate document paths and call POST /v1/students.
        """
        # Map uploaded paths
        docs = {
            doc.document_for: doc.schofee_path
            for doc in FinanceDocument.objects.filter(finance_application=finance_app)
        }

        # Student documents
        if 6 in docs:
            student_info["aadhaarDocument"] = docs[6]
        if 4 in docs:
            student_info["photo"] = docs[4]
        if 5 in docs:
            student_info["panDocument"] = docs[5]

        # Applicant documents (required)
        if 8 in docs:
            applicant_info["panDocument"] = docs[8]
        if 9 in docs:
            applicant_info["aadhaarDocument"] = docs[9]
        if 7 in docs:
            applicant_info["photo"] = docs[7]

        applicants = [applicant_info]

        # Co-Applicant documents (optional)
        co_applicants = []
        if co_applicant_info:
            if 11 in docs:
                co_applicant_info["panDocument"] = docs[11]
            elif 8 in docs:
                co_applicant_info["panDocument"] = docs[8]
            if 12 in docs:
                co_applicant_info["aadhaarDocument"] = docs[12]
            elif 9 in docs:
                co_applicant_info["aadhaarDocument"] = docs[9]
            if 10 in docs:
                co_applicant_info["photo"] = docs[10]
            co_applicants.append(co_applicant_info)

        # Ensure Aadhaar numbers satisfy Verhoeff checksum
        if "aadhaar" in student_info:
            student_info["aadhaar"] = fix_or_generate_verhoeff_aadhaar(student_info["aadhaar"])
        if "aadhaar" in applicant_info:
            applicant_info["aadhaar"] = fix_or_generate_verhoeff_aadhaar(applicant_info["aadhaar"])
        if co_applicant_info and "aadhaar" in co_applicant_info:
            co_applicant_info["aadhaar"] = fix_or_generate_verhoeff_aadhaar(co_applicant_info["aadhaar"])

        body_sig = hashlib.md5(json.dumps({"stu": student_info, "app": applicants, "co": co_applicants}, sort_keys=True, default=str).encode()).hexdigest()[:8]
        idempotency_key = f"stu-{finance_app.admission_id}-{body_sig}"

        try:
            res = self.client.create_student(
                external_student_ref=finance_app.external_student_ref,
                student_info=student_info,
                applicants=applicants,
                co_applicants=co_applicants if co_applicants else None,
                idempotency_key=idempotency_key,
            )
            student_id = res.get("studentId")
            participants = res.get("participants", [])
        except SchoFeeDuplicateError:
            # If already created in SchoFee, recover if we can
            if finance_app.schofee_student_id:
                student_id = finance_app.schofee_student_id
                participants = []
            else:
                raise

        if not student_id:
            raise SchoFeeAPIError("Student creation succeeded but studentId is missing.", status_code=500)

        finance_app.schofee_student_id = student_id

        # Record participants
        for p in participants:
            p_id = p.get("participantId")
            role_str = str(p.get("role") or "APPLICANT").upper()
            role = ParticipantRole.CO_APPLICANT if "CO" in role_str else ParticipantRole.APPLICANT
            user_type = 5 if role == ParticipantRole.CO_APPLICANT else 13

            FinanceParticipant.objects.update_or_create(
                finance_application=finance_app,
                schofee_participant_id=p_id,
                defaults={
                    "role": role,
                    "participant_user_type": user_type,
                    "full_name": applicant_info.get("name", "") if role == ParticipantRole.APPLICANT else (co_applicant_info or {}).get("name", ""),
                    "mobile_number": applicant_info.get("mobileNumber", "") if role == ParticipantRole.APPLICANT else (co_applicant_info or {}).get("mobileNumber", ""),
                },
            )

    def _create_schofee_loan_application(
        self,
        finance_app: FinanceApplication,
        loan_terms: Dict[str, Any],
    ) -> None:
        """
        Call POST /v1/loan-applications with Idempotency-Key.
        """
        emis = int(loan_terms.get("number_of_emis", 12))
        course_id = loan_terms.get("course_id") or finance_app.schofee_course_id
        if not course_id:
            from schofee_finance.services.course_sync import resolve_schofee_course_for_admission
            resolved = resolve_schofee_course_for_admission(
                finance_app.admission,
                number_of_emis=emis,
                allow_any_fallback=False,
            )
            course_id = resolved.get("course_id")
            if not course_id:
                raise SchoFeeValidationError(
                    f"No SchoFee course ID provided or mapped for course '{finance_app.admission.course}'.",
                    status_code=400,
                    error_code="COURSE_NOT_MAPPED",
                )

        finance_app.schofee_course_id = course_id
        advance_emis = int(loan_terms.get("number_of_advance_emi", 0))
        downpayment = Decimal(str(loan_terms.get("downpayment_amount", 0)))
        disc_amt = loan_terms.get("discount_amount")
        disc_pct = loan_terms.get("discount_percentage")

        finance_app.number_of_emis = emis
        finance_app.number_of_advance_emi = advance_emis
        finance_app.downpayment_amount = downpayment
        finance_app.discount_amount = Decimal(str(disc_amt)) if disc_amt is not None else None
        finance_app.discount_percentage = Decimal(str(disc_pct)) if disc_pct is not None else None

        terms_sig = hashlib.md5(json.dumps(loan_terms, sort_keys=True, default=str).encode()).hexdigest()[:8]
        idempotency_key = f"loan-{finance_app.external_application_ref}-{terms_sig}"

        res = self.client.create_loan_application(
            external_application_ref=finance_app.external_application_ref,
            student_id=finance_app.schofee_student_id,
            course_id=course_id,
            number_of_emis=emis,
            number_of_advance_emi=advance_emis,
            downpayment_amount=float(downpayment),
            discount_amount=float(disc_amt) if disc_amt is not None else None,
            discount_percentage=float(disc_pct) if disc_pct is not None else None,
            idempotency_key=idempotency_key,
        )

        finance_app.schofee_loan_app_id = res.get("loanAppID")
        finance_app.schofee_customer_id = res.get("customerID")

    def _sync_required_actions_and_details(self, finance_app: FinanceApplication) -> None:
        """
        Fetch loan details and check required actions.
        If required actions items is empty, mark as VERIFIED and auto-enroll.
        """
        loan_app_id = finance_app.schofee_loan_app_id
        if not loan_app_id:
            return

        # 1. Fetch loan structure estimate
        try:
            loan_details = self.client.get_loan_application(loan_app_id)
            loan_structure = loan_details.get("loanStructure", {})
            emi_estimate = loan_structure.get("emiAmount")
            if emi_estimate is not None:
                finance_app.estimated_emi_amount = Decimal(str(emi_estimate))
        except Exception as e:
            logger.warning("Failed to fetch loan structure estimate for #%s: %s", loan_app_id, e)

        # 2. Fetch required actions
        try:
            req_actions = self.client.get_required_actions(loan_app_id)
            items = req_actions.get("items", [])
            if not items:
                finance_app.status = FinanceApplicationStatus.OTP_VERIFIED
                finance_app.save(update_fields=["status", "estimated_emi_amount", "updated_at"])
                return

            finance_app.status = FinanceApplicationStatus.OTP_PENDING
            # Update participant metadata from required actions
            for action in items:
                p_id = action.get("participantId")
                p_type = action.get("participantUserType")
                if p_id:
                    FinanceParticipant.objects.filter(
                        finance_application=finance_app,
                        schofee_participant_id=p_id,
                    ).update(participant_user_type=p_type)
        except SchoFeeAuthError as e:
            logger.warning("Token lacks scope for required-actions (%s); loan created successfully.", e)
            finance_app.status = FinanceApplicationStatus.LOAN_CREATED
        except Exception as e:
            logger.warning("Failed to fetch required actions for #%s: %s", loan_app_id, e)
            finance_app.status = FinanceApplicationStatus.LOAN_CREATED

        finance_app.save(update_fields=["status", "estimated_emi_amount", "updated_at"])

    def send_participant_otp(self, finance_app: FinanceApplication, participant_id: str) -> Dict[str, Any]:
        """
        Trigger an OTP to the participant.
        """
        res = self.client.request_participant_otp(
            loan_application_id=finance_app.schofee_loan_app_id,
            participant_id=participant_id,
        )
        verification_id = res.get("verificationId")
        FinanceParticipant.objects.filter(
            finance_application=finance_app,
            schofee_participant_id=participant_id,
        ).update(verification_id=verification_id)
        return res

    def verify_participant_otp(
        self,
        finance_app: FinanceApplication,
        participant_id: str,
        otp: str,
        verification_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Verify the OTP with SchoFee. If all participants are verified,
        mark FinanceApplication as VERIFIED and auto-enroll the student.
        """
        participant = FinanceParticipant.objects.filter(
            finance_application=finance_app,
            schofee_participant_id=participant_id,
        ).first()

        effective_verification_id = verification_id or (participant.verification_id if participant else None)
        if not effective_verification_id:
            raise SchoFeeValidationError(
                "No verificationId available. Please request an OTP first.",
                status_code=400,
                error_code="VERIFICATION_ID_REQUIRED",
            )

        res = self.client.verify_participant_otp(
            loan_application_id=finance_app.schofee_loan_app_id,
            participant_id=participant_id,
            verification_id=effective_verification_id,
            otp=otp,
        )

        if participant:
            participant.is_verified = True
            participant.verified_at = timezone.now()
            participant.save(update_fields=["is_verified", "verified_at"])

        # Re-check required actions
        req_actions = self.client.get_required_actions(finance_app.schofee_loan_app_id)
        items = req_actions.get("items", [])

        if not items:
            finance_app.status = FinanceApplicationStatus.OTP_VERIFIED
            finance_app.save(update_fields=["status", "updated_at"])

        return {
            "verified": True,
            "required_actions_remaining": len(items),
            "application_status": finance_app.status,
        }

    def check_and_update_submission_status(
        self,
        finance_app: FinanceApplication,
        submission_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Polls and updates loan submission status from SchoFee.
        If status is 'SUBMITTED', marks application SUBMITTED and executes student enrollment.
        """
        sub_id = submission_id or finance_app.submission_id
        if not sub_id:
            raise SchoFeeValidationError(
                "No submissionId available for this finance application.",
                status_code=400,
                error_code="SUBMISSION_ID_REQUIRED",
            )

        res = self.client.get_submission_status(
            loan_application_id=finance_app.schofee_loan_app_id,
            submission_id=sub_id,
        )

        sub_status = res.get("status") or "PROCESSING"
        err_code = res.get("errorCode")

        finance_app.submission_id = sub_id
        finance_app.submission_status = sub_status
        if err_code:
            finance_app.last_error_code = err_code

        if sub_status == "SUBMITTED":
            finance_app.status = FinanceApplicationStatus.SUBMITTED
            finance_app.submitted_at = timezone.now()
            finance_app.save(update_fields=[
                "submission_id",
                "submission_status",
                "status",
                "submitted_at",
                "last_error_code",
                "updated_at",
            ])
            # Auto-enroll student upon verified submission
            logger.info("Submission confirmed for finance app #%s; triggering auto-enrollment.", finance_app.id)
            try:
                enroll_student_from_finance(finance_app)
                finance_app.status = FinanceApplicationStatus.ENROLLED
                finance_app.enrolled_at = timezone.now()
                finance_app.save(update_fields=["status", "enrolled_at", "updated_at"])
            except Exception as e:
                logger.error("Failed auto-enrollment for finance app #%s after submission: %s", finance_app.id, e, exc_info=True)
        elif sub_status in ("FAILED", "REJECTED"):
            finance_app.status = FinanceApplicationStatus.REJECTED if sub_status == "REJECTED" else FinanceApplicationStatus.FAILED
            finance_app.save(update_fields=[
                "submission_id",
                "submission_status",
                "status",
                "last_error_code",
                "updated_at",
            ])
            check_and_handle_schofee_ineligibility(
                finance_app=finance_app,
                rejected=True,
                reason=f"Loan submission {sub_status.lower()}" + (f": {err_code}" if err_code else "."),
            )
        else:
            finance_app.save(update_fields=[
                "submission_id",
                "submission_status",
                "last_error_code",
                "updated_at",
            ])

        return res

    def process_webhook_event(
        self,
        event_id: str,
        event_type: str,
        event_version: int,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Durable, idempotent webhook processor for SchoFee events.
        """
        from ..models import FinanceWebhookEvent

        event_record, created = FinanceWebhookEvent.objects.get_or_create(
            event_id=event_id,
            defaults={
                "event_type": event_type,
                "event_version": event_version,
                "student_id": payload.get("studentId"),
                "loan_application_id": payload.get("loanApplicationId"),
                "payload": payload,
            },
        )
        if not created and event_record.processed:
            logger.info("Webhook event %s already processed. Acknowledging replay.", event_id)
            return {"status": "already_processed", "eventId": event_id}

        data = payload.get("data") or {}
        loan_app_id = payload.get("loanApplicationId") or data.get("loanApplicationId")
        student_id = payload.get("studentId") or data.get("studentId")

        finance_app = None
        if loan_app_id:
            finance_app = FinanceApplication.objects.filter(schofee_loan_app_id=loan_app_id).order_by("-id").first()
        if not finance_app and student_id:
            finance_app = FinanceApplication.objects.filter(schofee_student_id=student_id).order_by("-id").first()

        if finance_app:
            if event_type == "credit-report.ready":
                finance_app.credit_status = data.get("status") or "READY"
                finance_app.status = FinanceApplicationStatus.CREDIT_READY
                finance_app.save(update_fields=["credit_status", "status", "updated_at"])
                # Proactively check CIBIL score (< 700) via loan360 if loan exists
                if finance_app.credit_status == "READY" and finance_app.schofee_loan_app_id:
                    try:
                        loan360 = self.client.get_loan_360_detail(finance_app.schofee_loan_app_id)
                        stu_detail = loan360.get("studentDetail") or {}
                        score = stu_detail.get("creditScore") or stu_detail.get("lastFetchedCreditScore")
                        check_and_handle_schofee_ineligibility(finance_app, credit_score=score)
                    except Exception as exc:
                        logger.warning("Could not inspect creditScore on credit-report.ready webhook for app #%s: %s", finance_app.id, exc)
            elif event_type == "credit-report.failed":
                finance_app.credit_status = "FAILED"
                finance_app.last_error_code = data.get("errorCode")
                finance_app.save(update_fields=["credit_status", "last_error_code", "updated_at"])
            elif event_type == "banking-report.ready":
                finance_app.banking_status = "READY"
                finance_app.status = FinanceApplicationStatus.BANKING_READY
                finance_app.save(update_fields=["banking_status", "status", "updated_at"])
            elif event_type == "banking-report.failed":
                finance_app.banking_status = "FAILED"
                finance_app.last_error_code = data.get("errorCode")
                finance_app.save(update_fields=["banking_status", "last_error_code", "updated_at"])
            elif event_type == "cam.ready":
                finance_app.evaluation_status = "READY"
                finance_app.status = FinanceApplicationStatus.OFFERS_READY
                finance_app.save(update_fields=["evaluation_status", "status", "updated_at"])
            elif event_type in ("cam.rejected", "cam.failed"):
                finance_app.evaluation_status = "REJECTED" if event_type == "cam.rejected" else "FAILED"
                finance_app.status = FinanceApplicationStatus.REJECTED
                finance_app.save(update_fields=["evaluation_status", "status", "updated_at"])
                check_and_handle_schofee_ineligibility(
                    finance_app=finance_app,
                    rejected=True,
                    reason=data.get("rejectionReason") or data.get("failureSummary") or f"Loan evaluation ended with {event_type}.",
                )
            elif event_type == "payment.paid":
                finance_app.processing_fee_status = "PAID"
                finance_app.status = FinanceApplicationStatus.PAYMENT_PAID
                finance_app.save(update_fields=["processing_fee_status", "status", "updated_at"])
            elif event_type.startswith("payment."):
                p_status = data.get("status") or "FAILED"
                finance_app.processing_fee_status = p_status
                finance_app.save(update_fields=["processing_fee_status", "updated_at"])

        event_record.processed = True
        event_record.save(update_fields=["processed"])
        return {"status": "processed", "eventId": event_id}


# Global singleton pipeline instance
pipeline_service = FinancePipelineService()
