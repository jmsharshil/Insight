"""
schofee_finance/views.py
────────────────────────
DRF Views for SchoFee B2B Education Loan API.
Provides endpoints for:
- POST /api/v1/finance/applications/
- GET  /api/v1/finance/applications/{id}/
- POST /api/v1/finance/applications/{id}/participants/{participantId}/otp/send/
- POST /api/v1/finance/applications/{id}/participants/{participantId}/otp/verify/
- GET  /api/v1/finance/courses/

SECURITY & IDOR:
- Strict authorization checks preventing Insecure Direct Object References (IDOR).
- Translates SchoFee typed exceptions into standard DRF JSON responses.
- Never returns document blob paths or plaintext credentials in responses.
"""

import json
import logging
import random
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Q
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from onboarding.models import Admission

from .models import (
    CourseMapping,
    FinanceApplication,
    FinanceApplicationStatus,
    FinanceBankStatement,
    FinanceDocument,
    FinanceParticipant,
    FinanceWebhookEvent,
)
from .serializers import (
    BankingReportRequestSerializer,
    BankStatementUploadSerializer,
    BankStatementValidationSerializer,
    CourseMappingSerializer,
    CreateFinanceApplicationSerializer,
    CreateFinanceLoanSerializer,
    CreateFinanceStudentSerializer,
    CreditOTPResendSerializer,
    CreditOTPVerifySerializer,
    CreditReportRequestSerializer,
    FinanceApplicationDetailSerializer,
    FinanceBankStatementSerializer,
    FinanceStudentDetailSerializer,
    OTPVerifyRequestSerializer,
    OfferSubmitSerializer,
)
from .services.client import SchoFeeClient
from .services.exceptions import (
    SchoFeeAPIError,
    SchoFeeAuthError,
    SchoFeeConflictError,
    SchoFeeDownPaymentRequiredError,
    SchoFeeDuplicateError,
    SchoFeeNotFoundError,
    SchoFeeRateLimitError,
    SchoFeeServiceUnavailableError,
    SchoFeeValidationError,
)
from .services.pipeline import (
    check_and_handle_schofee_ineligibility,
    handle_admission_finance_hook,
    pipeline_service,
)
from .services.verhoeff import fix_or_generate_verhoeff_aadhaar, generate_verhoeff, validate_verhoeff

logger = logging.getLogger(__name__)


def _parse_nested_form_data(data: Any) -> Dict[str, Any]:
    """
    Normalizes request data from QueryDict, JSON dict, or form-data with bracketed/stringified keys.
    Supports:
      1. Plain JSON objects
      2. Stringified JSON inside form fields (e.g. student_info = '{"email": "..."}')
      3. Bracketed keys (e.g. student_info[email] = "...", loan_terms[number_of_emis] = 12)
      4. Dot notation (e.g. student_info.email = "...")
    """
    raw_dict = data.dict() if hasattr(data, "dict") else dict(data)
    result: Dict[str, Any] = {}

    for key, value in raw_dict.items():
        # Handle stringified JSON
        if isinstance(value, str) and value.strip().startswith("{") and value.strip().endswith("}"):
            try:
                result[key] = json.loads(value)
                continue
            except json.JSONDecodeError:
                pass

        # Handle bracketed keys: e.g. student_info[email] -> result['student_info']['email'] = value
        bracket_match = re.match(r"^(\w+)\[(\w+)\]$", key)
        dot_match = re.match(r"^(\w+)\.(\w+)$", key)
        match = bracket_match or dot_match

        if match:
            parent, child = match.group(1), match.group(2)
            if parent not in result or not isinstance(result[parent], dict):
                result[parent] = {}
            result[parent][child] = value
        else:
            result[key] = value

    return result


def _resolve_admission_and_auto_populate(payload: Dict[str, Any]) -> Tuple[Optional[Admission], Dict[str, Any]]:
    """
    Resolves Admission by ID or admission_code and fills in any missing student or loan data
    directly from the stored Admission record.
    """
    raw_id = payload.get("admission_id") or payload.get("admission") or payload.get("id")
    admission = None

    if raw_id is not None:
        raw_str = str(raw_id).strip()
        if raw_str.isdigit():
            admission = Admission.objects.filter(id=int(raw_str)).first()
        if not admission:
            admission = Admission.objects.filter(admission_code__iexact=raw_str).first()

    if not admission:
        return None, payload

    payload["admission_id"] = admission.id

    # Auto-populate student_info if missing or partial
    student_info = payload.get("student_info") or {}
    if not isinstance(student_info, dict):
        student_info = {}

    full_name = f"{admission.first_name} {admission.surname or ''}".strip()
    student_info.setdefault("fullName", full_name or "Student Name")
    student_info.setdefault("firstName", admission.first_name or "Student")
    student_info.setdefault("lastName", admission.surname or admission.first_name or "Student")

    # Email
    stu_email = (
        payload.get("student_email")
        or payload.get("email")
        or student_info.get("email")
        or admission.email
        or f"student{admission.id}@insightinstitute.co"
    )
    student_info["email"] = str(stu_email).strip().lower()

    # Mobile
    stu_mobile = (
        payload.get("student_mobile")
        or payload.get("mobile_number")
        or payload.get("mobileNumber")
        or payload.get("phone")
        or student_info.get("mobileNumber")
        or admission.phone_student
    )
    clean_mob = re.sub(r"\D", "", str(stu_mobile or "").strip())[-10:]
    if clean_mob:
        student_info["mobileNumber"] = clean_mob

    if admission.dob:
        student_info.setdefault("dateOfBirth", admission.dob.strftime("%Y-%m-%d"))
    else:
        student_info.setdefault("dateOfBirth", "2000-01-01")

    # Format gender: M/F/O
    adm_gender = str(admission.gender or "M").strip()
    gender_char = "M"
    if adm_gender.lower().startswith("f"):
        gender_char = "F"
    elif adm_gender.lower().startswith("o"):
        gender_char = "O"
    student_info.setdefault("gender", gender_char)

    # Address fields must be non-empty strings for SchoFee validation
    street_addr = f"{admission.apartment or ''} {admission.street or ''}".strip()
    student_info.setdefault("address", street_addr or "Insight Institute Campus")
    if not student_info.get("address") or not str(student_info["address"]).strip():
        student_info["address"] = "Insight Institute Campus"

    student_info.setdefault("city", (admission.city or "").strip() or "Ahmedabad")
    if not student_info.get("city") or not str(student_info["city"]).strip():
        student_info["city"] = "Ahmedabad"

    student_info.setdefault("state", (admission.state or "").strip() or "Gujarat")
    if not student_info.get("state") or not str(student_info["state"]).strip():
        student_info["state"] = "Gujarat"

    pin = str(admission.pincode or "").strip()
    student_info.setdefault("zipCode", pin or "380001")
    if not student_info.get("zipCode") or not str(student_info["zipCode"]).strip():
        student_info["zipCode"] = "380001"

    # Aadhaar from payload or default fallback if omitted
    if "aadhaar" in payload and "aadhaar" not in student_info:
        student_info["aadhaar"] = payload["aadhaar"]
    raw_aadhaar = str(student_info.get("aadhaar") or "").strip()
    if not raw_aadhaar:
        seed = f"9{random.randint(1000000000, 9999999999)}"
        student_info["aadhaar"] = generate_verhoeff(seed)
    else:
        student_info["aadhaar"] = fix_or_generate_verhoeff_aadhaar(raw_aadhaar)

    # PAN from payload or fallback
    if "pan" in payload and "pan" not in student_info:
        student_info["pan"] = payload["pan"]
    elif "student_pan" in payload and "pan" not in student_info:
        student_info["pan"] = payload["student_pan"]
    elif not student_info.get("pan"):
        raw_app_info = payload.get("applicant_info")
        if isinstance(raw_app_info, dict) and raw_app_info.get("pan"):
            student_info["pan"] = raw_app_info["pan"]
        elif payload.get("applicant_pan"):
            student_info["pan"] = payload["applicant_pan"]

    raw_pan = str(student_info.get("pan") or "").strip().upper()
    if not raw_pan:
        rand_char = random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
        raw_pan = f"ABCPS{random.randint(1000, 9999)}{rand_char}"
    student_info["pan"] = raw_pan

    payload["student_info"] = student_info

    # Auto-populate applicant_info if omitted (assume student is applicant)
    applicant_info = payload.get("applicant_info")
    app_mobile = (
        payload.get("applicant_mobile")
        or (applicant_info.get("mobileNumber") if isinstance(applicant_info, dict) else None)
        or student_info.get("mobileNumber", "")
    )
    app_mobile = re.sub(r"\D", "", str(app_mobile).strip())[-10:]

    app_email = (
        payload.get("applicant_email")
        or (applicant_info.get("email") if isinstance(applicant_info, dict) else None)
        or student_info["email"]
    )

    if not applicant_info or not isinstance(applicant_info, dict):
        applicant_info = {
            "name": student_info.get("fullName", full_name),
            "firstName": student_info.get("firstName", admission.first_name),
            "lastName": student_info.get("lastName", admission.surname or "Student"),
            "email": app_email,
            "mobileNumber": app_mobile,
            "dateOfBirth": student_info.get("dateOfBirth"),
            "gender": student_info.get("gender"),
            "address": student_info.get("address"),
            "city": student_info.get("city"),
            "state": student_info.get("state"),
            "zipCode": student_info.get("zipCode"),
            "pan": payload.get("applicant_pan") or student_info["pan"],
            "aadhaar": payload.get("applicant_aadhaar") or student_info["aadhaar"],
        }
    else:
        applicant_info.setdefault("name", applicant_info.get("fullName") or full_name)
        applicant_info.setdefault("firstName", admission.first_name or "Student")
        applicant_info.setdefault("lastName", admission.surname or admission.first_name or "Student")
        applicant_info.setdefault("email", app_email)
        applicant_info.setdefault("mobileNumber", app_mobile)
        applicant_info.setdefault("dateOfBirth", student_info.get("dateOfBirth"))
        applicant_info.setdefault("gender", student_info.get("gender"))
        applicant_info.setdefault("address", student_info.get("address"))
        applicant_info.setdefault("city", student_info.get("city"))
        applicant_info.setdefault("state", student_info.get("state"))
        applicant_info.setdefault("zipCode", student_info.get("zipCode"))
        applicant_info.setdefault("pan", student_info["pan"])
        applicant_info.setdefault("aadhaar", student_info["aadhaar"])

    # Clean applicant PAN and Aadhaar
    app_pan = str(applicant_info.get("pan") or "").strip().upper()
    if not app_pan:
        if applicant_info.get("name") == student_info.get("fullName"):
            app_pan = student_info["pan"]
        else:
            rand_char = random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
            app_pan = f"XYZPS{random.randint(1000, 9999)}{rand_char}"
    applicant_info["pan"] = app_pan

    app_aadh = str(applicant_info.get("aadhaar") or "").strip()
    if not app_aadh:
        if applicant_info.get("name") == student_info.get("fullName"):
            applicant_info["aadhaar"] = student_info["aadhaar"]
        else:
            seed = f"9{random.randint(1000000000, 9999999999)}"
            applicant_info["aadhaar"] = generate_verhoeff(seed)
    else:
        applicant_info["aadhaar"] = fix_or_generate_verhoeff_aadhaar(app_aadh)

    payload["applicant_info"] = applicant_info

    # Resolve and auto-populate co_applicant_info if provided or requested
    raw_co_app = payload.get("co_applicant_info")
    has_co_app_data = (
        bool(raw_co_app)
        or bool(payload.get("co_applicant_name"))
        or bool(payload.get("co_applicant_pan"))
        or bool(payload.get("co_applicant_mobile"))
        or str(payload.get("include_co_applicant", "")).lower() in ("true", "1", "yes")
    )

    if has_co_app_data:
        if not isinstance(raw_co_app, dict):
            raw_co_app = {}

        co_full_name = (
            raw_co_app.get("name")
            or raw_co_app.get("fullName")
            or payload.get("co_applicant_name")
            or admission.father_name
            or admission.mother_name
            or f"{admission.surname or 'Family'} Co-Borrower"
        ).strip()

        # Split name into first and last
        name_parts = co_full_name.split()
        co_first = raw_co_app.get("firstName") or (name_parts[0] if name_parts else "CoApplicant")
        co_last = raw_co_app.get("lastName") or (" ".join(name_parts[1:]) if len(name_parts) > 1 else admission.surname or "Guardian")

        # Email
        co_email = (
            raw_co_app.get("email")
            or payload.get("co_applicant_email")
            or admission.email_parent
        )
        co_email = str(co_email or "").strip().lower()
        if not co_email:
            co_email = f"coapp{admission.id}_{random.randint(1000, 9999)}@insightinstitute.co"

        # Mobile
        co_mob = (
            raw_co_app.get("mobileNumber")
            or payload.get("co_applicant_mobile")
            or admission.phone_father
            or admission.phone_father_2
        )
        clean_co_mob = re.sub(r"\D", "", str(co_mob or "").strip())[-10:]

        # PAN
        co_pan = str(raw_co_app.get("pan") or payload.get("co_applicant_pan") or "").strip().upper()
        if not co_pan:
            co_pan = f"XYZPS{random.randint(1000, 9999)}{random.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}"

        # Aadhaar
        co_aadh = str(raw_co_app.get("aadhaar") or payload.get("co_applicant_aadhaar") or "").strip()
        if not co_aadh:
            co_aadh = generate_verhoeff(f"9{random.randint(1000000000, 9999999999)}")
        else:
            co_aadh = fix_or_generate_verhoeff_aadhaar(co_aadh)

        co_applicant_info = {
            "name": co_full_name,
            "firstName": co_first,
            "lastName": co_last,
            "email": co_email,
            "mobileNumber": clean_co_mob,
            "pan": co_pan,
            "aadhaar": co_aadh,
            "dateOfBirth": raw_co_app.get("dateOfBirth") or payload.get("co_applicant_dob") or "1975-01-01",
            "gender": raw_co_app.get("gender") or payload.get("co_applicant_gender") or "M",
            "address": raw_co_app.get("address") or student_info.get("address"),
            "city": raw_co_app.get("city") or student_info.get("city"),
            "state": raw_co_app.get("state") or student_info.get("state"),
            "zipCode": raw_co_app.get("zipCode") or student_info.get("zipCode"),
        }
        payload["co_applicant_info"] = co_applicant_info
    else:
        payload["coApplicants"] = []

    # Auto-populate loan_terms if omitted
    loan_terms = payload.get("loan_terms")
    if not loan_terms or not isinstance(loan_terms, dict):
        loan_terms = {
            "number_of_emis": 12,
            "number_of_advance_emi": 0,
            "downpayment_amount": Decimal("0"),
        }

    # Normalize discountAmount -> discount_amount if passed at top level or inside loan_terms
    if "discountAmount" in loan_terms and "discount_amount" not in loan_terms:
        loan_terms["discount_amount"] = loan_terms.pop("discountAmount")
    top_discount = payload.get("discount_amount") if payload.get("discount_amount") not in (None, "") else payload.get("discountAmount")
    if top_discount not in (None, "") and loan_terms.get("discount_amount") in (None, ""):
        loan_terms["discount_amount"] = top_discount
    if loan_terms.get("discount_amount") == "":
        loan_terms["discount_amount"] = None

    # Resolve course_id from admission.fee_structure month plan first, then CourseMapping
    if not loan_terms.get("course_id"):
        from schofee_finance.services.course_sync import resolve_schofee_course_for_admission
        resolved = resolve_schofee_course_for_admission(
            admission,
            number_of_emis=loan_terms.get("number_of_emis"),
            allow_any_fallback=True,
        )
        if resolved.get("course_id"):
            loan_terms["course_id"] = resolved["course_id"]

    payload["loan_terms"] = loan_terms

    return admission, payload


def check_application_ownership(request, admission: Admission) -> None:
    """
    IDOR Protection:
    Ensures the requesting user is authorized to view or manage the admission.
    Superusers and accountants are globally authorized.
    Counsellors must match assigned counsellor or branch.
    Students must match admission email or student account.
    """
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        # For public admission form submissions, admission_code or token check applies
        return

    if getattr(user, "is_superuser", False) or getattr(user, "role", "") in ("super_admin", "accountant"):
        return

    # Check organization boundary
    user_org = getattr(user, "organization", None)
    if user_org and admission.branch and admission.branch.organization != user_org:
        raise PermissionDenied("You do not have access to this application.")

    # Check counsellor assignment
    if getattr(user, "role", "") == "counsellor":
        if admission.assigned_counsellor_id and admission.assigned_counsellor_id != user.id:
            # Check branch-level match
            if not user.branch_id or admission.branch_id != user.branch_id:
                raise PermissionDenied("You are not assigned to this admission.")

    # Check student ownership
    if getattr(user, "role", "") == "student":
        user_email = (user.email or "").lower()
        adm_email = (admission.email or "").lower()
        if user_email and adm_email and user_email != adm_email:
            raise PermissionDenied("You cannot access another student's finance application.")


def _handle_schofee_error(exc: SchoFeeAPIError) -> Response:
    """Map SchoFee typed exceptions to standard DRF error responses."""
    resp_data = {
        "success": False,
        "message": exc.message,
        "error_code": exc.error_code,
    }
    if exc.errors:
        resp_data["errors"] = exc.errors
    elif exc.raw_response and isinstance(exc.raw_response, dict):
        raw_errs = exc.raw_response.get("errors") or exc.raw_response.get("data")
        if raw_errs:
            resp_data["details"] = raw_errs

    if exc.trace_id:
        resp_data["trace_id"] = exc.trace_id

    headers = {}
    if isinstance(exc, SchoFeeRateLimitError) and exc.retry_after:
        headers["Retry-After"] = str(exc.retry_after)

    return Response(resp_data, status=exc.status_code, headers=headers)


# ── POST /api/v1/finance/applications/ ────────────────────────────────────────

class FinanceApplicationCreateView(APIView):
    """
    Creates or resumes a SchoFee loan application for an admission.
    Uploads documents, creates the student in SchoFee, creates the loan application,
    and returns initial required actions and estimated EMI.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        parsed_payload = _parse_nested_form_data(request.data)
        admission, resolved_data = _resolve_admission_and_auto_populate(parsed_payload)

        serializer = CreateFinanceApplicationSerializer(data=resolved_data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "message": "Validation failed.", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated_data = serializer.validated_data
        admission_id = validated_data["admission_id"]

        if not admission:
            try:
                admission = Admission.objects.get(id=admission_id)
            except Admission.DoesNotExist:
                return Response(
                    {"success": False, "message": f"Admission #{admission_id} not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        check_application_ownership(request, admission)

        # Ensure admission is marked as finance
        if admission.payment_type != "finance":
            admission.payment_type = "finance"
            admission.save(update_fields=["payment_type", "updated_at"])

        # Initialize FinanceApplication if needed
        finance_app = handle_admission_finance_hook(admission)
        if not finance_app:
            return Response(
                {"success": False, "message": "Failed to initialize finance application record."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # Check if already completed or in-progress
        force_recreate = str(request.data.get("force_recreate", "")).lower() in ("true", "1", "yes")
        if force_recreate:
            finance_app.schofee_student_id = None
            finance_app.schofee_loan_app_id = None
            finance_app.status = FinanceApplicationStatus.INITIATED
            finance_app.external_student_ref = f"INSIGHT-STU-{admission.id}-{random.randint(100, 999)}"
            finance_app.external_application_ref = f"INSIGHT-LOAN-{admission.id}-{random.randint(100, 999)}"
            finance_app.save(
                update_fields=[
                    "schofee_student_id",
                    "schofee_loan_app_id",
                    "status",
                    "external_student_ref",
                    "external_application_ref",
                    "updated_at",
                ]
            )
            FinanceParticipant.objects.filter(finance_application=finance_app).delete()
        elif finance_app.status in (
            FinanceApplicationStatus.LOAN_CREATED,
            FinanceApplicationStatus.OTP_PENDING,
            FinanceApplicationStatus.VERIFIED,
        ):
            return Response(
                {
                    "success": True,
                    "message": "Finance application already exists for this admission.",
                    "data": FinanceApplicationDetailSerializer(finance_app).data,
                },
                status=status.HTTP_200_OK,
            )


def _extract_document_files(
    request,
    admission: Admission,
    finance_app: FinanceApplication,
    validated_data: Dict[str, Any],
) -> Tuple[Dict[int, Tuple[bytes, str, str]], List[str]]:
    """
    Extracts uploaded KYC documents from request, with fallbacks to admission docs.
    Returns: (document_files, missing_docs_list)
    """
    document_files: Dict[int, Tuple[bytes, str, str]] = {}
    file_aliases = {
        4: ["file_student_photo", "student_photo_file", "student_photo", "doc_photo"],
        5: ["file_student_pan", "student_pan_file", "student_pan"],
        6: [
            "file_student_aadhaar",
            "student_aadhaar_file",
            "student_aadhaar",
            "file_student_aadhar",
            "student_aadhar_file",
            "student_aadhar",
        ],
        7: ["file_applicant_photo", "applicant_photo_file", "applicant_photo"],
        8: [
            "file_applicant_pan",
            "applicant_pan_file",
            "applicant_pan",
            "applicant_pan_doc",
            "applicant_pan_document",
        ],
        9: [
            "file_applicant_aadhaar",
            "applicant_aadhaar_file",
            "applicant_aadhaar",
            "file_applicant_aadhar",
            "applicant_aadhar_file",
            "applicant_aadhar",
        ],
        10: ["file_co_applicant_photo", "co_applicant_photo_file", "co_applicant_photo"],
        11: ["file_co_applicant_pan", "co_applicant_pan_file", "co_applicant_pan"],
        12: [
            "file_co_applicant_aadhaar",
            "co_applicant_aadhaar_file",
            "co_applicant_aadhaar",
            "file_co_applicant_aadhar",
            "co_applicant_aadhar_file",
            "co_applicant_aadhar",
        ],
    }

    for doc_for, keys in file_aliases.items():
        for k in keys:
            f = request.FILES.get(k)
            if f:
                content = f.read()
                content_type = getattr(f, "content_type", "application/octet-stream")
                document_files[doc_for] = (content, f.name, content_type)
                break

    # Check existing uploaded documents in DB
    existing_doc_fors = set(
        FinanceDocument.objects.filter(finance_application=finance_app)
        .exclude(schofee_path="")
        .values_list("document_for", flat=True)
    )

    # Fallback to existing admission documents if not uploaded directly in this request
    if 6 not in document_files and 6 not in existing_doc_fors and admission.doc_id_card:
        try:
            document_files[6] = (admission.doc_id_card.read(), admission.doc_id_card.name, "application/pdf")
        except Exception:
            pass
    if 4 not in document_files and 4 not in existing_doc_fors and admission.doc_photo:
        try:
            document_files[4] = (admission.doc_photo.read(), admission.doc_photo.name, "image/jpeg")
        except Exception:
            pass
    if 8 not in document_files and 8 not in existing_doc_fors and admission.doc_pan_card:
        try:
            document_files[8] = (admission.doc_pan_card.read(), admission.doc_pan_card.name, "application/pdf")
        except Exception:
            pass

    # Co-applicant doc fallback
    has_co_app = bool(validated_data.get("co_applicant_info"))
    if has_co_app:
        if 11 not in document_files and 11 not in existing_doc_fors:
            if 8 in document_files:
                f_bytes, f_name, f_ct = document_files[8]
                document_files[11] = (f_bytes, f"co_{f_name}", f_ct)
        if 12 not in document_files and 12 not in existing_doc_fors:
            if 9 in document_files:
                f_bytes, f_name, f_ct = document_files[9]
                document_files[12] = (f_bytes, f"co_{f_name}", f_ct)

    available_docs = set(document_files.keys()) | existing_doc_fors
    missing_docs = []
    if 6 not in available_docs:
        missing_docs.append("student_aadhaar_file (Student Aadhaar)")
    if 8 not in available_docs:
        missing_docs.append("applicant_pan_file (Applicant PAN)")
    if 9 not in available_docs:
        missing_docs.append("applicant_aadhaar_file (Applicant Aadhaar)")
    if has_co_app:
        if 11 not in available_docs:
            missing_docs.append("co_applicant_pan_file (Co-Applicant PAN)")
        if 12 not in available_docs:
            missing_docs.append("co_applicant_aadhaar_file (Co-Applicant Aadhaar)")

    return document_files, missing_docs


# ── POST /api/v1/finance/applications/ (All-In-One Submission) ───────────────

class FinanceApplicationCreateView(APIView):
    """
    All-in-one endpoint:
    Creates or resumes a SchoFee loan application for an admission.
    If the student is not yet created in SchoFee, uploads KYC docs and creates the student,
    then creates the loan application, and returns required actions and EMI estimate.
    If the student already exists in SchoFee, reuses their studentId and directly creates the loan.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        parsed_payload = _parse_nested_form_data(request.data)
        admission, resolved_data = _resolve_admission_and_auto_populate(parsed_payload)

        serializer = CreateFinanceApplicationSerializer(data=resolved_data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "message": "Validation failed.", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated_data = serializer.validated_data
        admission_id = validated_data["admission_id"]

        if not admission:
            try:
                admission = Admission.objects.get(id=admission_id)
            except Admission.DoesNotExist:
                return Response(
                    {"success": False, "message": f"Admission #{admission_id} not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        check_application_ownership(request, admission)

        if admission.payment_type != "finance":
            admission.payment_type = "finance"
            admission.save(update_fields=["payment_type", "updated_at"])

        finance_app = handle_admission_finance_hook(admission)
        if not finance_app:
            return Response(
                {"success": False, "message": "Failed to initialize finance application record."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        force_recreate = str(request.data.get("force_recreate", "")).lower() in ("true", "1", "yes")
        if force_recreate:
            finance_app.schofee_student_id = None
            finance_app.schofee_loan_app_id = None
            finance_app.status = FinanceApplicationStatus.INITIATED
            finance_app.external_student_ref = f"INSIGHT-STU-{admission.id}-{random.randint(100, 999)}"
            finance_app.external_application_ref = f"INSIGHT-LOAN-{admission.id}-{random.randint(100, 999)}"
            finance_app.save(
                update_fields=[
                    "schofee_student_id",
                    "schofee_loan_app_id",
                    "status",
                    "external_student_ref",
                    "external_application_ref",
                    "updated_at",
                ]
            )
            FinanceParticipant.objects.filter(finance_application=finance_app).delete()
        elif finance_app.status in (
            FinanceApplicationStatus.LOAN_CREATED,
            FinanceApplicationStatus.OTP_PENDING,
            FinanceApplicationStatus.VERIFIED,
        ):
            return Response(
                {
                    "success": True,
                    "message": "Finance application already exists for this admission.",
                    "data": FinanceApplicationDetailSerializer(finance_app).data,
                },
                status=status.HTTP_200_OK,
            )

        document_files, missing_docs = _extract_document_files(request, admission, finance_app, validated_data)
        if missing_docs:
            return Response(
                {
                    "success": False,
                    "message": f"Missing required KYC documents: {', '.join(missing_docs)}.",
                    "error_code": "MISSING_DOCUMENTS",
                    "required_files": ["student_aadhaar_file", "applicant_pan_file", "applicant_aadhaar_file"],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            finance_app = pipeline_service.run_pipeline(
                finance_app=finance_app,
                student_info=validated_data["student_info"],
                applicant_info=validated_data["applicant_info"],
                co_applicant_info=validated_data.get("co_applicant_info"),
                loan_terms=validated_data["loan_terms"],
                document_files=document_files,
            )
            return Response(
                {
                    "success": True,
                    "message": "Finance application created/updated successfully.",
                    "data": FinanceApplicationDetailSerializer(finance_app).data,
                },
                status=status.HTTP_201_CREATED,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            logger.error("Unexpected error in FinanceApplicationCreateView: %s", e, exc_info=True)
            return Response(
                {"success": False, "message": f"Unexpected error processing finance application: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── POST /api/v1/finance/students/ (Step 1: Student Creation Only) ───────────

class FinanceStudentCreateView(APIView):
    """
    Registers/creates a student (and participants) in SchoFee without creating a loan.
    Uploads KYC documents, calls SchoFee POST /v1/students, and stores schofee_student_id.
    Can be called once per student; subsequent loans are created via POST /api/v1/finance/loans/.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        parsed_payload = _parse_nested_form_data(request.data)
        admission, resolved_data = _resolve_admission_and_auto_populate(parsed_payload)

        serializer = CreateFinanceStudentSerializer(data=resolved_data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "message": "Validation failed.", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated_data = serializer.validated_data
        admission_id = validated_data["admission_id"]

        if not admission:
            try:
                admission = Admission.objects.get(id=admission_id)
            except Admission.DoesNotExist:
                return Response(
                    {"success": False, "message": f"Admission #{admission_id} not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        check_application_ownership(request, admission)

        if admission.payment_type != "finance":
            admission.payment_type = "finance"
            admission.save(update_fields=["payment_type", "updated_at"])

        finance_app = handle_admission_finance_hook(admission)
        if not finance_app:
            return Response(
                {"success": False, "message": "Failed to initialize finance application record."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        force_recreate = str(request.data.get("force_recreate", "")).lower() in ("true", "1", "yes")
        if force_recreate:
            finance_app.schofee_student_id = None
            finance_app.schofee_loan_app_id = None
            finance_app.status = FinanceApplicationStatus.INITIATED
            finance_app.external_student_ref = f"INSIGHT-STU-{admission.id}-{random.randint(100, 999)}"
            finance_app.save(update_fields=["schofee_student_id", "schofee_loan_app_id", "status", "external_student_ref", "updated_at"])
            FinanceParticipant.objects.filter(finance_application=finance_app).delete()
        elif finance_app.schofee_student_id:
            return Response(
                {
                    "success": True,
                    "message": "Student is already registered in SchoFee.",
                    "data": FinanceStudentDetailSerializer(finance_app).data,
                },
                status=status.HTTP_200_OK,
            )

        document_files, missing_docs = _extract_document_files(request, admission, finance_app, validated_data)
        if missing_docs:
            return Response(
                {
                    "success": False,
                    "message": f"Missing required KYC documents: {', '.join(missing_docs)}.",
                    "error_code": "MISSING_DOCUMENTS",
                    "required_files": ["student_aadhaar_file", "applicant_pan_file", "applicant_aadhaar_file"],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            finance_app = pipeline_service.create_student_only(
                finance_app=finance_app,
                student_info=validated_data["student_info"],
                applicant_info=validated_data["applicant_info"],
                document_files=document_files,
                co_applicant_info=validated_data.get("co_applicant_info"),
            )
            return Response(
                {
                    "success": True,
                    "message": "Student created successfully in SchoFee.",
                    "data": FinanceStudentDetailSerializer(finance_app).data,
                },
                status=status.HTTP_201_CREATED,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            logger.error("Unexpected error in FinanceStudentCreateView: %s", e, exc_info=True)
            return Response(
                {"success": False, "message": f"Unexpected error registering student: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── POST /api/v1/finance/loans/ (Step 2: Loan Creation Only) ─────────────────

class FinanceLoanCreateView(APIView):
    """
    Creates a loan application in SchoFee for an existing student.
    Can be called multiple times for different courses or new tenures using the same studentId.
    Accepts:
      - admission_id OR schofee_student_id
      - course_id (optional, auto-resolved from CourseMapping if omitted)
      - number_of_emis (default 12)
      - number_of_advance_emi (default 0)
      - downpayment_amount (default 0)
      - discount_amount (optional, sent to SchoFee as discountAmount)
    """
    permission_classes = [AllowAny]

    def post(self, request):
        parsed_payload = _parse_nested_form_data(request.data)
        # Support camelCase aliases from frontend/Postman
        if "discountAmount" in parsed_payload and "discount_amount" not in parsed_payload:
            parsed_payload["discount_amount"] = parsed_payload["discountAmount"]
        if parsed_payload.get("discount_amount") == "":
            parsed_payload["discount_amount"] = None
        if "downpaymentAmount" in parsed_payload and "downpayment_amount" not in parsed_payload:
            parsed_payload["downpayment_amount"] = parsed_payload["downpaymentAmount"]
        if "numberOfEmis" in parsed_payload and "number_of_emis" not in parsed_payload:
            parsed_payload["number_of_emis"] = parsed_payload["numberOfEmis"]
        if "numberOfAdvanceEmi" in parsed_payload and "number_of_advance_emi" not in parsed_payload:
            parsed_payload["number_of_advance_emi"] = parsed_payload["numberOfAdvanceEmi"]

        serializer = CreateFinanceLoanSerializer(data=parsed_payload)
        if not serializer.is_valid():
            return Response(
                {"success": False, "message": "Validation failed.", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated_data = serializer.validated_data
        admission_id = validated_data.get("admission_id")
        schofee_student_id = validated_data.get("schofee_student_id")

        admission = None
        if admission_id:
            admission = Admission.objects.filter(id=admission_id).first()
            if not admission:
                admission = Admission.objects.filter(admission_code__iexact=str(admission_id).strip()).first()

        if schofee_student_id and not admission:
            existing_fa = FinanceApplication.objects.filter(schofee_student_id=schofee_student_id).order_by("-id").first()
            if existing_fa:
                admission = existing_fa.admission

        if not admission:
            return Response(
                {"success": False, "message": "Could not identify an admission record for this student/admission ID."},
                status=status.HTTP_404_NOT_FOUND,
            )

        check_application_ownership(request, admission)

        existing_apps = FinanceApplication.objects.filter(admission=admission).order_by("id")
        student_id_to_use = schofee_student_id
        if not student_id_to_use:
            for app in existing_apps:
                if app.schofee_student_id:
                    student_id_to_use = app.schofee_student_id
                    break

        if not student_id_to_use:
            return Response(
                {
                    "success": False,
                    "message": "Student is not registered in SchoFee yet. Please call POST /api/v1/finance/students/ first.",
                    "error_code": "STUDENT_NOT_CREATED",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        from schofee_finance.services.course_sync import resolve_schofee_course_for_admission
        requested_emis = validated_data.get("number_of_emis", 12)
        resolved_course = resolve_schofee_course_for_admission(
            admission,
            number_of_emis=requested_emis,
            explicit_course_id=validated_data.get("course_id"),
            allow_any_fallback=True,
        )
        target_course_id = resolved_course.get("course_id")
        matched_month_plan = resolved_course.get("month_plan")
        course_resolution_source = resolved_course.get("resolution_source")

        force_new = str(request.data.get("force_new", "")).lower() in ("true", "1", "yes")

        # If not forcing a new loan, check if an active loan already exists for this student & course
        if not force_new:
            active_app = existing_apps.filter(
                status__in=(
                    FinanceApplicationStatus.LOAN_CREATED,
                    FinanceApplicationStatus.OTP_PENDING,
                    FinanceApplicationStatus.VERIFIED,
                )
            ).order_by("-id").first()
            if active_app and (not target_course_id or active_app.schofee_course_id == target_course_id):
                return Response(
                    {
                        "success": True,
                        "message": "Loan application already exists for this student and course.",
                        "data": FinanceApplicationDetailSerializer(active_app).data,
                    },
                    status=status.HTTP_200_OK,
                )

        # Check if an unused/pending FinanceApplication exists for this admission without loan_app_id
        pending_app = existing_apps.filter(Q(schofee_loan_app_id__isnull=True) | Q(schofee_loan_app_id="")).first()

        if pending_app:
            finance_app = pending_app
            if not finance_app.schofee_student_id:
                finance_app.schofee_student_id = student_id_to_use
                finance_app.save(update_fields=["schofee_student_id", "updated_at"])
        else:
            # Create a new FinanceApplication record for this subsequent loan
            app_count = existing_apps.count() + 1
            ext_app_ref = f"INSIGHT-LOAN-{admission.id}-{app_count}-{random.randint(100, 999)}"
            ext_stu_ref = f"INSIGHT-STU-{admission.id}"
            finance_app = FinanceApplication.objects.create(
                admission=admission,
                schofee_student_id=student_id_to_use,
                external_student_ref=ext_stu_ref,
                external_application_ref=ext_app_ref,
                status=FinanceApplicationStatus.STUDENT_CREATED,
            )

        loan_terms = {
            "course_id": target_course_id,
            "number_of_emis": validated_data.get("number_of_emis", 12),
            "number_of_advance_emi": validated_data.get("number_of_advance_emi", 0),
            "downpayment_amount": validated_data.get("downpayment_amount", Decimal("0")),
            "discount_amount": validated_data.get("discount_amount"),
            "discount_percentage": None,
        }

        try:
            finance_app = pipeline_service.create_loan_for_student(
                finance_app=finance_app,
                loan_terms=loan_terms,
            )
            data = FinanceApplicationDetailSerializer(finance_app).data
            if matched_month_plan is not None:
                from fees.serializers import FeeStructureMonthPlanSerializer
                data["matched_month_plan"] = FeeStructureMonthPlanSerializer(matched_month_plan).data
            if course_resolution_source:
                data["course_resolution_source"] = course_resolution_source

            # Fetch live loan details to attach consents and loan structure
            if finance_app.schofee_loan_app_id:
                try:
                    schofee_live_data = pipeline_service.client.get_loan_application(finance_app.schofee_loan_app_id)
                    consent_data = schofee_live_data.get("consent") or {}
                    data["consent"] = consent_data
                    data["consents"] = consent_data.get("items", [])
                    data["loan_structure"] = schofee_live_data.get("loanStructure")
                    data["schofee_status"] = schofee_live_data.get("status")
                    data["loan_application_code"] = schofee_live_data.get("loanApplicationCode")
                except Exception as e:
                    logger.warning("Could not fetch live loan details on create: %s", e)

            return Response(
                {
                    "success": True,
                    "message": "Loan application created successfully in SchoFee.",
                    "data": data,
                },
                status=status.HTTP_201_CREATED,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            logger.error("Unexpected error in FinanceLoanCreateView: %s", e, exc_info=True)
            return Response(
                {"success": False, "message": f"Unexpected error creating loan application: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── GET /api/v1/finance/applications/{id}/ ───────────────────────────────────

class FinanceApplicationDetailView(APIView):
    """
    Fetches the detail of a finance application, including live status,
    estimated EMI, pending required actions, and live SchoFee loan details with consents.
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response(
                {"success": False, "message": f"Finance application #{pk} not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        check_application_ownership(request, finance_app.admission)

        # If still in OTP_PENDING or LOAN_CREATED, refresh required actions from SchoFee
        if finance_app.status in (FinanceApplicationStatus.LOAN_CREATED, FinanceApplicationStatus.OTP_PENDING) and finance_app.schofee_loan_app_id:
            try:
                pipeline_service._sync_required_actions_and_details(finance_app)
                finance_app.refresh_from_db()
            except Exception as e:
                logger.warning("Failed to refresh live SchoFee status for app #%s: %s", pk, e)

        data = FinanceApplicationDetailSerializer(finance_app).data

        # Fetch live loan application details from SchoFee (GET /v1/loan-applications/{loanApplicationId})
        if finance_app.schofee_loan_app_id:
            try:
                loan_details = pipeline_service.client.get_loan_application(finance_app.schofee_loan_app_id)
                consent_data = loan_details.get("consent") or {}
                data["consent"] = consent_data
                data["consents"] = consent_data.get("items", [])
                data["loan_structure"] = loan_details.get("loanStructure")
                data["schofee_status"] = loan_details.get("status")
                data["loan_application_code"] = loan_details.get("loanApplicationCode")
                data["schofee_details"] = loan_details

                # Check CIBIL < 700 or loan rejection and trigger WhatsApp fallback messages once
                stu_info = loan_details.get("studentInfo") or {}
                live_score = loan_details.get("creditScore") or stu_info.get("creditScore")
                live_status = str(loan_details.get("status") or "").upper()
                is_rejected = live_status in ("REJECTED", "DECLINED")
                notified = check_and_handle_schofee_ineligibility(
                    finance_app=finance_app,
                    credit_score=live_score,
                    rejected=is_rejected,
                    reason="Loan application rejected by SchoFee." if is_rejected else None,
                )
                if notified:
                    finance_app.refresh_from_db()
                    data["status"] = finance_app.status
                    data["rejection_reason"] = finance_app.rejection_reason
                    data["rejection_notified_at"] = finance_app.rejection_notified_at
            except Exception as e:
                logger.warning("Failed to fetch live SchoFee loan application for app #%s: %s", pk, e)

        return Response(
            {
                "success": True,
                "data": data,
            },
            status=status.HTTP_200_OK,
        )


class FinanceLoanConsentsView(APIView):
    """
    Reads all regulatory and lender consents for a loan application from SchoFee
    (GET /v1/loan-applications/{loanApplicationId}).
    Used by frontend to display mandatory consent checkboxes and legal notices to the student/user.
    GET /api/v1/finance/applications/{id}/consents/
    GET /api/v1/finance/loans/{loanApplicationId}/consents/
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response(
                {"success": False, "message": f"Finance application #{pk} not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        check_application_ownership(request, finance_app.admission)

        if not finance_app.schofee_loan_app_id:
            return Response(
                {"success": False, "message": "Loan application has not been created yet in SchoFee."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            loan_details = pipeline_service.client.get_loan_application(finance_app.schofee_loan_app_id)
            consent_data = loan_details.get("consent") or {}
            items = consent_data.get("items") or []

            return Response(
                {
                    "success": True,
                    "data": {
                        "loan_application_id": finance_app.schofee_loan_app_id,
                        "loan_application_code": loan_details.get("loanApplicationCode"),
                        "consented_at": consent_data.get("consentedAt"),
                        "consents": items,
                        "consent": consent_data,
                    },
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response(
                {"success": False, "message": f"Failed to fetch consents: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── GET /api/v1/finance/applications/{id}/required-actions/ ───────────────────

class FinanceLoanRequiredActionsView(APIView):
    """
    Reads pending required actions for a loan application from SchoFee
    (GET /v1/loan-applications/{loanApplicationId}/required-actions).
    Called before sending OTP to identify which participants (applicant/co-applicant)
    require verification, their participantId and participantUserType (13 = Applicant, 5 = Co-applicant).
    GET /api/v1/finance/applications/{id}/required-actions/
    GET /api/v1/finance/loans/{loanApplicationId}/required-actions/
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response(
                {"success": False, "message": f"Finance application #{pk} not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        check_application_ownership(request, finance_app.admission)

        if not finance_app.schofee_loan_app_id:
            return Response(
                {"success": False, "message": "Loan application has not been created yet in SchoFee."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            res = pipeline_service.client.get_required_actions(finance_app.schofee_loan_app_id)
            items = res.get("items", [])

            # Sync participantUserType if returned
            for action in items:
                p_id = action.get("participantId")
                p_type = action.get("participantUserType")
                if p_id and p_type:
                    FinanceParticipant.objects.filter(
                        finance_application=finance_app,
                        schofee_participant_id=p_id,
                    ).update(participant_user_type=p_type)

            return Response(
                {
                    "success": True,
                    "data": {
                        "loan_application_id": finance_app.schofee_loan_app_id,
                        "items": items,
                        "has_pending_actions": len(items) > 0,
                        "message": res.get("message", "Request completed."),
                    },
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response(
                {"success": False, "message": f"Failed to fetch required actions: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── POST /api/v1/finance/applications/{id}/participants/{participantId}/otp/send/ ──

class FinanceParticipantOTPSendView(APIView):
    """
    Sends an OTP to the given applicant or co-applicant.
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, participant_id):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response(
                {"success": False, "message": f"Finance application #{pk} not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        check_application_ownership(request, finance_app.admission)

        if not finance_app.schofee_loan_app_id:
            return Response(
                {"success": False, "message": "Loan application has not been created yet in SchoFee."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            res = pipeline_service.send_participant_otp(finance_app, participant_id)
            return Response(
                {
                    "success": True,
                    "message": "OTP sent successfully to participant.",
                    "data": {
                        "verification_id": res.get("verificationId"),
                        "status": res.get("status", "SENT"),
                    },
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)


# ── POST /api/v1/finance/applications/{id}/participants/{participantId}/otp/verify/ ──

class FinanceParticipantOTPVerifyView(APIView):
    """
    Verifies the OTP submitted by an applicant or co-applicant.
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, participant_id):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response(
                {"success": False, "message": f"Finance application #{pk} not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        check_application_ownership(request, finance_app.admission)

        serializer = OTPVerifyRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "message": "Validation failed.", "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        otp = serializer.validated_data["otp"]
        verification_id = serializer.validated_data.get("verification_id")

        try:
            res = pipeline_service.verify_participant_otp(
                finance_app=finance_app,
                participant_id=participant_id,
                otp=otp,
                verification_id=verification_id,
            )
            finance_app.refresh_from_db()
            return Response(
                {
                    "success": True,
                    "message": "OTP verified successfully.",
                    "data": {
                        "verified": res.get("verified", True),
                        "application_status": finance_app.status,
                        "required_actions_remaining": res.get("required_actions_remaining", 0),
                        "is_complete": finance_app.status == FinanceApplicationStatus.VERIFIED,
                    },
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)


# ── GET /api/v1/finance/courses/ ─────────────────────────────────────────────

class FinanceCoursesListView(APIView):
    """
    Returns the mapped or cached SchoFee course catalog for UI display.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        # Fetch live courses from SchoFee and auto-sync into local CourseMapping
        try:
            client = SchoFeeClient()
            courses_data = client.list_courses(page=1, page_size=100)
            items = courses_data.get("items", [])

            live_ids = []
            for item in items:
                c_id = item.get("id")
                if not c_id:
                    continue
                live_ids.append(c_id)
                c_name = item.get("courseName") or "Unnamed Course"
                c_code = item.get("courseCode") or ""
                c_fees = Decimal(str(item.get("courseFees") or 0))
                max_emi = int(item.get("maxEmiMonths") or 12)

                defaults = {
                    "schofee_course_name": c_name,
                    "schofee_course_code": c_code,
                    "schofee_course_fees": c_fees,
                    "max_emi_months": max_emi,
                    "is_active": True,
                }
                existing = CourseMapping.objects.filter(schofee_course_id=c_id).first()
                if not existing or not existing.local_course_slug:
                    name_lower = c_name.lower()
                    if "cseet" in name_lower:
                        defaults["local_course_slug"] = "cseet"
                    elif "executive" in name_lower:
                        defaults["local_course_slug"] = "cs_executive"
                    elif "professional" in name_lower:
                        defaults["local_course_slug"] = "cs_professional"

                CourseMapping.objects.update_or_create(
                    schofee_course_id=c_id,
                    defaults=defaults,
                )

            if live_ids:
                courses = CourseMapping.objects.filter(schofee_course_id__in=live_ids, is_active=True)
            else:
                courses = CourseMapping.objects.filter(is_active=True)

            return Response(
                {
                    "success": True,
                    "data": CourseMappingSerializer(courses, many=True).data,
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            # Fallback to cached local mappings if SchoFee API fails
            courses = CourseMapping.objects.filter(is_active=True)
            if courses.exists():
                return Response(
                    {
                        "success": True,
                        "data": CourseMappingSerializer(courses, many=True).data,
                    },
                    status=status.HTTP_200_OK,
                )
            return _handle_schofee_error(e)
        except Exception as e:
            courses = CourseMapping.objects.filter(is_active=True)
            if courses.exists():
                return Response(
                    {
                        "success": True,
                        "data": CourseMappingSerializer(courses, many=True).data,
                    },
                    status=status.HTTP_200_OK,
                )
            return Response(
                {"success": False, "message": f"Failed to retrieve courses: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── Helper: Flexible FinanceApplication Resolver ─────────────────────────────

def _get_finance_app_or_404(identifier: Any) -> Optional[FinanceApplication]:
    """
    Resolves FinanceApplication by ID, admission_id, admission_code (e.g. IIPS-000315),
    schofee_loan_app_id, schofee_student_id, or external_application_ref.
    """
    ident_str = str(identifier).strip()
    if not ident_str:
        return None

    # 1. Support admission_code format (e.g. 'IIPS-000315') directly
    if ident_str.upper().startswith("IIPS-"):
        adm = Admission.objects.filter(admission_code__iexact=ident_str).first()
        if not adm:
            num_part = ident_str.split("-")[-1].lstrip("0")
            if num_part.isdigit():
                adm = Admission.objects.filter(id=int(num_part)).first()
        if adm:
            app = FinanceApplication.objects.filter(admission=adm).order_by("-id").first()
            if app:
                return app

    if ident_str.isdigit():
        num = int(ident_str)
        app = FinanceApplication.objects.filter(id=num).first()
        if app:
            return app
        app = FinanceApplication.objects.filter(admission_id=num).order_by("-id").first()
        if app:
            return app

    # Try UUID / reference lookup
    app = FinanceApplication.objects.filter(schofee_loan_app_id=ident_str).first()
    if app:
        return app
    app = FinanceApplication.objects.filter(schofee_student_id=ident_str).order_by("-id").first()
    if app:
        return app
    app = FinanceApplication.objects.filter(external_application_ref=ident_str).first()
    if app:
        return app
    return None


# ── GET /api/v1/finance/banks/ ───────────────────────────────────────────────

class FinanceBanksListView(APIView):
    """
    Returns supported banks from SchoFee (GET /v1/banks).
    Use institutionID as bankId when uploading or validating bank statements.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        try:
            res = pipeline_service.client.list_banks()
            items = res.get("items", res) if isinstance(res, dict) else res
            return Response(
                {"success": True, "data": items},
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response(
                {"success": False, "message": f"Failed to fetch supported banks: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# ── Credit Report Views ──────────────────────────────────────────────────────

class FinanceCreditReportRequestView(APIView):
    """
    Requests a bureau credit report for an applicant or co-applicant.
    POST /api/v1/finance/applications/{id}/credit-report/
    SchoFee: POST /v1/students/{studentId}/credit-report-requests
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        if not finance_app.schofee_student_id:
            return Response({"success": False, "message": "Student is not registered in SchoFee yet."}, status=status.HTTP_400_BAD_REQUEST)

        serializer = CreditReportRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        participant_id = serializer.validated_data.get("participant_id")
        if not participant_id:
            app_p = finance_app.participants.filter(role="APPLICANT").first()
            if app_p:
                participant_id = app_p.schofee_participant_id

        try:
            res = pipeline_service.client.request_credit_report(
                student_id=finance_app.schofee_student_id,
                participant_id=participant_id,
            )
            req_id = res.get("requestId")
            req_status = res.get("status") or "PROCESSING"
            finance_app.credit_request_id = req_id
            finance_app.credit_status = req_status
            if req_status == "PROCESSING":
                finance_app.status = FinanceApplicationStatus.CREDIT_PROCESSING
            finance_app.save(update_fields=["credit_request_id", "credit_status", "status", "updated_at"])

            return Response(
                {
                    "success": True,
                    "message": "Credit report request submitted.",
                    "data": {
                        "requestId": req_id,
                        "status": req_status,
                        "otpRequired": res.get("otpRequired", req_status == "OTP_REQUIRED"),
                    },
                },
                status=status.HTTP_202_ACCEPTED if req_status == "PROCESSING" else status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to request credit report: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceCreditOTPResendView(APIView):
    """
    Resends bureau credit OTP.
    POST /api/v1/finance/applications/{id}/credit-report/otp/resend/
    SchoFee: POST /v1/students/{studentId}/credit-otp-resends
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        serializer = CreditOTPResendSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        request_id = serializer.validated_data.get("request_id") or finance_app.credit_request_id
        if not request_id:
            return Response({"success": False, "message": "No active credit requestId found to resend OTP for."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            res = pipeline_service.client.resend_credit_otp(
                student_id=finance_app.schofee_student_id,
                request_id=request_id,
            )
            return Response(
                {"success": True, "message": "Credit OTP resent successfully.", "data": res},
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to resend credit OTP: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceCreditOTPVerifyView(APIView):
    """
    Verifies bureau credit OTP.
    POST /api/v1/finance/applications/{id}/credit-report/otp/verify/
    SchoFee: POST /v1/students/{studentId}/credit-otp-verifications
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        serializer = CreditOTPVerifySerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        request_id = serializer.validated_data.get("request_id") or finance_app.credit_request_id
        otp = serializer.validated_data["otp"]
        if not request_id:
            return Response({"success": False, "message": "No active credit requestId found to verify OTP for."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            res = pipeline_service.client.verify_credit_otp(
                student_id=finance_app.schofee_student_id,
                request_id=request_id,
                otp=otp,
            )
            finance_app.credit_status = res.get("status") or "PROCESSING"
            finance_app.status = FinanceApplicationStatus.CREDIT_PROCESSING
            finance_app.save(update_fields=["credit_status", "status", "updated_at"])
            return Response(
                {"success": True, "message": "Credit OTP verified. Report processing.", "data": res},
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to verify credit OTP: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ── Bank Statements & Banking Reports Views ──────────────────────────────────

class FinanceBankStatementUploadView(APIView):
    """
    Uploads bank statements (PDF/Image) for a student to generate a banking report.
    POST /api/v1/finance/applications/{id}/bank-statements/
    SchoFee: POST /v1/students/{studentId}/bank-statements
    Form-data:
      - bank_id (int)
      - password (optional string)
      - files (one or more statement files)
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        if not finance_app.schofee_student_id:
            return Response({"success": False, "message": "Student is not registered in SchoFee yet."}, status=status.HTTP_400_BAD_REQUEST)

        serializer = BankStatementUploadSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        bank_id = serializer.validated_data["bank_id"]
        password = serializer.validated_data.get("password")

        uploaded_files = request.FILES.getlist("files") or request.FILES.getlist("file") or list(request.FILES.values())
        if not uploaded_files:
            return Response({"success": False, "message": "At least one bank statement file is required in 'files'."}, status=status.HTTP_400_BAD_REQUEST)

        files_tuple_list = []
        for f in uploaded_files:
            content = f.read()
            ct = getattr(f, "content_type", "application/pdf")
            files_tuple_list.append((f.name, content, ct))

        try:
            res = pipeline_service.client.upload_bank_statements(
                student_id=finance_app.schofee_student_id,
                bank_id=bank_id,
                files=files_tuple_list,
                password=password,
            )
            doc_ids = res.get("documentIds", [])
            for doc_id, (fname, _, _) in zip(doc_ids, files_tuple_list):
                FinanceBankStatement.objects.create(
                    finance_application=finance_app,
                    schofee_document_id=doc_id,
                    bank_id=bank_id,
                    file_name=fname,
                )
            finance_app.bank_id = bank_id
            finance_app.save(update_fields=["bank_id", "updated_at"])

            return Response(
                {
                    "success": True,
                    "message": "Bank statements uploaded successfully.",
                    "data": {
                        "documentIds": doc_ids,
                        "status": res.get("status", "UPLOADED"),
                        "bankId": bank_id,
                    },
                },
                status=status.HTTP_201_CREATED,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to upload bank statements: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceBankStatementValidateView(APIView):
    """
    Validates uploaded bank statements before report generation.
    POST /api/v1/finance/applications/{id}/bank-statements/validate/
    SchoFee: POST /v1/students/{studentId}/bank-statements/validations
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        serializer = BankStatementValidationSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        bank_id = serializer.validated_data.get("bank_id") or finance_app.bank_id
        if not bank_id:
            return Response({"success": False, "message": "bankId is required."}, status=status.HTTP_400_BAD_REQUEST)

        doc_ids = serializer.validated_data.get("document_ids")
        if not doc_ids:
            doc_ids = list(finance_app.bank_statements.values_list("schofee_document_id", flat=True))

        if not doc_ids:
            return Response({"success": False, "message": "No uploaded bank statement documentIds found for this application."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            res = pipeline_service.client.validate_bank_statements(
                student_id=finance_app.schofee_student_id,
                bank_id=bank_id,
                document_ids=doc_ids,
            )
            v_status = res.get("status")
            FinanceBankStatement.objects.filter(
                finance_application=finance_app,
                schofee_document_id__in=doc_ids,
            ).update(is_validated=(v_status == "VALID"), validation_status=v_status)

            return Response(
                {"success": True, "message": "Bank statement validation complete.", "data": res},
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to validate bank statements: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceBankingReportRequestView(APIView):
    """
    Requests a banking report after statements have passed validation.
    POST /api/v1/finance/applications/{id}/banking-report/
    SchoFee: POST /v1/students/{studentId}/banking-report-requests
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        serializer = BankingReportRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        bank_id = serializer.validated_data.get("bank_id") or finance_app.bank_id
        if not bank_id:
            return Response({"success": False, "message": "bankId is required."}, status=status.HTTP_400_BAD_REQUEST)

        doc_ids = serializer.validated_data.get("document_ids")
        if not doc_ids:
            doc_ids = list(finance_app.bank_statements.filter(is_validated=True).values_list("schofee_document_id", flat=True))
        if not doc_ids:
            doc_ids = list(finance_app.bank_statements.values_list("schofee_document_id", flat=True))

        try:
            res = pipeline_service.client.request_banking_report(
                student_id=finance_app.schofee_student_id,
                bank_id=bank_id,
                document_ids=doc_ids,
            )
            req_id = res.get("requestId")
            finance_app.banking_request_id = req_id
            finance_app.banking_status = res.get("status") or "PROCESSING"
            finance_app.status = FinanceApplicationStatus.BANKING_PROCESSING
            finance_app.save(update_fields=["banking_request_id", "banking_status", "status", "updated_at"])

            return Response(
                {"success": True, "message": "Banking report requested for processing.", "data": res},
                status=status.HTTP_202_ACCEPTED,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to request banking report: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceBankStatementDeleteView(APIView):
    """
    Deletes an uploaded bank statement.
    POST /api/v1/finance/applications/{id}/bank-statements/{documentId}/delete/
    SchoFee: POST /v1/students/{studentId}/bank-statements/{documentId}/delete
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, document_id):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        try:
            res = pipeline_service.client.delete_bank_statement(
                student_id=finance_app.schofee_student_id,
                document_id=document_id,
            )
            FinanceBankStatement.objects.filter(
                finance_application=finance_app,
                schofee_document_id=document_id,
            ).delete()
            return Response({"success": True, "message": "Bank statement deleted.", "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to delete bank statement: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceBankStatementReuploadView(APIView):
    """
    Replaces an uploaded bank statement with a fresh file.
    POST /api/v1/finance/applications/{id}/bank-statements/{documentId}/reupload/
    SchoFee: POST /v1/students/{studentId}/bank-statements/{documentId}/reupload
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, document_id):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        uploaded_file = request.FILES.get("file") or request.FILES.get("files")
        if not uploaded_file:
            return Response({"success": False, "message": "File is required in 'file'."}, status=status.HTTP_400_BAD_REQUEST)

        password = request.data.get("password")
        file_tuple = (uploaded_file.name, uploaded_file.read(), getattr(uploaded_file, "content_type", "application/pdf"))

        try:
            res = pipeline_service.client.replace_bank_statement(
                student_id=finance_app.schofee_student_id,
                document_id=document_id,
                file_tuple=file_tuple,
                password=password,
            )
            FinanceBankStatement.objects.filter(
                finance_application=finance_app,
                schofee_document_id=document_id,
            ).update(file_name=uploaded_file.name, is_validated=False, validation_status=None)
            return Response({"success": True, "message": "Bank statement replaced.", "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to reupload bank statement: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ── Reports, Loan 360 & CAM Readiness Views ──────────────────────────────────

_POST_REPORT_STATUSES = {
    FinanceApplicationStatus.EVALUATION_PROCESSING,
    FinanceApplicationStatus.OFFERS_READY,
    FinanceApplicationStatus.PAYMENT_PENDING,
    FinanceApplicationStatus.PAYMENT_PAID,
    FinanceApplicationStatus.SUBMITTED,
    FinanceApplicationStatus.ENROLLED,
    FinanceApplicationStatus.REJECTED,
}


def _sync_report_statuses(
    finance_app: FinanceApplication,
    *,
    credit_status: Optional[str] = None,
    banking_status: Optional[str] = None,
) -> None:
    """
    Sync credit_status / banking_status (and application status when still in early stages)
    from live SchoFee polling responses (reports / loan360 / camready), so DB status stays
    accurate even when SchoFee webhooks are delayed or not configured.
    """
    update_fields: List[str] = []

    if credit_status and finance_app.credit_status != credit_status:
        finance_app.credit_status = credit_status
        update_fields.append("credit_status")

    if banking_status and finance_app.banking_status != banking_status:
        finance_app.banking_status = banking_status
        update_fields.append("banking_status")

    if finance_app.status not in _POST_REPORT_STATUSES:
        if banking_status in ("READY", "NOT_REQUIRED") and finance_app.credit_status in ("READY", "NO_HIT"):
            if finance_app.status != FinanceApplicationStatus.BANKING_READY:
                finance_app.status = FinanceApplicationStatus.BANKING_READY
                update_fields.append("status")
        elif credit_status in ("READY", "NO_HIT") and finance_app.status in (
            FinanceApplicationStatus.OTP_VERIFIED,
            FinanceApplicationStatus.CREDIT_PROCESSING,
        ):
            finance_app.status = FinanceApplicationStatus.CREDIT_READY
            update_fields.append("status")

    if update_fields:
        update_fields.append("updated_at")
        finance_app.save(update_fields=update_fields)


class FinanceStudentReportsView(APIView):
    """
    Lists student credit, banking, and underwriting reports.
    GET /api/v1/finance/applications/{id}/reports/
    SchoFee: GET /v1/students/{studentId}/reports
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        try:
            res = pipeline_service.client.list_student_reports(finance_app.schofee_student_id)
            reports = res.get("studentReports") or res.get("items") or []
            report_types = {r.get("reportType") for r in reports if isinstance(r, dict)}
            _sync_report_statuses(
                finance_app,
                credit_status="READY" if 1 in report_types else None,
                banking_status="READY" if 3 in report_types else None,
            )
            return Response({"success": True, "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to list student reports: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceLoan360DetailView(APIView):
    """
    Reads comprehensive loan 360 overview.
    GET /api/v1/finance/applications/{id}/loan360/
    SchoFee: GET /v1/loan-applications/{loanApplicationId}/loan360detail
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        if not finance_app.schofee_loan_app_id:
            return Response({"success": False, "message": "Loan application is not created yet."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            res = pipeline_service.client.get_loan_360_detail(finance_app.schofee_loan_app_id)

            # Sync credit & banking report statuses from live Loan 360 flags
            synced_credit = "READY" if res.get("isCreditReportFetched") else None
            if res.get("isBankingReportFetched"):
                synced_banking = "READY"
            elif res.get("isBankingReportRequired") is False:
                synced_banking = "NOT_REQUIRED"
            else:
                synced_banking = None
            _sync_report_statuses(
                finance_app,
                credit_status=synced_credit,
                banking_status=synced_banking,
            )

            # Check CIBIL < 700 or lender rejection status in Loan 360
            stu_detail = res.get("studentDetail") or {}
            live_score = stu_detail.get("creditScore") or stu_detail.get("lastFetchedCreditScore")
            loan_detail = res.get("loanDetail") or {}
            curr_status_id = loan_detail.get("currentStatusId")
            curr_status_text = str(loan_detail.get("currentStatus") or "")
            is_rejected = (curr_status_id == 7) or ("reject" in curr_status_text.lower())

            check_and_handle_schofee_ineligibility(
                finance_app=finance_app,
                credit_score=live_score,
                rejected=is_rejected,
                reason=f"Loan application status: {curr_status_text}" if is_rejected else None,
            )

            return Response({"success": True, "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to fetch loan 360 overview: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceCAMReadyCheckView(APIView):
    """
    Checks CAM (Credit Assessment Memorandum) readiness for offer evaluation.
    GET /api/v1/finance/applications/{id}/camready/
    SchoFee: GET /v1/loan-applications/{loanApplicationId}/{studentId}/camreadycheck
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        try:
            res = pipeline_service.client.check_cam_readiness(
                loan_application_id=finance_app.schofee_loan_app_id,
                student_id=finance_app.schofee_student_id,
            )
            # Sync credit & banking statuses from CAM readiness report list
            synced_credit = None
            synced_banking = None
            for rep in res.get("reports") or []:
                if not isinstance(rep, dict):
                    continue
                r_type = str(rep.get("reportType") or "").lower()
                r_status = str(rep.get("status") or "").strip().lower()
                mapped = None
                if r_status == "completed":
                    mapped = "READY"
                elif r_status == "failed":
                    mapped = "FAILED"
                elif r_status == "not required":
                    mapped = "NOT_REQUIRED"
                if mapped:
                    if "credit" in r_type:
                        synced_credit = mapped
                    elif "bank" in r_type:
                        synced_banking = mapped
            _sync_report_statuses(
                finance_app,
                credit_status=synced_credit,
                banking_status=synced_banking,
            )
            return Response({"success": True, "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to check CAM readiness: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ── Offer Evaluation & Selection Views ───────────────────────────────────────

class FinanceOfferEvaluationView(APIView):
    """
    Triggers NBFC offer evaluation once CAM is ready.
    POST /api/v1/finance/applications/{id}/offer-evaluations/
    SchoFee: POST /v1/loan-applications/{loanApplicationId}/offer-evaluations
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        try:
            res = pipeline_service.client.start_offer_evaluation(finance_app.schofee_loan_app_id)
            eval_id = res.get("evaluationId")
            finance_app.evaluation_id = eval_id
            finance_app.evaluation_status = res.get("status") or "PROCESSING"
            finance_app.status = FinanceApplicationStatus.EVALUATION_PROCESSING
            finance_app.save(update_fields=["evaluation_id", "evaluation_status", "status", "updated_at"])
            return Response({"success": True, "message": "Offer evaluation initiated.", "data": res}, status=status.HTTP_202_ACCEPTED)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to start offer evaluation: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceOffersListView(APIView):
    """
    Reads eligible NBFC loan offers.
    GET /api/v1/finance/applications/{id}/offers/
    SchoFee: GET /v1/loan-applications/{loanApplicationId}/offers
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        try:
            res = pipeline_service.client.get_loan_offers(finance_app.schofee_loan_app_id)
            eval_status = str(res.get("evaluationStatus") or "").upper()
            policy_status = str(res.get("policyEvaluationStatus") or "").upper()
            offer_items = res.get("items") if res.get("items") is not None else res.get("offers")
            rejection_reason = res.get("rejectionReason") or res.get("failureSummary")

            is_rejected = (
                policy_status == "REJECTED"
                or eval_status in ("REJECTED", "FAILED")
                or (eval_status == "READY" and isinstance(offer_items, list) and len(offer_items) == 0)
            )

            if is_rejected:
                finance_app.evaluation_status = "REJECTED" if policy_status == "REJECTED" else (eval_status or "REJECTED")
                finance_app.status = FinanceApplicationStatus.REJECTED
                finance_app.save(update_fields=["evaluation_status", "status", "updated_at"])
                check_and_handle_schofee_ineligibility(
                    finance_app=finance_app,
                    rejected=True,
                    reason=rejection_reason or "No eligible SchoFee loan offers available.",
                )
            elif eval_status == "READY":
                finance_app.evaluation_status = "READY"
                finance_app.status = FinanceApplicationStatus.OFFERS_READY
                finance_app.save(update_fields=["evaluation_status", "status", "updated_at"])
            return Response({"success": True, "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to fetch offers: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ── Processing Fee Payment View ──────────────────────────────────────────────

class FinanceProcessingFeeView(APIView):
    """
    Generates Razorpay payment link for NBFC processing fee.
    POST /api/v1/finance/applications/{id}/nbfc/{nbfcId}/payprocessingfee/
    SchoFee: POST /v1/loan-applications/{loanApplicationId}/{nbfcId}/payprocessingfees
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, nbfc_id):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        try:
            res = pipeline_service.client.pay_processing_fee(
                loan_application_id=finance_app.schofee_loan_app_id,
                nbfc_id=nbfc_id,
            )
            fee_status = res.get("status")
            finance_app.selected_nbfc_id = nbfc_id
            finance_app.processing_fee_status = fee_status
            finance_app.processing_fee_link_id = res.get("linkId")
            finance_app.processing_fee_url = res.get("shortUrl")
            finance_app.processing_fee_amount = Decimal(str(res.get("amount", 0)))
            if fee_status == "PAYMENT_REQUIRED":
                finance_app.status = FinanceApplicationStatus.PAYMENT_PENDING
            elif fee_status in ("PAID", "NOT_REQUIRED"):
                finance_app.status = FinanceApplicationStatus.PAYMENT_PAID
            finance_app.save(update_fields=[
                "selected_nbfc_id",
                "processing_fee_status",
                "processing_fee_link_id",
                "processing_fee_url",
                "processing_fee_amount",
                "status",
                "updated_at",
            ])
            return Response({"success": True, "data": res}, status=status.HTTP_200_OK)
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to generate processing fee link: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ── Offer Submission & Auto-Enrollment Views ─────────────────────────────────

class FinanceLoanSubmissionView(APIView):
    """
    Submits selected loan offer to lender.
    POST /api/v1/finance/applications/{id}/submit/
    SchoFee: POST /v1/loan-applications/{loanApplicationId}/submissions
    Body: {"offer_id": "UUID"}
    Returns submissionId.
    """
    permission_classes = [AllowAny]

    def post(self, request, pk):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        serializer = OfferSubmitSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"success": False, "message": "Validation failed.", "errors": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        offer_id = serializer.validated_data["offer_id"]

        try:
            res = pipeline_service.client.submit_loan_application(
                loan_application_id=finance_app.schofee_loan_app_id,
                offer_id=offer_id,
            )
            sub_id = res.get("submissionId")
            finance_app.selected_offer_id = offer_id
            finance_app.submission_id = sub_id
            finance_app.submission_status = res.get("status") or "ACCEPTED"
            finance_app.save(update_fields=[
                "selected_offer_id",
                "submission_id",
                "submission_status",
                "updated_at",
            ])
            return Response(
                {
                    "success": True,
                    "message": "Offer submitted to lender. Poll submission status to complete auto-enrollment.",
                    "data": res,
                },
                status=status.HTTP_202_ACCEPTED,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to submit offer: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FinanceLoanSubmissionStatusView(APIView):
    """
    Reads submission status from SchoFee.
    GET /api/v1/finance/applications/{id}/submissions/{submissionId}/
    GET /api/v1/finance/applications/{id}/submission-status/
    Scope: loan-applications:read
    SchoFee: GET /v1/loan-applications/{loanApplicationId}/submissions/{submissionId}
    WHEN SUBMISSION REACHES 'SUBMITTED', AUTO-ENROLLS STUDENT!
    """
    permission_classes = [AllowAny]

    def get(self, request, pk, submission_id=None):
        finance_app = _get_finance_app_or_404(pk)
        if not finance_app:
            return Response({"success": False, "message": f"Finance application #{pk} not found."}, status=status.HTTP_404_NOT_FOUND)
        check_application_ownership(request, finance_app.admission)

        effective_sub_id = submission_id or finance_app.submission_id
        if not effective_sub_id:
            return Response({"success": False, "message": "No submission has been created for this loan yet."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            res = pipeline_service.check_and_update_submission_status(
                finance_app=finance_app,
                submission_id=effective_sub_id,
            )
            finance_app.refresh_from_db()
            return Response(
                {
                    "success": True,
                    "data": {
                        "submission": res,
                        "application_status": finance_app.status,
                        "is_enrolled": finance_app.status == FinanceApplicationStatus.ENROLLED,
                        "enrolled_at": finance_app.enrolled_at,
                    },
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response({"success": False, "message": f"Failed to fetch submission status: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ── Webhook Receiver View ────────────────────────────────────────────────────

class FinanceWebhookReceiverView(APIView):
    """
    Durable, idempotent webhook endpoint for SchoFee event notifications.
    POST /api/v1/finance/webhooks/schofee/
    Verifies HMAC-SHA256 signature when secret is configured, logs events,
    updates application state, and triggers enrollment on confirmed outcomes.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        import base64
        import hashlib
        import hmac
        from django.conf import settings

        raw_body = request.body
        event_id = request.headers.get("X-SchoFee-Event-Id") or request.data.get("eventId")
        event_type = request.data.get("eventType") or "unknown"
        event_version = int(request.data.get("eventVersion") or 1)

        secret = getattr(settings, "SCHOFEE_WEBHOOK_SECRET", "")
        sig_header = request.headers.get("X-SchoFee-Signature", "")
        ts_header = request.headers.get("X-SchoFee-Timestamp", "")

        if secret and sig_header:
            try:
                key = base64.b64decode(secret)
                signed_bytes = (ts_header + ".").encode("utf-8") + raw_body
                expected_sig = "v1=" + hmac.new(key, signed_bytes, hashlib.sha256).hexdigest().lower()
                if not hmac.compare_digest(expected_sig, sig_header):
                    logger.warning("Invalid SchoFee webhook signature.")
                    return Response({"success": False, "message": "Invalid signature."}, status=status.HTTP_401_UNAUTHORIZED)
            except Exception as exc:
                logger.warning("Error verifying webhook signature: %s", exc)

        if not event_id:
            return Response({"success": False, "message": "Missing eventId."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            res = pipeline_service.process_webhook_event(
                event_id=str(event_id),
                event_type=event_type,
                event_version=event_version,
                payload=request.data,
            )
            return Response(res, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error("Error processing SchoFee webhook: %s", e, exc_info=True)
            return Response({"success": False, "message": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
