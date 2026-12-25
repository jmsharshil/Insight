from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from rest_framework import status
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated

from core.qr_utils import (
    ALLOWED_URL_QUERY_PARAMS,
    FORM_DEFINITIONS,
    build_form_url,
    generate_qr_base64,
    generate_qr_png_bytes,
    generate_qr_svg_bytes,
)

from auth_user.models import Organization, User
from branch.models import Branch
from batches.models import Course, Subject, Batch, Classroom
from faculty.models import FacultyProfile
from students.models import Student
from exams.models import Exam
from leave.models import LeavePolicy, LEAVE_STATUS_CHOICES
from fees.models import FeeStructure, FEE_STATUS_CHOICES, PAYMENT_MODE_CHOICES, INSTALLMENT_PLAN_STATUS_CHOICES
from payroll.models import LateEntryPolicy, PAYROLL_STATUS_CHOICES
from students.models import STUDENT_STATUS_CHOICES, GENDER_CHOICES, INVENTORY_ITEM_CHOICES, BLOOD_GROUP_CHOICES, RELATIONSHIP_CHOICES
from faculty.models import LEVEL_CHOICES, EMPLOYMENT_TYPE_CHOICES, SCAN_TYPE_CHOICES, SESSION_STATUS_CHOICES
from batches.models import COURSE_TYPE_CHOICES, DAY_CHOICES, SESSION_CHOICES
from exams.models import EXAM_MODE_CHOICES, EXAM_TYPE_CHOICES, EXAM_STATUS_CHOICES

class PublicDropdownsView(APIView):
    """
    API for unauthenticated users (without token).
    Returns basic organizational structures and courses.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        organizations = Organization.objects.values('id', 'name')
        branches = Branch.objects.filter(is_deleted=False, is_active=True).values('id', 'name', 'organization_id', 'city')
        courses = Course.objects.values('id', 'name', 'organization_id')
        
        return Response({
            "success": True,
            "data": {
                "organizations": list(organizations),
                "branches": list(branches),
                "courses": list(courses),
                "roles": [{"value": r[0], "label": r[1]} for r in User.ROLE_CHOICES]
            }
        })

class AuthenticatedDropdownsView(APIView):
    """
    API for authenticated users (with token).
    Returns comprehensive dropdown data filtered by the user's organization.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        org_id = user.organization_id if user.organization else None
        
        # Base queries - filtered by organization if user has one
        # Users
        users_qs = User.objects.all()
        branches_qs = Branch.objects.all()
        students_qs = Student.objects.all()
        faculty_qs = FacultyProfile.objects.all()
        courses_qs = Course.objects.all()
        subjects_qs = Subject.objects.all()
        batches_qs = Batch.objects.all()
        classrooms_qs = Classroom.objects.all()
        exams_qs = Exam.objects.filter(is_deleted=False)
        leave_policies_qs = LeavePolicy.objects.filter(is_active=True)
        fee_structures_qs = FeeStructure.objects.filter(is_active=True)
        late_policies_qs = LateEntryPolicy.objects.filter(is_active=True)

        if org_id:
            users_qs = users_qs.filter(organization_id=org_id)
            branches_qs = branches_qs.filter(organization_id=org_id)
            students_qs = students_qs.filter(branch__organization_id=org_id)
            faculty_qs = faculty_qs.filter(branch__organization_id=org_id)
            courses_qs = courses_qs.filter(organization_id=org_id)
            subjects_qs = subjects_qs.filter(organization_id=org_id)
            batches_qs = batches_qs.filter(organization_id=org_id)
            classrooms_qs = classrooms_qs.filter(organization_id=org_id)
            exams_qs = exams_qs.filter(branch__organization_id=org_id)
            leave_policies_qs = leave_policies_qs.filter(branch__organization_id=org_id)
            fee_structures_qs = fee_structures_qs.filter(course__organization_id=org_id)
            late_policies_qs = late_policies_qs.filter(branch__organization_id=org_id)

        # Build responses
        users = list(users_qs.values('id', 'name', 'email', 'role', 'branch_id'))
        branches = list(branches_qs.values('id', 'name', 'organization_id', 'city'))
        students = list(students_qs.values('id', 'user__name', 'user__email', 'admission_number', 'branch_id'))
        
        # Format students to use 'name' and 'email' directly
        for s in students:
            s['name'] = s.pop('user__name')
            s['email'] = s.pop('user__email')

        faculty = list(faculty_qs.values('id', 'user__name', 'employee_id', 'branch_id'))
        for f in faculty:
            f['name'] = f.pop('user__name')

        courses = list(courses_qs.values('id', 'name', 'organization_id'))
        subjects = list(subjects_qs.values('id', 'name', 'level__course_id', 'code'))
        batches = list(batches_qs.values('id', 'name', 'course_id', 'organization_id'))
        classrooms = list(classrooms_qs.values('id', 'name', 'capacity', 'organization_id'))
        exams = list(exams_qs.values('id', 'title', 'exam_mode', 'exam_type', 'status', 'branch_id'))
        leave_policies = list(leave_policies_qs.values('id', 'leave_type', 'annual_quota', 'branch_id'))
        fee_structures = list(fee_structures_qs.values('id', 'name', 'course_id', 'total_amount'))
        late_policies = list(late_policies_qs.values('id', 'branch_id', 'grace_period_minutes'))

        return Response({
            "success": True,
            "data": {
                "roles": [{"value": r[0], "label": r[1]} for r in User.ROLE_CHOICES],
                "users": users,
                "branches": branches,
                "students": students,
                "faculty": faculty,
                "courses": courses,
                "subjects": subjects,
                "batches": batches,
                "classrooms": classrooms,
                "exams": exams,
                "leave_policies": leave_policies,
                "fee_structures": fee_structures,
                "late_policies": late_policies,
                "choices": {
                    "student_status": [{"value": r[0], "label": r[1]} for r in STUDENT_STATUS_CHOICES],
                    "gender": [{"value": r[0], "label": r[1]} for r in GENDER_CHOICES],
                    "inventory_item": [{"value": r[0], "label": r[1]} for r in INVENTORY_ITEM_CHOICES],
                    "blood_group": [{"value": r[0], "label": r[1]} for r in BLOOD_GROUP_CHOICES],
                    "relationship": [{"value": r[0], "label": r[1]} for r in RELATIONSHIP_CHOICES],
                    "faculty_level": [{"value": r[0], "label": r[1]} for r in LEVEL_CHOICES],
                    "employment_type": [{"value": r[0], "label": r[1]} for r in EMPLOYMENT_TYPE_CHOICES],
                    "scan_type": [{"value": r[0], "label": r[1]} for r in SCAN_TYPE_CHOICES],
                    "session_status": [{"value": r[0], "label": r[1]} for r in SESSION_STATUS_CHOICES],
                    "course_type": [{"value": r[0], "label": r[1]} for r in COURSE_TYPE_CHOICES],
                    "day": [{"value": r[0], "label": r[1]} for r in DAY_CHOICES],
                    "batch_session": [{"value": r[0], "label": r[1]} for r in SESSION_CHOICES],
                    "fee_status": [{"value": r[0], "label": r[1]} for r in FEE_STATUS_CHOICES],
                    "payment_mode": [{"value": r[0], "label": r[1]} for r in PAYMENT_MODE_CHOICES],
                    "installment_status": [{"value": r[0], "label": r[1]} for r in INSTALLMENT_PLAN_STATUS_CHOICES],
                    "payroll_status": [{"value": r[0], "label": r[1]} for r in PAYROLL_STATUS_CHOICES],
                    "leave_status": [{"value": r[0], "label": r[1]} for r in LEAVE_STATUS_CHOICES],
                    "exam_mode": [{"value": r[0], "label": r[1]} for r in EXAM_MODE_CHOICES],
                    "exam_type": [{"value": r[0], "label": r[1]} for r in EXAM_TYPE_CHOICES],
                    "exam_status": [{"value": r[0], "label": r[1]} for r in EXAM_STATUS_CHOICES],
                }
            }
        })


class _PNGRenderer(BaseRenderer):
    media_type = "image/png"
    format = "png"
    charset = None
    render_style = "binary"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


class _SVGRenderer(BaseRenderer):
    media_type = "image/svg+xml"
    format = "svg"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


def _is_truthy(val) -> bool:
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_box_size(val, default: int = 12) -> int:
    try:
        return max(4, min(int(val), 30))
    except (TypeError, ValueError):
        return default


def _extract_forward_params(request) -> dict:
    return {
        key: request.query_params.get(key)
        for key in ALLOWED_URL_QUERY_PARAMS
        if request.query_params.get(key)
    }


class FormQRCodeListView(APIView):
    """
    Returns metadata, target URLs, direct download URLs, and base64 QR images
    for all supported public forms (`inquiry` and `admission`).

    Optional query params:
      - `labeled`: true/false (include title & URL card frame on PNG)
      - `box_size`: int 4..30 (default 12)
      - `id`, `branch`, `source`, `course`, `ref`: forwarded as query params on the form URL
    """
    permission_classes = [AllowAny]

    def get(self, request):
        labeled = _is_truthy(request.query_params.get("labeled"))
        box_size = _parse_box_size(request.query_params.get("box_size"), default=12)
        forward_params = _extract_forward_params(request)

        forms_payload = {}
        for form_key, meta in FORM_DEFINITIONS.items():
            target_url = build_form_url(form_key, query_params=forward_params)
            detail_path = reverse("form-qr-detail", kwargs={"form_type": form_key})
            detail_abs = request.build_absolute_uri(detail_path)

            forms_payload[form_key] = {
                "form_type": form_key,
                "title": meta["title"],
                "target_url": target_url,
                "png_url": f"{detail_abs}?format=png",
                "svg_url": f"{detail_abs}?format=svg",
                "download_png_url": f"{detail_abs}?format=png&download=true",
                "download_svg_url": f"{detail_abs}?format=svg&download=true",
                "qr_base64": generate_qr_base64(
                    url=target_url,
                    box_size=box_size,
                    title=meta["title"] if labeled else None,
                    subtitle=meta["subtitle"] if labeled else None,
                ),
            }

        return Response({
            "success": True,
            "data": forms_payload,
        })


class FormQRCodeDetailView(APIView):
    """
    Generates and returns a QR code for either `inquiry` or `admission` form.

    Path param:
      - `form_type`: `inquiry` | `admission`

    Query params:
      - `format`: `png` (default) | `svg` | `json`
      - `download`: `true` to force file download (`Content-Disposition: attachment`)
      - `labeled`: `true` to include a printable title + URL frame (PNG & JSON)
      - `box_size`: int 4..30 (default 12)
      - `id`, `branch`, `source`, `course`, `ref`: optional query params appended to form URL
    """
    permission_classes = [AllowAny]
    renderer_classes = [JSONRenderer, _PNGRenderer, _SVGRenderer]

    def get(self, request, form_type):
        form_key = (form_type or "").strip().lower()
        if form_key not in FORM_DEFINITIONS:
            return JsonResponse(
                {
                    "success": False,
                    "error": f"Invalid form_type '{form_type}'. Use one of: {', '.join(FORM_DEFINITIONS.keys())}.",
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        meta = FORM_DEFINITIONS[form_key]
        output_format = (
            request.query_params.get("format")
            or request.query_params.get("output")
            or "png"
        ).strip().lower()
        download = _is_truthy(request.query_params.get("download"))
        labeled = _is_truthy(request.query_params.get("labeled"))
        box_size = _parse_box_size(request.query_params.get("box_size"), default=12)
        forward_params = _extract_forward_params(request)

        target_url = build_form_url(form_key, query_params=forward_params)
        suffix = "_labeled" if labeled and output_format == "png" else ""

        if output_format == "json":
            return Response({
                "success": True,
                "data": {
                    "form_type": form_key,
                    "title": meta["title"],
                    "target_url": target_url,
                    "qr_base64": generate_qr_base64(
                        url=target_url,
                        box_size=box_size,
                        title=meta["title"] if labeled else None,
                        subtitle=meta["subtitle"] if labeled else None,
                    ),
                },
            })

        if output_format == "svg":
            svg_bytes = generate_qr_svg_bytes(url=target_url, box_size=box_size)
            response = HttpResponse(svg_bytes, content_type="image/svg+xml")
            filename = f"{meta['filename_prefix']}.svg"
            disposition = "attachment" if download else "inline"
            response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
            response["Cache-Control"] = "public, max-age=3600"
            return response

        if output_format == "png":
            png_bytes = generate_qr_png_bytes(
                url=target_url,
                box_size=box_size,
                title=meta["title"] if labeled else None,
                subtitle=meta["subtitle"] if labeled else None,
            )
            response = HttpResponse(png_bytes, content_type="image/png")
            filename = f"{meta['filename_prefix']}{suffix}.png"
            disposition = "attachment" if download else "inline"
            response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
            response["Cache-Control"] = "public, max-age=3600"
            return response

        return JsonResponse(
            {
                "success": False,
                "error": f"Unsupported format '{output_format}'. Use 'png', 'svg', or 'json'.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )
