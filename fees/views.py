import logging
from datetime import date as dt_date, datetime as dt_datetime, timezone as dt_timezone
from decimal import Decimal
from core.pagination import paginate_queryset, StandardPagination

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.filters import SearchFilter, OrderingFilter
from rest_framework.permissions import AllowAny
from django_filters.rest_framework import DjangoFilterBackend
from core.utils import apply_filters

from django.db import transaction
from django.db.models import Sum, Count, Q
from django.utils import timezone

from .models import (
    FeeStructure, StudentFee,
    InstallmentPlan, InstallmentItem,
    Payment, Refund, BankAccount,
    FEE_STATUS_CHOICES, FINAL_APPROVED_PAYMENT_STATUSES, PENDING_PAYMENT_STATUSES,
)
from .serializers import (
    FeeStructureListSerializer, FeeStructureDetailSerializer, FeeStructureCreateUpdateSerializer,
    FeeStructureMonthPlanSerializer,
    StudentFeeListSerializer, StudentFeeDetailSerializer, StudentFeeCreateUpdateSerializer,
    InstallmentPlanListSerializer, InstallmentPlanCreateSerializer, InstallmentPlanApproveSerializer,
    InstallmentItemSerializer,
    PaymentListSerializer, GroupedStudentPaymentSummarySerializer, GroupedStudentPaymentSerializer,
    PaymentDetailSerializer, PaymentCreateSerializer, PaymentVerifySerializer,
    RefundListSerializer, RefundCreateSerializer,
    BankAccountListSerializer, BankAccountCreateUpdateSerializer,
    FeeReportSerializer,
)
from .utils import (
    update_student_fee_status, mark_installment_paid, get_installment_plan_status,
    get_recipient_emails, calculate_month_based_installment_schedule, normalize_installment_months,
    get_applicable_icsi_fee, get_icsi_fee_components, compute_icsi_fee_status,
    sync_student_fee_after_24_hours, get_remaining_fee_link_expiry, get_student_fee_token_paid_at,
    get_fee_timing_config, format_duration_label,
    REMAINING_FEE_WINDOW_DAYS, AFTER_24H_WINDOW_HOURS,
)
from .services import send_payment_receipt

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
#  Fee Structure Views
# ═══════════════════════════════════════════════════════════════════════════════

class FeeStructureListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['course', 'batch', 'level', 'syllabus', 'is_active']
    search_fields = ['name']
    ordering_fields = '__all__'

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return super().get_permissions()

    def get(self, request):
        queryset = FeeStructure.objects.select_related('course', 'batch', 'level', 'syllabus').prefetch_related('student_fees', 'syllabus__modules', 'month_plans').all()
        if getattr(request.user, 'organization', None):
            queryset = queryset.filter(
                Q(course__organization=request.user.organization) |
                Q(batch__organization=request.user.organization)
            )

        course_id = request.GET.get('course_id')
        batch_id = request.GET.get('batch_id')
        level_id = request.GET.get('level_id') or request.GET.get('level')
        syllabus_id = request.GET.get('syllabus_id') or request.GET.get('syllabus')
        is_active = request.GET.get('is_active')

        if course_id:
            queryset = queryset.filter(course_id=course_id)
        if batch_id:
            queryset = queryset.filter(batch_id=batch_id)
        if level_id:
            queryset = queryset.filter(level_id=level_id)
        if syllabus_id:
            queryset = queryset.filter(syllabus_id=syllabus_id)
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')

        queryset = apply_filters(self, request, queryset)

        return paginate_queryset(queryset, request, FeeStructureListSerializer)

    def post(self, request):
        serializer = FeeStructureCreateUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'message': 'Please fix the errors below.', 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        fee_structure = serializer.save(
            created_by=request.user if request.user.is_authenticated else None
        )
        return Response(
            {'success': True, 'message': 'Fee structure created.',
             'data': FeeStructureDetailSerializer(fee_structure).data},
            status=status.HTTP_201_CREATED,
        )


class FeeStructureDetailView(APIView):

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return super().get_permissions()

    def _get(self, request, pk):
        try:
            queryset = FeeStructure.objects.select_related('course', 'batch', 'level', 'syllabus').prefetch_related('syllabus__modules', 'month_plans').all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(
                    Q(course__organization=request.user.organization) |
                    Q(batch__organization=request.user.organization)
                )
            return queryset.get(pk=pk)
        except FeeStructure.DoesNotExist:
            return None

    def get(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Fee structure not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'data': FeeStructureDetailSerializer(obj).data})

    def patch(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Fee structure not found.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = FeeStructureCreateUpdateSerializer(obj, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response({'success': False, 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)
        serializer.save()
        return Response({'success': True, 'message': 'Fee structure updated.',
                         'data': FeeStructureDetailSerializer(obj).data})

    def delete(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Fee structure not found.'}, status=status.HTTP_404_NOT_FOUND)
        obj.delete()
        return Response({'success': True, 'message': 'Fee structure deleted.'})


class FeeStructureSyncSchoFeeCoursesView(APIView):
    """
    GET  /api/v1/fee-structures/<uuid>/sync-schofee-courses/
         Returns month-wise sub fee structures and their ready-to-send SchoFee course payloads.
    POST /api/v1/fee-structures/<uuid>/sync-schofee-courses/
         Rebuilds month-wise sub fee structures from `installment_months` and syncs all N
         month-wise courses to SchoFee in a single API call.
    """

    def _get(self, request, pk):
        try:
            queryset = FeeStructure.objects.select_related('course', 'batch', 'level', 'syllabus').prefetch_related('month_plans').all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(
                    Q(course__organization=request.user.organization) |
                    Q(batch__organization=request.user.organization)
                )
            return queryset.get(pk=pk)
        except FeeStructure.DoesNotExist:
            return None

    def get(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Fee structure not found.'}, status=status.HTTP_404_NOT_FOUND)
        from .utils import sync_fee_structure_month_plans
        from schofee_finance.services.course_sync import (
            build_schofee_course_payload,
            build_schofee_fee_structure_course_payload,
        )
        plans = sync_fee_structure_month_plans(obj)
        return Response({
            'success': True,
            'data': {
                'fee_structure_id': str(obj.id),
                'fee_structure_name': obj.name,
                'installment_months': obj.installment_months,
                'month_plans': FeeStructureMonthPlanSerializer(plans, many=True).data,
                'schofee_course_payload': build_schofee_fee_structure_course_payload(obj, plans),
                'schofee_course_payloads': [build_schofee_course_payload(p) for p in plans],
            },
        })

    def post(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Fee structure not found.'}, status=status.HTTP_404_NOT_FOUND)
        from .utils import sync_fee_structure_month_plans
        from schofee_finance.services.course_sync import sync_fee_structure_courses_to_schofee
        sync_fee_structure_month_plans(obj)
        force = bool(request.data.get('force', False))
        sync_summary = sync_fee_structure_courses_to_schofee(obj, force=force)
        plans = obj.month_plans.filter(is_active=True).order_by('months')
        return Response({
            'success': True,
            'message': (
                f"Synced {sync_summary['synced_count']} of {sync_summary['total_plans']} month-wise course(s) to SchoFee."
                if sync_summary['enabled']
                else f"Generated {sync_summary['total_plans']} month-wise sub fee structure(s). SchoFee Create Course API is not yet enabled."
            ),
            'data': {
                'fee_structure_id': str(obj.id),
                'fee_structure_name': obj.name,
                'sync_summary': sync_summary,
                'month_plans': FeeStructureMonthPlanSerializer(plans, many=True).data,
            },
        })


# ═══════════════════════════════════════════════════════════════════════════════
#  Student Fee Views
# ═══════════════════════════════════════════════════════════════════════════════

class StudentFeeListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['student', 'status', 'fee_structure']
    search_fields = ['student__first_name', 'student__surname', 'fee_structure__name']
    ordering_fields = '__all__'

    def get(self, request):
        # Optimized: prefetch_related for reverse relations
        queryset = StudentFee.objects.select_related('student', 'fee_structure').prefetch_related('payments', 'installment_plans').all()
        if getattr(request.user, 'organization', None):
            queryset = queryset.filter(student__branch__organization=request.user.organization)

        student_id = request.GET.get('student_id')
        status_filter = request.GET.get('status')
        fee_structure_id = request.GET.get('fee_structure_id')
        branch_id = request.GET.get("branch_id")
        batch_id = request.GET.get("batch_id")
        date_from = request.GET.get("date_from")
        date_to = request.GET.get("date_to")

        if student_id:
            queryset = queryset.filter(student_id=student_id)
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        if fee_structure_id:
            queryset = queryset.filter(fee_structure_id=fee_structure_id)
        if branch_id:
            queryset = queryset.filter(student__branch_id=branch_id)
        if batch_id:
            queryset = queryset.filter(student__batch_id=batch_id)
        if date_from or date_to:
            date_q = Q()
            item_q = Q()
            if date_from:
                date_q &= Q(due_date__gte=date_from[:10])
                item_q &= Q(installment_plans__items__due_date__gte=date_from[:10])
            if date_to:
                date_q &= Q(due_date__lte=date_to[:10])
                item_q &= Q(installment_plans__items__due_date__lte=date_to[:10])
            queryset = queryset.filter(date_q | item_q).distinct()

        queryset = apply_filters(self, request, queryset)

        return paginate_queryset(queryset, request, StudentFeeListSerializer)

    def post(self, request):
        serializer = StudentFeeCreateUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'message': 'Please fix the errors below.', 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        student_fee = serializer.save()
        return Response(
            {'success': True, 'message': 'Student fee assigned.',
             'data': StudentFeeDetailSerializer(student_fee).data},
            status=status.HTTP_201_CREATED,
        )


class StudentFeeDetailView(APIView):

    def _get(self, request, pk):
        try:
            queryset = StudentFee.objects.select_related('student', 'fee_structure').all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(student__branch__organization=request.user.organization)
            return queryset.get(pk=pk)
        except StudentFee.DoesNotExist:
            return None

    def get(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Student fee not found.'}, status=status.HTTP_404_NOT_FOUND)
        from .razorpay_service import sync_student_fee_razorpay_links
        sync_student_fee_razorpay_links(obj)
        return Response({'success': True, 'data': StudentFeeDetailSerializer(obj).data})

    def patch(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Student fee not found.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = StudentFeeCreateUpdateSerializer(obj, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response({'success': False, 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)
        serializer.save()
        update_student_fee_status(obj.id)  # recalculate status
        return Response({'success': True, 'message': 'Student fee updated.',
                         'data': StudentFeeDetailSerializer(obj).data})

    def delete(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Student fee not found.'}, status=status.HTTP_404_NOT_FOUND)
        obj.delete()
        return Response({'success': True, 'message': 'Student fee deleted.'})


class StudentFeeByStudentView(APIView):
    """GET /api/v1/fees/student/<student_id>/ — full fee overview for a student."""

    def get(self, request, student_id):
        from students.models import Student
        try:
            queryset = Student.objects.all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(branch__organization=request.user.organization)
            student = queryset.get(id=student_id)
        except Student.DoesNotExist:
            return Response({'success': False, 'message': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)

        student_fees = StudentFee.objects.select_related(
            'fee_structure', 'student', 'student__admission'
        ).filter(student=student).order_by('-created_at')
        from .razorpay_service import sync_student_fee_razorpay_links
        for sf in student_fees:
            sync_student_fee_razorpay_links(sf)
            sync_student_fee_after_24_hours(sf)

        # Summary
        total_billed = student_fees.aggregate(
            total=Sum('total_amount')
        )['total'] or 0
        total_discount = student_fees.aggregate(
            total=Sum('discount')
        )['total'] or 0
        total_paid = student_fees.aggregate(
            total=Sum('amount_paid')
        )['total'] or 0
        icsi_total = student_fees.aggregate(
            total=Sum('icsi_total_amount')
        )['total'] or Decimal('0')
        icsi_paid = student_fees.aggregate(
            total=Sum('icsi_amount_paid')
        )['total'] or Decimal('0')
        admission = getattr(student, 'admission', None)
        if icsi_total <= Decimal('0') and admission is not None:
            fs = student_fees.first().fee_structure if student_fees.exists() else getattr(admission, 'fee_structure', None)
            icsi_total = get_applicable_icsi_fee(fs, admission=admission)
        icsi_remaining = max(Decimal('0'), Decimal(str(icsi_total)) - Decimal(str(icsi_paid)))
        pending_icsi_statuses = set(
            Payment.objects.filter(
                student=student,
                fee_type='icsi',
                status__in=PENDING_PAYMENT_STATUSES,
            ).values_list('status', flat=True)
        )
        icsi_status = compute_icsi_fee_status(icsi_total, icsi_paid, pending_statuses=pending_icsi_statuses)

        serializer = StudentFeeListSerializer(student_fees, many=True)
        return Response({
            'success': True,
            'data': {
                'student_id': str(student.id),
                'student_name': student.full_name,
                'summary': {
                    'total_billed': total_billed,
                    'total_discount': total_discount,
                    'total_paid': total_paid,
                    'total_due': total_billed - total_discount - total_paid,
                    'icsi_fees_payment': getattr(admission, 'icsi_fees_payment', None) if admission else None,
                    'icsi_fees_total': icsi_total,
                    'icsi_fees_paid': icsi_paid,
                    'icsi_fees_remaining': icsi_remaining,
                    'icsi_fees_status': icsi_status,
                },
                'fees': serializer.data,
            },
        })


# ═══════════════════════════════════════════════════════════════════════════════
#  Installment Plan Views
# ═══════════════════════════════════════════════════════════════════════════════

class InstallmentPlanListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['student_fee', 'status']
    search_fields = ['student_fee__student__first_name', 'student_fee__student__surname']
    ordering_fields = '__all__'

    def get(self, request):
        queryset = InstallmentPlan.objects.select_related(
            'student_fee__student', 'student_fee__fee_structure'
        ).prefetch_related('items').all()
        if getattr(request.user, 'organization', None):
            queryset = queryset.filter(student_fee__student__branch__organization=request.user.organization)

        student_fee_id = request.GET.get('student_fee_id') or request.GET.get('student_fee')
        plan_status = request.GET.get('status')

        if student_fee_id:
            try:
                from .razorpay_service import sync_student_fee_razorpay_links
                target_sf = StudentFee.objects.select_related('student', 'student__admission').filter(pk=student_fee_id).first()
                if target_sf is not None:
                    sync_student_fee_razorpay_links(target_sf)
            except Exception:
                pass
            queryset = queryset.filter(student_fee_id=student_fee_id)
        if plan_status:
            queryset = queryset.filter(status=plan_status)

        queryset = apply_filters(self, request, queryset)

        return paginate_queryset(queryset, request, InstallmentPlanListSerializer)


INSTALLMENT_PLAN_CREATOR_ROLES = {
    'super_admin',
    'admin',
    'accountant',
    'counsellor',
    'branch_manager',
    'admin_senior_executive',
    'admin_executive',
}

INSTALLMENT_PLAN_APPROVER_ROLES = {
    'super_admin',
}


class InstallmentPlanCreateView(APIView):

    def post(self, request):
        from onboarding.notifications import user_has_payment_role
        if not user_has_payment_role(request.user, INSTALLMENT_PLAN_CREATOR_ROLES):
            return Response(
                {
                    'success': False,
                    'message': 'Permission denied. Only Accountant, Counsellor, or Admin can create an installment plan.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = InstallmentPlanCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'message': 'Please fix the errors below.', 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = serializer.validated_data
        student_fee_id = data['student_fee_id']
        requested_months = data.get('installment_months')
        items_data = data.get('items')
        start_date = data.get('start_date')
        using_fee_structure_months = not items_data

        try:
            student_fee = StudentFee.objects.select_related(
                'student', 'student__branch', 'fee_structure', 'fee_structure__level', 'fee_structure__course'
            ).get(id=student_fee_id)
        except StudentFee.DoesNotExist:
            return Response({'success': False, 'message': 'Student fee not found.'}, status=status.HTTP_404_NOT_FOUND)

        fee_structure = student_fee.fee_structure
        now_ts = timezone.now()

        if using_fee_structure_months:
            allowed_months = normalize_installment_months(
                getattr(fee_structure, 'installment_months', None) if fee_structure else []
            )
            if not allowed_months:
                return Response(
                    {
                        'success': False,
                        'message': (
                            'No installment items provided and the linked fee structure '
                            'does not have installment months configured.'
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if requested_months is None:
                if len(allowed_months) == 1:
                    chosen_months = allowed_months[0]
                else:
                    return Response(
                        {
                            'success': False,
                            'message': (
                                f"Please specify 'installment_months'. "
                                f"Allowed options for this fee structure: {allowed_months}."
                            ),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            else:
                if requested_months not in allowed_months:
                    return Response(
                        {
                            'success': False,
                            'message': (
                                f"Invalid installment_months ({requested_months}). "
                                f"Allowed options for this fee structure: {allowed_months}."
                            ),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                chosen_months = requested_months

            schedule = calculate_month_based_installment_schedule(
                student_fee=student_fee,
                installment_months=chosen_months,
                base_date=start_date,
            )

            with transaction.atomic():
                plan = InstallmentPlan.objects.create(
                    student_fee=student_fee,
                    installment_months=schedule['installment_months'],
                    charge_percentage=schedule['charge_percentage'],
                    base_amount=schedule['base_amount'],
                    per_installment_amount=schedule['per_installment_amount'],
                    token_deducted=schedule['token_deducted'],
                    total_amount_after_installment=schedule['total_amount_after_installment'],
                    created_by=request.user if request.user.is_authenticated else None,
                    status='pending_approval',
                )
                for item in schedule['items']:
                    InstallmentItem.objects.create(
                        plan=plan,
                        original_amount=item['original_amount'],
                        token_deducted=item['token_deducted'],
                        amount=item['amount'],
                        due_date=item['due_date'],
                        is_paid=item['is_paid'],
                        paid_at=now_ts if item['is_paid'] else None,
                    )
        else:
            # Custom items: validate sum matches student_fee.amount_due
            items_total = sum(Decimal(str(item['amount'])) for item in items_data)
            if abs(items_total - Decimal(str(student_fee.amount_due))) > Decimal('0.01'):
                return Response(
                    {'success': False,
                     'message': f'Sum of installment items (₹{items_total}) must equal amount due (₹{student_fee.amount_due}).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            with transaction.atomic():
                plan = InstallmentPlan.objects.create(
                    student_fee=student_fee,
                    created_by=request.user if request.user.is_authenticated else None,
                    status='pending_approval',
                )
                for item in items_data:
                    amt = Decimal(str(item['amount'])).quantize(Decimal('0.01'))
                    InstallmentItem.objects.create(
                        plan=plan,
                        original_amount=amt,
                        token_deducted=Decimal('0.00'),
                        amount=amt,
                        due_date=item['due_date'],
                    )

        # Notify Super Admin for approval
        try:
            from core.utils import notify_users_by_role
            target_student = getattr(student_fee, 'student', None)
            target_branch = getattr(target_student, 'branch', None)
            target_org = getattr(target_branch, 'organization', None) if target_branch else None
            student_name = target_student.full_name if target_student else 'Student'
            creator_name = (
                getattr(request.user, 'name', '') or getattr(request.user, 'username', '') or 'Staff'
            )
            months_label = f"{plan.installment_months}-month " if plan.installment_months else ""
            total_label = (
                f" (Total after installment: ₹{plan.total_amount_after_installment})"
                if plan.total_amount_after_installment is not None
                else ""
            )
            notify_users_by_role(
                roles=['super_admin'],
                title='Installment Plan Approval Required',
                body=(
                    f"A {months_label}installment plan for {student_name}{total_label} "
                    f"was created by {creator_name} and requires Super Admin approval."
                ),
                organization=target_org,
                branch=target_branch,
                metadata={
                    'installment_plan_id': str(plan.id),
                    'plan_id': str(plan.id),
                    'student_fee_id': str(student_fee.id),
                    'type': 'installment_plan_pending_approval',
                },
                email_subject=f"Installment Plan Approval Required: {student_name}",
                notification_type='fees',
                action_required=True,
            )
        except Exception as notif_exc:
            logger.error(f"[Installment Create] Failed to notify super_admin: {notif_exc}")

        return Response(
            {
                'success': True,
                'message': 'Installment plan created and pending Super Admin approval.',
                'data': InstallmentPlanListSerializer(plan).data,
            },
            status=status.HTTP_201_CREATED,
        )


class InstallmentPlanApproveView(APIView):

    def post(self, request, pk):
        from onboarding.notifications import user_has_payment_role
        if not user_has_payment_role(request.user, INSTALLMENT_PLAN_APPROVER_ROLES):
            return Response(
                {
                    'success': False,
                    'message': 'Permission denied. Only Super Admin can approve or reject an installment plan.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            queryset = InstallmentPlan.objects.select_related('student_fee', 'student_fee__student')
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(student_fee__student__branch__organization=request.user.organization)
            plan = queryset.get(pk=pk)
        except InstallmentPlan.DoesNotExist:
            return Response({'success': False, 'message': 'Installment plan not found.'}, status=status.HTTP_404_NOT_FOUND)

        if plan.status != 'pending_approval':
            return Response(
                {'success': False, 'message': f'Cannot approve plan in {plan.status} status.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = InstallmentPlanApproveSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({'success': False, 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        new_status = serializer.validated_data['status']

        with transaction.atomic():
            plan.status = new_status

            if new_status == 'approved':
                plan.approved_by = request.user if request.user.is_authenticated else None
                plan.approved_at = timezone.now()
            elif new_status == 'rejected':
                plan.rejection_reason = serializer.validated_data.get('rejection_reason', '')

            plan.save()

            if new_status == 'approved' and plan.total_amount_after_installment is not None:
                sf = StudentFee.objects.select_for_update().get(pk=plan.student_fee_id)
                if sf.original_total_amount is None:
                    sf.original_total_amount = sf.total_amount
                sf.total_fees_after_installment = plan.total_amount_after_installment
                discount = Decimal(str(sf.discount or 0))
                sf.total_amount = (
                    Decimal(str(plan.total_amount_after_installment)) + discount
                ).quantize(Decimal('0.01'))
                sf.save(update_fields=[
                    'original_total_amount',
                    'total_fees_after_installment',
                    'total_amount',
                    'updated_at',
                ])

                has_institute_payments = Payment.objects.filter(
                    student_fee=sf,
                    fee_type='institute',
                    status__in=FINAL_APPROVED_PAYMENT_STATUSES,
                ).exists()
                if has_institute_payments:
                    update_student_fee_status(sf.id)
                else:
                    amount_due = sf.total_amount - sf.discount - sf.amount_paid
                    if amount_due <= Decimal('0'):
                        sf.status = 'paid'
                    elif sf.amount_paid > Decimal('0'):
                        sf.status = 'partial'
                    sf.save(update_fields=['status', 'updated_at'])
                    if not plan.items.filter(is_paid=False).exists():
                        plan.status = 'completed'
                        plan.save(update_fields=['status'])
                    if sf.status == 'paid' and sf.student_id:
                        try:
                            from incentives.services import calculate_incentives_for_student
                            calculate_incentives_for_student(sf.student, acting_user=request.user)
                        except Exception as inc_exc:
                            logger.error(
                                f"Incentive calculation failed for student {sf.student_id} "
                                f"after installment plan approval: {inc_exc}"
                            )

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='installment_plan',
                record_id=plan.id,
                is_final=True,
                action_status='approved' if new_status == 'approved' else 'rejected',
            )
        except Exception as notif_e:
            logger.error(f"[Installment Approve] mark_approval_notification_as_read error: {notif_e}")

        plan.refresh_from_db()
        return Response(
            {'success': True, 'message': f'Installment plan {new_status}.',
             'data': InstallmentPlanListSerializer(plan).data},
        )


# ═══════════════════════════════════════════════════════════════════════════════
#  Payment Views
# ═══════════════════════════════════════════════════════════════════════════════

def _base_payment_queryset(include_refunds=False):
    qs = Payment.objects.select_related(
        'student',
        'student__admission',
        'student__admission__branch',
        'student__admission__fee_structure',
        'student__admission__fee_structure__course',
        'student__admission__fee_structure__batch',
        'student__batch',
        'student__batch__course',
        'student_fee',
        'student_fee__fee_structure',
        'student_fee__fee_structure__course',
        'student_fee__fee_structure__batch',
        'admission',
        'admission__branch',
        'admission__fee_structure',
        'admission__fee_structure__course',
        'admission__fee_structure__batch',
        'admission__student_profile',
        'admission__student_profile__batch',
        'admission__student_profile__batch__course',
        'deposit_bank_account',
    )
    prefetches = [
        'student__student_fees__fee_structure__course',
        'student__student_fees__fee_structure__batch',
        'admission__student_profile__student_fees__fee_structure__course',
        'admission__student_profile__student_fees__fee_structure__batch',
    ]
    if include_refunds:
        prefetches.insert(0, 'refunds')
    return qs.prefetch_related(*prefetches).all()


def _resolve_grouped_course_name(student, admission, student_fees):
    for sf in student_fees:
        fs = getattr(sf, 'fee_structure', None)
        if fs and getattr(fs, 'course', None) and fs.course.name:
            return fs.course.name
    if admission:
        fs = getattr(admission, 'fee_structure', None)
        if fs and getattr(fs, 'course', None) and fs.course.name:
            return fs.course.name
        if getattr(admission, 'course', None):
            return admission.get_course_display() if hasattr(admission, 'get_course_display') else str(admission.course)
    if student:
        if getattr(student, 'batch', None) and getattr(student.batch, 'course', None) and student.batch.course.name:
            return student.batch.course.name
        if getattr(student, 'course', None):
            return student.get_course_display() if hasattr(student, 'get_course_display') else str(student.course)
    return None


def _resolve_grouped_batch_name(student, admission, student_fees):
    for sf in student_fees:
        fs = getattr(sf, 'fee_structure', None)
        if fs and getattr(fs, 'batch', None) and fs.batch.name:
            return fs.batch.name
    if student:
        if getattr(student, 'batch', None) and student.batch.name:
            return student.batch.name
        if getattr(student, 'current_batch_name', None):
            return student.current_batch_name
    if admission:
        fs = getattr(admission, 'fee_structure', None)
        if fs and getattr(fs, 'batch', None) and fs.batch.name:
            return fs.batch.name
        if hasattr(admission, 'get_batch_attempt_display') and admission.batch_attempt:
            return f"{admission.get_batch_attempt_display()} {admission.attempt_year or ''}".strip()
        if getattr(admission, 'batch_attempt', None):
            return str(admission.batch_attempt)
    return None


def _resolve_grouped_fee_structure_name(admission, student_fees):
    for sf in student_fees:
        fs = getattr(sf, 'fee_structure', None)
        if fs and fs.name:
            return fs.name
    if admission and getattr(admission, 'fee_structure', None) and admission.fee_structure.name:
        return admission.fee_structure.name
    return None


def _build_grouped_payment_payloads(page_entries, include_payments=True):
    """Build grouped summary (and optionally nested payments) payloads with bulk verified lookup."""
    page_admission_ids = {
        e['admission'].id for e in page_entries if e['admission'] is not None
    }
    page_student_ids = {
        e['student'].id for e in page_entries if e['student'] is not None
    }
    verified_by_group = {}
    pending_icsi_by_group = {}
    if page_admission_ids or page_student_ids:
        verified_q = Q()
        if page_admission_ids:
            verified_q |= Q(admission_id__in=page_admission_ids) | Q(student__admission_id__in=page_admission_ids)
        if page_student_ids:
            verified_q |= Q(student_id__in=page_student_ids)

        verified_rows = Payment.objects.filter(
            status__in=FINAL_APPROVED_PAYMENT_STATUSES
        ).filter(verified_q).values(
            'id', 'admission_id', 'student_id', 'student__admission_id', 'student_fee_id', 'amount', 'fee_type'
        ).distinct()

        for row in verified_rows:
            row_adm_id = row['admission_id'] or row['student__admission_id']
            if row_adm_id is not None:
                r_key = ('admission', row_adm_id)
            elif row['student_id'] is not None:
                r_key = ('student', str(row['student_id']))
            else:
                r_key = ('payment', str(row['id']))
            verified_by_group.setdefault(r_key, []).append(row)

        pending_icsi_rows = Payment.objects.filter(
            fee_type='icsi',
            status__in=PENDING_PAYMENT_STATUSES,
        ).filter(verified_q).values(
            'id', 'admission_id', 'student_id', 'student__admission_id', 'status'
        ).distinct()

        for row in pending_icsi_rows:
            row_adm_id = row['admission_id'] or row['student__admission_id']
            if row_adm_id is not None:
                r_key = ('admission', row_adm_id)
            elif row['student_id'] is not None:
                r_key = ('student', str(row['student_id']))
            else:
                r_key = ('payment', str(row['id']))
            pending_icsi_by_group.setdefault(r_key, set()).add(row['status'])

    payloads = []
    min_dt = dt_datetime.min.replace(tzinfo=dt_timezone.utc)
    for entry in page_entries:
        admission = entry['admission']
        student = entry['student']
        group_payments = entry['payments']
        g_key = entry['key']

        # Collect unique StudentFee instances for this student/group
        sf_map = {}
        if student is not None:
            for sf in student.student_fees.all():
                sf_map[sf.id] = sf
        for p in group_payments:
            if p.student_fee_id and p.student_fee:
                sf_map[p.student_fee_id] = p.student_fee
        student_fees = list(sf_map.values())
        for sf in student_fees:
            sync_student_fee_after_24_hours(sf)

        group_verified_rows = verified_by_group.get(g_key, [])
        institute_verified_rows = [r for r in group_verified_rows if (r.get('fee_type') or 'institute') != 'icsi']
        icsi_verified_rows = [r for r in group_verified_rows if r.get('fee_type') == 'icsi']

        # Calculate institute fee totals (strictly separate from ICSI fees)
        if student_fees:
            sf_ids = set(sf_map.keys())
            total_billed = sum((Decimal(str(sf.total_amount or 0)) for sf in student_fees), Decimal('0'))
            total_discount = sum((Decimal(str(sf.discount or 0)) for sf in student_fees), Decimal('0'))
            net_total = max(Decimal('0'), total_billed - total_discount)
            sf_paid = sum((Decimal(str(sf.amount_paid or 0)) for sf in student_fees), Decimal('0'))
            unlinked_verified = sum(
                (
                    Decimal(str(r['amount'] or 0))
                    for r in institute_verified_rows
                    if r['student_fee_id'] not in sf_ids
                ),
                Decimal('0'),
            )
            total_fees = total_billed
            total_paid = sf_paid + unlinked_verified
            remaining_fees = max(Decimal('0'), net_total - total_paid)

            # Separate ICSI fee totals
            icsi_fees_total = sum((Decimal(str(sf.icsi_total_amount or 0)) for sf in student_fees), Decimal('0'))
            if icsi_fees_total <= Decimal('0') and admission is not None:
                fs = student_fees[0].fee_structure or getattr(admission, 'fee_structure', None)
                icsi_fees_total = get_applicable_icsi_fee(fs, admission=admission)
            sf_icsi_paid = sum((Decimal(str(sf.icsi_amount_paid or 0)) for sf in student_fees), Decimal('0'))
            unlinked_icsi_verified = sum(
                (
                    Decimal(str(r['amount'] or 0))
                    for r in icsi_verified_rows
                    if r['student_fee_id'] not in sf_ids
                ),
                Decimal('0'),
            )
            icsi_fees_paid = sf_icsi_paid + unlinked_icsi_verified
            icsi_fees_remaining = max(Decimal('0'), icsi_fees_total - icsi_fees_paid)
        elif admission is not None:
            total_fees = Decimal(str(admission.total_fees or 0))
            verified_sum = sum(
                (Decimal(str(r['amount'] or 0)) for r in institute_verified_rows),
                Decimal('0'),
            )
            if verified_sum > Decimal('0'):
                total_paid = verified_sum
            elif getattr(admission, 'is_razorpay_paid', False) or getattr(admission, 'is_paid', False):
                total_paid = Decimal(str(admission.payment_amount or total_fees or 0))
            else:
                total_paid = Decimal('0')
            remaining_fees = max(Decimal('0'), total_fees - total_paid)

            icsi_fees_total = get_applicable_icsi_fee(getattr(admission, 'fee_structure', None), admission=admission)
            icsi_fees_paid = sum(
                (Decimal(str(r['amount'] or 0)) for r in icsi_verified_rows),
                Decimal('0'),
            )
            icsi_fees_remaining = max(Decimal('0'), icsi_fees_total - icsi_fees_paid)
        else:
            total_fees = sum(
                (
                    Decimal(str(p.amount or 0))
                    for p in group_payments
                    if p.status != 'rejected' and getattr(p, 'fee_type', 'institute') != 'icsi'
                ),
                Decimal('0'),
            )
            total_paid = sum(
                (
                    Decimal(str(p.amount or 0))
                    for p in group_payments
                    if p.status in FINAL_APPROVED_PAYMENT_STATUSES and getattr(p, 'fee_type', 'institute') != 'icsi'
                ),
                Decimal('0'),
            )
            remaining_fees = max(Decimal('0'), total_fees - total_paid)

            icsi_fees_total = sum(
                (
                    Decimal(str(p.amount or 0))
                    for p in group_payments
                    if p.status != 'rejected' and getattr(p, 'fee_type', 'institute') == 'icsi'
                ),
                Decimal('0'),
            )
            icsi_fees_paid = sum(
                (
                    Decimal(str(p.amount or 0))
                    for p in group_payments
                    if p.status in FINAL_APPROVED_PAYMENT_STATUSES and getattr(p, 'fee_type', 'institute') == 'icsi'
                ),
                Decimal('0'),
            )
            icsi_fees_remaining = max(Decimal('0'), icsi_fees_total - icsi_fees_paid)

        icsi_fees_payment = getattr(admission, 'icsi_fees_payment', None) if admission is not None else None
        icsi_fees_status = compute_icsi_fee_status(
            icsi_fees_total,
            icsi_fees_paid,
            pending_statuses=pending_icsi_by_group.get(g_key, set()),
        )

        sorted_payments = sorted(
            group_payments,
            key=lambda p: (
                p.payment_date or dt_date.min,
                p.created_at or min_dt,
            ),
        )
        dates = [p.payment_date for p in sorted_payments if p.payment_date]
        latest_payment_date = max(dates) if dates else None

        if student is not None:
            student_name = student.full_name
            student_email = getattr(student, 'email', None) or (admission.email if admission else '') or ''
            student_phone = getattr(student, 'phone_student', None) or (admission.phone_student if admission else '') or ''
        elif admission is not None:
            student_name = f"{admission.first_name} {admission.surname}".strip()
            student_email = admission.email or ''
            student_phone = admission.phone_student or ''
        else:
            student_name = ''
            student_email = ''
            student_phone = ''

        payload = {
            'admission_id': admission.id if admission is not None else None,
            'admission_code': getattr(admission, 'admission_code', None) if admission is not None else None,
            'student_id': student.id if student is not None else None,
            'admission_number': getattr(student, 'admission_number', None) if student is not None else None,
            'student_name': student_name,
            'student_email': student_email,
            'student_phone': student_phone,
            'course_name': _resolve_grouped_course_name(student, admission, student_fees),
            'batch_name': _resolve_grouped_batch_name(student, admission, student_fees),
            'fee_structure_name': _resolve_grouped_fee_structure_name(admission, student_fees),
            'total_fees': total_fees,
            'total_paid': total_paid,
            'remaining_fees': remaining_fees,
            'icsi_fees_payment': icsi_fees_payment,
            'icsi_fees_total': icsi_fees_total,
            'icsi_fees_paid': icsi_fees_paid,
            'icsi_fees_remaining': icsi_fees_remaining,
            'icsi_fees_status': icsi_fees_status,
            'payment_count': len(sorted_payments),
            'latest_payment_date': latest_payment_date,
        }
        if include_payments:
            payload['payments'] = sorted_payments
        payloads.append(payload)

    return payloads


class PaymentListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'payment_mode', 'fee_type']
    search_fields = [
        'student__first_name', 'student__surname', 'student__admission_number',
        'student__admission__admission_code',
        'admission__first_name', 'admission__surname', 'admission__admission_code',
        'transaction_ref', 'receipt_number',
    ]
    ordering_fields = '__all__'

    def get(self, request):
        queryset = _base_payment_queryset(include_refunds=False)

        if getattr(request.user, 'organization', None):
            queryset = queryset.filter(
                Q(student__branch__organization=request.user.organization) |
                Q(admission__branch__organization=request.user.organization)
            )

        student_id = request.GET.get('student_id') or request.GET.get('student')
        admission_id = request.GET.get('admission_id') or request.GET.get('admission')
        payment_status = request.GET.get('status')
        payment_mode = request.GET.get('payment_mode')
        fee_type_filter = request.GET.get('fee_type')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')

        if student_id:
            queryset = queryset.filter(
                Q(student_id=student_id) | Q(admission__student_profile__id=student_id)
            )
        if admission_id:
            clean_adm = str(admission_id).strip()
            lookup = (
                Q(admission__admission_code__iexact=clean_adm)
                | Q(student__admission__admission_code__iexact=clean_adm)
                | Q(student__admission_number__iexact=clean_adm)
            )
            if clean_adm.isdigit():
                adm_pk = int(clean_adm)
                lookup |= Q(admission_id=adm_pk) | Q(student__admission_id=adm_pk)
            elif clean_adm.upper().startswith('IIPS-'):
                num_part = clean_adm.split('-')[-1].lstrip('0')
                if num_part.isdigit():
                    adm_pk = int(num_part)
                    lookup |= Q(admission_id=adm_pk) | Q(student__admission_id=adm_pk)
            queryset = queryset.filter(lookup)
        if payment_status:
            queryset = queryset.filter(status=payment_status)
        if payment_mode:
            queryset = queryset.filter(payment_mode=payment_mode)
        if fee_type_filter:
            queryset = queryset.filter(fee_type=fee_type_filter)
        if date_from:
            queryset = queryset.filter(payment_date__gte=date_from[:10])
        if date_to:
            queryset = queryset.filter(payment_date__lte=date_to[:10])

        queryset = apply_filters(self, request, queryset)

        # Group payments by student / admission while preserving queryset ordering
        grouped_map = {}
        for payment in queryset:
            admission = payment.admission
            if admission is None and payment.student_id and getattr(payment.student, 'admission_id', None):
                admission = payment.student.admission

            student = payment.student
            if student is None and admission is not None:
                try:
                    student = admission.student_profile
                except Exception:
                    student = None

            if admission is not None:
                group_key = ('admission', admission.id)
            elif student is not None:
                group_key = ('student', str(student.id))
            else:
                group_key = ('payment', str(payment.id))

            entry = grouped_map.get(group_key)
            if entry is None:
                entry = {
                    'key': group_key,
                    'admission': admission,
                    'student': student,
                    'payments': [],
                }
                grouped_map[group_key] = entry
            else:
                if entry['admission'] is None and admission is not None:
                    entry['admission'] = admission
                if entry['student'] is None and student is not None:
                    entry['student'] = student

            entry['payments'].append(payment)

        grouped_entries = list(grouped_map.values())

        paginator = StandardPagination()
        page = paginator.paginate_queryset(grouped_entries, request)
        page_entries = page if page is not None else grouped_entries

        payloads = _build_grouped_payment_payloads(page_entries, include_payments=False)
        serializer = GroupedStudentPaymentSummarySerializer(
            payloads, many=True, context={'request': request}
        )

        if page is not None:
            return Response({
                'success': True,
                'count': paginator.page.paginator.count,
                'next': paginator.get_next_link(),
                'previous': paginator.get_previous_link(),
                'page_size': paginator.get_page_size(request),
                'data': serializer.data,
            }, status=status.HTTP_200_OK)

        return Response({
            'success': True,
            'count': len(grouped_entries),
            'next': None,
            'previous': None,
            'page_size': len(serializer.data),
            'data': serializer.data,
        }, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = PaymentCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'message': 'Please fix the errors below.', 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payment = serializer.save(
            recorded_by=request.user if request.user.is_authenticated else None,
        )

        # Update StudentFee paid amount
        update_student_fee_status(payment.student_fee_id)

        # If linked to installment item, check if paid
        if payment.installment_item_id:
            try:
                mark_installment_paid(payment.installment_item_id)
            except Exception as e:
                logger.error(f'Failed to mark installment paid: {e}')

        # Notify admins if approval pending
        if payment.status == 'approval_pending':
            from core.utils import notify_users_by_role
            is_icsi_pay = (getattr(payment, 'fee_type', 'institute') == 'icsi')
            target_student_name = (
                payment.student.first_name
                if payment.student
                else (payment.admission.first_name if payment.admission else 'Student')
            )
            notify_roles = ['front_desk', 'accountant', 'super_admin'] if (is_icsi_pay or payment.payment_mode == 'cash') else ['super_admin', 'branch_manager']
            notif_title = 'ICSI Cash Payment Approval Required' if is_icsi_pay else 'Payment Approval Required'
            notif_body = (
                f"A new ICSI cash payment of ₹{payment.amount} by {target_student_name} requires approval."
                if is_icsi_pay
                else f"A new payment of ₹{payment.amount} by {target_student_name} requires approval."
            )
            notify_users_by_role(
                roles=notify_roles,
                title=notif_title,
                body=notif_body,
                organization=payment.student.branch.organization if getattr(payment.student, 'branch', None) else None,
                branch=payment.student.branch if getattr(payment.student, 'branch', None) else None,
                metadata={
                    'payment_id': str(payment.id),
                    'fee_type': payment.fee_type,
                    'type': 'payment_approval_pending',
                },
                email_subject='Pending ICSI Payment Approval' if is_icsi_pay else 'Pending Payment Approval',
                notification_type='fees',
                action_required=True,
            )
            admission = payment.admission or (getattr(payment.student, 'admission', None) if payment.student else None)
            if admission:
                proof_url = None
                if payment.payment_proof:
                    try:
                        proof_url = request.build_absolute_uri(payment.payment_proof.url)
                    except Exception:
                        proof_url = str(payment.payment_proof)
                if is_icsi_pay:
                    admission.add_payment_history_entry('payment_approval_pending', {
                        'fee_type': 'icsi',
                        'fee_type_display': 'ICSI Fee',
                        'payment_choice': payment.payment_mode,
                        'payment_type': 'icsi_fees',
                        'payment_type_display': 'ICSI Fees',
                        'amount': float(payment.amount),
                        'amount_to_pay': float(payment.amount),
                        'icsi_fees_total': float(admission.icsi_fees_total),
                        'icsi_fees_paid': float(admission.icsi_fees_paid),
                        'icsi_fees_remaining': float(admission.icsi_fees_remaining),
                        'transaction_id': payment.transaction_ref,
                        'receipt_number': payment.receipt_number,
                        'status': 'approval_pending',
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'date': timezone.now().date().isoformat(),
                        'note': payment.note or "ICSI fee cash payment recorded. Pending approval.",
                    })
                else:
                    admission.add_payment_history_entry('payment_approval_pending', {
                        'fee_type': 'institute',
                        'fee_type_display': 'Institute Fee',
                        'payment_choice': payment.payment_mode,
                        'payment_type': admission.payment_type,
                        'payment_type_display': admission.get_payment_type_display(),
                        'amount': float(payment.amount),
                        'total_fees': float(admission.total_fees),
                        'remaining_fees': float(admission.remaining_fees),
                        'transaction_id': payment.transaction_ref,
                        'receipt_number': payment.receipt_number,
                        'status': 'approval_pending',
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'date': timezone.now().date().isoformat(),
                        'note': f"Manual {payment.payment_mode} payment recorded in Student Fees. Pending approval.",
                    })

        return Response(
            {'success': True, 'message': 'Payment recorded.',
             'data': PaymentDetailSerializer(payment, context={'request': request}).data},
            status=status.HTTP_201_CREATED,
        )


class StudentPaymentDetailView(APIView):
    """
    Returns detailed payment summary and full nested `payments` array for a single
    admission identified by `admission_id` (GET /api/v1/payments/<admission_id>/).
    """

    def get(self, request, admission_id):
        from onboarding.models import Admission

        user_org = getattr(request.user, 'organization', None)
        adm_qs = Admission.objects.select_related(
            'branch',
            'fee_structure',
            'fee_structure__course',
            'fee_structure__batch',
            'student_profile',
            'student_profile__batch',
            'student_profile__batch__course',
        ).prefetch_related(
            'student_profile__student_fees__fee_structure__course',
            'student_profile__student_fees__fee_structure__batch',
        ).filter(id=admission_id)
        if user_org:
            adm_qs = adm_qs.filter(branch__organization=user_org)

        admission = adm_qs.first()
        if admission is None:
            return Response(
                {'success': False, 'message': 'Admission payment record not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            student = admission.student_profile
        except Exception:
            student = None

        if student is not None:
            from .razorpay_service import sync_student_fee_razorpay_links
            for sf in StudentFee.objects.select_related('student', 'student__admission').filter(student=student):
                sync_student_fee_razorpay_links(sf)

        payment_q = Q(admission=admission) | Q(student__admission=admission)
        if student is not None:
            payment_q |= Q(student=student)

        payments_qs = _base_payment_queryset(include_refunds=True).filter(payment_q).distinct()

        payment_status = request.GET.get('status')
        payment_mode = request.GET.get('payment_mode')
        fee_type_filter = request.GET.get('fee_type')
        date_from = request.GET.get('date_from')
        date_to = request.GET.get('date_to')
        if payment_status:
            payments_qs = payments_qs.filter(status=payment_status)
        if payment_mode:
            payments_qs = payments_qs.filter(payment_mode=payment_mode)
        if fee_type_filter:
            payments_qs = payments_qs.filter(fee_type=fee_type_filter)
        if date_from:
            payments_qs = payments_qs.filter(payment_date__gte=date_from[:10])
        if date_to:
            payments_qs = payments_qs.filter(payment_date__lte=date_to[:10])

        entry = {
            'key': ('admission', admission.id),
            'admission': admission,
            'student': student,
            'payments': list(payments_qs),
        }

        payload = _build_grouped_payment_payloads([entry], include_payments=True)[0]
        serializer = GroupedStudentPaymentSerializer(payload, context={'request': request})
        return Response({'success': True, 'data': serializer.data}, status=status.HTTP_200_OK)


class PaymentDetailView(APIView):

    def _get(self, request, pk):
        try:
            queryset = Payment.objects.select_related('student', 'student_fee', 'admission').all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(
                    Q(student__branch__organization=request.user.organization) |
                    Q(admission__branch__organization=request.user.organization)
                )
            return queryset.get(pk=pk)
        except Payment.DoesNotExist:
            return None

    def get(self, request, pk):
        obj = self._get(request, pk)
        if obj is None:
            return Response({'success': False, 'message': 'Payment not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'data': PaymentDetailSerializer(obj).data})


def _mark_payment_notifications_read(payment, admission=None, user=None, step=None, is_final=False, action_status='approved'):
    """Marks pending payment (and linked admission) approval notifications as read on action."""
    try:
        from chat.notifications import mark_approval_notification_as_read
        mark_approval_notification_as_read(
            approval_type='payment',
            record_id=payment.id,
            user=user,
            step=step,
            is_final=is_final,
            action_status=action_status,
        )
        if admission:
            mark_approval_notification_as_read(
                approval_type='admission',
                record_id=admission.id,
                user=user,
                step=step,
                is_final=is_final,
                action_status=action_status,
            )
    except Exception as notif_e:
        logger.error(f"[PaymentVerify] mark_approval_notification_as_read error: {notif_e}")


class PaymentVerifyView(APIView):

    def post(self, request, pk):
        role = getattr(request.user, 'role', '') if (request.user and request.user.is_authenticated) else ''
        from onboarding.notifications import user_has_payment_role

        is_super_admin = user_has_payment_role(request.user, {'super_admin'})
        is_accountant = user_has_payment_role(request.user, {'accountant'})
        is_front_desk = user_has_payment_role(request.user, {'front_desk'})

        if not (is_super_admin or is_accountant or is_front_desk):
            return Response(
                {
                    'success': False,
                    'message': 'Permission denied. Only Front Desk, Accountant, or Super Admin can verify payments.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            queryset = Payment.objects.select_related(
                'installment_item__plan', 'student_fee', 'student',
                'admission', 'admission__branch', 'deposit_bank_account',
            ).all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(
                    Q(student__branch__organization=request.user.organization) |
                    Q(admission__branch__organization=request.user.organization)
                )
            payment = queryset.get(pk=pk)
        except Payment.DoesNotExist:
            return Response({'success': False, 'message': 'Payment not found.'}, status=status.HTTP_400_BAD_REQUEST)

        mode_lower = (payment.payment_mode or '').strip().lower()
        is_cash = mode_lower == 'cash'
        is_cheque = mode_lower in ('cheque', 'check')
        is_icsi_payment = (getattr(payment, 'fee_type', 'institute') == 'icsi')

        # Front Desk is authorized to handle cash payments and mark cheque payments as collected
        if not (is_cash or is_cheque) and not (is_super_admin or is_accountant):
            return Response(
                {
                    'success': False,
                    'message': 'Permission denied. Front Desk can only process cash payments and mark cheque payments as collected; other payments require Accountant or Super Admin.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        if payment.status not in ('approval_pending', 'received', 'collected', 'deposited', 'level_1_approved'):
            return Response(
                {'success': False, 'message': f'Payment is already {payment.status}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from students.models import CourseUpgrade
        is_upgrade_fee = bool(
            payment.student_fee_id
            and CourseUpgrade.objects.filter(student_fee_id=payment.student_fee_id).exists()
        )
        admission = None if is_upgrade_fee else (
            payment.admission or (
                payment.student.admission if getattr(payment, 'student', None) and hasattr(payment.student, 'admission') else None
            )
        )
        is_level1_role = (is_accountant and not is_super_admin)

        # Prevent approving/verifying payments linked to pending_approval installment plans.
        if payment.installment_item and payment.installment_item.plan.status == 'pending_approval':
            plan = payment.installment_item.plan
            return Response(
                {
                    'success': False,
                    'message': 'Cannot approve/verify this payment before the associated InstallmentPlan is approved.',
                    'errors': {'installment_plan': f'Plan {plan.id} is pending approval (approved_by not set).'}
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = PaymentVerifySerializer(data=request.data)
        if not serializer.is_valid():
            return Response({'success': False, 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)

        new_status = serializer.validated_data['status']
        note = serializer.validated_data.get('note', '')

        proof_url = None
        if payment.payment_proof:
            try:
                proof_url = request.build_absolute_uri(payment.payment_proof.url) if request else payment.payment_proof.url
            except Exception:
                proof_url = str(payment.payment_proof)

        verifier_name = (
            getattr(request.user, 'name', None) or getattr(request.user, 'email', None) or getattr(request.user, 'username', None)
            if (request.user and request.user.is_authenticated)
            else 'Admin/Accountant'
        )
        role_label = (
            getattr(request.user, 'get_role_display', lambda: role)()
            if (request.user and request.user.is_authenticated)
            else role.replace('_', ' ').title()
        )

        # ── CASH PAYMENT 2-STAGE FLOW: approval_pending -> received (Front Desk / Accountant) -> approved (Super Admin only)
        if is_cash:
            if new_status in ('collected', 'deposited', 'credited', 'bounced'):
                return Response(
                    {'success': False, 'message': f"'{new_status}' status is only applicable to cheque payments."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if new_status == 'received':
                if payment.status == 'received':
                    return Response(
                        {
                            'success': False,
                            'message': 'Cash payment is already marked as received. Pending final approval by Super Admin.',
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                payment.status = 'received'
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = timezone.now()
                if note:
                    payment.note = note
                payment.save(update_fields=['status', 'verified_by', 'verified_at', 'note'])

                received_note = note or (
                    f'ICSI cash payment marked as received by {role_label} via Payment Tab.'
                    if is_icsi_payment
                    else f'Cash payment marked as received by {role_label} via Payment Tab.'
                )
                if admission:
                    from onboarding.utils import AdmissionService
                    if not is_icsi_payment and admission.status in ('approval_pending', 'payment_submitted', 'payment_pending'):
                        AdmissionService.update_status(
                            admission=admission,
                            new_status='approved',
                            note=received_note,
                            user=request.user,
                        )

                    received_history_payload = {
                        'fee_type': 'icsi' if is_icsi_payment else 'institute',
                        'fee_type_display': 'ICSI Fee' if is_icsi_payment else 'Institute Fee',
                        'payment_choice': payment.payment_mode,
                        'payment_type': 'icsi_fees' if is_icsi_payment else getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': (
                            'ICSI Fees'
                            if is_icsi_payment
                            else (admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '')
                        ),
                        'amount': float(payment.amount),
                        'amount_to_pay': float(payment.amount),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': payment.transaction_ref,
                        'receipt_number': payment.receipt_number,
                        'status': 'received',
                        'level': 1,
                        'approver_role': role,
                        'verified_by': verifier_name,
                        'verified_at': timezone.now().isoformat(),
                        'date': timezone.now().date().isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': received_note,
                    }
                    if is_icsi_payment:
                        received_history_payload['icsi_fees_total'] = float(admission.icsi_fees_total)
                        received_history_payload['icsi_fees_paid'] = float(admission.icsi_fees_paid)
                        received_history_payload['icsi_fees_remaining'] = float(admission.icsi_fees_remaining)
                    admission.update_current_payment_history_entry('payment_received', received_history_payload)

                    if not is_icsi_payment:
                        try:
                            from onboarding.notifications import send_payment_verification_whatsapp
                            send_payment_verification_whatsapp(admission, level=2)
                        except Exception as exc:
                            logger.error(f"Failed to dispatch Level 2 WhatsApp: {exc}")

                # Mark Step-1 pending payment/admission notifications as read before notifying Super Admin
                _mark_payment_notifications_read(
                    payment,
                    admission=admission,
                    user=request.user if request.user.is_authenticated else None,
                    step=1,
                    is_final=False,
                )

                # Notify Super Admins via in-app/email
                try:
                    from core.utils import notify_users_by_role
                    target_name = (
                        f"{admission.first_name} {admission.surname}".strip()
                        if admission
                        else (payment.student.full_name if payment.student else 'Student')
                    )
                    target_branch = (
                        getattr(admission, 'branch', None)
                        or getattr(payment.student, 'branch', None)
                    )
                    target_org = getattr(target_branch, 'organization', None) if target_branch else None
                    notify_users_by_role(
                        roles=['super_admin'],
                        title='ICSI Cash Payment Received — Approval Required' if is_icsi_payment else 'Cash Payment Received — Approval Required',
                        body=(
                            f"ICSI cash payment of ₹{payment.amount} for {target_name} was marked as received by {role_label} and requires Super Admin approval."
                            if is_icsi_payment
                            else f"Cash payment of ₹{payment.amount} for {target_name} was marked as received by {role_label} and requires Super Admin approval."
                        ),
                        organization=target_org,
                        branch=target_branch,
                        metadata={
                            'payment_id': str(payment.id),
                            'admission_id': str(admission.id) if admission else '',
                            'fee_type': payment.fee_type,
                            'step': 'level_2_approval',
                            'type': 'payment_approval_pending',
                        },
                        email_subject=f"{'ICSI ' if is_icsi_payment else ''}Cash Payment Approval Required: {target_name}",
                        notification_type='fees',
                        action_required=True,
                    )
                except Exception as exc:
                    logger.error(f"Failed to notify super_admin: {exc}")

                return Response({
                    'success': True,
                    'message': (
                        f'ICSI cash payment marked as received by {role_label}. Pending final approval by Super Admin.'
                        if is_icsi_payment
                        else f'Cash payment marked as received by {role_label}. Pending final approval by Super Admin.'
                    ),
                    'data': PaymentDetailSerializer(payment, context={'request': request}).data,
                }, status=status.HTTP_200_OK)

            elif new_status in ('approved', 'verified'):
                if not is_super_admin:
                    return Response(
                        {
                            'success': False,
                            'message': "Permission denied. Only Super Admin can approve cash payments. Front Desk and Accountant can mark cash payments as 'received' or 'rejected'.",
                        },
                        status=status.HTTP_403_FORBIDDEN,
                    )

                # Super Admin can approve directly from approval_pending OR after received — no second approval needed
                payment.status = 'approved'
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = timezone.now()
                if note:
                    payment.note = note
                payment.save(update_fields=['status', 'verified_by', 'verified_at', 'note'])

                final_note = note or (
                    'ICSI cash payment approved by Super Admin via Payment Tab.'
                    if is_icsi_payment
                    else 'Cash payment approved by Super Admin via Payment Tab.'
                )
                if admission and not is_icsi_payment:
                    from onboarding.utils import AdmissionService
                    if admission.status != 'enrolled':
                        AdmissionService.update_status(
                            admission=admission,
                            new_status='enrolled',
                            note=final_note,
                            user=request.user,
                        )

                        from auth_user.models import User
                        student_user = User.objects.filter(
                            email__iexact=admission.email, role='student'
                        ).first()

                        if student_user and not payment.student:
                            try:
                                from students.utils import StudentService
                                student = StudentService.create_from_admission(
                                    admission=admission,
                                    user=student_user,
                                    acting_user=request.user,
                                )
                                payment.student = student
                                if not payment.student_fee and hasattr(student, 'student_fees'):
                                    payment.student_fee = student.student_fees.first()
                                payment.save(update_fields=['student', 'student_fee'])
                            except Exception as exc:
                                logger.error(f"Failed to auto-create student from admission in PaymentVerifyView: {exc}")

                if not payment.student_fee and payment.student and hasattr(payment.student, 'student_fees'):
                    payment.student_fee = payment.student.student_fees.first()
                    payment.save(update_fields=['student_fee'])

                if payment.student_fee_id:
                    update_student_fee_status(payment.student_fee_id)

                if payment.installment_item_id and not is_icsi_payment:
                    try:
                        mark_installment_paid(payment.installment_item_id)
                    except Exception as e:
                        logger.error(f'Failed to mark installment paid: {e}')

                if admission:
                    approved_history_payload = {
                        'fee_type': 'icsi' if is_icsi_payment else 'institute',
                        'fee_type_display': 'ICSI Fee' if is_icsi_payment else 'Institute Fee',
                        'payment_choice': payment.payment_mode,
                        'payment_type': 'icsi_fees' if is_icsi_payment else getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': (
                            'ICSI Fees'
                            if is_icsi_payment
                            else (admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '')
                        ),
                        'amount': float(payment.amount),
                        'amount_to_pay': float(payment.amount),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': payment.transaction_ref,
                        'receipt_number': payment.receipt_number,
                        'status': 'approved',
                        'level': 2,
                        'approver_role': 'super_admin',
                        'verified_by': verifier_name,
                        'verified_at': timezone.now().isoformat(),
                        'date': timezone.now().date().isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': final_note,
                    }
                    if is_icsi_payment:
                        approved_history_payload['icsi_fees_total'] = float(admission.icsi_fees_total)
                        approved_history_payload['icsi_fees_paid'] = float(admission.icsi_fees_paid)
                        approved_history_payload['icsi_fees_remaining'] = float(admission.icsi_fees_remaining)
                    admission.update_current_payment_history_entry('payment_approved', approved_history_payload)

                send_payment_receipt(payment)

                _mark_payment_notifications_read(payment, admission=admission, is_final=True)

                return Response({
                    'success': True,
                    'message': 'ICSI cash payment approved successfully.' if is_icsi_payment else 'Cash payment approved successfully.',
                    'data': PaymentDetailSerializer(payment, context={'request': request}).data,
                }, status=status.HTTP_200_OK)

            elif new_status == 'rejected':
                if payment.status == 'received' and not is_super_admin:
                    return Response(
                        {
                            'success': False,
                            'message': 'Cash payment is already marked as received. Only Super Admin can approve or reject it now.',
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                # Fall through to shared rejection handler below

        # ── CHEQUE PAYMENT FLOW: approval_pending -> collected (Front Desk / Accountant / Super Admin) -> deposited -> credited / bounced (Accountant & Super Admin)
        if is_cheque:
            if not (is_super_admin or is_accountant) and new_status != 'collected':
                return Response(
                    {
                        'success': False,
                        'message': "Permission denied. Front Desk can only mark cheque payments as 'collected'. Depositing, crediting, bouncing, or rejecting requires Accountant or Super Admin.",
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            if new_status in ('received', 'approved', 'verified'):
                return Response(
                    {
                        'success': False,
                        'message': "Cheque payments use statuses: 'collected', 'deposited', 'credited', 'bounced', or 'rejected'.",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if new_status == 'collected':
                if payment.status != 'approval_pending':
                    return Response(
                        {'success': False, 'message': f"Cheque cannot be marked as 'collected' from '{payment.status}'."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                now_ts = timezone.now()
                payment.status = 'collected'
                payment.collected_at = now_ts
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = now_ts
                if note:
                    payment.note = note
                payment.save(update_fields=['status', 'collected_at', 'verified_by', 'verified_at', 'note'])

                collected_note = note or f'Cheque collected by {role_label}.'
                if admission:
                    admission.update_current_payment_history_entry('payment_collected', {
                        'payment_choice': payment.payment_mode,
                        'payment_type': getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '',
                        'amount': float(payment.amount),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': payment.transaction_ref,
                        'receipt_number': payment.receipt_number,
                        'status': 'collected',
                        'approver_role': role,
                        'verified_by': verifier_name,
                        'collected_at': now_ts.isoformat(),
                        'date': now_ts.date().isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': collected_note,
                    })

                _mark_payment_notifications_read(
                    payment,
                    admission=admission,
                    user=request.user if request.user.is_authenticated else None,
                    step=1,
                    is_final=False,
                )

                return Response({
                    'success': True,
                    'message': 'Cheque marked as collected successfully.',
                    'data': PaymentDetailSerializer(payment, context={'request': request}).data,
                }, status=status.HTTP_200_OK)

            elif new_status == 'deposited':
                if payment.status != 'collected':
                    return Response(
                        {'success': False, 'message': "Cheque must be marked as 'collected' before it can be marked as 'deposited'."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                vdata = serializer.validated_data
                payer_bank_name = (vdata.get('payer_bank_name') or '').strip()
                cheque_number = (vdata.get('cheque_number') or '').strip()
                name_on_cheque = (vdata.get('name_on_cheque') or '').strip()
                cheque_date = vdata.get('cheque_date')
                deposited_amount = vdata.get('deposited_amount') if vdata.get('deposited_amount') is not None else vdata.get('amount')
                deposit_bank_id = vdata.get('deposit_bank_account') or vdata.get('bank_account')
                deposit_date = vdata.get('deposit_date') or timezone.now().date()
                deposit_slip = vdata.get('deposit_slip')

                missing_errors = {}
                if not payer_bank_name:
                    missing_errors['payer_bank_name'] = 'Payer bank name is required when marking cheque as deposited.'
                if not cheque_number:
                    missing_errors['cheque_number'] = 'Cheque number is required when marking cheque as deposited.'
                if not name_on_cheque:
                    missing_errors['name_on_cheque'] = 'Name on cheque is required when marking cheque as deposited.'
                if not cheque_date:
                    missing_errors['cheque_date'] = 'Cheque date is required when marking cheque as deposited.'
                if deposited_amount is None or Decimal(str(deposited_amount)) <= Decimal('0'):
                    missing_errors['deposited_amount'] = 'A valid deposited amount (> 0) is required.'
                if not deposit_bank_id:
                    missing_errors['deposit_bank_account'] = 'Deposit bank account ID is required.'

                bank_account_obj = None
                if deposit_bank_id:
                    try:
                        bank_account_obj = BankAccount.objects.get(pk=deposit_bank_id, is_active=True)
                    except BankAccount.DoesNotExist:
                        missing_errors['deposit_bank_account'] = 'Selected bank account does not exist or is inactive.'
                    else:
                        if not bank_account_obj.is_available_for_credit:
                            missing_errors['deposit_bank_account'] = (
                                f"Bank account '{bank_account_obj.name}' has reached its payment limit "
                                f"(₹{bank_account_obj.max_payment_amount}). Please select another bank account."
                            )

                if missing_errors:
                    return Response(
                        {'success': False, 'message': 'Please fill all required cheque deposit details.', 'errors': missing_errors},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                now_ts = timezone.now()
                deposited_amount = Decimal(str(deposited_amount))
                payment.status = 'deposited'
                payment.payer_bank_name = payer_bank_name
                payment.cheque_number = cheque_number
                payment.transaction_ref = cheque_number
                payment.name_on_cheque = name_on_cheque
                payment.cheque_date = cheque_date
                payment.deposited_amount = deposited_amount
                payment.amount = deposited_amount
                payment.deposit_bank_account = bank_account_obj
                payment.deposit_date = deposit_date
                if deposit_slip:
                    payment.deposit_slip = deposit_slip
                payment.deposited_at = now_ts
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = now_ts
                if note:
                    payment.note = note
                payment.save()

                deposit_note = note or f"Cheque #{cheque_number} deposited into {bank_account_obj.name} ({bank_account_obj.bank_name}) by {role_label}."
                if admission:
                    admission.update_current_payment_history_entry('payment_deposited', {
                        'payment_choice': payment.payment_mode,
                        'payment_type': getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '',
                        'amount': float(deposited_amount),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': cheque_number,
                        'cheque_number': cheque_number,
                        'payer_bank_name': payer_bank_name,
                        'name_on_cheque': name_on_cheque,
                        'cheque_date': cheque_date.isoformat(),
                        'deposit_date': deposit_date.isoformat(),
                        'deposit_bank_account_id': str(bank_account_obj.id),
                        'deposit_bank_account_name': f"{bank_account_obj.name} — {bank_account_obj.bank_name}",
                        'receipt_number': payment.receipt_number,
                        'status': 'deposited',
                        'approver_role': role,
                        'verified_by': verifier_name,
                        'deposited_at': now_ts.isoformat(),
                        'date': deposit_date.isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': deposit_note,
                    })

                return Response({
                    'success': True,
                    'message': 'Cheque marked as deposited successfully.',
                    'data': PaymentDetailSerializer(payment, context={'request': request}).data,
                }, status=status.HTTP_200_OK)

            elif new_status == 'credited':
                if payment.status != 'deposited':
                    return Response(
                        {'success': False, 'message': "Cheque must be marked as 'deposited' before it can be marked as 'credited'."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                now_ts = timezone.now()
                credit_amt = Decimal(str(payment.deposited_amount or payment.amount or 0))
                updated_bank = None
                cycle_reset = False

                with transaction.atomic():
                    if payment.deposit_bank_account_id:
                        bank = BankAccount.objects.select_for_update().get(pk=payment.deposit_bank_account_id)
                        if not bank.is_available_for_credit:
                            return Response(
                                {
                                    'success': False,
                                    'message': (
                                        f"Bank account '{bank.name}' has reached its payment limit "
                                        f"(₹{bank.max_payment_amount}) and cannot be credited."
                                    ),
                                    'errors': {
                                        'deposit_bank_account': (
                                            f"Bank account '{bank.name}' has reached its payment limit."
                                        ),
                                    },
                                },
                                status=status.HTTP_400_BAD_REQUEST,
                            )
                        bank.credited_amount = Decimal(str(bank.credited_amount or 0)) + credit_amt
                        bank.total_credited_amount = Decimal(str(bank.total_credited_amount or 0)) + credit_amt
                        bank.save()
                        cycle_reset = BankAccount.reset_all_limited_accounts_if_exhausted()
                        if cycle_reset:
                            bank.refresh_from_db()
                        updated_bank = bank

                    payment.status = 'credited'
                    payment.credited_at = now_ts
                    payment.verified_by = request.user if request.user.is_authenticated else None
                    payment.verified_at = now_ts
                    if note:
                        payment.note = note
                    payment.save(update_fields=['status', 'credited_at', 'verified_by', 'verified_at', 'note'])

                final_note = note or f'Cheque #{payment.cheque_number or payment.transaction_ref} credited by {role_label}.'
                if admission:
                    from onboarding.utils import AdmissionService
                    if admission.status != 'enrolled':
                        AdmissionService.update_status(
                            admission=admission,
                            new_status='enrolled',
                            note=final_note,
                            user=request.user,
                        )

                    from auth_user.models import User
                    student_user = User.objects.filter(
                        email__iexact=admission.email, role='student'
                    ).first()

                    if student_user and not payment.student:
                        try:
                            from students.utils import StudentService
                            existing_student = getattr(admission, 'student_profile', None)
                            if existing_student:
                                student = existing_student
                            else:
                                student = StudentService.create_from_admission(
                                    admission=admission,
                                    user=student_user,
                                    acting_user=request.user,
                                )
                            payment.student = student
                            if not payment.student_fee and hasattr(student, 'student_fees'):
                                payment.student_fee = student.student_fees.first()
                            payment.save(update_fields=['student', 'student_fee'])
                        except Exception as exc:
                            logger.error(f"Failed to auto-create student from admission on cheque credit: {exc}")

                if not payment.student_fee and payment.student and hasattr(payment.student, 'student_fees'):
                    payment.student_fee = payment.student.student_fees.first()
                    payment.save(update_fields=['student_fee'])

                if admission:
                    admission.update_current_payment_history_entry('payment_approved', {
                        'payment_choice': payment.payment_mode,
                        'payment_type': getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '',
                        'amount': float(credit_amt),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': payment.cheque_number or payment.transaction_ref,
                        'cheque_number': payment.cheque_number,
                        'payer_bank_name': payment.payer_bank_name,
                        'name_on_cheque': payment.name_on_cheque,
                        'receipt_number': payment.receipt_number,
                        'status': 'credited',
                        'approver_role': role,
                        'verified_by': verifier_name,
                        'credited_at': now_ts.isoformat(),
                        'verified_at': now_ts.isoformat(),
                        'date': now_ts.date().isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': final_note,
                    })

                if payment.student_fee_id:
                    update_student_fee_status(payment.student_fee_id)

                if payment.installment_item_id:
                    try:
                        mark_installment_paid(payment.installment_item_id)
                    except Exception as e:
                        logger.error(f'Failed to mark installment paid: {e}')

                send_payment_receipt(payment)

                _mark_payment_notifications_read(payment, admission=admission, is_final=True)

                resp_payload = {
                    'success': True,
                    'message': (
                        'Cheque credited successfully. All limited bank accounts reached capacity and have been reset.'
                        if cycle_reset
                        else 'Cheque credited successfully. Bank account updated and student enrolled.'
                    ),
                    'data': PaymentDetailSerializer(payment, context={'request': request}).data,
                    'bank_cycle_reset': cycle_reset,
                }
                if updated_bank is not None:
                    resp_payload['bank_account'] = BankAccountListSerializer(updated_bank).data
                return Response(resp_payload, status=status.HTTP_200_OK)

            elif new_status == 'bounced':
                if payment.status != 'deposited':
                    return Response(
                        {'success': False, 'message': "Cheque must be marked as 'deposited' before it can be marked as 'bounced'."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                now_ts = timezone.now()
                bounce_reason = (serializer.validated_data.get('bounce_reason') or note or '').strip()
                payment.status = 'bounced'
                payment.bounced_at = now_ts
                payment.bounce_reason = bounce_reason
                if note or bounce_reason:
                    payment.note = note or bounce_reason
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = now_ts
                payment.save(update_fields=['status', 'bounced_at', 'bounce_reason', 'note', 'verified_by', 'verified_at'])

                if payment.student_fee_id and getattr(payment, 'fee_type', 'institute') == 'institute':
                    sync_student_fee_after_24_hours(payment.student_fee)

                if admission:
                    admission.update_current_payment_history_entry('payment_bounced', {
                        'payment_choice': payment.payment_mode,
                        'payment_type': getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '',
                        'amount': float(payment.deposited_amount or payment.amount),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': payment.cheque_number or payment.transaction_ref,
                        'cheque_number': payment.cheque_number,
                        'payer_bank_name': payment.payer_bank_name,
                        'name_on_cheque': payment.name_on_cheque,
                        'receipt_number': payment.receipt_number,
                        'status': 'bounced',
                        'bounced_at': now_ts.isoformat(),
                        'bounce_reason': bounce_reason,
                        'verified_by': verifier_name,
                        'date': now_ts.date().isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': bounce_reason or 'Cheque bounced.',
                    })
                    if admission.status != 'enrolled':
                        from onboarding.utils import AdmissionService
                        AdmissionService.update_status(
                            admission=admission,
                            new_status='payment_pending',
                            note=bounce_reason or f'Cheque #{payment.cheque_number or payment.transaction_ref} bounced. Awaiting fresh payment.',
                            user=request.user,
                        )
                        admission.payment_choice = None
                        admission.payment_screenshot = None
                        admission.transaction_id = ''
                        admission.payment_submitted_at = None
                        admission.save(update_fields=[
                            'payment_choice', 'payment_screenshot', 'transaction_id', 'payment_submitted_at', 'updated_at'
                        ])

                recipients = []
                if payment.student:
                    recipients = get_recipient_emails(payment.student)
                elif payment.admission and getattr(payment.admission, 'email', None):
                    recipients = [payment.admission.email]

                if recipients:
                    try:
                        from core.sender import send_email
                        student_name = (
                            getattr(payment.student, 'first_name', None)
                            or (payment.admission.first_name if payment.admission else 'Student')
                        )
                        reason_text = bounce_reason or 'Cheque was returned/bounced by the bank.'
                        send_email(
                            to=recipients,
                            subject=f"Cheque Bounced - {payment.cheque_number or payment.receipt_number}",
                            text=(
                                f"Dear {student_name},\n\n"
                                f"Your cheque payment of ₹{payment.deposited_amount or payment.amount} "
                                f"(Cheque No: {payment.cheque_number or 'N/A'}) has bounced.\n"
                                f"Reason: {reason_text}\n\n"
                                f"Please contact the institute office to arrange an alternate payment.\n\n"
                                f"Best regards,\nInsight Institute"
                            ),
                        )
                    except Exception as mail_exc:
                        logger.error(f"Failed to send cheque bounce email: {mail_exc}")

                _mark_payment_notifications_read(payment, admission=admission, is_final=True, action_status='rejected')

                return Response({
                    'success': True,
                    'message': 'Cheque marked as bounced.',
                    'data': PaymentDetailSerializer(payment, context={'request': request}).data,
                }, status=status.HTTP_200_OK)

            elif new_status == 'rejected':
                if payment.status == 'deposited':
                    return Response(
                        {'success': False, 'message': "Deposited cheque cannot be rejected; mark it as 'credited' or 'bounced'."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                # Fall through to shared rejection handler below

        # ── OTHER NON-CASH / NON-CHEQUE PAYMENT FLOW (existing Accountant Level 1 -> Super Admin Level 2) ──
        if not is_cash and not is_cheque:
            if new_status in ('received', 'collected', 'deposited', 'credited', 'bounced'):
                return Response(
                    {'success': False, 'message': f"'{new_status}' status is not applicable to {payment.payment_mode} payments."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if admission and is_level1_role and payment.status == 'level_1_approved':
                return Response(
                    {
                        'success': False,
                        'message': 'Level 1 approval is already completed. Pending Level 2 (final) approval by Super Admin.',
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if not is_cash and not is_cheque and new_status in ('verified', 'approved'):
            if admission and is_level1_role:
                # ── LEVEL 1 APPROVAL (Accountant) ─────────────────────────────
                payment.status = 'level_1_approved'
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = timezone.now()
                payment.save(update_fields=['status', 'verified_by', 'verified_at'])

                from onboarding.utils import AdmissionService
                level1_note = note or f'Level 1 payment approval completed by {role_label} via Payment Tab.'
                if admission.status in ('approval_pending', 'payment_submitted', 'payment_pending'):
                    AdmissionService.update_status(
                        admission=admission,
                        new_status='approved',
                        note=level1_note,
                        user=request.user,
                    )

                admission.update_current_payment_history_entry('payment_verified', {
                    'payment_choice': payment.payment_mode,
                    'payment_type': getattr(admission, 'payment_type', 'full'),
                    'payment_type_display': admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '',
                    'amount': float(payment.amount),
                    'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                    'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                    'transaction_id': payment.transaction_ref,
                    'receipt_number': payment.receipt_number,
                    'status': 'level_1_approved',
                    'level': 1,
                    'approver_role': role,
                    'verified_by': verifier_name,
                    'verified_at': timezone.now().isoformat(),
                    'date': timezone.now().date().isoformat(),
                    'payment_screenshot': proof_url,
                    'payment_proof': proof_url,
                    'note': level1_note,
                })

                # Dispatch Level 2 WhatsApp notification to Super Admins
                try:
                    from onboarding.notifications import send_payment_verification_whatsapp
                    send_payment_verification_whatsapp(admission, level=2)
                except Exception as exc:
                    logger.error(f"Failed to dispatch Level 2 WhatsApp: {exc}")

                # Mark Step-1 pending payment/admission notifications as read before notifying Super Admin
                _mark_payment_notifications_read(
                    payment,
                    admission=admission,
                    user=request.user if request.user.is_authenticated else None,
                    step=1,
                    is_final=False,
                )

                # Notify Super Admins via in-app/email
                try:
                    from core.utils import notify_users_by_role
                    notify_users_by_role(
                        roles=['super_admin'],
                        title='Admission Payment Ready for Final Approval',
                        body=f"Payment for admission #{admission.id} ({admission.first_name} {admission.surname}) was verified by Accountant and requires Super Admin final approval.",
                        organization=admission.branch.organization if getattr(admission, 'branch', None) else None,
                        branch=admission.branch if getattr(admission, 'branch', None) else None,
                        metadata={
                            'payment_id': str(payment.id),
                            'admission_id': str(admission.id),
                            'admission_code': getattr(admission, 'admission_code', '') or '',
                            'step': 'level_2_approval',
                            'type': 'payment_approval_pending',
                        },
                        email_subject=f'Final Approval Required: Admission #{admission.id}',
                        notification_type='admission',
                        action_required=True,
                    )
                except Exception as exc:
                    logger.error(f"Failed to notify super_admin: {exc}")

                return Response({
                    'success': True,
                    'message': 'Level 1 payment approval completed by Accountant. Pending Level 2 (final) approval by Super Admin.',
                    'data': PaymentDetailSerializer(payment).data,
                }, status=status.HTTP_200_OK)

            else:
                # ── LEVEL 2 (FINAL) APPROVAL (Super Admin) ────────────────────
                payment.status = 'verified'
                payment.verified_by = request.user if request.user.is_authenticated else None
                payment.verified_at = timezone.now()
                payment.save(update_fields=['status', 'verified_by', 'verified_at'])

                final_note = note or 'Level 2 final payment approval completed by Super Admin via Payment Tab.'
                if admission:
                    from onboarding.utils import AdmissionService
                    if admission.status != 'enrolled':
                        AdmissionService.update_status(
                            admission=admission,
                            new_status='enrolled',
                            note=final_note,
                            user=request.user,
                        )

                        from auth_user.models import User
                        student_user = User.objects.filter(
                            email__iexact=admission.email, role='student'
                        ).first()

                        if student_user and not payment.student:
                            try:
                                from students.utils import StudentService
                                student = StudentService.create_from_admission(
                                    admission=admission,
                                    user=student_user,
                                    acting_user=request.user,
                                )
                                payment.student = student
                                if not payment.student_fee and hasattr(student, 'student_fees'):
                                    payment.student_fee = student.student_fees.first()
                                payment.save(update_fields=['student', 'student_fee'])
                            except Exception as exc:
                                logger.error(f"Failed to auto-create student from admission in PaymentVerifyView: {exc}")

                if not payment.student_fee and payment.student and hasattr(payment.student, 'student_fees'):
                    payment.student_fee = payment.student.student_fees.first()
                    payment.save(update_fields=['student_fee'])

                if admission:
                    admission.update_current_payment_history_entry('payment_approved', {
                        'payment_choice': payment.payment_mode,
                        'payment_type': getattr(admission, 'payment_type', 'full'),
                        'payment_type_display': admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '',
                        'amount': float(payment.amount),
                        'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                        'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                        'transaction_id': payment.transaction_ref,
                        'receipt_number': payment.receipt_number,
                        'status': 'verified',
                        'level': 2,
                        'approver_role': 'super_admin',
                        'verified_by': verifier_name,
                        'verified_at': timezone.now().isoformat(),
                        'date': timezone.now().date().isoformat(),
                        'payment_screenshot': proof_url,
                        'payment_proof': proof_url,
                        'note': final_note,
                    })

                # Recalculate student fee status if student_fee exists
                if payment.student_fee_id:
                    update_student_fee_status(payment.student_fee_id)

                # If linked to installment item, check if paid
                if payment.installment_item_id:
                    try:
                        mark_installment_paid(payment.installment_item_id)
                    except Exception as e:
                        logger.error(f'Failed to mark installment paid: {e}')

                send_payment_receipt(payment)

                _mark_payment_notifications_read(payment, admission=admission, is_final=True)

                return Response({
                    'success': True,
                    'message': 'Payment verified and approved successfully.',
                    'data': PaymentDetailSerializer(payment).data,
                }, status=status.HTTP_200_OK)

        elif new_status == 'rejected':
            is_admission_form_payment = bool(
                admission is not None
                and not is_upgrade_fee
                and not is_icsi_payment
                and admission.status != 'enrolled'
                and not (payment.student_fee_id and payment.admission_id is None)
            )

            payment.status = 'rejected'
            payment.note = note
            payment.verified_by = request.user if request.user.is_authenticated else None
            payment.verified_at = timezone.now()
            payment.save(update_fields=['status', 'note', 'verified_by', 'verified_at'])

            if payment.student_fee_id and not is_icsi_payment:
                sync_student_fee_after_24_hours(payment.student_fee)

            _mark_payment_notifications_read(payment, admission=admission, is_final=True, action_status='rejected')

            if admission:
                from onboarding.utils import AdmissionService
                if not is_icsi_payment and admission.status != 'enrolled':
                    AdmissionService.update_status(
                        admission=admission,
                        new_status='rejected',
                        note=note or 'Payment rejected via Payment Tab.',
                        user=request.user,
                    )
                rejected_history_payload = {
                    'fee_type': 'icsi' if is_icsi_payment else 'institute',
                    'fee_type_display': 'ICSI Fee' if is_icsi_payment else 'Institute Fee',
                    'payment_choice': payment.payment_mode,
                    'payment_type': 'icsi_fees' if is_icsi_payment else getattr(admission, 'payment_type', 'full'),
                    'payment_type_display': (
                        'ICSI Fees'
                        if is_icsi_payment
                        else (admission.get_payment_type_display() if hasattr(admission, 'get_payment_type_display') else '')
                    ),
                    'amount': float(payment.amount),
                    'amount_to_pay': float(payment.amount),
                    'total_fees': float(getattr(admission, 'total_fees', 0) or 0),
                    'remaining_fees': float(getattr(admission, 'remaining_fees', 0) or 0),
                    'transaction_id': payment.transaction_ref,
                    'receipt_number': payment.receipt_number,
                    'status': 'rejected',
                    'rejected_by': verifier_name,
                    'date': timezone.now().date().isoformat(),
                    'payment_screenshot': proof_url,
                    'payment_proof': proof_url,
                    'note': payment.note or ('ICSI payment rejected in Student Fees.' if is_icsi_payment else 'Payment rejected in Student Fees.'),
                }
                if is_icsi_payment:
                    rejected_history_payload['icsi_fees_total'] = float(admission.icsi_fees_total)
                    rejected_history_payload['icsi_fees_paid'] = float(admission.icsi_fees_paid)
                    rejected_history_payload['icsi_fees_remaining'] = float(admission.icsi_fees_remaining)
                admission.update_current_payment_history_entry('payment_rejected', rejected_history_payload)

            recipients = []
            if payment.student:
                recipients = get_recipient_emails(payment.student)
            elif payment.admission and getattr(payment.admission, 'email', None):
                recipients = [payment.admission.email]

            student_name = (
                getattr(payment.student, 'first_name', None) or
                (payment.admission.first_name if payment.admission else 'Student')
            )
            amount_str = f"{float(payment.amount):,.2f}"
            rejection_reason = payment.note if getattr(payment, 'note', None) else 'No reason provided'

            adm_code = None
            admission_form_link = None
            if is_admission_form_payment and admission is not None:
                from .razorpay_service import build_admission_form_link
                adm_code = (
                    getattr(admission, 'admission_code', None)
                    or getattr(admission, 'admission_number', None)
                    or f"IIPS-{admission.id:06d}"
                )
                admission_form_link = build_admission_form_link(admission)

            if recipients:
                from core.sender import send_email
                subject = f"Payment Rejected - {payment.transaction_ref or payment.id}"
                text_body = (
                    f"Dear {student_name},\n\n"
                    f"Unfortunately, your payment of ₹{amount_str} has been rejected.\n\n"
                )
                if getattr(payment, 'note', None):
                    text_body += f"Reason: {payment.note}\n\n"
                if is_admission_form_payment and admission_form_link:
                    text_body += (
                        f"Admission ID: {adm_code}\n\n"
                        f"Please open your admission form using the link below to upload payment proof again or generate a new payment link:\n"
                        f"{admission_form_link}\n\n"
                    )
                else:
                    text_body += (
                        "Please log in to your student portal to upload payment proof again or generate a new payment link.\n\n"
                    )
                text_body += "Insight Institute of Professional Studies"

                template_context = {
                    'student_name': student_name,
                    'amount': amount_str,
                    'reason': rejection_reason,
                    'is_admission_form_payment': is_admission_form_payment,
                    'adm_code': adm_code,
                    'admission_form_link': admission_form_link,
                    'primary_color': '#ed7c31',
                    'org_name': 'Insight Institute of Professional Studies',
                }

                for recipient in recipients:
                    try:
                        send_email(
                            to=recipient,
                            subject=subject,
                            text=text_body,
                            template="emails/payment_rejected.html",
                            template_context=template_context,
                        )
                        logger.info(f"Rejection email (with HTML template) sent to {recipient}")
                    except Exception as e:
                        logger.error(f"Failed to send rejection email to {recipient}: {e}")

            # WhatsApp: notify student + parent phones
            try:
                from chat.notifications import send_whatsapp_with_fallback
                if is_admission_form_payment and adm_code and admission_form_link:
                    wa_template_name = getattr(
                        settings,
                        'WHATSAPP_ADMISSION_PAYMENT_REJECTED_TEMPLATE',
                        'admission_payment_rejected',
                    )
                    wa_components = [
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": student_name},
                                {"type": "text", "text": amount_str},
                                {"type": "text", "text": rejection_reason},
                                {"type": "text", "text": str(adm_code)},
                            ],
                        },
                        {
                            "type": "button",
                            "sub_type": "url",
                            "index": 0,
                            "parameters": [
                                {"type": "text", "text": str(adm_code)},
                            ],
                        },
                    ]
                    wa_fallback = (
                        f"Dear {student_name},\n\n"
                        f"Unfortunately your admission payment of ₹{amount_str} has been rejected.\n"
                        f"Reason: {rejection_reason}\n"
                        f"Admission ID: {adm_code}\n\n"
                        f"Please open your admission form using the link below to upload payment proof again or generate a new payment link:\n"
                        f"{admission_form_link}\n\n"
                        f"Thank you,\n"
                        f"Insight Institute of Professional Studies"
                    )
                else:
                    wa_template_name = getattr(
                        settings,
                        'WHATSAPP_STUDENT_PAYMENT_REJECTED_TEMPLATE',
                        'payment_rejected_',
                    )
                    wa_components = [{
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": student_name},
                            {"type": "text", "text": amount_str},
                            {"type": "text", "text": rejection_reason},
                        ],
                    }]
                    wa_fallback = (
                        f"Dear {student_name},\n\n"
                        f"Unfortunately your payment of ₹{amount_str} has been rejected.\n"
                        f"Reason: {rejection_reason}\n\n"
                        f"Please log in to your student portal to upload payment proof again or generate a new payment link.\n\n"
                        f"Thank you,\n"
                        f"Insight Institute of Professional Studies"
                    )

                wa_phones = set()
                if payment.admission:
                    if getattr(payment.admission, 'phone_student', None):
                        wa_phones.add(payment.admission.phone_student)
                    if getattr(payment.admission, 'phone_father', None):
                        wa_phones.add(payment.admission.phone_father)
                if payment.student:
                    if getattr(payment.student, 'phone_student', None):
                        wa_phones.add(payment.student.phone_student)
                    if getattr(payment.student, 'phone_father', None):
                        wa_phones.add(payment.student.phone_father)
                    student_user = getattr(payment.student, 'user', None)
                    if student_user and getattr(student_user, 'phone', None):
                        wa_phones.add(student_user.phone)

                for phone in filter(None, wa_phones):
                    try:
                        send_whatsapp_with_fallback(
                            to=phone,
                            template_name=wa_template_name,
                            language_code="en",
                            components=wa_components,
                            fallback_body=wa_fallback,
                        )
                        logger.info(f"[Payment Rejected] WhatsApp ({wa_template_name}) sent to {phone}")
                    except Exception as wa_err:
                        logger.error(f"[Payment Rejected] WhatsApp to {phone} failed: {wa_err}")
            except Exception as wa_import_err:
                logger.error(f"[Payment Rejected] WhatsApp block failed: {wa_import_err}")

            return Response(
                {
                    'success': True,
                    'message': 'Payment rejected successfully.',
                    'data': PaymentDetailSerializer(payment).data,
                },
                status=status.HTTP_200_OK,
            )

        return Response(
            {'success': True, 'message': f'Payment {new_status}.',
             'data': PaymentDetailSerializer(payment).data},
        )


class PaymentReceiptRegenerateView(APIView):
    """
    POST /api/v1/fees/payments/<uuid:pk>/regenerate-receipt/
    Force-regenerates the PDF receipt (clearing any existing document if force_regenerate=True),
    persists it to payment.payment_document, sends email (Django template) + WhatsApp document.
    This addresses cases where receipt was not generated on L2 approval, webhook, or offline paths.
    """
    def post(self, request, pk):
        try:
            queryset = Payment.objects.select_related(
                'student', 'student_fee', 'admission'
            ).all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(
                    Q(student__branch__organization=request.user.organization) |
                    Q(admission__branch__organization=request.user.organization)
                )
            payment = queryset.get(pk=pk)
        except Payment.DoesNotExist:
            return Response({'success': False, 'message': 'Payment not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Permission check (reuse same logic as verify)
        from onboarding.notifications import user_has_payment_role
        if not user_has_payment_role(request.user, ('accountant', 'super_admin')):
            return Response(
                {'success': False, 'message': 'Permission denied. Only Accountant or Super Admin can regenerate receipts.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if payment.status not in FINAL_APPROVED_PAYMENT_STATUSES:
            return Response(
                {
                    'success': False,
                    'message': (
                        f"Cannot generate a fee receipt for payment with status '{payment.status}'. "
                        "Receipts are only allowed for verified, approved, or credited payments."
                    ),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            send_payment_receipt(
                payment,
                force_regenerate=True,
                resend_notifications=True
            )
            receipt_url = None
            if payment.payment_document:
                try:
                    receipt_url = request.build_absolute_uri(payment.payment_document.url)
                except Exception:
                    receipt_url = str(payment.payment_document.url) if hasattr(payment.payment_document, 'url') else None

            return Response({
                'success': True,
                'message': f'Receipt regenerated and notifications re-sent for payment {payment.receipt_number or payment.id}.',
                'data': {
                    'payment_id': str(payment.id),
                    'receipt_number': payment.receipt_number,
                    'receipt_document_url': receipt_url,
                }
            })
        except Exception as e:
            logger.error(f"Receipt regeneration failed for payment {pk}: {e}", exc_info=True)
            return Response({
                'success': False,
                'message': f'Failed to regenerate receipt: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ═══════════════════════════════════════════════════════════════════════════════
#  Refund Views
# ═══════════════════════════════════════════════════════════════════════════════

class RefundListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['status', 'payment']
    search_fields = ['payment__receipt_number', 'reason']
    ordering_fields = '__all__'

    def get(self, request):
        queryset = Refund.objects.select_related('payment').all()
        if getattr(request.user, 'organization', None):
            queryset = queryset.filter(payment__student__branch__organization=request.user.organization)
        refund_status = request.GET.get('status')
        if refund_status:
            queryset = queryset.filter(status=refund_status)

        queryset = apply_filters(self, request, queryset)

        return paginate_queryset(queryset, request, RefundListSerializer)


def trigger_razorpay_refund(refund):
    """
    Auto-trigger Razorpay refund if payment was made online.
    Returns a tuple (rp_refund_id, rp_error).
    """
    rp_refund_id = None
    rp_error     = None
    transaction_ref = refund.payment.transaction_ref or ''
    if transaction_ref.startswith('pay_'):
        try:
            from .razorpay_service import create_refund as rp_create_refund
            rp_result = rp_create_refund(
                payment_id=transaction_ref,
                amount=float(refund.amount),
                reason=refund.reason or f'Refund for receipt {refund.payment.receipt_number}',
            )
            if rp_result.get('success'):
                rp_refund_id = rp_result['data'].get('id', '')
                logger.info(
                    f"[Refund] Razorpay refund {rp_refund_id} initiated "
                    f"for local Refund {refund.id} / Payment {refund.payment.id}"
                )
            else:
                rp_error = rp_result.get('error', 'Unknown Razorpay error')
                logger.error(f"[Refund] Razorpay refund failed for Payment {refund.payment.id}: {rp_error}")
        except Exception as exc:
            rp_error = str(exc)
            logger.error(f"[Refund] Razorpay refund exception for Payment {refund.payment.id}: {exc}")
    
    return rp_refund_id, rp_error

def send_refund_notifications(refund, rp_refund_id):
    """Send refund confirmation via email + WhatsApp to the student (and parent)."""
    from core.sender import send_email
    from django.utils import timezone

    payment      = refund.payment
    student      = payment.student
    refund_date  = timezone.localtime().strftime('%d %b, %Y')
    student_name = getattr(student, 'full_name', '') or str(student)
    student_user = getattr(student, 'user', None)
    org          = getattr(student_user, 'organization', None) if student_user else None

    amount_fmt = f"{float(refund.amount):,.2f}"
    subject    = f"Refund Processed \u2013 \u20b9{float(refund.amount):,.0f} | Insight Institute"
    text_body  = (
        f"Dear {student_name},\n\n"
        f"A refund of \u20b9{amount_fmt} has been successfully processed to your original payment source.\n\n"
        f"Receipt No : {payment.receipt_number}\n"
        f"Refund ID  : {rp_refund_id or 'N/A (offline)'}\n"
        f"Amount     : \u20b9{amount_fmt}\n"
        f"Date       : {refund_date}\n"
        f"Reason     : {refund.reason or 'N/A'}\n\n"
        f"Online refunds typically reflect within 5\u20137 business days depending on your bank.\n\n"
        f"Thank you,\nInsight Institute of Professional Studies"
    )
    template_context = {
        'student_name':        student_name,
        'amount':              amount_fmt,
        'razorpay_refund_id':  rp_refund_id or 'N/A (offline refund)',
        'razorpay_payment_id': payment.transaction_ref or 'N/A',
        'refund_date':         refund_date,
        'reason':              refund.reason,
        'primary_color':       '#ed7c31',
        'org_name':            getattr(org, 'name', 'Insight Institute of Professional Studies'),
    }

    # Email: student + parent
    emails = set()
    if student_user and getattr(student_user, 'email', None):
        emails.add(student_user.email)
    try:
        admission = student.admission
        if getattr(admission, 'email_parent', None):
            emails.add(admission.email_parent)
    except Exception:
        pass

    for email_addr in filter(None, emails):
        try:
            send_email(
                to=email_addr,
                subject=subject,
                text=text_body,
                template='emails/refund_confirmation.html',
                template_context=template_context,
                organization=org,
            )
            logger.info(f"[Refund] Email sent to {email_addr}")
        except Exception as e:
            logger.error(f"[Refund] Email to {email_addr} failed: {e}")

    # WhatsApp: student + parent phones
    try:
        from chat.notifications import send_whatsapp_with_fallback
        wa_message = (
            f"\u2705 *Refund Processed \u2014 Insight Institute*\n\n"
            f"Dear {student_name},\n\n"
            f"A refund of *\u20b9{float(refund.amount):,.0f}* has been processed.\n\n"
            f"\ud83c\udd94 Refund ID: {rp_refund_id or 'N/A'}\n"
            f"\ud83d\udcc5 Date: {refund_date}\n"
            f"\ud83d\udcdd Reason: {refund.reason or 'N/A'}\n\n"
            f"Online refunds reflect within *5\u20137 business days*.\n"
            f"\u2014 Insight Institute of Professional Studies"
        )
        phones = set()
        try:
            admission = student.admission
            if getattr(admission, 'phone_student', None):
                phones.add(admission.phone_student)
            if getattr(admission, 'phone_father', None):
                phones.add(admission.phone_father)
        except Exception:
            pass
        if student_user and getattr(student_user, 'phone', None):
            phones.add(student_user.phone)

        for phone in filter(None, phones):
            try:
                send_whatsapp_with_fallback(
                    to=phone,
                    template_name="refund_confirmation_",
                    language_code="en",
                    components=[{"type": "body", "parameters": [{"type": "text", "text": student_name},{"type": "text", "text": amount_fmt},{"type": "text", "text": rp_refund_id or 'N/A'},{"type": "text", "text": refund_date},{"type": "text", "text": refund.reason or 'N/A'}]}],
                    fallback_body=wa_message,
                )
                logger.info(f"[Refund] WhatsApp sent to {phone}")
            except Exception as e:
                logger.error(f"[Refund] WhatsApp to {phone} failed: {e}")
    except Exception as wa_err:
        logger.error(f"[Refund] WhatsApp error: {wa_err}")

        
class RefundCreateView(APIView):

    def post(self, request):
        serializer = RefundCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'message': 'Please fix the errors below.', 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        refund = serializer.save(
            processed_by=request.user if request.user.is_authenticated else None,
        )

        rp_refund_id = None
        rp_error = None
        
        # If refund is created as completed immediately, trigger Razorpay and notifications
        if refund.status == 'completed':
            update_student_fee_status(refund.payment.student_fee_id)
            rp_refund_id, rp_error = trigger_razorpay_refund(refund)
            
            try:
                send_refund_notifications(refund=refund, rp_refund_id=rp_refund_id)
            except Exception as notif_err:
                logger.error(f"[Refund] Notification failed for Refund {refund.id}: {notif_err}")

        response_data = RefundListSerializer(refund).data
        if rp_refund_id:
            response_data['razorpay_refund_id'] = rp_refund_id
        if rp_error:
            response_data['razorpay_warning'] = f'Local refund recorded, but Razorpay refund failed: {rp_error}'

        return Response(
            {'success': True, 'message': 'Refund created.', 'data': response_data},
            status=status.HTTP_201_CREATED,
        )


class RefundUpdateView(APIView):
    """PATCH to mark refund as completed/rejected."""

    def patch(self, request, pk):
        try:
            queryset = Refund.objects.all()
            if getattr(request.user, 'organization', None):
                queryset = queryset.filter(payment__student__branch__organization=request.user.organization)
            refund = queryset.get(pk=pk)
        except Refund.DoesNotExist:
            return Response({'success': False, 'message': 'Refund not found.'}, status=status.HTTP_404_NOT_FOUND)

        new_status = request.data.get('status')
        if new_status not in ('completed', 'rejected'):
            return Response(
                {'success': False, 'message': 'Status must be completed or rejected.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        old_status = refund.status
        refund.status = new_status
        refund.save()

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='refund',
                record_id=refund.id,
                is_final=True,
                action_status='completed' if new_status == 'completed' else 'rejected',
            )
        except Exception as notif_e:
            logger.error(f"[Refund Update] mark_approval_notification_as_read error: {notif_e}")

        rp_refund_id = None
        rp_error = None
        
        if new_status == 'completed' and old_status != 'completed':
            update_student_fee_status(refund.payment.student_fee_id)
            rp_refund_id, rp_error = trigger_razorpay_refund(refund)
            
            try:
                send_refund_notifications(refund=refund, rp_refund_id=rp_refund_id)
            except Exception as notif_err:
                logger.error(f"[Refund] Notification failed for Refund {refund.id}: {notif_err}")

        response_data = RefundListSerializer(refund).data
        if rp_refund_id:
            response_data['razorpay_refund_id'] = rp_refund_id
        if rp_error:
            response_data['razorpay_warning'] = f'Local refund recorded, but Razorpay refund failed: {rp_error}'

        return Response(
            {'success': True, 'message': f'Refund {new_status}.', 'data': response_data},
        )


# ═══════════════════════════════════════════════════════════════════════════════
#  Bank Account Views
# ═══════════════════════════════════════════════════════════════════════════════

class BankAccountListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_active', 'has_limit']
    search_fields = ['name', 'bank_name', 'account_number', 'ifsc_code']
    ordering_fields = '__all__'

    def get(self, request):
        queryset = BankAccount.objects.all()
        is_active = request.GET.get('is_active')
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')

        available_for_credit = request.GET.get('available_for_credit')
        if available_for_credit is not None:
            open_q = Q(is_active=True) & (
                Q(has_limit=False)
                | Q(max_payment_amount__isnull=True)
                | Q(remaining_capacity__gt=Decimal('0.00'))
            )
            if available_for_credit.lower() == 'true':
                queryset = queryset.filter(open_q)
            elif available_for_credit.lower() == 'false':
                queryset = queryset.exclude(open_q)

        queryset = apply_filters(self, request, queryset)
        
        serializer = BankAccountListSerializer(queryset, many=True)
        return Response({'success': True, 'count': queryset.count(), 'data': serializer.data})

    def post(self, request):
        serializer = BankAccountCreateUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({'success': False, 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)
        bank = serializer.save()
        return Response(
            {'success': True, 'message': 'Bank account created.',
             'data': BankAccountListSerializer(bank).data},
            status=status.HTTP_201_CREATED,
        )


class BankAccountDetailView(APIView):

    def _get(self, pk):
        try:
            return BankAccount.objects.get(pk=pk)
        except BankAccount.DoesNotExist:
            return None

    def get(self, request, pk):
        obj = self._get(pk)
        if obj is None:
            return Response({'success': False, 'message': 'Bank account not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'data': BankAccountListSerializer(obj).data})

    def patch(self, request, pk):
        obj = self._get(pk)
        if obj is None:
            return Response({'success': False, 'message': 'Bank account not found.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = BankAccountCreateUpdateSerializer(obj, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response({'success': False, 'errors': serializer.errors}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            serializer.save()
            cycle_reset = BankAccount.reset_all_limited_accounts_if_exhausted()
            if cycle_reset:
                obj.refresh_from_db()
        return Response({'success': True, 'message': 'Bank account updated.',
                         'bank_cycle_reset': cycle_reset,
                         'data': BankAccountListSerializer(obj).data})

    def delete(self, request, pk):
        obj = self._get(pk)
        if obj is None:
            return Response({'success': False, 'message': 'Bank account not found.'}, status=status.HTTP_404_NOT_FOUND)
        obj.delete()
        return Response({'success': True, 'message': 'Bank account deleted.'})


# ═══════════════════════════════════════════════════════════════════════════════
#  Fee Report View
# ═══════════════════════════════════════════════════════════════════════════════

class FeeReportView(APIView):
    """GET /api/v1/fees/report/ — fee collection report."""

    def get(self, request):
        course_id = request.GET.get('course_id')
        month = request.GET.get('month')   # YYYY-MM
        year = request.GET.get('year')

        # Base queryset — student fees
        sf_qs = StudentFee.objects.all()
        if getattr(request.user, 'organization', None):
            sf_qs = sf_qs.filter(student__branch__organization=request.user.organization)

        if course_id:
            sf_qs = sf_qs.filter(fee_structure__course_id=course_id)

        total_billed = sf_qs.aggregate(total=Sum('total_amount'))['total'] or 0
        total_discount = sf_qs.aggregate(total=Sum('discount'))['total'] or 0
        total_paid = sf_qs.aggregate(total=Sum('amount_paid'))['total'] or 0
        total_pending = max(0, total_billed - total_discount - total_paid)
        
        net_billed = total_billed - total_discount
        collected_pct = round((total_paid / net_billed) * 100, 2) if net_billed > 0 else 0
        pending_pct = round((total_pending / net_billed) * 100, 2) if net_billed > 0 else 0
        
        total_overdue = sf_qs.filter(status='overdue').aggregate(
            total=Sum('total_amount') - Sum('discount') - Sum('amount_paid')
        )['total'] or 0
        total_overdue = max(0, total_overdue)

        total_partial = sf_qs.filter(status='partial').aggregate(
            total=Sum('total_amount') - Sum('discount') - Sum('amount_paid')
        )['total'] or 0
        total_partial = max(0, total_partial)

        total_approval_pending = sf_qs.filter(status='approval_pending').aggregate(
            total=Sum('total_amount') - Sum('discount') - Sum('amount_paid')
        )['total'] or 0
        total_approval_pending = max(0, total_approval_pending)

        # Collection by payment mode
        payment_qs = Payment.objects.filter(status__in=FINAL_APPROVED_PAYMENT_STATUSES)
        if getattr(request.user, 'organization', None):
            payment_qs = payment_qs.filter(student__branch__organization=request.user.organization)
        if month:
            parts = month.split('-')
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                payment_qs = payment_qs.filter(payment_date__year=int(parts[0]), payment_date__month=int(parts[1]))
            elif month.isdigit():
                payment_qs = payment_qs.filter(payment_date__month=int(month))
        if year:
            payment_qs = payment_qs.filter(payment_date__year=int(year))

        from .models import Refund
        refund_qs = Refund.objects.filter(status='completed', payment__in=payment_qs)
        refunds_by_mode = {}
        for row in refund_qs.values('payment__payment_mode').annotate(total=Sum('amount')):
            refunds_by_mode[row['payment__payment_mode']] = row['total']

        collection_by_mode = {}
        for row in payment_qs.values('payment_mode').annotate(total=Sum('amount')):
            mode = row['payment_mode']
            net = row['total'] - refunds_by_mode.get(mode, 0)
            if net > 0:
                collection_by_mode[mode] = net

        # Monthly trend (last 6 months)
        from django.db.models.functions import TruncMonth
        monthly_trend = []
        trend_qs = payment_qs.annotate(
            month_group=TruncMonth('payment_date')
        ).values('month_group').annotate(
            collected=Sum('amount')
        ).order_by('month_group')
        monthly_trend_dict = {}
        for row in trend_qs:
            month_str = row['month_group'].strftime('%Y-%m') if row['month_group'] else None
            if month_str:
                monthly_trend_dict[month_str] = row['collected']

        trend_refunds = refund_qs.annotate(
            month_group=TruncMonth('payment__payment_date')
        ).values('month_group').annotate(
            refunded=Sum('amount')
        )
        for row in trend_refunds:
            month_str = row['month_group'].strftime('%Y-%m') if row['month_group'] else None
            if month_str and month_str in monthly_trend_dict:
                monthly_trend_dict[month_str] -= row['refunded']
                if monthly_trend_dict[month_str] < 0:
                    monthly_trend_dict[month_str] = 0
                    
        for month_str, collected in sorted(monthly_trend_dict.items()):
            monthly_trend.append({
                'month': month_str,
                'collected': collected,
            })

        data = {
            'total_billed': total_billed,
            'total_collected': total_paid,
            'collected_percentage': collected_pct,
            'total_pending': total_pending,
            'pending_percentage': pending_pct,
            "total_discount":total_discount,
            'total_overdue': total_overdue,
            'total_partial': total_partial,
            'total_approval_pending': total_approval_pending,
            'collection_by_mode': collection_by_mode,
            'monthly_trend': monthly_trend,
        }
        return Response({'success': True, 'data': data})

class StudentFeeSummaryView(APIView):
    """GET /api/v1/fees/student-fees/summary/ — summary of student fees grouped by status."""

    def get(self, request):
        qs = StudentFee.objects.all()
        if getattr(request.user, 'organization', None):
            qs = qs.filter(student__branch__organization=request.user.organization)

        course_id = request.GET.get('course_id')
        batch_id = request.GET.get('batch_id')
        if course_id:
            qs = qs.filter(fee_structure__course_id=course_id)
        if batch_id:
            qs = qs.filter(fee_structure__batch_id=batch_id)

        # Aggregate by status
        summary_data = qs.values('status').annotate(
            student_count=Count('id'),
            total_amount=Sum('total_amount'),
            total_paid=Sum('amount_paid'),
            total_discount=Sum('discount')
        )

        status_choices_dict = dict(FEE_STATUS_CHOICES)
        results = []
        for item in summary_data:
            t_amount = item['total_amount'] or 0
            t_paid = item['total_paid'] or 0
            t_discount = item['total_discount'] or 0
            amount_due = max(0, t_amount - t_discount - t_paid)
            
            net_amount = max(0, t_amount - t_discount)
            paid_pct = round((t_paid / net_amount) * 100, 2) if net_amount > 0 else 0
            due_pct = round((amount_due / net_amount) * 100, 2) if net_amount > 0 else 0

            results.append({
                'status': item['status'],
                'status_display': status_choices_dict.get(item['status'], item['status']),
                'student_count': item['student_count'],
                'total_amount': t_amount,
                'total_paid': t_paid,
                'paid_percentage': paid_pct,
                'total_discount': t_discount,
                'amount_due': amount_due,
                'due_percentage': due_pct
            })

        return Response({'success': True, 'data': results})

def _user_role(user):
    from core.utils import get_user_role
    return get_user_role(user)


def _ordinal_installment_label(index: int) -> str:
    """Return human-readable ordinal installment label (e.g. 1 -> '1st Installment')."""
    if 10 <= (index % 100) <= 20:
        suffix = 'th'
    else:
        suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(index % 10, 'th')
    return f"{index}{suffix} Installment"


def _is_default_lumpsum_plan(plan, items) -> bool:
    """
    Detect auto-created single-item lumpsum placeholder plans generated during
    enrollment/fee-structure auto-assignment (1 item equal to StudentFee.total_amount
    or StudentFee.original_total_amount, with no installment_months configured).
    Explicit installment plans created by Accountant/Counsellor/Admin return False
    and are surfaced in the student portal once approved by Super Admin.
    """
    if getattr(plan, 'installment_months', None) is not None:
        return False
    if len(items) != 1:
        return False
    sf = getattr(plan, 'student_fee', None)
    if sf is None:
        return False
    item_amt = Decimal(str(items[0].amount))
    if abs(item_amt - Decimal(str(sf.total_amount))) <= Decimal('0.01'):
        return True
    if sf.original_total_amount is not None and abs(item_amt - Decimal(str(sf.original_total_amount))) <= Decimal('0.01'):
        return True
    return False


def _get_installment_item_label(item) -> str:
    """Resolve the chronological ordinal label for an InstallmentItem within its plan."""
    plan_items = list(
        InstallmentItem.objects.filter(plan_id=item.plan_id).order_by('due_date', 'id')
    )
    for idx, plan_item in enumerate(plan_items, start=1):
        if plan_item.id == item.id:
            return _ordinal_installment_label(idx)
    return 'Installment'


def _build_student_portal_installments(student_fees, payments):
    """
    Build the installment plans payload for GET /api/v1/fees/my-fees/.
    Returns (serialized_plans, installments_enabled, installment_payment_options, has_unpaid_installments).
    """
    today = timezone.now().date()

    approved_by_item = {}
    pending_by_item = {}
    for p in payments:
        item_id = getattr(p, 'installment_item_id', None)
        if not item_id:
            continue
        amt = Decimal(str(p.amount or 0))
        if p.status in FINAL_APPROVED_PAYMENT_STATUSES:
            approved_by_item[item_id] = approved_by_item.get(item_id, Decimal('0')) + amt
        elif p.status in PENDING_PAYMENT_STATUSES:
            pending_by_item[item_id] = pending_by_item.get(item_id, Decimal('0')) + amt

    plans_qs = (
        InstallmentPlan.objects.filter(
            student_fee__in=student_fees,
            status__in=('approved', 'active', 'completed'),
        )
        .select_related('student_fee__student', 'student_fee__fee_structure')
        .prefetch_related('items')
        .order_by('-created_at')
    )

    serialized_plans = []
    next_payable_item = None
    total_installments_remaining = Decimal('0')
    has_unpaid_installments = False

    for plan in plans_qs:
        items = list(plan.items.all().order_by('due_date', 'id'))
        if not items or _is_default_lumpsum_plan(plan, items):
            continue

        plan_payable = plan.status in ('approved', 'active')
        serialized_items = []
        plan_total = Decimal('0')
        plan_paid = Decimal('0')
        plan_remaining = Decimal('0')
        paid_count = 0

        for idx, item in enumerate(items, start=1):
            item_amount = Decimal(str(item.amount or 0))
            item_paid = approved_by_item.get(item.id, Decimal('0'))
            item_pending = pending_by_item.get(item.id, Decimal('0'))
            item_remaining = Decimal('0') if item.is_paid else max(Decimal('0'), item_amount - item_paid)
            is_overdue = bool((not item.is_paid) and item.due_date and item.due_date < today)

            if item.is_paid or item_remaining <= Decimal('0'):
                item_payment_status = 'paid'
                paid_count += 1
            elif item_pending > Decimal('0'):
                item_payment_status = 'approval_pending'
            elif is_overdue:
                item_payment_status = 'overdue'
            else:
                item_payment_status = 'pending'

            can_pay = bool(plan_payable and (not item.is_paid) and item_remaining > Decimal('0') and item_pending == Decimal('0'))

            if plan_payable and not item.is_paid and item_remaining > Decimal('0'):
                has_unpaid_installments = True
                total_installments_remaining += item_remaining

            label = _ordinal_installment_label(idx)
            item_payload = {
                'id': str(item.id),
                'plan_id': str(plan.id),
                'student_fee_id': str(plan.student_fee_id),
                'installment_number': idx,
                'label': label,
                'original_amount': float(item.original_amount) if item.original_amount is not None else float(item_amount),
                'token_deducted': float(item.token_deducted or 0),
                'amount': float(item_amount),
                'due_date': item.due_date.isoformat() if item.due_date else None,
                'is_paid': bool(item.is_paid),
                'paid_at': item.paid_at.isoformat() if item.paid_at else None,
                'amount_paid': float(item_paid),
                'amount_remaining': float(item_remaining),
                'pending_payment_amount': float(item_pending),
                'payment_status': item_payment_status,
                'is_overdue': is_overdue,
                'can_pay': can_pay,
                'payment_choices': ['online', 'cash', 'cheque'] if can_pay else [],
            }
            serialized_items.append(item_payload)

            if can_pay and next_payable_item is None:
                next_payable_item = item_payload

            plan_total += item_amount
            plan_paid += min(item_amount, item_paid) if not item.is_paid else item_amount
            plan_remaining += item_remaining

        serialized_plans.append({
            'id': str(plan.id),
            'student_fee': str(plan.student_fee_id),
            'student_name': plan.student_fee.student.full_name if plan.student_fee and plan.student_fee.student else '',
            'fee_name': plan.student_fee.fee_structure.name if plan.student_fee and plan.student_fee.fee_structure else '',
            'installment_months': plan.installment_months,
            'charge_percentage': float(plan.charge_percentage or 0),
            'base_amount': float(plan.base_amount) if plan.base_amount is not None else None,
            'per_installment_amount': float(plan.per_installment_amount) if plan.per_installment_amount is not None else None,
            'token_deducted': float(plan.token_deducted or 0),
            'total_amount_after_installment': (
                float(plan.total_amount_after_installment)
                if plan.total_amount_after_installment is not None
                else None
            ),
            'status': plan.status,
            'status_display': plan.get_status_display(),
            'approved_by': str(plan.approved_by_id) if plan.approved_by_id else None,
            'approved_at': plan.approved_at.isoformat() if plan.approved_at else None,
            'rejection_reason': plan.rejection_reason,
            'created_at': plan.created_at.isoformat() if plan.created_at else None,
            'total_installment_amount': float(plan_total),
            'total_paid_amount': float(plan_paid),
            'total_remaining_amount': float(plan_remaining),
            'paid_installments_count': paid_count,
            'total_installments_count': len(serialized_items),
            'items': serialized_items,
        })

    installments_enabled = len(serialized_plans) > 0
    installment_payment_options = None
    if installments_enabled and has_unpaid_installments:
        installment_payment_options = {
            'next_installment': next_payable_item,
            'total_installments_remaining': float(total_installments_remaining),
            'payment_type': 'installment',
            'payment_choices': [
                {'key': 'online', 'label': 'Online Transfer (Razorpay)'},
                {'key': 'cash', 'label': 'Cash'},
                {'key': 'cheque', 'label': 'Cheque'},
            ],
            'instruction': (
                'To pay an installment, submit POST /api/v1/fees/my-fees/ with '
                'payment_type="installment", installment_item_id, and payment_choice ("online", "cash", or "cheque"). '
                'If online: Razorpay link is generated for the installment amount. '
                'If cash/cheque: payment entry is recorded and pending verification.'
            ),
        }

    return serialized_plans, installments_enabled, installment_payment_options, has_unpaid_installments


class MyFeesAPIView(APIView):
    """
    Returns the fee, installment plan, and payment records for the authenticated student based on their token.
    Allows submitting remaining fee or installment payment:
      - payment_type: 'full_payment' | 'finance' | 'installment'
      - installment_item_id: UUID of InstallmentItem (when payment_type='installment')
      - payment_choice: 'online' (generates Razorpay link) | 'cash' | 'cheque' (uploads proof)
    """
    # permission_classes = [IsAuthenticated]
    
    def get(self, request):
        user = request.user
        role = _user_role(user)
        
        if role not in ['student', 'parents']:
            return Response({'success': False, 'message': 'Only students or parents can access this API.'}, status=403)
            
        from students.models import Student, ParentLink
        try:
            if role == 'student':
                student_id = request.GET.get('student_id')
                student_qs = Student.objects.select_related('admission', 'branch').filter(user=user)
                if student_id:
                    student = student_qs.filter(id=student_id).first()
                else:
                    student = student_qs.order_by('-created_at').first()
                if not student:
                    raise Student.DoesNotExist
            else:
                student_id = request.GET.get('student_id')
                if student_id:
                    link = ParentLink.objects.select_related('student__admission', 'student__branch').filter(parent=user, student_id=student_id).first()
                    if not link:
                        raise ParentLink.DoesNotExist
                    student = link.student
                else:
                    link = ParentLink.objects.select_related('student__admission', 'student__branch').filter(parent=user).first()
                    if not link:
                        return Response({'success': False, 'message': 'No linked students found.'}, status=404)
                    student = link.student
        except (Student.DoesNotExist, ParentLink.DoesNotExist):
            return Response({'success': False, 'message': 'Student profile not found or access denied.'}, status=404)
            
        student_fees = StudentFee.objects.select_related('fee_structure', 'student', 'student__admission').filter(student=student).order_by('-created_at')
        from .razorpay_service import sync_student_fee_razorpay_links
        for sf in student_fees:
            sync_student_fee_razorpay_links(sf)
            sync_student_fee_after_24_hours(sf)
        payments = Payment.objects.filter(student=student).order_by('-payment_date', '-created_at')
        
        from .models import Refund
        from .serializers import RefundListSerializer
        
        refunds = Refund.objects.filter(payment__student=student).order_by('-created_at')
        
        fee_serializer = StudentFeeListSerializer(student_fees, many=True, context={'request': request})
        payment_serializer = PaymentListSerializer(payments, many=True, context={'request': request})
        refund_serializer = RefundListSerializer(refunds, many=True, context={'request': request})
        
        # Summary (Institute Fees — strictly separate from ICSI Fees)
        total_billed = student_fees.aggregate(total=Sum('total_amount'))['total'] or Decimal('0')
        total_discount = student_fees.aggregate(total=Sum('discount'))['total'] or Decimal('0')
        total_paid = student_fees.aggregate(total=Sum('amount_paid'))['total'] or Decimal('0')
        total_due = max(Decimal('0'), Decimal(str(total_billed)) - Decimal(str(total_discount)) - Decimal(str(total_paid)))

        # Separate ICSI Fees Summary (applicable when student chose pay_through_institute)
        admission = getattr(student, 'admission', None)
        icsi_fees_payment = getattr(admission, 'icsi_fees_payment', None) if admission else None
        primary_sf = student_fees.first()
        primary_fs = primary_sf.fee_structure if primary_sf else (getattr(admission, 'fee_structure', None) if admission else None)
        icsi_components = get_icsi_fee_components(primary_fs, admission=admission)

        icsi_fees_total = student_fees.aggregate(total=Sum('icsi_total_amount'))['total'] or Decimal('0')
        if icsi_fees_total <= Decimal('0') and icsi_components['total'] > Decimal('0'):
            icsi_fees_total = icsi_components['total']
        icsi_fees_paid = student_fees.aggregate(total=Sum('icsi_amount_paid'))['total'] or Decimal('0')
        icsi_fees_remaining = max(Decimal('0'), Decimal(str(icsi_fees_total)) - Decimal(str(icsi_fees_paid)))

        icsi_pending_qs = payments.filter(fee_type='icsi', status__in=PENDING_PAYMENT_STATUSES).order_by('-created_at')
        pending_icsi_statuses = set(icsi_pending_qs.values_list('status', flat=True))
        icsi_fees_status = compute_icsi_fee_status(
            icsi_fees_total, icsi_fees_paid, pending_statuses=pending_icsi_statuses
        )
        latest_pending_icsi = icsi_pending_qs.first()
        pending_icsi_payment_data = None
        if latest_pending_icsi is not None:
            p_icsi_proof = None
            if latest_pending_icsi.payment_proof:
                try:
                    p_icsi_proof = request.build_absolute_uri(latest_pending_icsi.payment_proof.url)
                except Exception:
                    p_icsi_proof = str(latest_pending_icsi.payment_proof)
            pending_icsi_payment_data = {
                'payment_id': str(latest_pending_icsi.id),
                'receipt_number': latest_pending_icsi.receipt_number,
                'amount': float(latest_pending_icsi.amount),
                'payment_mode': latest_pending_icsi.payment_mode,
                'status': latest_pending_icsi.status,
                'status_display': latest_pending_icsi.get_status_display(),
                'payment_proof_url': p_icsi_proof,
                'payment_date': latest_pending_icsi.payment_date.isoformat() if latest_pending_icsi.payment_date else None,
            }

        icsi_fee_options = None
        if icsi_fees_total > Decimal('0'):
            icsi_fee_options = {
                'icsi_fees_payment': icsi_fees_payment,
                'total_amount': float(icsi_fees_total),
                'base_total_amount': float(icsi_components['base_total']),
                'icsi_discount_percent': float(icsi_components['discount_percent']),
                'is_sc_st_concession': icsi_components['is_sc_st_concession'],
                'amount_paid': float(icsi_fees_paid),
                'amount_due': float(icsi_fees_remaining),
                'icsi_registration_fees': float(icsi_components['icsi_registration_fees']),
                'icsi_exam_fees': float(icsi_components['icsi_exam_fees']),
                'status': icsi_fees_status,
                'payment_type': 'icsi_fees',
                'payment_choices': [
                    {'key': 'cash', 'label': 'Cash'},
                ],
                'has_pending_payment': latest_pending_icsi is not None,
                'pending_payment': pending_icsi_payment_data,
                'instruction': (
                    f"ICSI fees of ₹{float(icsi_fees_remaining):,.0f}"
                    f"{' (50% SC/ST concession applied)' if icsi_components['is_sc_st_concession'] else ''} "
                    "must be paid in Cash. "
                    "Submit POST /api/v1/fees/my-fees/ with payment_type='icsi_fees', payment_choice='cash', and upload payment_proof."
                    if icsi_fees_remaining > Decimal('0')
                    else "ICSI fees have been paid."
                ),
            }

        admission_id = getattr(student, 'admission_id', None)
        admission_number = getattr(student, 'admission_number', None)

        # ── Admin/Accountant-Created Installment Plans ─────────────────────────
        installments_data, installments_enabled, installment_payment_options, has_unpaid_installments = (
            _build_student_portal_installments(student_fees, payments)
        )

        # ── 15-Day Finance Rule Notice ─────────────────────────────────────────
        finance_notice = None
        remaining_fee_options = None

        timing_cfg = get_fee_timing_config()
        window_days = timing_cfg['remaining_fee_window_days']

        if total_due > 0:
            # Enrolled date when credentials were generated & issued
            enrolled_datetime = getattr(student, 'enrolled_at', None) or getattr(student, 'created_at', None) or timezone.now()
            enrolled_date = enrolled_datetime.date() if hasattr(enrolled_datetime, 'date') else enrolled_datetime

            finance_deadline_date = enrolled_date + timezone.timedelta(days=window_days)
            today = timezone.now().date()
            days_left = (finance_deadline_date - today).days

            if days_left > 0:
                is_moved_to_finance = False
                note_message = (
                    f"Please pay your remaining fee of ₹{total_due:,.0f} within {window_days} days of receiving your login credentials "
                    f"(deadline: {finance_deadline_date.strftime('%d %b %Y')}, {days_left} day(s) remaining). "
                    f"If not paid within {window_days} days, your fee balance will automatically be moved to the finance process."
                )
            elif days_left == 0:
                is_moved_to_finance = False
                note_message = (
                    f"Today is the final day (deadline: {finance_deadline_date.strftime('%d %b %Y')}) to pay your remaining fee of ₹{total_due:,.0f}. "
                    "If not paid today, your fee balance will automatically be moved to the finance process tomorrow."
                )
            else:
                is_moved_to_finance = True
                days_overdue = abs(days_left)
                note_message = (
                    f"The {window_days}-day payment window for remaining fees expired on {finance_deadline_date.strftime('%d %b %Y')} "
                    f"({days_overdue} day(s) ago). Your remaining fee balance of ₹{total_due:,.0f} has been moved to the finance process. "
                    "Our finance team will coordinate the finance/loan process with you."
                )
                # Auto-sync admission payment_type to finance if not already set
                if getattr(student, 'admission', None) and student.admission.payment_type != 'finance':
                    student.admission.payment_type = 'finance'
                    student.admission.save(update_fields=['payment_type', 'updated_at'])

            finance_notice = {
                'enrolled_date': enrolled_date.isoformat(),
                'deadline_date': finance_deadline_date.isoformat(),
                'deadline_date_display': finance_deadline_date.strftime('%d %b %Y'),
                'days_left': max(0, days_left),
                'days_overdue': abs(days_left) if days_left < 0 else 0,
                'is_moved_to_finance': is_moved_to_finance,
                'status': 'moved_to_finance' if is_moved_to_finance else 'pending_payment',
                'note': note_message,
            }

            payment_type_options = [
                {'key': 'full_payment', 'label': 'Full Payment'},
                {'key': 'finance', 'label': 'Installment/Finance (No Immediate Payment)'},
            ]
            if installments_enabled and has_unpaid_installments:
                payment_type_options.append({'key': 'installment', 'label': 'Pay Installment'})

            remaining_fee_options = {
                'amount_due': float(total_due),
                'finance_notice': finance_notice,
                'payment_types': payment_type_options,
                'payment_choices': [
                    {'key': 'online', 'label': 'Online Transfer (Razorpay)'},
                    {'key': 'cash', 'label': 'Cash'},
                    {'key': 'cheque', 'label': 'Cheque'},
                ],
                'instruction': (
                    f"{note_message} "
                    'To pay remaining fees, submit POST /api/v1/fees/my-fees/ with payment_type and payment_choice. '
                    'If full_payment and online: Razorpay link is generated. '
                    'If full_payment and cash/cheque: upload payment_proof and transaction_ref. '
                    'If installment: pass installment_item_id with payment_choice (online/cash/cheque). '
                    'If finance: finance option is registered.'
                ),
            }

        # Payment History (complete audit trail, same as admission form)
        payment_history = []
        if getattr(student, 'admission', None):
            try:
                payment_history = student.admission.get_payment_history_list(request=request)
            except Exception as hist_err:
                logger.error(f"Error fetching admission payment_history: {hist_err}")
                payment_history = list(getattr(student.admission, 'payment_history', []) or [])
        else:
            for p in payments:
                p_proof = None
                if p.payment_proof:
                    try:
                        p_proof = request.build_absolute_uri(p.payment_proof.url) if request else p.payment_proof.url
                    except Exception:
                        p_proof = str(p.payment_proof)
                p_fee_type = getattr(p, 'fee_type', 'institute') or 'institute'
                payment_history.append({
                    'event': 'payment_approved' if p.status in FINAL_APPROVED_PAYMENT_STATUSES else ('payment_rejected' if p.status == 'rejected' else ('payment_received' if p.status == 'received' else 'payment_approval_pending')),
                    'fee_type': p_fee_type,
                    'fee_type_display': 'ICSI Fee' if p_fee_type == 'icsi' else 'Institute Fee',
                    'payment_type': 'icsi_fees' if p_fee_type == 'icsi' else 'full_payment',
                    'payment_type_display': 'ICSI Fees' if p_fee_type == 'icsi' else 'Full Payment',
                    'payment_choice': p.payment_mode,
                    'payment_choice_display': p.payment_mode.title() if p.payment_mode else 'N/A',
                    'amount': float(p.amount),
                    'transaction_id': p.transaction_ref,
                    'receipt_number': p.receipt_number,
                    'status': p.status,
                    'date': p.payment_date.isoformat() if p.payment_date else None,
                    'created_at': p.created_at.isoformat() if p.created_at else None,
                    'payment_screenshot': p_proof,
                    'payment_proof': p_proof,
                    'note': p.note or None,
                    'total_fees': float(total_billed),
                    'remaining_fees': float(total_due),
                })

        is_institute_fees_paid = (total_due == 0 and not has_unpaid_installments)
        is_icsi_fees_paid = (icsi_fees_remaining == 0)

        after_24h_fee_info = None
        if primary_sf is not None and primary_fs is not None:
            raw_after_24h = getattr(primary_fs, 'after_24_hours_till_15_days_amount', None)
            if raw_after_24h is not None and Decimal(str(raw_after_24h)) > Decimal('0'):
                token_ts = get_student_fee_token_paid_at(primary_sf)
                deadline_24h_dt = (token_ts + timezone.timedelta(minutes=timing_cfg['fee_escalation_after_minutes'])) if token_ts else None
                base_total = primary_sf.original_total_amount or primary_sf.total_amount
                after_24h_dec = Decimal(str(raw_after_24h))
                after_24h_fee_info = {
                    'has_after_24h_tier': True,
                    'after_24h_fee_applied': bool(primary_sf.after_24h_fee_applied),
                    'after_24h_fee_applied_at': (
                        primary_sf.after_24h_fee_applied_at.isoformat()
                        if primary_sf.after_24h_fee_applied_at
                        else None
                    ),
                    'original_total_amount': float(base_total),
                    'after_24h_total_amount': float(after_24h_dec),
                    'remaining_within_24h': float(max(Decimal('0'), Decimal(str(base_total)) - Decimal(str(primary_sf.discount or 0)) - Decimal(str(primary_sf.amount_paid or 0)))),
                    'remaining_after_24h': float(max(Decimal('0'), after_24h_dec - Decimal(str(primary_sf.discount or 0)) - Decimal(str(primary_sf.amount_paid or 0)))),
                    'token_paid_at': token_ts.isoformat() if token_ts else None,
                    'deadline_24h': deadline_24h_dt.isoformat() if deadline_24h_dt else None,
                    'next_link_expiry': (
                        format_duration_label(timing_cfg['second_remaining_link_expiry_minutes'])
                        if primary_sf.after_24h_fee_applied
                        else format_duration_label(timing_cfg['first_remaining_link_expiry_minutes'])
                    ),
                }

        return Response({
            'success': True, 
            'role': role, 
            'student_id': str(student.id),
            'admission_id': admission_id,
            'admission_number': admission_number,
            'payment_history': payment_history,
            'data': {
                'admission_id': admission_id,
                'admission_number': admission_number,
                'is_fully_paid': (is_institute_fees_paid and is_icsi_fees_paid),
                'is_institute_fees_paid': is_institute_fees_paid,
                'is_icsi_fees_paid': is_icsi_fees_paid,
                'summary': {
                    'total_billed': total_billed,
                    'total_discount': total_discount,
                    'total_paid': total_paid,
                    'total_due': total_due,
                    'icsi_fees_payment': icsi_fees_payment,
                    'icsi_discount_percent': float(icsi_components['discount_percent']),
                    'icsi_fees_total': icsi_fees_total,
                    'icsi_fees_paid': icsi_fees_paid,
                    'icsi_fees_remaining': icsi_fees_remaining,
                    'icsi_fees_status': icsi_fees_status,
                },
                'after_24h_fee_info': after_24h_fee_info,
                'finance_notice': finance_notice,
                'remaining_fee_options': remaining_fee_options,
                'icsi_fee_options': icsi_fee_options,
                'installment_payment_options': installment_payment_options,
                'fees': fee_serializer.data,
                'installments': installments_data,
                'installments_enabled': installments_enabled,
                'payments': payment_serializer.data,
                'refunds': refund_serializer.data,
                'payment_history': payment_history,
            }
        })

    def post(self, request):
        user = request.user
        role = _user_role(user)
        
        if role not in ['student', 'parents']:
            return Response({'success': False, 'message': 'Only students or parents can access this API.'}, status=403)
            
        import re
        import time
        from students.models import Student, ParentLink

        try:
            if role == 'student':
                student_id = request.data.get('student_id') or request.GET.get('student_id')
                student_qs = Student.objects.select_related('admission', 'branch').filter(user=user)
                if student_id:
                    student = student_qs.filter(id=student_id).first()
                else:
                    student = student_qs.order_by('-created_at').first()
                if not student:
                    raise Student.DoesNotExist
            else:
                student_id = request.data.get('student_id') or request.GET.get('student_id')
                if student_id:
                    link = ParentLink.objects.select_related('student__admission', 'student__branch').filter(parent=user, student_id=student_id).first()
                    if not link:
                        raise ParentLink.DoesNotExist
                    student = link.student
                else:
                    link = ParentLink.objects.select_related('student__admission', 'student__branch').filter(parent=user).first()
                    if not link:
                        return Response({'success': False, 'message': 'No linked students found.'}, status=404)
                    student = link.student
        except (Student.DoesNotExist, ParentLink.DoesNotExist):
            return Response({'success': False, 'message': 'Student profile not found or access denied.'}, status=404)

        installment_item_id = request.data.get('installment_item_id') or request.data.get('installment_item')
        raw_payment_type = (request.data.get('payment_type') or '').strip().lower()
        if raw_payment_type in ('icsi', 'icsi_fee', 'icsi_fees'):
            payment_type = 'icsi_fees'
        elif raw_payment_type:
            payment_type = raw_payment_type
        elif installment_item_id:
            payment_type = 'installment'
        else:
            payment_type = 'full_payment'

        default_choice = 'cash' if payment_type == 'icsi_fees' else 'online'
        payment_choice = (request.data.get('payment_choice') or request.data.get('payment_mode') or default_choice).strip().lower()

        # Validate payment_type
        if payment_type not in ('full_payment', 'finance', 'installment', 'icsi_fees'):
            return Response({
                'success': False,
                'message': "Invalid payment_type. Must be 'full_payment', 'finance', 'installment', or 'icsi_fees'."
            }, status=status.HTTP_400_BAD_REQUEST)

        installment_item = None
        installment_label = None
        student_fee_id_param = request.data.get('student_fee_id')

        # ── 0. Separate ICSI Fee Cash Payment Flow ────────────────────────────
        if payment_type == 'icsi_fees':
            if payment_choice != 'cash':
                return Response({
                    'success': False,
                    'message': "ICSI fees can only be paid via cash (payment_choice='cash').",
                }, status=status.HTTP_400_BAD_REQUEST)

            if student_fee_id_param:
                student_fee = StudentFee.objects.select_related('fee_structure').filter(
                    id=student_fee_id_param, student=student
                ).first()
            else:
                student_fee = StudentFee.objects.select_related('fee_structure').filter(
                    student=student
                ).order_by('-created_at').first()
            if not student_fee:
                return Response({'success': False, 'message': 'No student fee record found.'}, status=404)

            admission = getattr(student, 'admission', None)
            icsi_total = Decimal(str(student_fee.icsi_total_amount or 0))
            if icsi_total <= Decimal('0') and admission is not None:
                inferred_icsi = get_applicable_icsi_fee(student_fee.fee_structure, admission=admission)
                if inferred_icsi > Decimal('0'):
                    student_fee.icsi_total_amount = inferred_icsi
                    student_fee.icsi_status = 'pending' if Decimal(str(student_fee.icsi_amount_paid or 0)) <= Decimal('0') else student_fee.icsi_status
                    student_fee.save(update_fields=['icsi_total_amount', 'icsi_status', 'updated_at'])
                    icsi_total = inferred_icsi

            if icsi_total <= Decimal('0'):
                return Response({
                    'success': False,
                    'message': 'No ICSI fees are payable through the institute for this enrollment.',
                }, status=status.HTTP_400_BAD_REQUEST)

            icsi_paid = Decimal(str(student_fee.icsi_amount_paid or 0))
            icsi_remaining = max(Decimal('0'), icsi_total - icsi_paid)
            if icsi_remaining <= Decimal('0'):
                return Response({
                    'success': False,
                    'message': 'ICSI fees have already been fully paid.',
                    'data': {
                        'icsi_fees_total': float(icsi_total),
                        'icsi_fees_paid': float(icsi_paid),
                        'icsi_fees_remaining': 0.0,
                        'icsi_fees_status': 'paid',
                    },
                }, status=status.HTTP_400_BAD_REQUEST)

            pending_icsi_qs = Payment.objects.filter(
                student_fee=student_fee,
                fee_type='icsi',
                status__in=PENDING_PAYMENT_STATUSES,
            ).order_by('-created_at')
            pending_icsi_sum = pending_icsi_qs.aggregate(total=Sum('amount'))['total'] or Decimal('0')
            available_icsi_due = max(Decimal('0'), icsi_remaining - Decimal(str(pending_icsi_sum)))
            if available_icsi_due <= Decimal('0'):
                existing_pending = pending_icsi_qs.first()
                return Response({
                    'success': False,
                    'message': 'An ICSI cash payment proof is already submitted and pending approval.',
                    'data': {
                        'payment_id': str(existing_pending.id) if existing_pending else None,
                        'receipt_number': existing_pending.receipt_number if existing_pending else None,
                        'amount': float(existing_pending.amount) if existing_pending else float(pending_icsi_sum),
                        'payment_mode': 'cash',
                        'fee_type': 'icsi',
                        'status': existing_pending.status if existing_pending else 'approval_pending',
                    },
                }, status=status.HTTP_409_CONFLICT)

            raw_amount = request.data.get('amount')
            if raw_amount is not None and str(raw_amount).strip() != '':
                try:
                    amount_to_pay = Decimal(str(raw_amount))
                except Exception:
                    return Response({
                        'success': False,
                        'message': 'Please provide a valid ICSI payment amount.',
                    }, status=status.HTTP_400_BAD_REQUEST)
                if amount_to_pay <= Decimal('0'):
                    return Response({
                        'success': False,
                        'message': 'ICSI payment amount must be greater than 0.',
                    }, status=status.HTTP_400_BAD_REQUEST)
                if amount_to_pay > available_icsi_due + Decimal('0.01'):
                    return Response({
                        'success': False,
                        'message': f"ICSI payment amount (₹{amount_to_pay}) exceeds the remaining ICSI fee due (₹{available_icsi_due}).",
                    }, status=status.HTTP_400_BAD_REQUEST)
            else:
                amount_to_pay = available_icsi_due

            payment_proof = request.FILES.get('payment_proof') or request.FILES.get('payment_screenshot')
            transaction_ref = (request.data.get('transaction_ref') or request.data.get('transaction_id') or '').strip()
            payment_note = (request.data.get('payment_note') or request.data.get('note') or '').strip()

            note_text = "ICSI fee payment (CASH) submitted by student."
            if payment_note:
                note_text += f" Note: {payment_note}"

            payment = Payment.objects.create(
                student=student,
                admission=admission,
                student_fee=student_fee,
                installment_item=None,
                fee_type='icsi',
                amount=amount_to_pay,
                payment_mode='cash',
                transaction_ref=transaction_ref,
                payment_proof=payment_proof,
                status='approval_pending',
                payment_date=timezone.now().date(),
                note=note_text,
            )

            proof_url = None
            if payment.payment_proof:
                try:
                    proof_url = request.build_absolute_uri(payment.payment_proof.url)
                except Exception:
                    proof_url = str(payment.payment_proof)

            if admission is not None:
                admission.add_payment_history_entry('payment_approval_pending', {
                    'fee_type': 'icsi',
                    'fee_type_display': 'ICSI Fee',
                    'payment_choice': 'cash',
                    'payment_type': 'icsi_fees',
                    'payment_type_display': 'ICSI Fees',
                    'amount': float(amount_to_pay),
                    'amount_to_pay': float(amount_to_pay),
                    'icsi_fees_total': float(icsi_total),
                    'icsi_fees_paid': float(icsi_paid),
                    'icsi_fees_remaining': float(icsi_remaining),
                    'transaction_id': transaction_ref,
                    'receipt_number': payment.receipt_number,
                    'status': 'approval_pending',
                    'payment_screenshot': proof_url,
                    'payment_proof': proof_url,
                    'date': timezone.now().date().isoformat(),
                    'note': note_text,
                })

            try:
                from core.utils import notify_users_by_role
                notify_users_by_role(
                    roles=['front_desk', 'accountant', 'super_admin'],
                    title='ICSI Fee Cash Payment Proof Submitted',
                    body=(
                        f"Student {student.full_name} submitted ICSI fee cash payment proof of "
                        f"₹{float(amount_to_pay):,.0f}. Ref: {transaction_ref or 'N/A'}. Pending approval."
                    ),
                    organization=student.branch.organization if getattr(student, 'branch', None) else None,
                    branch=student.branch if getattr(student, 'branch', None) else None,
                    metadata={
                        'payment_id': str(payment.id),
                        'admission_id': str(admission.id) if admission else '',
                        'fee_type': 'icsi',
                        'type': 'payment_approval_pending',
                    },
                    notification_type='fees',
                    action_required=True,
                )
            except Exception as notify_err:
                logger.error(f"Failed to notify staff of ICSI cash payment: {notify_err}")

            return Response({
                'success': True,
                'payment_type': 'icsi_fees',
                'payment_choice': 'cash',
                'fee_type': 'icsi',
                'message': (
                    'ICSI fee cash payment proof submitted successfully! '
                    'It is pending verification by Front Desk / Accountant and final approval by Super Admin.'
                ),
                'data': {
                    'payment_id': str(payment.id),
                    'receipt_number': payment.receipt_number,
                    'student_id': str(student.id),
                    'admission_id': getattr(student, 'admission_id', None),
                    'student_fee_id': str(student_fee.id),
                    'fee_type': 'icsi',
                    'fee_type_display': 'ICSI Fee',
                    'payment_type': 'icsi_fees',
                    'payment_type_display': 'ICSI Fees',
                    'amount': float(payment.amount),
                    'payment_mode': payment.payment_mode,
                    'transaction_ref': payment.transaction_ref,
                    'status': payment.status,
                    'status_display': payment.get_status_display(),
                    'payment_date': payment.payment_date.isoformat(),
                    'payment_proof_url': proof_url,
                },
            }, status=status.HTTP_201_CREATED)

        if payment_type == 'installment':
            if installment_item_id:
                try:
                    installment_item = InstallmentItem.objects.select_related(
                        'plan', 'plan__student_fee', 'plan__student_fee__fee_structure'
                    ).get(
                        pk=installment_item_id,
                        plan__student_fee__student=student,
                    )
                except (InstallmentItem.DoesNotExist, ValueError):
                    return Response(
                        {'success': False, 'message': 'Installment item not found for this student.'},
                        status=status.HTTP_404_NOT_FOUND,
                    )
                student_fee = installment_item.plan.student_fee
            else:
                # Auto-select earliest unpaid item from an approved/active admin/accountant installment plan
                candidate_plans = (
                    InstallmentPlan.objects.filter(
                        student_fee__student=student,
                        status__in=('approved', 'active'),
                    )
                    .select_related('student_fee', 'student_fee__fee_structure')
                    .prefetch_related('items')
                    .order_by('-created_at')
                )
                for plan in candidate_plans:
                    plan_items = list(plan.items.all().order_by('due_date', 'id'))
                    if not plan_items or _is_default_lumpsum_plan(plan, plan_items):
                        continue
                    unpaid = next((it for it in plan_items if not it.is_paid), None)
                    if unpaid is not None:
                        installment_item = unpaid
                        student_fee = plan.student_fee
                        break
                if installment_item is None:
                    return Response(
                        {'success': False, 'message': 'No unpaid approved installment item found for this student.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            plan = installment_item.plan
            if plan.status == 'pending_approval':
                return Response(
                    {'success': False, 'message': 'This installment plan is pending approval and cannot be paid yet.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if plan.status == 'rejected':
                return Response(
                    {'success': False, 'message': 'This installment plan has been rejected.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if installment_item.is_paid or plan.status == 'completed':
                return Response(
                    {'success': False, 'message': 'This installment has already been paid.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Prevent duplicate pending offline payment submissions for the same installment item
            existing_pending_inst_payment = Payment.objects.filter(
                installment_item=installment_item,
                status__in=PENDING_PAYMENT_STATUSES,
            ).order_by('-created_at').first()
            if existing_pending_inst_payment is not None:
                return Response(
                    {
                        'success': False,
                        'message': 'A payment for this installment is already submitted and pending verification.',
                        'data': {
                            'payment_id': str(existing_pending_inst_payment.id),
                            'installment_item_id': str(installment_item.id),
                            'amount': float(existing_pending_inst_payment.amount),
                            'payment_mode': existing_pending_inst_payment.payment_mode,
                            'status': existing_pending_inst_payment.status,
                        },
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            item_paid_sum = Payment.objects.filter(
                installment_item=installment_item,
                status__in=FINAL_APPROVED_PAYMENT_STATUSES,
            ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
            target_amount = max(Decimal('0'), Decimal(str(installment_item.amount)) - Decimal(str(item_paid_sum)))
            if target_amount <= Decimal('0'):
                return Response(
                    {'success': False, 'message': 'This installment has already been fully paid.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            installment_label = _get_installment_item_label(installment_item)
            amount_due = student_fee.amount_due
        else:
            if student_fee_id_param:
                student_fee = StudentFee.objects.select_related('fee_structure').filter(
                    id=student_fee_id_param, student=student
                ).first()
            else:
                student_fee = StudentFee.objects.select_related('fee_structure').filter(
                    student=student
                ).order_by('-created_at').first()
            if not student_fee:
                return Response({'success': False, 'message': 'No student fee record found.'}, status=404)

            # Apply 24-hour fee escalation if >24h elapsed since token payment (for Online, Cash & Cheque)
            sync_student_fee_after_24_hours(student_fee)

            amount_due = student_fee.amount_due
            if amount_due <= 0:
                return Response({
                    'success': False,
                    'message': 'No remaining fees due. Your fee has already been fully paid.',
                    'data': {
                        'total_amount': float(student_fee.total_amount),
                        'amount_paid': float(student_fee.amount_paid),
                        'amount_due': 0,
                        'status': student_fee.status,
                    }
                }, status=status.HTTP_400_BAD_REQUEST)
            target_amount = Decimal(str(amount_due))

        # ── 1. Finance Option ──────────────────────────────────────────────────
        if payment_type == 'finance':
            if getattr(student, 'admission', None):
                student.admission.payment_type = 'finance'
                student.admission.save(update_fields=['payment_type', 'updated_at'])
                student.admission.add_payment_history_entry('finance_process_selected', {
                    'payment_type': 'finance',
                    'amount_due': float(amount_due),
                    'status': 'finance_selected',
                    'date': timezone.now().date().isoformat(),
                    'note': 'Student opted for Installment/Finance option for remaining fees.',
                })

            return Response({
                'success': True,
                'payment_type': 'finance',
                'message': 'Installment/Finance option selected. No immediate payment is required. Our finance team will assist you with the process.',
                'data': {
                    'student_id': str(student.id),
                    'admission_id': getattr(student, 'admission_id', None),
                    'student_fee_id': str(student_fee.id),
                    'payment_type': 'finance',
                    'amount_due': float(amount_due),
                    'status': 'finance_selected',
                }
            }, status=status.HTTP_200_OK)

        # ── 2. Full Payment or Installment Payment ────────────────────────────
        if payment_choice not in ('online', 'cash', 'cheque'):
            return Response({
                'success': False,
                'message': "Invalid payment_choice. Must be 'online', 'cash', or 'cheque'."
            }, status=status.HTTP_400_BAD_REQUEST)

        from .razorpay_service import create_payment_link, fetch_payment_link, cancel_payment_link

        # ── Reuse guard: an active unpaid Razorpay link for these dues already exists ──
        # Blocks BOTH generating another Razorpay link AND submitting cash/cheque while link is active.
        admission = getattr(student, 'admission', None)
        if admission is not None:
            with transaction.atomic():
                admission = type(admission).objects.select_for_update().get(pk=admission.pk)
                student.admission = admission

                history = list(admission.payment_history or [])
                pending_entry = next(
                    (
                        e for e in reversed(history)
                        if e.get('event') == 'payment_link_created'
                        and e.get('status') in ('pending', 'payment_pending', 'partially_paid')
                        and e.get('razorpay_payment_link_id')
                    ),
                    None,
                )
                if pending_entry:
                    old_link_id = pending_entry.get('razorpay_payment_link_id')
                    old_account_key = pending_entry.get('razorpay_account_key') or None
                    live = (
                        fetch_payment_link(old_link_id, account_key=old_account_key)
                        if old_account_key
                        else fetch_payment_link(old_link_id)
                    )
                    live_status = (live.get('data') or {}).get('status') if live.get('success') else None
                    try:
                        pending_amount = Decimal(str(pending_entry.get('amount') or 0))
                    except Exception:
                        pending_amount = Decimal('0')

                    current_inst_id = str(installment_item.id) if installment_item else None
                    pending_inst_id = pending_entry.get('installment_item_id')
                    same_target = (
                        pending_amount == target_amount
                        and pending_inst_id == current_inst_id
                    )

                    if live_status in ('expired', 'cancelled'):
                        # Dead link -> mark expired, notify once if expired, re-sync 24h fee, allow fresh link/offline.
                        pending_entry['status'] = live_status
                        pending_entry['whatsapp_sent'] = pending_entry.get('whatsapp_sent', False)
                        already_notified = bool(pending_entry.get('expiry_notified'))
                        if live_status == 'expired':
                            pending_entry['expired_at'] = timezone.now().isoformat()
                            pending_entry['expiry_notified'] = True
                        admission.payment_history = history
                        upd_f = ['payment_history', 'updated_at']
                        if admission.razorpay_payment_link_id == old_link_id:
                            admission.razorpay_payment_link = None
                            admission.razorpay_payment_link_id = None
                            upd_f.extend(['razorpay_payment_link', 'razorpay_payment_link_id'])
                        admission.save(update_fields=upd_f)
                        if live_status == 'expired':
                            if installment_item is None:
                                sync_student_fee_after_24_hours(student_fee)
                                amount_due = student_fee.amount_due
                                target_amount = Decimal(str(amount_due))
                            if not already_notified:
                                from .razorpay_service import send_payment_link_expired_whatsapp
                                send_payment_link_expired_whatsapp(
                                    admission=admission,
                                    student=student,
                                    amount=pending_amount,
                                    remaining_amount=target_amount,
                                    is_enrolled_student=True,
                                )
                    elif live_status == 'paid' and same_target:
                        try:
                            from .razorpay_service import sync_payment_link_status as _sync_rzp_link
                            if old_account_key:
                                _sync_rzp_link(old_link_id, reference_id_fallback=f"SF_{student_fee.id}", account_key=old_account_key)
                            else:
                                _sync_rzp_link(old_link_id, reference_id_fallback=f"SF_{student_fee.id}")
                        except Exception as sync_err:
                            logger.warning(f"[MyFees] Failed auto-syncing paid link {old_link_id}: {sync_err}")
                        return Response({
                            'success': False,
                            'message': 'Your payment for this link has already been received and recorded. Please refresh your fees.',
                            'data': {'payment_link_id': old_link_id, 'status': 'paid'},
                        }, status=status.HTTP_409_CONFLICT)
                    elif same_target:
                        # live_status is 'created' / 'partially_paid' / unknown (fetch failed)
                        # An active unpaid link exists: block both online generation and cash/cheque submission.
                        return Response({
                            'success': False,
                            'message': 'Your payment link for this payment is already generated. Please pay from the payment history.',
                            'data': {
                                'payment_link_url': pending_entry.get('razorpay_payment_link') or admission.razorpay_payment_link,
                                'payment_link_id': old_link_id,
                                'amount': float(pending_amount),
                                'installment_item_id': current_inst_id,
                                'status': 'link_already_generated',
                            },
                        }, status=status.HTTP_409_CONFLICT)
                    elif live_status != 'paid':
                        # Amount or target installment changed since the old link was made -> cancel old link.
                        if old_account_key:
                            cancel_payment_link(old_link_id, account_key=old_account_key)
                        else:
                            cancel_payment_link(old_link_id)
                        pending_entry['status'] = 'cancelled'
                        pending_entry['note'] = 'Link cancelled: payment target or amount changed.'
                        admission.payment_history = history
                        admission.save(update_fields=['payment_history', 'updated_at'])

        # ── 2A. Online Payment via Razorpay ──────────────────────────────────
        if payment_choice == 'online':
            unique_ref = f"SF_{int(time.time())}_{student_fee.id.hex[:16]}"
            course_name = (
                student_fee.fee_structure.name
                if (student_fee.fee_structure and student_fee.fee_structure.name)
                else 'Insight Institute'
            )
            description = (
                f"{installment_label} Payment ({course_name})"
                if installment_item is not None
                else f"Remaining Fee Payment ({course_name})"
            )

            customer_phone = (
                student.phone_student
                or getattr(student, 'phone', '')
                or (getattr(student.user, 'phone', '') if getattr(student, 'user', None) else '')
                or (getattr(student.admission, 'phone_student', '') if getattr(student, 'admission', None) else '')
            )
            clean_phone = re.sub(r'\D', '', customer_phone or '')
            if len(clean_phone) > 10:
                clean_phone = clean_phone[-10:]

            notes = {
                'student_fee_id': str(student_fee.id),
                'student_id': str(student.id),
                'payment_type': payment_type,
            }
            if installment_item is not None:
                notes['installment_item_id'] = str(installment_item.id)
                inst_mins = get_fee_timing_config()['second_remaining_link_expiry_minutes']
                expires_at_dt = timezone.now() + timezone.timedelta(minutes=inst_mins)
                link_expiry_info = {
                    'expire_by': int(expires_at_dt.timestamp()),
                    'expires_at': expires_at_dt,
                    'expiry_label': format_duration_label(inst_mins),
                    'fee_tier': 'installment',
                }
            else:
                link_expiry_info = get_remaining_fee_link_expiry(student_fee)
                target_amount = Decimal(str(student_fee.amount_due))
                notes['fee_tier'] = link_expiry_info['fee_tier']

            from .utils import select_razorpay_bank_account
            selected_bank, selected_account_key = select_razorpay_bank_account(target_amount)
            if selected_bank is not None:
                notes['bank_account_id'] = str(selected_bank.id)
            if selected_account_key:
                notes['razorpay_account_key'] = selected_account_key

            sf_link_kwargs = {
                'amount': float(target_amount),
                'reference_id': unique_ref,
                'customer_name': student.full_name,
                'customer_email': student.email or '',
                'customer_contact': clean_phone,
                'description': description,
                'notes': notes,
                'expire_by': link_expiry_info['expire_by'],
            }
            if selected_account_key:
                sf_link_kwargs['account_key'] = selected_account_key

            result = create_payment_link(**sf_link_kwargs)

            if not result.get('success'):
                return Response({
                    'success': False,
                    'message': f"Failed to generate Razorpay payment link: {result.get('error', 'Unknown error')}",
                    'detail': result.get('detail'),
                }, status=status.HTTP_502_BAD_GATEWAY)

            rp_data = result.get('data', {})
            link_url = rp_data.get('short_url') or rp_data.get('url') or ''
            link_id = rp_data.get('id')
            effective_expire_by = int(rp_data.get('expire_by') or link_expiry_info['expire_by'])
            effective_expires_at = link_expiry_info['expires_at'].isoformat()

            if getattr(student, 'admission', None):
                student.admission.razorpay_payment_link = link_url
                student.admission.razorpay_payment_link_id = link_id
                student.admission.save(update_fields=['razorpay_payment_link', 'razorpay_payment_link_id', 'updated_at'])
                history_payload = {
                    'fee_type': 'institute',
                    'fee_type_display': 'Institute Fee',
                    'link_scope': 'student_fee',
                    'student_fee_id': str(student_fee.id),
                    'payment_choice': 'online',
                    'payment_type': payment_type,
                    'amount': float(target_amount),
                    'razorpay_payment_link': link_url,
                    'razorpay_payment_link_id': link_id,
                    'expire_by': effective_expire_by,
                    'expires_at': effective_expires_at,
                    'expiry_label': link_expiry_info['expiry_label'],
                    'fee_tier': link_expiry_info['fee_tier'],
                    'status': 'payment_pending',
                    'date': timezone.now().date().isoformat(),
                    'note': (
                        f'{installment_label} payment link generated via Razorpay.'
                        if installment_item is not None
                        else f"Remaining fee payment link generated via Razorpay (expires in {link_expiry_info['expiry_label']})."
                    ),
                }
                if selected_bank is not None:
                    history_payload['bank_account_id'] = str(selected_bank.id)
                if selected_account_key:
                    history_payload['razorpay_account_key'] = selected_account_key
                if installment_item is not None:
                    history_payload['installment_item_id'] = str(installment_item.id)
                    history_payload['installment_label'] = installment_label
                student.admission.add_payment_history_entry('payment_link_created', history_payload)
                try:
                    from .tasks import schedule_payment_link_expiry_check
                    sched_kwargs = {
                        'link_id': link_id,
                        'expire_by': effective_expire_by,
                        'admission_id': student.admission.id,
                        'student_fee_id': student_fee.id,
                    }
                    if selected_account_key:
                        sched_kwargs['account_key'] = selected_account_key
                    schedule_payment_link_expiry_check(**sched_kwargs)
                except Exception as sched_err:
                    logger.warning(f"[MyFees] Failed scheduling expiry check for {link_id}: {sched_err}")

            # Send WhatsApp razorpay_link template to student if phone is available
            recipient_phone = clean_phone or getattr(student, 'phone_student', None) or (getattr(student.admission, 'phone_student', None) if getattr(student, 'admission', None) else None)
            if recipient_phone and link_url:
                try:
                    from chat.notifications import send_whatsapp_with_fallback
                    rzp_suffix = str(link_url).strip()
                    for prefix in ("https://rzp.io/", "http://rzp.io/", "rzp.io/"):
                        if rzp_suffix.startswith(prefix):
                            rzp_suffix = rzp_suffix[len(prefix):]
                            break

                    send_whatsapp_with_fallback(
                        to=recipient_phone,
                        template_name="razorpay_link",
                        language_code="en",
                        components=[
                            {
                                "type": "body",
                                "parameters": [
                                    {"type": "text", "text": f"{float(target_amount):,.0f}"},
                                ]
                            },
                            {
                                "type": "button",
                                "sub_type": "url",
                                "index": 0,
                                "parameters": [
                                    {"type": "text", "text": rzp_suffix}
                                ]
                            }
                        ],
                        fallback_body=(
                            f"INSIGHT INSTITUTE OF PROFESSIONAL STUDIES has requested payment of INR {float(target_amount):,.0f}. "
                            f"You can pay through clicking below: {link_url}"
                        ),
                    )
                    logger.info(f"[MyFees] WhatsApp payment link sent to {recipient_phone} for student {student.id}")
                except Exception as wa_err:
                    logger.error(f"[MyFees] Failed to send WhatsApp razorpay_link to {recipient_phone}: {wa_err}")

            response_data = {
                'student_id': str(student.id),
                'admission_id': getattr(student, 'admission_id', None),
                'student_fee_id': str(student_fee.id),
                'amount': float(target_amount),
                'payment_link_url': link_url,
                'payment_link_id': link_id,
                'expire_by': effective_expire_by,
                'expires_at': effective_expires_at,
                'expiry_label': link_expiry_info['expiry_label'],
                'fee_tier': link_expiry_info['fee_tier'],
                'payment_mode': 'online',
                'status': 'link_generated',
            }
            if installment_item is not None:
                response_data['installment_item_id'] = str(installment_item.id)
                response_data['installment_label'] = installment_label

            return Response({
                'success': True,
                'payment_type': payment_type,
                'payment_choice': 'online',
                'message': (
                    f'Razorpay payment link generated successfully for {installment_label}.'
                    if installment_item is not None
                    else 'Razorpay payment link generated successfully for remaining fees.'
                ),
                'data': response_data,
            }, status=status.HTTP_200_OK)

        # ── 2B. Cash / Cheque with Proof Upload ──────────────────────────────
        payment_proof = request.FILES.get('payment_proof') or request.FILES.get('payment_screenshot')
        transaction_ref = (request.data.get('transaction_ref') or request.data.get('transaction_id') or '').strip()
        payment_note = (request.data.get('payment_note') or request.data.get('note') or '').strip()

        if payment_choice == 'cheque' and not transaction_ref and not payment_proof:
            return Response({
                'success': False,
                'message': 'Please provide the cheque number (transaction_ref) or upload a photo of the cheque (payment_proof).'
            }, status=status.HTTP_400_BAD_REQUEST)

        raw_amount = request.data.get('amount')
        if raw_amount is not None and str(raw_amount).strip() != '':
            try:
                amount_to_pay = Decimal(str(raw_amount))
            except Exception:
                amount_to_pay = target_amount
        else:
            amount_to_pay = target_amount
        if amount_to_pay <= Decimal('0'):
            amount_to_pay = target_amount
        if installment_item is not None and amount_to_pay > target_amount + Decimal('0.01'):
            return Response({
                'success': False,
                'message': f"Payment amount (₹{amount_to_pay}) exceeds the remaining installment amount (₹{target_amount}).",
            }, status=status.HTTP_400_BAD_REQUEST)

        if installment_item is not None:
            note_text = f"{installment_label} payment ({payment_choice.upper()}) submitted by student."
        else:
            note_text = f"Remaining fee payment ({payment_choice.upper()}) submitted by student."
        if payment_note:
            note_text += f" Note: {payment_note}"

        cheque_kwargs = {}
        if payment_choice == 'cheque':
            if request.data.get('payer_bank_name'):
                cheque_kwargs['payer_bank_name'] = str(request.data.get('payer_bank_name')).strip()
            if request.data.get('cheque_number') or transaction_ref:
                cheque_kwargs['cheque_number'] = str(request.data.get('cheque_number') or transaction_ref).strip()
            if request.data.get('name_on_cheque'):
                cheque_kwargs['name_on_cheque'] = str(request.data.get('name_on_cheque')).strip()
            if request.data.get('cheque_date'):
                cheque_kwargs['cheque_date'] = request.data.get('cheque_date')

        payment = Payment.objects.create(
            student=student,
            admission=getattr(student, 'admission', None),
            student_fee=student_fee,
            installment_item=installment_item,
            amount=amount_to_pay,
            payment_mode=payment_choice,
            transaction_ref=transaction_ref,
            payment_proof=payment_proof,
            status='approval_pending',
            payment_date=timezone.now().date(),
            note=note_text,
            **cheque_kwargs,
        )

        if getattr(student, 'admission', None):
            offline_proof_url = request.build_absolute_uri(payment.payment_proof.url) if payment.payment_proof else None
            offline_history_payload = {
                'fee_type': 'institute',
                'fee_type_display': 'Institute Fee',
                'payment_choice': payment_choice,
                'payment_type': payment_type,
                'amount': float(amount_to_pay),
                'amount_to_pay': float(amount_to_pay),
                'transaction_id': transaction_ref,
                'receipt_number': payment.receipt_number,
                'status': 'approval_pending',
                'payment_screenshot': offline_proof_url,
                'payment_proof': offline_proof_url,
                'date': timezone.now().date().isoformat(),
                'note': note_text,
            }
            if installment_item is not None:
                offline_history_payload['installment_item_id'] = str(installment_item.id)
                offline_history_payload['installment_label'] = installment_label
            student.admission.add_payment_history_entry('offline_payment_selected', offline_history_payload)

        try:
            from core.utils import notify_users_by_role
            notif_subject = (
                f'{installment_label} Payment Proof Submitted ({payment_choice.title()})'
                if installment_item is not None
                else f'Remaining Fee Payment Proof Submitted ({payment_choice.title()})'
            )
            notif_body = (
                f"Student {student.full_name} submitted {installment_label.lower()} payment proof of ₹{float(amount_to_pay):,.0f} "
                f"via {payment_choice.title()}. Transaction/Ref: {transaction_ref or 'N/A'}. Pending verification."
                if installment_item is not None
                else (
                    f"Student {student.full_name} submitted remaining fee payment proof of ₹{float(amount_to_pay):,.0f} "
                    f"via {payment_choice.title()}. Transaction/Ref: {transaction_ref or 'N/A'}. Pending verification."
                )
            )
            notify_users_by_role(
                roles=['accountant', 'super_admin'],
                title=notif_subject,
                body=notif_body,
                organization=student.branch.organization if getattr(student, 'branch', None) else None,
                branch=student.branch if getattr(student, 'branch', None) else None,
                metadata={
                    'payment_id': str(payment.id),
                    'installment_item_id': str(installment_item.id) if installment_item else None,
                    'type': 'payment_approval_pending',
                },
                notification_type='fees',
                action_required=True,
            )
        except Exception as notify_err:
            logger.error(f"Failed to notify admins of fee payment: {notify_err}")

        proof_url = request.build_absolute_uri(payment.payment_proof.url) if payment.payment_proof else None

        response_data = {
            'payment_id': str(payment.id),
            'receipt_number': payment.receipt_number,
            'student_id': str(student.id),
            'admission_id': getattr(student, 'admission_id', None),
            'student_fee_id': str(student_fee.id),
            'amount': float(payment.amount),
            'payment_mode': payment.payment_mode,
            'transaction_ref': payment.transaction_ref,
            'status': payment.status,
            'status_display': payment.get_status_display(),
            'payment_date': payment.payment_date.isoformat(),
            'payment_proof_url': proof_url,
        }
        if installment_item is not None:
            response_data['installment_item_id'] = str(installment_item.id)
            response_data['installment_label'] = installment_label

        return Response({
            'success': True,
            'payment_type': payment_type,
            'payment_choice': payment_choice,
            'message': (
                f"{installment_label} payment proof for {payment_choice.title()} submitted successfully! "
                "It is pending verification by the accountant and super admin."
                if installment_item is not None
                else (
                    f"Remaining fee payment proof for {payment_choice.title()} submitted successfully! "
                    "It is pending verification by the accountant and super admin."
                )
            ),
            'data': response_data,
        }, status=status.HTTP_201_CREATED)

import json
from django.conf import settings
from rest_framework.permissions import AllowAny
from .razorpay_service import (
    create_payment_link,
    build_upi_link,
    fetch_payment_link,
    sync_payment_link_status,
    cancel_payment_link,
    fetch_payment,
    create_refund,
    process_payment_link_paid_event,
    process_payment_link_cancelled_event,
    process_refund_processed_event,
    is_razorpay_enabled,
    verify_webhook_signature,
)


class RazorpayGeneratePaymentLinkView(APIView):
    """
    POST /api/v1/fees/razorpay/generate-link/
    Body: {
        "student_fee_id": "<uuid>",
        "payment_type":   "token_full" | "token_finance",
        "amount":         5000           # optional override
    }
    payment_type='token_full'    → charges the full outstanding amount
    payment_type='token_finance' → charges only the token/registration amount
    """

    def post(self, request):
        student_fee_id      = request.data.get('student_fee_id')
        payment_type        = request.data.get('payment_type', 'token_full')
        override_amount     = request.data.get('amount')
        installment_item_id = request.data.get('installment_item_id')

        if not student_fee_id:
            return Response({'success': False, 'message': 'student_fee_id is required.'}, status=400)

        try:
            sf = StudentFee.objects.select_related('student', 'fee_structure').get(pk=student_fee_id)
        except StudentFee.DoesNotExist:
            return Response({'success': False, 'message': 'Student fee not found.'}, status=404)

        student, fee_structure = sf.student, sf.fee_structure

        installment_item = None
        if installment_item_id:
            try:
                installment_item = InstallmentItem.objects.select_related('plan').get(
                    pk=installment_item_id,
                    plan__student_fee=sf,
                )
            except InstallmentItem.DoesNotExist:
                return Response({'success': False, 'message': 'Installment item not found for this student fee.'}, status=404)

        # Resolve amount
        if override_amount:
            amount = float(override_amount)
        elif installment_item is not None:
            amount = float(installment_item.amount)
        elif payment_type == 'token_full':
            amount = float(sf.amount_due)
        else:
            amount = float(fee_structure.token_amount) if (fee_structure and fee_structure.token_amount) else float(sf.amount_due)

        if amount <= 0:
            return Response({'success': False, 'message': 'Amount must be greater than zero.'}, status=400)

        admission = getattr(student, 'admission', None)
        if admission is None:
            try:
                from onboarding.models import Admission
                admission = Admission.objects.filter(email=student.email).order_by('-submitted_at').first()
            except Exception:
                pass

        import time
        ref_id = f"SF_{int(time.time())}_{sf.id.hex[:16]}"
        notes = {
            'student_fee_id': str(sf.id),
            'student_id': str(student.id),
            'payment_type': str(payment_type),
        }
        if installment_item is not None:
            notes['installment_item_id'] = str(installment_item.id)
            inst_mins = get_fee_timing_config()['second_remaining_link_expiry_minutes']
            expires_at_dt = timezone.now() + timezone.timedelta(minutes=inst_mins)
            gen_expire_by = int(expires_at_dt.timestamp())
        else:
            gen_expiry_info = get_remaining_fee_link_expiry(sf)
            gen_expire_by = gen_expiry_info['expire_by']
            expires_at_dt = gen_expiry_info['expires_at']

        from .utils import select_razorpay_bank_account
        selected_bank, selected_account_key = select_razorpay_bank_account(Decimal(str(amount)))
        if selected_bank is not None:
            notes['bank_account_id'] = str(selected_bank.id)
        if selected_account_key:
            notes['razorpay_account_key'] = selected_account_key

        gen_link_kwargs = {
            'amount': amount,
            'reference_id': ref_id,
            'customer_name': student.full_name,
            'customer_email': student.email or '',
            'customer_contact': (
                getattr(student, 'phone_student', None)
                or getattr(student, 'phone', None)
                or (getattr(admission, 'phone_student', None) if admission else None)
                or ''
            ),
            'description': f"Fee Payment — {fee_structure.name if fee_structure else 'Insight Institute'}",
            'notes': notes,
            'expire_by': gen_expire_by,
        }
        if selected_account_key:
            gen_link_kwargs['account_key'] = selected_account_key

        result = create_payment_link(**gen_link_kwargs)

        if not result['success']:
            return Response({'success': False, 'message': result['error'], 'detail': result.get('detail')}, status=502)

        rp = result['data']
        effective_gen_expire_by = int(rp.get('expire_by') or gen_expire_by)

        # Persist link back to admission record if available
        try:
            if admission:
                admission.razorpay_payment_link    = rp.get('short_url', '')
                admission.razorpay_payment_link_id = rp.get('id', '')
                admission.save(update_fields=['razorpay_payment_link', 'razorpay_payment_link_id', 'updated_at'])
                gen_hist_payload = {
                    'fee_type': 'institute',
                    'fee_type_display': 'Institute Fee',
                    'link_scope': 'student_fee',
                    'student_fee_id': str(sf.id),
                    'payment_choice': 'online',
                    'payment_type': 'installment' if installment_item is not None else str(payment_type),
                    'amount': float(amount),
                    'razorpay_payment_link': rp.get('short_url', ''),
                    'razorpay_payment_link_id': rp.get('id', ''),
                    'expire_by': effective_gen_expire_by,
                    'expires_at': expires_at_dt.isoformat(),
                    'status': 'payment_pending',
                    'date': timezone.now().date().isoformat(),
                    'note': 'Payment link generated via Razorpay.',
                }
                if selected_bank is not None:
                    gen_hist_payload['bank_account_id'] = str(selected_bank.id)
                if selected_account_key:
                    gen_hist_payload['razorpay_account_key'] = selected_account_key
                if installment_item is not None:
                    gen_hist_payload['installment_item_id'] = str(installment_item.id)
                    gen_hist_payload['installment_label'] = _get_installment_item_label(installment_item)
                admission.add_payment_history_entry('payment_link_created', gen_hist_payload)
                from .tasks import schedule_payment_link_expiry_check
                sched_kwargs = {
                    'link_id': rp.get('id', ''),
                    'expire_by': effective_gen_expire_by,
                    'admission_id': admission.id,
                    'student_fee_id': sf.id,
                }
                if selected_account_key:
                    sched_kwargs['account_key'] = selected_account_key
                schedule_payment_link_expiry_check(**sched_kwargs)
        except Exception:
            pass

        # Send WhatsApp razorpay_link template to student if phone is available
        recipient_phone = getattr(student, 'phone', None) or (getattr(admission, 'phone_student', None) if admission else None)
        short_url = rp.get('short_url', '')
        if recipient_phone and short_url:
            try:
                from chat.notifications import send_whatsapp_with_fallback
                rzp_suffix = str(short_url).strip()
                for prefix in ("https://rzp.io/", "http://rzp.io/", "rzp.io/"):
                    if rzp_suffix.startswith(prefix):
                        rzp_suffix = rzp_suffix[len(prefix):]
                        break

                send_whatsapp_with_fallback(
                    to=recipient_phone,
                    template_name="razorpay_link",
                    language_code="en",
                    components=[
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": f"{float(amount):,.0f}"},
                            ]
                        },
                        {
                            "type": "button",
                            "sub_type": "url",
                            "index": 0,
                            "parameters": [
                                {"type": "text", "text": rzp_suffix}
                            ]
                        }
                    ],
                    fallback_body=(
                        f"INSIGHT INSTITUTE OF PROFESSIONAL STUDIES has requested payment of INR {float(amount):,.0f}. "
                        f"You can pay through clicking below: {short_url}"
                    ),
                )
            except Exception as e:
                logger.error(f"Failed to send WhatsApp razorpay_link to student: {e}")

        return Response({
            'success': True,
            'message': 'Razorpay payment link created.',
            'data': {
                'payment_link_id': rp.get('id'),
                'short_url':       rp.get('short_url'),
                'amount':          amount,
                'payment_type':    payment_type,
                'status':          rp.get('status'),
                'expire_by':       rp.get('expire_by'),
            }
        }, status=201)


class RazorpayDirectPaymentLinkView(APIView):
    """
    POST /api/v1/fees/razorpay/generate-direct-link/
    Generate a Razorpay payment link directly with the parameters passed in the body.
    Body parameters:
    - amount (required): Amount in INR
    - reference_id (required): Unique string identifier
    - customer_name (required): Payer name
    - customer_email (optional): Payer email
    - customer_contact (optional): Payer phone (10-digit)
    - description (optional): Description for payment
    - upi_id (optional): UPI ID
    """
    
    def post(self, request):
        amount = request.data.get('amount')
        reference_id = request.data.get('reference_id')
        customer_name = request.data.get('customer_name')
        customer_contact = request.data.get('customer_contact')
        
        if not amount or not reference_id or not customer_name:
            return Response({
                'success': False, 
                'message': 'amount, reference_id, and customer_name are required.'
            }, status=400)
            

        from .utils import select_razorpay_bank_account
        selected_bank, selected_account_key = select_razorpay_bank_account(Decimal(str(amount)))
        direct_notes = {}
        if selected_bank is not None:
            direct_notes['bank_account_id'] = str(selected_bank.id)
        if selected_account_key:
            direct_notes['razorpay_account_key'] = selected_account_key

        direct_kwargs = {
            'amount': amount,
            'reference_id': reference_id,
            'customer_name': customer_name,
            'customer_email': request.data.get('customer_email', ''),
            'customer_contact': customer_contact or '',
            'description': request.data.get('description', 'Direct Payment'),
            'upi_id': request.data.get('upi_id'),
        }
        if direct_notes:
            direct_kwargs['notes'] = direct_notes
        if selected_account_key:
            direct_kwargs['account_key'] = selected_account_key

        result = create_payment_link(**direct_kwargs)
        
        if not result['success']:
            return Response({'success': False, 'message': result['error'], 'detail': result.get('detail')}, status=502)
            
        rp_data = result.get('data') or {}
        short_url = rp_data.get('short_url', '')
        if customer_contact and short_url:
            try:
                from chat.notifications import send_whatsapp_with_fallback
                rzp_suffix = str(short_url).strip()
                for prefix in ("https://rzp.io/", "http://rzp.io/", "rzp.io/"):
                    if rzp_suffix.startswith(prefix):
                        rzp_suffix = rzp_suffix[len(prefix):]
                        break

                send_whatsapp_with_fallback(
                    to=customer_contact,
                    template_name="razorpay_link",
                    language_code="en",
                    components=[
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": f"{float(amount):,.0f}"},
                            ]
                        },
                        {
                            "type": "button",
                            "sub_type": "url",
                            "index": 0,
                            "parameters": [
                                {"type": "text", "text": rzp_suffix}
                            ]
                        }
                    ],
                    fallback_body=(
                        f"INSIGHT INSTITUTE OF PROFESSIONAL STUDIES has requested payment of INR {float(amount):,.0f}. "
                        f"You can pay through clicking below: {short_url}"
                    ),
                )
            except Exception as e:
                logger.error(f"Failed to send WhatsApp razorpay_link for direct payment: {e}")

        return Response({
            'success': True,
            'message': 'Razorpay payment link created.',
            'data': result['data']
        }, status=201)



class RazorpayFetchPaymentLinkView(APIView):
    """
    GET /api/v1/fees/razorpay/payment-link/<link_id>/
    Fetch live status of a Razorpay payment link and auto-approve if paid.
    """

    def get(self, request, link_id):
        result = sync_payment_link_status(link_id)
        if not result['success']:
            return Response({'success': False, 'message': result['error'], 'detail': result.get('detail')}, status=404)
        return Response({'success': True, 'data': result['data'], 'auto_processed': result.get('auto_processed')})


class RazorpayCancelPaymentLinkView(APIView):
    """
    POST /api/v1/fees/razorpay/cancel-link/<link_id>/
    Cancel/expire a Razorpay payment link.
    """

    def post(self, request, link_id):
        result = cancel_payment_link(link_id)
        if not result['success']:
            return Response({'success': False, 'message': result['error'], 'detail': result.get('detail')}, status=400)

        # Clear from any linked admission
        try:
            from onboarding.models import Admission
            Admission.objects.filter(razorpay_payment_link_id=link_id).update(
                razorpay_payment_link=None,
                razorpay_payment_link_id=None,
            )
        except Exception:
            pass

        return Response({'success': True, 'message': 'Payment link cancelled.', 'data': result['data']})


class RazorpayFetchPaymentView(APIView):
    """
    GET /api/v1/fees/razorpay/payment/<razorpay_payment_id>/
    Fetch full details of a Razorpay payment.
    """

    def get(self, request, razorpay_payment_id):
        result = fetch_payment(razorpay_payment_id)
        if not result['success']:
            return Response({'success': False, 'message': result['error'], 'detail': result.get('detail')}, status=404)
        return Response({'success': True, 'data': result['data']})


class RazorpayRefundView(APIView):
    """
    POST /api/v1/fees/razorpay/refund/
    Body: {
        "payment_id":       "pay_xxx",    # Razorpay payment ID
        "amount":           1000,         # INR amount to refund
        "reason":           "...",
        "local_payment_id": "<uuid>"      # optional â€” local Payment record to create Refund against
    }
    """

    def post(self, request):
        razorpay_payment_id = request.data.get('payment_id')
        amount              = request.data.get('amount')
        reason              = request.data.get('reason', '')
        local_payment_id    = request.data.get('local_payment_id')

        if not razorpay_payment_id or not amount:
            return Response({'success': False, 'message': 'payment_id and amount are required.'}, status=400)

        result = create_refund(payment_id=razorpay_payment_id, amount=amount, reason=reason)
        if not result['success']:
            return Response({'success': False, 'message': result['error'], 'detail': result.get('detail')}, status=502)

        rp = result['data']

        # Optionally create local Refund record
        local_refund = None
        if local_payment_id:
            try:
                local_payment = Payment.objects.get(pk=local_payment_id)
                local_refund  = Refund.objects.create(
                    payment      = local_payment,
                    amount       = float(amount),
                    reason       = reason,
                    status       = 'completed',
                    processed_by = request.user if request.user.is_authenticated else None,
                )
                update_student_fee_status(local_payment.student_fee_id)
            except Payment.DoesNotExist:
                logger.warning(f"Local payment {local_payment_id} not found â€” Razorpay refund still processed.")
            except Exception as exc:
                logger.error(f"Local refund record creation failed: {exc}")

        return Response({
            'success': True,
            'message': 'Refund initiated on Razorpay.',
            'data': {
                'razorpay_refund_id':  rp.get('id'),
                'razorpay_payment_id': razorpay_payment_id,
                'amount':              float(amount),
                'status':              rp.get('status'),
                'local_refund_id':     str(local_refund.id) if local_refund else None,
            }
        }, status=201)


class RazorpayWebhookView(APIView):
    """
    POST /api/v1/fees/razorpay/webhook/
    Receives and processes Razorpay webhook events.
    Register this URL in Razorpay Dashboard â†’ Webhooks.
    Supported events: payment_link.paid, refund.processed
    """

    def get_permissions(self):
        return [AllowAny()]

    def post(self, request):
        # Verify signature
        signature = request.headers.get('X-Razorpay-Signature', '')
        if not verify_webhook_signature(request.body, signature):
            logger.warning("Razorpay webhook: invalid signature â€” rejected.")
            return Response({'success': False, 'message': 'Invalid signature.'}, status=400)

        try:
            payload = json.loads(request.body)
        except json.JSONDecodeError:
            return Response({'success': False, 'message': 'Invalid JSON.'}, status=400)

        event = payload.get('event', '')
        logger.info(f"Razorpay webhook received: {event}")

        if event in ('payment_link.paid', 'payment_link.partially_paid', 'payment.captured', 'order.paid'):
            result = process_payment_link_paid_event(payload)

        elif event == 'refund.processed':
            result = process_refund_processed_event(payload)
            
        elif event in ('payment_link.cancelled', 'payment_link.expired'):
            result = process_payment_link_cancelled_event(payload)
        else:
            return Response({'success': True})

        if not result.get('success'):
            logger.error(f"Razorpay webhook processing failed for {event}: {result.get('error')}")
            return Response(
                {'success': False, 'message': result.get('error', 'Webhook processing failed.')},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return Response({'success': True})


class RazorpayWebhookTestView(APIView):
    """
    POST /api/v1/fees/razorpay/webhook/test/
    Safe test endpoint that simulates a 'payment_link.paid' webhook event
    without requiring a live Razorpay callback. Runs the full pipeline:
    - Payment record creation (SF_ flow) or Admission status update (ADM_ flow)
    - Receipt PDF auto-generation
    - Email dispatch (with PDF attachment)
    - WhatsApp notification (PDF document or text fallback)

    Request body:
    {
        "reference_id": "SF_<uuid>_token_full" | "ADM_<admission_id>",
        "amount": 5000,
        "rp_payment_id": "pay_TEST123"   (optional)
    }
    """

    def post(self, request):
        reference_id  = request.data.get('reference_id', '')
        amount_inr    = request.data.get('amount', 100)
        rp_payment_id = request.data.get('rp_payment_id') or f'pay_TEST_{reference_id[:8]}'

        if not reference_id:
            return Response(
                {
                    'success': False,
                    'message': (
                        'reference_id is required. '
                        'Examples: "SF_<uuid>_token_full" or "ADM_<admission_id>"'
                    ),
                },
                status=400,
            )

        amount_paise = int(float(amount_inr) * 100)
        simulated_payload = {
            'event': 'payment_link.paid',
            'payload': {
                'payment_link': {
                    'entity': {
                        'id': f'plink_TEST_{reference_id[:8]}',
                        'reference_id': reference_id,
                        'amount_paid': amount_paise,
                        'status': 'paid',
                    }
                },
                'payment': {
                    'entity': {
                        'id': rp_payment_id,
                        'amount': amount_paise,
                        'status': 'captured',
                    }
                },
            },
        }

        logger.info(
            '[RazorpayTest] Simulating payment_link.paid — '
            f'reference_id={reference_id}, amount=Rs.{amount_inr}'
        )

        result = process_payment_link_paid_event(simulated_payload)

        return Response({
            'success': True,
            'message': (
                'Webhook simulation complete. '
                'Check server logs and the recipient inbox / WhatsApp.'
            ),
            'simulated_payload': simulated_payload,
            'result': result,
        })
