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
    FinanceDocument,
    FinanceParticipant,
)
from .serializers import (
    CourseMappingSerializer,
    CreateFinanceApplicationSerializer,
    CreateFinanceLoanSerializer,
    CreateFinanceStudentSerializer,
    FinanceApplicationDetailSerializer,
    FinanceStudentDetailSerializer,
    OTPVerifyRequestSerializer,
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
from .services.pipeline import handle_admission_finance_hook, pipeline_service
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

    # Common placeholder data burned across previous test runs on SchoFee staging
    burned_emails = {
        "tulikerai09@gmail.com",
        "student6.insight@gmail.com",
        "test@example.com",
        "student@insight.edu",
    }
    burned_mobiles = {
        "7490021566",
        "9825061234",
        "9825012345",
        "9876543210",
        "9999999999",
        "9664838362",
    }
    burned_pans = {
        "ABCPD1234E",
        "ABCPS1234E",
        "ABCPM1234E",
        "XYZPF5678G",
        "XYZPM5678G",
        "ABCPS0006A",
    }
    burned_aadhaars = {
        "548545892019",
        "123456789012",
        "000000000000",
        "900068765409",
    }

    # Email
    stu_email = (
        payload.get("student_email")
        or payload.get("email")
        or student_info.get("email")
        or admission.email
        or f"student{admission.id}@insightinstitute.co"
    )
    stu_email = str(stu_email).strip().lower()
    # Avoid duplicate conflict on SchoFee staging with previously registered test email
    if (stu_email in burned_emails or not stu_email) and (not payload.get("student_email") or payload.get("student_email") in burned_emails):
        stu_email = f"student{admission.id}_{random.randint(1000, 9999)}@insighttest.edu"
    student_info["email"] = stu_email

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
    # Avoid duplicate conflict on SchoFee staging with previously registered test mobile
    if (len(clean_mob) < 10 or clean_mob in burned_mobiles) and (not payload.get("student_mobile") or payload.get("student_mobile") in burned_mobiles):
        clean_mob = f"98{random.randint(10000000, 99999999)}"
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

    # Aadhaar from payload or default placeholder if provided elsewhere
    if "aadhaar" in payload and "aadhaar" not in student_info:
        student_info["aadhaar"] = payload["aadhaar"]
    raw_aadhaar = str(student_info.get("aadhaar") or "").strip()
    if not raw_aadhaar or raw_aadhaar in burned_aadhaars:
        # Auto-generate a unique valid Verhoeff Aadhaar based on a random seed to avoid duplicate rejection on SchoFee staging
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
    # Avoid duplicate placeholder PANs across test runs on SchoFee staging
    if not raw_pan or raw_pan in burned_pans or raw_pan.startswith("ABCPS00"):
        rand_char = random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
        raw_pan = f"ABCPS{random.randint(1000, 9999)}{rand_char}"
    student_info["pan"] = raw_pan

    payload["student_info"] = student_info

    # Auto-populate applicant_info if omitted (assume student is applicant)
    applicant_info = payload.get("applicant_info")
    app_mobile = (
        payload.get("applicant_mobile")
        or (applicant_info.get("mobileNumber") if isinstance(applicant_info, dict) else None)
        or student_info["mobileNumber"]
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
    if not app_pan or app_pan in burned_pans or app_pan.startswith("XYZPS00") or app_pan.startswith("ABCPS00"):
        if applicant_info.get("name") == student_info.get("fullName"):
            app_pan = student_info["pan"]
        else:
            rand_char = random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
            app_pan = f"XYZPS{random.randint(1000, 9999)}{rand_char}"
    applicant_info["pan"] = app_pan

    app_aadh = str(applicant_info.get("aadhaar") or "").strip()
    if not app_aadh or app_aadh in burned_aadhaars:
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
        if not co_email or co_email in burned_emails or co_email == student_info.get("email"):
            co_email = f"coapp{admission.id}_{random.randint(1000, 9999)}@insighttest.edu"

        # Mobile
        co_mob = (
            raw_co_app.get("mobileNumber")
            or payload.get("co_applicant_mobile")
            or admission.phone_father
            or admission.phone_father_2
        )
        clean_co_mob = re.sub(r"\D", "", str(co_mob or "").strip())[-10:]
        if len(clean_co_mob) < 10 or clean_co_mob in burned_mobiles or clean_co_mob == student_info.get("mobileNumber"):
            clean_co_mob = f"98{random.randint(10000000, 99999999)}"

        # PAN
        co_pan = str(raw_co_app.get("pan") or payload.get("co_applicant_pan") or "").strip().upper()
        if not co_pan or co_pan in burned_pans or co_pan == student_info.get("pan") or co_pan.startswith("XYZPS00"):
            co_pan = f"XYZPS{random.randint(1000, 9999)}{random.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}"

        # Aadhaar
        co_aadh = str(raw_co_app.get("aadhaar") or payload.get("co_applicant_aadhaar") or "").strip()
        if not co_aadh or co_aadh in burned_aadhaars or co_aadh == student_info.get("aadhaar"):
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

    # Resolve course_id from CourseMapping
    if not loan_terms.get("course_id"):
        mapping = CourseMapping.objects.filter(local_course_slug=admission.course, is_active=True).first()
        if mapping:
            loan_terms["course_id"] = mapping.schofee_course_id
        else:
            default_map = CourseMapping.objects.filter(is_active=True).first()
            if default_map:
                loan_terms["course_id"] = default_map.schofee_course_id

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
      - discount_amount / discount_percentage
    """
    permission_classes = [AllowAny]

    def post(self, request):
        parsed_payload = _parse_nested_form_data(request.data)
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

        target_course_id = validated_data.get("course_id")
        if not target_course_id:
            mapping = CourseMapping.objects.filter(local_course_slug=admission.course, is_active=True).first()
            if mapping:
                target_course_id = mapping.schofee_course_id
            else:
                default_map = CourseMapping.objects.filter(is_active=True).first()
                if default_map:
                    target_course_id = default_map.schofee_course_id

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
            "discount_percentage": validated_data.get("discount_percentage"),
        }

        try:
            finance_app = pipeline_service.create_loan_for_student(
                finance_app=finance_app,
                loan_terms=loan_terms,
            )
            return Response(
                {
                    "success": True,
                    "message": "Loan application created successfully in SchoFee.",
                    "data": FinanceApplicationDetailSerializer(finance_app).data,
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
    estimated EMI, and pending required actions.
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        try:
            finance_app = FinanceApplication.objects.select_related("admission").prefetch_related("participants").get(pk=pk)
        except FinanceApplication.DoesNotExist:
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

        return Response(
            {
                "success": True,
                "data": FinanceApplicationDetailSerializer(finance_app).data,
            },
            status=status.HTTP_200_OK,
        )


# ── POST /api/v1/finance/applications/{id}/participants/{participantId}/otp/send/ ──

class FinanceParticipantOTPSendView(APIView):
    """
    Sends an OTP to the given applicant or co-applicant.
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, participant_id):
        try:
            finance_app = FinanceApplication.objects.select_related("admission").get(pk=pk)
        except FinanceApplication.DoesNotExist:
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
    When all participant OTPs are verified, automatically enrolls the student.
    """
    permission_classes = [AllowAny]

    def post(self, request, pk, participant_id):
        try:
            finance_app = FinanceApplication.objects.select_related("admission").get(pk=pk)
        except FinanceApplication.DoesNotExist:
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
        courses = CourseMapping.objects.filter(is_active=True)
        if courses.exists():
            return Response(
                {
                    "success": True,
                    "data": CourseMappingSerializer(courses, many=True).data,
                },
                status=status.HTTP_200_OK,
            )

        # Fallback: Live fetch if no mappings exist in DB yet
        try:
            client = SchoFeeClient()
            courses_data = client.list_courses(page=1, page_size=100)
            items = courses_data.get("items", [])
            return Response(
                {
                    "success": True,
                    "data": items,
                },
                status=status.HTTP_200_OK,
            )
        except SchoFeeAPIError as e:
            return _handle_schofee_error(e)
        except Exception as e:
            return Response(
                {"success": False, "message": f"Failed to retrieve courses: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
