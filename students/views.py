from django.shortcuts import render

# Create your views here.

import logging
from core.pagination import paginate_queryset

from django.db.models import Q
from django.db import transaction
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend

from core.utils import apply_filters

from .models import Student, InventoryIssue, CourseUpgrade
from .serializers import (
    StudentListSerializer, StudentDetailSerializer, StudentSelfProfileSerializer,
    StudentUpdateSerializer, StudentStatusUpdateSerializer, StudentTopperUpdateSerializer,
    BatchAllocateSerializer, DocumentUploadSerializer, InventoryIssueCreateSerializer,
    InventoryIssueReadSerializer, QRIdentitySerializer, CourseUpgradeInitiateSerializer,
    CourseUpgradeCompleteSerializer, CourseUpgradeReadSerializer, CourseUpgradeCancelSerializer,
    AdmissionAcademicUpdateSerializer,
)
from .utils import StudentService

logger = logging.getLogger(__name__)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_student(request, student_id):
    try:
        queryset = Student.objects.select_related(
            'branch', 'batch', 'batch__course', 'assigned_counsellor', 'user', 'admission',
            'admission__branch', 'admission__assigned_counsellor',
            'admission__fee_structure', 'admission__bank_account', 'id_card',
        ).prefetch_related(
            'parent_links__parent',
            'batch_history',
            'batch_enrollments__batch__course',
            'inventory_issues',
            'status_history',
            'student_fees__fee_structure',
            'student_fees__payments',
            'student_fees__installment_plans__items',
        )
        if getattr(request.user, 'organization', None):
            user_org = request.user.organization
            queryset = queryset.filter(
                Q(branch__organization=user_org)
                | Q(branch__isnull=True, user__organization=user_org)
                | Q(branch__isnull=True, user__organization__isnull=True)
            )

        if request.user.role == 'student':
            queryset = queryset.filter(user=request.user)

        if request.user.role == 'parents':
            queryset = queryset.filter(parent_links__parent=request.user)
        
        try:
            return queryset.get(id=student_id)
        except Student.DoesNotExist:
            # Fallback to check if student_id is actually a user ID
            from django.contrib.auth import get_user_model
            User = get_user_model()
            if User.objects.filter(id=student_id).exists():
                return queryset.get(user_id=student_id)
            raise
    except Student.DoesNotExist:
        return None


def _not_found(student_id):
    return Response(
        {'success': False, 'message': f'Student {student_id} not found.'},
        status=status.HTTP_404_NOT_FOUND,
    )


# ── GET  /api/students/  — list ───────────────────────────────────────────────

def _get_student_list_queryset(request):
    qs = Student.objects.select_related('branch', 'batch', 'batch__course').prefetch_related(
        'batch_enrollments__batch__course'
    ).all()
    if getattr(request.user, 'organization', None):
        user_org = request.user.organization
        qs = qs.filter(
            Q(branch__organization=user_org)
            | Q(branch__isnull=True, user__organization=user_org)
            | Q(branch__isnull=True, user__organization__isnull=True)
        )

    # Retain custom param mapping for backwards compatibility
    batch_name = request.GET.get('batch_name')
    batch = request.GET.get('batch') or request.GET.get('batch_id')
    branch_id = request.GET.get('branch_id')
    if batch_name:
        qs = qs.filter(
            Q(current_batch_name=batch_name)
            | Q(batch__name=batch_name)
            | Q(batch_enrollments__batch__name=batch_name)
        ).distinct()
    if batch:
        qs = qs.filter(
            Q(batch_id=batch) | Q(batch_enrollments__batch_id=batch)
        ).distinct()
    if branch_id:
        qs = qs.filter(branch_id=branch_id)

    if request.user.role == 'student':
        qs = qs.filter(user=request.user)

    if request.user.role == 'parents':
        qs = qs.filter(parent_links__parent=request.user).distinct()

    return qs


class StudentListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'course', 'branch', 'current_batch_name', 'is_topper']
    search_fields = ['first_name', 'surname', 'admission_number', 'email', 'phone_student']
    ordering_fields = '__all__'

    def get(self, request):
        qs = _get_student_list_queryset(request)
        qs = apply_filters(self, request, qs)
        return paginate_queryset(qs, request, StudentListSerializer, serializer_context={'request': request})


# ── GET  /api/students/toppers/  — topper students list ──────────────────────

class TopperStudentListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'course', 'branch', 'current_batch_name']
    search_fields = ['first_name', 'surname', 'admission_number', 'email', 'phone_student']
    ordering_fields = '__all__'

    def get(self, request):
        qs = _get_student_list_queryset(request).filter(is_topper=True)
        qs = apply_filters(self, request, qs)
        return paginate_queryset(qs, request, StudentListSerializer, serializer_context={'request': request})


# ── GET  /api/students/toppers/batch-wise/  — batch-wise topper students ─────

class BatchWiseTopperStudentListView(APIView):
    """
    GET /api/v1/students/toppers/batch-wise/
    Returns topper students grouped by batch.
    Supports filters: branch / branch_id, course / course_id, batch / batch_id,
    status, is_active (batch active flag), search, include_empty=true.
    """
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'course', 'branch', 'current_batch_name']
    search_fields = ['first_name', 'surname', 'admission_number', 'email', 'phone_student']
    ordering_fields = '__all__'

    def get(self, request):
        from batches.models import Batch

        toppers_qs = _get_student_list_queryset(request).filter(is_topper=True)
        toppers_qs = apply_filters(self, request, toppers_qs)
        toppers = list(toppers_qs)

        batches_qs = Batch.objects.select_related('course', 'branch').all()
        if getattr(request.user, 'organization', None):
            batches_qs = batches_qs.filter(organization=request.user.organization)

        branch_filter = request.GET.get('branch_id') or request.GET.get('branch')
        batch_filter = request.GET.get('batch_id') or request.GET.get('batch')
        course_id_filter = request.GET.get('course_id')
        is_active_param = request.GET.get('is_active')
        include_empty = request.GET.get('include_empty', '').lower() == 'true'

        if branch_filter:
            batches_qs = batches_qs.filter(branch_id=branch_filter)
        if batch_filter:
            batches_qs = batches_qs.filter(id=batch_filter)
        if course_id_filter:
            batches_qs = batches_qs.filter(course_id=course_id_filter)
        if is_active_param is not None:
            batches_qs = batches_qs.filter(is_active=is_active_param.lower() == 'true')

        if request.user.role == 'student':
            batches_qs = batches_qs.filter(
                Q(enrolled_students__user=request.user)
                | Q(batch_students__student__user=request.user)
            ).distinct()
        elif request.user.role == 'parents':
            batches_qs = batches_qs.filter(
                Q(enrolled_students__parent_links__parent=request.user)
                | Q(batch_students__student__parent_links__parent=request.user)
            ).distinct()

        # Map each topper to all batches they belong to (primary batch + BatchStudent enrollments)
        batch_toppers_map = {}
        unassigned_toppers = []
        for student in toppers:
            student_batch_ids = set()
            if student.batch_id:
                student_batch_ids.add(student.batch_id)
            for enrollment in student.batch_enrollments.all():
                if enrollment.batch_id:
                    student_batch_ids.add(enrollment.batch_id)

            if not student_batch_ids:
                unassigned_toppers.append(student)
            else:
                for bid in student_batch_ids:
                    batch_toppers_map.setdefault(bid, []).append(student)

        data = []
        for b in batches_qs:
            b_toppers = batch_toppers_map.get(b.id, [])
            if not b_toppers and not include_empty:
                continue
            data.append({
                'batch_id': str(b.id),
                'batch_name': b.name,
                'batch_code': b.batch_code,
                'course_id': str(b.course_id) if b.course_id else None,
                'course_name': b.course.name if b.course_id else None,
                'branch_id': str(b.branch_id) if b.branch_id else None,
                'branch_name': b.branch.name if b.branch_id else None,
                'group_module': b.group_module,
                'batch_attempt': b.batch_attempt,
                'attempt_year': b.attempt_year,
                'start_date': b.start_date.isoformat() if b.start_date else None,
                'end_date': b.end_date.isoformat() if b.end_date else None,
                'is_active': b.is_active,
                'topper_count': len(b_toppers),
                'students': StudentListSerializer(
                    b_toppers, many=True, context={'request': request}
                ).data,
            })

        response_payload = {
            'success': True,
            'count': len(data),
            'total_toppers': len(toppers),
            'data': data,
        }
        if unassigned_toppers and not batch_filter:
            response_payload['unassigned_toppers'] = StudentListSerializer(
                unassigned_toppers, many=True, context={'request': request}
            ).data

        return Response(response_payload, status=status.HTTP_200_OK)


# ── GET / PATCH  /api/students/<id>/ ─────────────────────────────────────────

class StudentDetailView(APIView):

    def get(self, request, student_id):
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = StudentDetailSerializer(student, context={'request': request})
        return Response({'success': True, 'data': serializer.data}, status=status.HTTP_200_OK)

    def patch(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to update student records.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        student_data = request.data.copy()
        has_admission_update = 'admission' in student_data
        admission_data = student_data.pop('admission', None)

        student_serializer = StudentUpdateSerializer(student, data=student_data, partial=True)
        admission_serializer = None
        if has_admission_update:
            admission_serializer = AdmissionAcademicUpdateSerializer(
                student.admission,
                data=admission_data,
                partial=True,
            )

        student_is_valid = student_serializer.is_valid()
        admission_is_valid = (
            admission_serializer.is_valid() if admission_serializer is not None else True
        )
        if not student_is_valid or not admission_is_valid:
            errors = {}
            if not student_is_valid:
                errors.update(student_serializer.errors)
            if not admission_is_valid:
                errors['admission'] = admission_serializer.errors
            return Response(
                {'success': False, 'message': 'Validation failed.', 'errors': errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with transaction.atomic():
            student_serializer.save()
            if admission_serializer is not None:
                admission_serializer.save()
        return Response(
            {
                'success': True,
                'message': 'Student profile updated.',
                'data': StudentDetailSerializer(student, context={'request': request}).data,
            },
            status=status.HTTP_200_OK,
        )

    def delete(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to delete student records.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)
        student.delete()
        return Response(
            {
                "success": True,
                "message": "Student deleted successfully."
            },
            status=status.HTTP_200_OK,
        )


# ── GET  /api/students/<id>/profile/  — self-profile ─────────────────────────

class StudentSelfProfileView(APIView):

    def get(self, request, student_id):
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = StudentSelfProfileSerializer(student, context={'request': request})
        return Response({'success': True, 'data': serializer.data}, status=status.HTTP_200_OK)


# ── GET  /api/students/<id>/qr-id/ ───────────────────────────────────────────

class StudentQRIdentityView(APIView):

    def get(self, request, student_id):
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        # if not student.id_card_ready:
        #     return Response(
        #         {
        #             'success': False,
        #             'message': (
        #                 'QR identity pass cannot be generated: '
        #                 'profile photo is required. '
        #                 'Please upload a photo via PATCH /api/students/<id>/documents/.'
        #             ),
        #         },
        #         status=status.HTTP_400_BAD_REQUEST,
        #     )

        try:
            data = StudentService.get_qr_identity_data(student, request=request)
        except Exception as exc:
            logger.error(f"QR generation error for student {student_id}: {exc}")
            return Response(
                {'success': False, 'message': 'Could not generate QR pass. Please try again.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        serializer = QRIdentitySerializer(data)
        return Response({'success': True, 'data': serializer.data}, status=status.HTTP_200_OK)


# ── POST /api/students/<id>/regenerate-id-card/ ───────────────────────────────

class StudentRegenerateIDCardView(APIView):

    def post(self, request, student_id):
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        # if not student.has_photo:
        #     return Response(
        #         {'success': False, 'message': 'Student does not have a photo uploaded. Cannot generate ID card.'},
        #         status=status.HTTP_400_BAD_REQUEST,
        #     )

        # Delete existing card so it regenerates fresh
        from .models import DigitalIDCard
        DigitalIDCard.objects.filter(student=student).delete()

        try:
            id_card = StudentService.generate_id_card(student)
        except Exception as exc:
            logger.error(f"ID card regeneration error for student {student_id}: {exc}")
            return Response(
                {'success': False, 'message': f'ID card regeneration failed: {exc}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {
                'success': True,
                'message': 'ID card regenerated successfully.',
                'data': {
                    'qr_image': request.build_absolute_uri(id_card.qr_image.url) if id_card.qr_image else None,
                    'card_image': request.build_absolute_uri(id_card.card_image.url) if id_card.card_image else None,
                },
            },
            status=status.HTTP_200_OK,
        )


# ── POST /api/students/<id>/status/ ──────────────────────────────────────────

class StudentStatusUpdateView(APIView):

    def post(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to update student status.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = StudentStatusUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        student = StudentService.update_status(
            student      = student,
            new_status   = serializer.validated_data['status'],
            reason       = serializer.validated_data.get('reason', ''),
            acting_user  = request.user if request.user.is_authenticated else None,
        )

        return Response(
            {
                'success': True,
                'message': f"Student status updated to '{student.status}'.",
                'data': {
                    'student_id'      : student.id,
                    'admission_number': student.admission_number,
                    'status'          : student.status,
                },
            },
            status=status.HTTP_200_OK,
        )


# ── POST / PATCH  /api/students/<id>/topper/ ─────────────────────────────────

class StudentTopperUpdateView(APIView):

    def _update_topper(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to update topper status.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = StudentTopperUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if 'is_topper' in serializer.validated_data:
            student.is_topper = serializer.validated_data['is_topper']
        else:
            student.is_topper = not student.is_topper

        student.save(update_fields=['is_topper', 'updated_at'])

        message = (
            'Student marked as topper.'
            if student.is_topper
            else 'Student removed from topper list.'
        )
        return Response(
            {
                'success': True,
                'message': message,
                'data': {
                    'student_id': student.id,
                    'admission_number': student.admission_number,
                    'full_name': student.full_name,
                    'is_topper': student.is_topper,
                },
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, student_id):
        return self._update_topper(request, student_id)

    def patch(self, request, student_id):
        return self._update_topper(request, student_id)


# ── POST /api/students/<id>/batch/ ────────────────────────────────────────────

class StudentBatchAllocateView(APIView):

    def post(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to allocate batches.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = BatchAllocateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        batch_name = serializer.validated_data['batch_name']
        reason     = serializer.validated_data.get('reason', '')

        student = StudentService.allocate_batch(
            student     = student,
            batch_name  = batch_name,
            reason      = reason,
            acting_user = request.user if request.user.is_authenticated else None,
        )

        return Response(
            {
                'success': True,
                'message': f"Student allocated to batch '{batch_name}'.",
                'data': {
                    'student_id'  : student.id,
                    'batch_name'  : batch_name,
                },
            },
            status=status.HTTP_200_OK,
        )


# ── POST /api/students/<id>/documents/ ───────────────────────────────────────

class StudentDocumentUploadView(APIView):

    def post(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to upload documents.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        data = {'field_name': request.data.get('field_name'), 'file': request.FILES.get('file')}
        serializer = DocumentUploadSerializer(data=data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        field_name = serializer.validated_data['field_name']
        file       = serializer.validated_data['file']

        try:
            StudentService.upload_document(student, field_name, file)
        except ValueError as exc:
            return Response(
                {'success': False, 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # If a photo was uploaded, attempt to (re)generate the ID card
        if field_name == 'photo':
            try:
                StudentService.generate_id_card(student)
            except Exception as exc:
                logger.warning(f"ID card regeneration after photo upload failed: {exc}")

        return Response(
            {
                'success': True,
                'message': f"Document '{field_name}' uploaded successfully.",
                'data'   : {'field_name': field_name},
            },
            status=status.HTTP_200_OK,
        )


# ── GET / POST  /api/students/<id>/inventory/ ────────────────────────────────

class StudentInventoryView(APIView):

    def get(self, request, student_id):
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        items = InventoryIssue.objects.filter(student=student).select_related('issued_by')
        serializer = InventoryIssueReadSerializer(items, many=True)
        return Response(
            {'success': True, 'count': items.count(), 'data': serializer.data},
            status=status.HTTP_200_OK,
        )

    def post(self, request, student_id):
        if request.user.role in ('student', 'parents'):
            return Response(
                {'success': False, 'message': 'You do not have permission to issue inventory items.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = InventoryIssueCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        issue = InventoryIssue.objects.create(
            student   = student,
            issued_by = request.user if request.user.is_authenticated else None,
            **serializer.validated_data,
        )

        return Response(
            {
                'success': True,
                'message': 'Inventory item issued.',
                'data'   : InventoryIssueReadSerializer(issue).data,
            },
            status=status.HTTP_201_CREATED,
        )



# ── Course Upgrade Views (CSEET → CS Executive) ──────────────────────────────

UPGRADE_ALLOWED_ROLES = ('student', 'parents')

PAYMENT_VERIFY_ROLES = ('super_admin', 'accountant')


class CourseUpgradeInitiateView(APIView):
    """
    POST /api/v1/students/<student_id>/upgrade-course/
    Allows the student or their linked parent to initiate a course upgrade
    (CSEET → CS Executive or CS Executive → CS Professional):
      - Accepts application/json or multipart/form-data (for optional result_document upload)
      - Creates StudentFee + InstallmentPlan for the target course
      - Creates CourseUpgrade (status='payment_pending')
      - Student is NOT transferred until payment is confirmed/verified.
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, student_id):
        role = getattr(request.user, 'role', None)
        if role not in UPGRADE_ALLOWED_ROLES:
            return Response(
                {'success': False, 'message': 'Only the student or their linked parent can initiate a course upgrade.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        serializer = CourseUpgradeInitiateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            upgrade = StudentService.initiate_upgrade(
                student=student,
                group_module=serializer.validated_data['group_module'],
                batch_attempt=serializer.validated_data['batch_attempt'],
                acting_user=request.user if request.user.is_authenticated else None,
                fee_structure_id=serializer.validated_data.get('fee_structure_id'),
                batch_id=serializer.validated_data.get('batch_id'),
                notes=serializer.validated_data.get('notes', ''),
                to_course=serializer.validated_data.get('to_course'),
                result_document=serializer.validated_data.get('result_document'),
                attempt_year=serializer.validated_data.get('attempt_year'),
            )
        except ValueError as exc:
            return Response(
                {'success': False, 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        target_label = StudentService.COURSE_DISPLAY_NAMES.get(upgrade.to_course, upgrade.to_course)
        return Response(
            {
                'success': True,
                'message': (
                    'Course upgrade initiated. Please confirm/verify the upgrade fee payment '
                    f'to complete the transfer to {target_label}.'
                ),
                'data': CourseUpgradeReadSerializer(upgrade, context={'request': request}).data,
            },
            status=status.HTTP_201_CREATED,
        )


class CourseUpgradeCompleteView(APIView):
    """
    POST /api/v1/students/<student_id>/upgrade-course/<upgrade_id>/complete/
    Confirms payment (if inline payment_mode provided, records & verifies it first)
    and completes the transfer to the target course (CS Executive or CS Professional),
    auto-creating a batch if needed.
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, student_id, upgrade_id):
        role = getattr(request.user, 'role', None)
        if role not in UPGRADE_ALLOWED_ROLES + PAYMENT_VERIFY_ROLES:
            return Response(
                {'success': False, 'message': 'You do not have permission to complete a course upgrade.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        try:
            upgrade = CourseUpgrade.objects.select_related('student', 'student_fee', 'new_batch').get(
                id=upgrade_id, student=student
            )
        except CourseUpgrade.DoesNotExist:
            return Response(
                {'success': False, 'message': f'CourseUpgrade {upgrade_id} not found for this student.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if upgrade.status == 'completed':
            return Response(
                {
                    'success': True,
                    'message': 'Course upgrade is already completed.',
                    'data': CourseUpgradeReadSerializer(upgrade, context={'request': request}).data,
                },
                status=status.HTTP_200_OK,
            )

        if upgrade.status == 'cancelled':
            return Response(
                {'success': False, 'message': 'Cannot complete a cancelled course upgrade.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = CourseUpgradeCompleteSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = serializer.validated_data
        target_label = StudentService.COURSE_DISPLAY_NAMES.get(upgrade.to_course, upgrade.to_course)

        if data.get('result_document'):
            upgrade.result_document = data['result_document']
            upgrade.save(update_fields=['result_document'])

        # If inline payment confirmation details are provided, verify permission & record+verify Payment
        if data.get('payment_mode'):
            from onboarding.notifications import user_has_payment_role
            if not user_has_payment_role(request.user, PAYMENT_VERIFY_ROLES):
                return Response(
                    {
                        'success': False,
                        'message': 'Only Super Admin or Accountant can confirm and verify upgrade payments inline.',
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            if not upgrade.student_fee:
                return Response(
                    {'success': False, 'message': 'No upgrade fee found to record payment against.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            from django.utils import timezone
            from fees.models import Payment

            fee = upgrade.student_fee
            pay_amount = data.get('amount') or fee.amount_due
            if pay_amount <= 0:
                return Response(
                    {'success': False, 'message': 'Payment amount must be greater than zero.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            first_item = None
            plan = fee.installment_plans.first()
            if plan:
                first_item = plan.items.filter(is_paid=False).first()

            Payment.objects.create(
                student=student,
                student_fee=fee,
                installment_item=first_item,
                amount=pay_amount,
                payment_mode=data['payment_mode'],
                transaction_ref=data.get('transaction_ref', ''),
                payment_date=data.get('payment_date') or timezone.now().date(),
                note=data.get('note', '') or f'Confirmed during {target_label} upgrade ({upgrade.id})',
                status='verified',
                recorded_by=request.user if request.user.is_authenticated else None,
                verified_by=request.user if request.user.is_authenticated else None,
                verified_at=timezone.now(),
            )
            upgrade.refresh_from_db()
            student.refresh_from_db()
            if upgrade.status == 'completed':
                dual_msg = (
                    f'Payment confirmed. New {target_label} batch assigned while your current batch remains active.'
                    if student.course != upgrade.to_course
                    else f'Payment confirmed and student upgraded to {target_label}.'
                )
                return Response(
                    {
                        'success': True,
                        'message': dual_msg,
                        'data': CourseUpgradeReadSerializer(upgrade, context={'request': request}).data,
                    },
                    status=status.HTTP_200_OK,
                )

        try:
            upgrade = StudentService.complete_upgrade(
                upgrade=upgrade,
                acting_user=request.user if request.user.is_authenticated else None,
                require_verified_payment=True,
            )
        except ValueError as exc:
            return Response(
                {'success': False, 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        student.refresh_from_db()
        done_msg = (
            f'New {target_label} batch assigned while current batch remains active.'
            if student.course != upgrade.to_course
            else f'Student upgraded to {target_label} successfully.'
        )
        return Response(
            {
                'success': True,
                'message': done_msg,
                'data': CourseUpgradeReadSerializer(upgrade, context={'request': request}).data,
            },
            status=status.HTTP_200_OK,
        )


class CourseUpgradeCancelView(APIView):
    """
    POST /api/students/<student_id>/upgrade-course/<upgrade_id>/cancel/
    Cancels a pending course upgrade.
    """

    def post(self, request, student_id, upgrade_id):
        role = getattr(request.user, 'role', None)
        if role not in UPGRADE_ALLOWED_ROLES:
            return Response(
                {'success': False, 'message': 'Only the student or their linked parent can cancel a course upgrade.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        try:
            upgrade = CourseUpgrade.objects.get(id=upgrade_id, student=student)
        except CourseUpgrade.DoesNotExist:
            return Response(
                {'success': False, 'message': f'CourseUpgrade {upgrade_id} not found for this student.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = CourseUpgradeCancelSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            upgrade = StudentService.cancel_upgrade(
                upgrade=upgrade,
                acting_user=request.user if request.user.is_authenticated else None,
                reason=serializer.validated_data.get('reason', ''),
            )
        except ValueError as exc:
            return Response(
                {'success': False, 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'success': True,
                'message': 'Course upgrade cancelled.',
                'data': CourseUpgradeReadSerializer(upgrade, context={'request': request}).data,
            },
            status=status.HTTP_200_OK,
        )


class CourseUpgradeHistoryView(APIView):
    """
    GET /api/students/<student_id>/upgrade-history/
    Lists all course upgrade records for the student.
    """

    def get(self, request, student_id):
        student = _get_student(request, student_id)
        if not student:
            return _not_found(student_id)

        upgrades = (
            CourseUpgrade.objects
            .filter(student=student)
            .select_related('student', 'new_batch', 'student_fee', 'initiated_by', 'completed_by')
        )
        serializer = CourseUpgradeReadSerializer(upgrades, many=True, context={'request': request})
        return Response(
            {'success': True, 'count': upgrades.count(), 'data': serializer.data},
            status=status.HTTP_200_OK,
        )
