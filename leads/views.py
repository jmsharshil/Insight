import logging
from decimal import Decimal
from core.pagination import paginate_queryset

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.exceptions import ValidationError

from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from core.utils import (
    apply_filters, has_user_branch_access,
    get_user_branch_ids, get_role_filter_q,
    get_lead_filter_q,
    RESTRICTED_ROLES,
    FULL_LEAD_ACCESS_ROLES,
    get_user_role,
)

from django.conf import settings

from .serializers import (
    get_lead_serializer, LeadStageUpdateSerializer, LeadListSerializer,
    LeadDetailSerializer, LeadUpdateSerializer, LeadReassignSerializer, LeadFeedbackSerializer,
    LeadScholarshipSerializer, LeadScholarshipApproveSerializer, LeadScholarshipRejectSerializer,
    SalesDailyPlanSerializer, SalesDailyActivitySerializer, SalesActivityPhotoSerializer,
    OdometerReadingSerializer, OdometerApproveSerializer, OdometerRejectSerializer,
    MonthlyOdometerApproveSerializer, MonthlyOdometerRejectSerializer, SERIALIZER_MAP,
)
from .utils import LeadService, apply_approved_scholarship_to_admission_and_fees
from .models import (
    Lead, LeadStage, LeadAssignmentLog, LeadFeedback, LeadScholarship,
    SalesDailyPlan, SalesDailyActivity, SalesActivityPhoto, SalesDailyActivityTiming,
    OdometerReading, FORM_TYPE_CHOICES, STAGE_CHOICES, COURSE_TYPE_CHOICES,
    GROUP_MODULE_CHOICES, ATTEMPT_TYPE_CHOICES, SCHOLARSHIP_CRITERIA_CHOICES,
)
from django.db.models import Q
import re
from rest_framework.permissions import AllowAny
from datetime import datetime
from django.utils import timezone
from chat.notifications import send_whatsapp_with_fallback, send_system_notification

FORM_TYPE_DISPLAY = dict(FORM_TYPE_CHOICES)
STAGE_DISPLAY = dict(STAGE_CHOICES)
COURSE_DISPLAY = dict(COURSE_TYPE_CHOICES)
GROUP_MODULE_DISPLAY = dict(GROUP_MODULE_CHOICES)
ATTEMPT_DISPLAY = dict(ATTEMPT_TYPE_CHOICES)

logger = logging.getLogger(__name__)

# ── Roles ────────────────────────────────────────────────────────────────────────
# RESTRICTED_ROLES and FULL_LEAD_ACCESS_ROLES imported from core.utils
# (unified with reports, dashboard, RoleChecker/additional_roles support).
# front_desk = full view access (all org leads + unassigned) but modify only
# assigned-to-self or unassigned leads.
SENIOR_ROLES = {
    'sales_senior_executive', 'branch_manager', 'super_admin',
    'admin_senior_executive', 'admin_executive'
}

def _can_modify_lead(user, lead=None):
    """
    Determines write access consistent with get_lead_filter_q + RoleChecker
    (supports additional_roles JSONField).

    - FULL modify for SENIOR_ROLES (branch_manager, sales_senior_executive,
      super_admin, admin_*)
    - front_desk / receptionist: full VIEW but modify only assigned-to-self
      or unassigned leads (branch__isnull=True)
    - RESTRICTED_ROLES: only their personally assigned leads.
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return False

    role_checker = get_user_role(user)
    if not role_checker:
        return False

    if role_checker in SENIOR_ROLES or getattr(user, 'is_superuser', False):
        return True

    if role_checker in ('front_desk', 'receptionist'):
        return bool(
            lead is None
            or (lead and (lead.assigned_to_id == user.id or lead.assigned_to_id is None))
        )

    if role_checker in RESTRICTED_ROLES:
        return bool(
            lead is None or (lead and lead.assigned_to_id == user.id)
        )

    return False

SALES_ROLES = {
    'sales_senior_executive', 'sales_executive', 'counsellor',
    'tele_caller', 'senior_tele_caller', 'telecaller',
    'associate_bdm', 'cmo', 'front_desk', 'receptionist', 'sales',
}

ODOMETER_APPROVER_ROLES = {'super_admin', 'accountant'}

def _sales_activity_access(user, activity=None):
    user_role = getattr(user, 'role', None)
    if user_role not in SALES_ROLES | ODOMETER_APPROVER_ROLES:
        return False
    return activity is None or activity.user_id == user.id or user_role in ODOMETER_APPROVER_ROLES

class SalesDailyActivityView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['activity_date', 'user', 'status', 'standard', 'board', 'medium']
    search_fields = ['user__name', 'user__email', 'user__phone', 'name', 'notes', 'target_name']
    ordering_fields = '__all__'

    def get(self, request):
        if not _sales_activity_access(request.user):
            return Response({'detail': 'Only sales staff and managers can access sales activities.'}, status=status.HTTP_403_FORBIDDEN)
        queryset = SalesDailyActivity.objects.prefetch_related('photos').select_related('user', 'odometer_reading')
        if request.user.role not in ODOMETER_APPROVER_ROLES:
            queryset = queryset.filter(user=request.user)
        elif request.user.role == 'branch_manager':
            branch_ids = get_user_branch_ids(request.user)
            if branch_ids:
                queryset = queryset.filter(user__branch_id__in=branch_ids)

        # ── Filters ──
        # 1. Search by user name, email, phone
        search = request.query_params.get('search') or request.query_params.get('name')
        if search:
            queryset = queryset.filter(
                Q(user__name__icontains=search) |
                Q(user__email__icontains=search) |
                Q(user__phone__icontains=search) |
                Q(name__icontains=search) |
                Q(notes__icontains=search) |
                Q(target_name__icontains=search)
            )

        # 2. Filter by date (supports YYYY-MM-DD or 'today')
        date_param = request.query_params.get('date')
        if date_param:
            if date_param.lower() == 'today':
                queryset = queryset.filter(activity_date=timezone.localdate())
            else:
                try:
                    parsed_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                    queryset = queryset.filter(activity_date=parsed_date)
                except ValueError:
                    return Response({'detail': 'Invalid date format. Use YYYY-MM-DD or "today".'}, status=status.HTTP_400_BAD_REQUEST)

        # 3. Date range filter
        from_date = request.query_params.get('from_date')
        if from_date:
            try:
                parsed_from = datetime.strptime(from_date, '%Y-%m-%d').date()
                queryset = queryset.filter(activity_date__gte=parsed_from)
            except ValueError:
                return Response({'detail': 'Invalid from_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        to_date = request.query_params.get('to_date')
        if to_date:
            try:
                parsed_to = datetime.strptime(to_date, '%Y-%m-%d').date()
                queryset = queryset.filter(activity_date__lte=parsed_to)
            except ValueError:
                return Response({'detail': 'Invalid to_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        user_id = request.query_params.get('user_id')
        if user_id:
            if request.user.role in ODOMETER_APPROVER_ROLES or str(request.user.id) == str(user_id):
                queryset = queryset.filter(user_id=user_id)
            else:
                return Response({'detail': 'You can only view your own sales activities.'}, status=status.HTTP_403_FORBIDDEN)

        queryset = apply_filters(self, request, queryset)

        queryset = queryset.order_by('-activity_date', '-created_at')
        serializer = SalesDailyActivitySerializer(queryset, many=True, context={'request': request})
        return Response(serializer.data)

    def post(self, request):
        if not _sales_activity_access(request.user):
            return Response({'detail': 'Only sales staff can upload sales activities.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = SalesDailyActivitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        activity_date = serializer.validated_data.get('activity_date') or timezone.localdate()
        name = serializer.validated_data.get('name', '')

        # Auto-link to the day's active plan if one exists (first matching non-cancelled plan for the date)
        plan = SalesDailyPlan.objects.filter(
            user=request.user,
            plan_date=activity_date,
        ).exclude(status='cancelled').first()

        # Always create NEW activity to support multiple per user per day (name helps distinguish them)
        activity = SalesDailyActivity.objects.create(
            user=request.user,
            activity_date=activity_date,
            name=name,
            notes=serializer.validated_data.get('notes', ''),
            plan=plan,
            target_name=serializer.validated_data.get('target_name', ''),
            target_number=serializer.validated_data.get('target_number', ''),
            students_expected=serializer.validated_data.get('students_expected'),
            students_attended=serializer.validated_data.get('students_attended'),
            standard=serializer.validated_data.get('standard', ''),
            board=serializer.validated_data.get('board', ''),
            medium=serializer.validated_data.get('medium', ''),
            seminar_reference_by=serializer.validated_data.get('seminar_reference_by', ''),
            seminar_given_by=serializer.validated_data.get('seminar_given_by', ''),
            location_link=serializer.validated_data.get('location_link', ''),
            from_date=serializer.validated_data.get('from_date'),
            to_date=serializer.validated_data.get('to_date'),
        )

        timings_data = serializer.validated_data.get('timings', [])
        for timing_data in timings_data:
            SalesDailyActivityTiming.objects.create(
                activity=activity,
                date=timing_data.get('date'),
                start_time=timing_data.get('start_time'),
                end_time=timing_data.get('end_time')
            )

        from .utils import notify_sales_event_change
        notify_sales_event_change(plan=plan, activity=activity, action='created', actor=request.user)

        return Response(
            SalesDailyActivitySerializer(activity, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class SalesDailyActivityCompleteView(APIView):
    """
    POST /api/v1/sales/activities/<uuid>/complete/
    Marks an activity as completed and updates its students_attended and notes.
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def post(self, request, activity_id):
        try:
            activity = SalesDailyActivity.objects.select_related('user').get(id=activity_id)
        except SalesDailyActivity.DoesNotExist:
            return Response({'detail': 'Sales activity not found.'}, status=status.HTTP_404_NOT_FOUND)

        if not _sales_activity_access(request.user, activity):
            return Response({'detail': 'You cannot modify this activity.'}, status=status.HTTP_403_FORBIDDEN)

        update_fields = ['status', 'updated_at']
        activity.status = 'completed'

        if 'students_attended' in request.data:
            val = request.data.get('students_attended')
            activity.students_attended = None if val in ('', 'null', 'undefined') else val
            update_fields.append('students_attended')
            
        if 'notes' in request.data:
            activity.notes = request.data.get('notes')
            update_fields.append('notes')

        if 'target_name' in request.data:
            activity.target_name = request.data.get('target_name')
            update_fields.append('target_name')

        if 'target_number' in request.data:
            activity.target_number = request.data.get('target_number')
            update_fields.append('target_number')
            
        if 'self_vehicle' in request.data:
            val = request.data.get('self_vehicle')
            if isinstance(val, str):
                val = val.lower() in ('true', 'yes', '1')
            activity.self_vehicle = bool(val)
            update_fields.append('self_vehicle')
            
        for field in ['standard', 'board', 'medium', 'seminar_reference_by', 'seminar_given_by', 'location_link', 'from_date', 'to_date']:
            if field in request.data:
                val = request.data.get(field)
                setattr(activity, field, None if val in ('', 'null', 'undefined') else val)
                update_fields.append(field)

        activity.save(update_fields=update_fields)

        if activity.plan:
            import json
            import re
            from .models import SalesPlanReminder
            
            reminders_data = request.data.get('custom_reminders')
            if isinstance(reminders_data, str):
                try:
                    reminders_data = json.loads(reminders_data)
                except json.JSONDecodeError:
                    reminders_data = []
                    
            if isinstance(reminders_data, list):
                for r_data in reminders_data:
                    if isinstance(r_data, dict) and r_data.get('reminder_time'):
                        try:
                            SalesPlanReminder.objects.create(
                                plan=activity.plan,
                                reminder_time=r_data['reminder_time'],
                                purpose=r_data.get('purpose', '')
                            )
                        except Exception:
                            pass
            else:
                # Handle FormData array like custom_reminders[0][reminder_time]
                reminder_keys = [k for k in request.data.keys() if k.startswith('custom_reminders[')]
                if reminder_keys:
                    reminders_dict = {}
                    for k in reminder_keys:
                        # Extract index and field name
                        match = re.search(r'custom_reminders\[(\d+)\]\[?([^\]]+)\]?', k)
                        if match:
                            idx = match.group(1)
                            field = match.group(2).strip('."\'')
                            if idx not in reminders_dict:
                                reminders_dict[idx] = {}
                            reminders_dict[idx][field] = request.data.get(k)
                    
                    for r_data in reminders_dict.values():
                        if r_data.get('reminder_time'):
                            try:
                                SalesPlanReminder.objects.create(
                                    plan=activity.plan,
                                    reminder_time=r_data['reminder_time'],
                                    purpose=r_data.get('purpose', '')
                                )
                            except Exception:
                                pass

        from .utils import notify_sales_event_change
        notify_sales_event_change(plan=activity.plan, activity=activity, action='updated', actor=request.user)

        return Response(
            SalesDailyActivitySerializer(activity, context={'request': request}).data,
            status=status.HTTP_200_OK,
        )


def handle_inventory_allocations(activity, inventory_items_data):
    if not inventory_items_data:
        return
    from inventory.models import Item, ItemAllocation, StockTransaction
    from rest_framework.exceptions import ValidationError
    for inv_data in inventory_items_data:
        item_id = inv_data.get('item_id')
        quantity = int(inv_data.get('quantity', 1))
        try:
            item = Item.objects.get(id=item_id)
            allocation = ItemAllocation.objects.create(
                item=item,
                sales_user=activity.user,
                quantity=quantity,
                status='issued',
                issued_by=activity.user
            )
            activity.inventory_allocations.add(allocation)
            StockTransaction.objects.create(
                item=item,
                transaction_type='allocation',
                quantity=-quantity,
                reference=f"Allocated to {activity.user.name} for activity",
                created_by=activity.user
            )
            if activity.plan_id and (
                activity.plan.inventory_status != 'pending'
                or activity.plan.inventory_24h_reminder_sent
            ):
                activity.plan.inventory_status = 'pending'
                activity.plan.inventory_24h_reminder_sent = False
                activity.plan.inventory_24h_reminder_sent_at = None
                activity.plan.save(update_fields=[
                    'inventory_status', 'inventory_24h_reminder_sent',
                    'inventory_24h_reminder_sent_at', 'updated_at',
                ])
        except Item.DoesNotExist:
            pass
        except Exception as e:
            raise ValidationError({"inventory_items": str(e)})


def _reset_plan_for_contact_reconfirmation(plan):
    """
    Reset a SalesDailyPlan back to `pending_approval` and clear all previous
    contact reminder / 1-day re-confirmation flags so a fresh confirmation
    lifecycle starts after any of the 10 seminar details are updated.
    """
    plan.status = 'pending_approval'
    plan.contact_approval_status = 'pending'
    plan.contact_responded_at = None
    plan.contact_rejection_reason = ''
    plan.contact_reminder_3d_sent = False
    plan.contact_reminder_2d_sent = False
    plan.contact_reminder_1d_sent = False
    plan.contact_confirmed_reminder_7d_sent = False
    plan.contact_confirmed_reminder_3d_sent = False
    plan.contact_1d_reconfirm_sent = False
    plan.contact_1d_reconfirm_status = 'not_sent'
    plan.contact_1d_responded_at = None
    plan.save(update_fields=[
        'status', 'contact_approval_status', 'contact_responded_at',
        'contact_rejection_reason',
        'contact_reminder_3d_sent', 'contact_reminder_2d_sent', 'contact_reminder_1d_sent',
        'contact_confirmed_reminder_7d_sent', 'contact_confirmed_reminder_3d_sent',
        'contact_1d_reconfirm_sent', 'contact_1d_reconfirm_status', 'contact_1d_responded_at',
        'updated_at',
    ])


class SalesDailyPlanView(APIView):
    """
    GET  /api/v1/sales/plans/        — List daily plans (with nested activities).
    POST /api/v1/sales/plans/        — Create or update today's plan (description).
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['plan_date', 'type', 'user', 'place']
    search_fields = ['user__name', 'user__email', 'user__phone', 'place', 'description', 'type']
    ordering_fields = '__all__'

    def get(self, request):
        queryset = SalesDailyPlan.objects.prefetch_related(
            'activities', 'activities__photos', 'activities__odometer_reading',
        ).select_related('user')

        if request.user.role not in ODOMETER_APPROVER_ROLES:
            queryset = queryset.filter(user=request.user)
        elif request.user.role == 'branch_manager':
            branch_ids = get_user_branch_ids(request.user)
            if branch_ids:
                queryset = queryset.filter(user__branch_id__in=branch_ids)

        # ── Filters ──
        search = request.query_params.get('search') or request.query_params.get('name')
        if search:
            queryset = queryset.filter(
                Q(user__name__icontains=search) |
                Q(user__email__icontains=search) |
                Q(user__phone__icontains=search) |
                Q(place__icontains=search) |
                Q(description__icontains=search) |
                Q(type__icontains=search)
            )

        date_param = request.query_params.get('date')
        if date_param:
            if date_param.lower() == 'today':
                queryset = queryset.filter(plan_date=timezone.localdate())
            else:
                try:
                    parsed_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                    queryset = queryset.filter(plan_date=parsed_date)
                except ValueError:
                    return Response({'detail': 'Invalid date format. Use YYYY-MM-DD or "today".'}, status=status.HTTP_400_BAD_REQUEST)

        from_date = request.query_params.get('from_date')
        if from_date:
            try:
                parsed_from = datetime.strptime(from_date, '%Y-%m-%d').date()
                queryset = queryset.filter(plan_date__gte=parsed_from)
            except ValueError:
                return Response({'detail': 'Invalid from_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        to_date = request.query_params.get('to_date')
        if to_date:
            try:
                parsed_to = datetime.strptime(to_date, '%Y-%m-%d').date()
                queryset = queryset.filter(plan_date__lte=parsed_to)
            except ValueError:
                return Response({'detail': 'Invalid to_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        user_id = request.query_params.get('user_id')
        if user_id:
            if request.user.role in ODOMETER_APPROVER_ROLES or str(request.user.id) == str(user_id):
                queryset = queryset.filter(user_id=user_id)
            else:
                return Response({'detail': 'You can only view your own sales plans.'}, status=status.HTTP_403_FORBIDDEN)

        queryset = apply_filters(self, request, queryset)
        
        queryset = queryset.order_by('-plan_date', '-created_at')
        serializer = SalesDailyPlanSerializer(queryset, many=True, context={'request': request})
        return Response(serializer.data)

    def post(self, request):
        plan_id = request.data.get('id') or request.data.get('plan_id')
        existing_plan = None
        if plan_id:
            try:
                existing_plan = SalesDailyPlan.objects.get(id=plan_id, user=request.user)
            except SalesDailyPlan.DoesNotExist:
                return Response({'detail': 'Plan with specified ID not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = SalesDailyPlanSerializer(
            existing_plan,
            data=request.data,
            partial=bool(existing_plan),
            context={'request': request},
        )
        serializer.is_valid(raise_exception=True)
        plan_date = serializer.validated_data.get('plan_date') or (existing_plan.plan_date if existing_plan else timezone.localdate())
        description = serializer.validated_data.get('description', existing_plan.description if existing_plan else '')
        event_type = serializer.validated_data.get('type', existing_plan.type if existing_plan else '')
        start_time = serializer.validated_data.get('start_time', existing_plan.start_time if existing_plan else None)
        end_time = serializer.validated_data.get('end_time', existing_plan.end_time if existing_plan else None)
        place = serializer.validated_data.get('place', existing_plan.place if existing_plan else '')
        plan_status = serializer.validated_data.get('status', existing_plan.status if existing_plan else 'scheduled')
        self_vehicle = request.data.get('self_vehicle', existing_plan.self_vehicle if existing_plan else False)
        
        # Parse self_vehicle to boolean if it comes as string
        if isinstance(self_vehicle, str):
            self_vehicle = self_vehicle.lower() in ('true', 'yes', '1')

        # Extract nested activities early so we can check target_name/target_number
        # whether sent at top-level or inside `activities`
        raw_activities = request.data.get('activities')
        activities_list = []
        if isinstance(raw_activities, list) and raw_activities:
            activities_list = [a for a in raw_activities if isinstance(a, dict)]
        elif isinstance(raw_activities, dict):
            activities_list = [raw_activities]
        first_act_data = activities_list[0] if activities_list else {}

        def _pick_target(field_name, fallback=''):
            for source in (first_act_data, request.data):
                if field_name in source and source.get(field_name) not in (None, 'null', 'undefined'):
                    return str(source.get(field_name)).strip()
            return fallback

        existing_first_act = existing_plan.activities.first() if existing_plan else None
        old_seminar_params = None
        if existing_plan:
            from .utils import _build_seminar_template_details
            old_seminar_params = _build_seminar_template_details(
                existing_plan, activity=existing_first_act
            )['params']

        old_target_number = (existing_first_act.target_number if existing_first_act else '') or ''
        resolved_target_number = _pick_target(
            'target_number',
            fallback=old_target_number,
        )
        resend_flag = str(request.data.get('resend_confirmation', '')).strip().lower() in ('1', 'true', 'yes')
        should_send_contact_whatsapp = False

        if existing_plan:
            plan = existing_plan
            plan.plan_date = plan_date
            plan.description = description
            plan.type = event_type
            plan.start_time = start_time
            plan.end_time = end_time
            plan.place = place
            plan.status = plan_status
            plan.self_vehicle = self_vehicle
            plan.save()
            created = False
        else:
            initial_contact_approval = 'not_required'
            if resolved_target_number and plan_status not in ('cancelled', 'completed', 'rejected'):
                plan_status = 'pending_approval'
                initial_contact_approval = 'pending'
                should_send_contact_whatsapp = True

            plan = SalesDailyPlan.objects.create(
                user=request.user,
                plan_date=plan_date,
                description=description,
                type=event_type,
                start_time=start_time,
                end_time=end_time,
                place=place,
                status=plan_status,
                self_vehicle=self_vehicle,
                contact_approval_status=initial_contact_approval,
            )
            created = True

        # Link day's activity container to the plan (create default activity only for new plans
        # or if none exists for this plan; supports multiple activities per day via name)

        if created or not plan.activities.exists():
            payloads = activities_list if activities_list else [{}]
            activity = None
            for act_data in payloads:
                name = act_data.get('activity_name') or act_data.get('name') or request.data.get('activity_name', '') or request.data.get('name', '')
                
                s_exp = act_data.get('students_expected') if 'students_expected' in act_data else request.data.get('students_expected')
                s_att = act_data.get('students_attended') if 'students_attended' in act_data else request.data.get('students_attended')
                standard = act_data.get('standard') if 'standard' in act_data else request.data.get('standard')
                board = act_data.get('board') if 'board' in act_data else request.data.get('board')
                medium = act_data.get('medium') if 'medium' in act_data else request.data.get('medium')
                seminar_reference_by = act_data.get('seminar_reference_by') if 'seminar_reference_by' in act_data else request.data.get('seminar_reference_by')
                seminar_given_by = act_data.get('seminar_given_by') if 'seminar_given_by' in act_data else request.data.get('seminar_given_by')
                target_name = act_data.get('target_name') if 'target_name' in act_data else request.data.get('target_name')
                target_number = act_data.get('target_number') if 'target_number' in act_data else request.data.get('target_number')
                location_link = act_data.get('location_link') if 'location_link' in act_data else request.data.get('location_link')
                from_date = act_data.get('from_date') if 'from_date' in act_data else request.data.get('from_date')
                to_date = act_data.get('to_date') if 'to_date' in act_data else request.data.get('to_date')
                
                act_self_veh = act_data.get('self_vehicle') if 'self_vehicle' in act_data else self_vehicle
                if isinstance(act_self_veh, str):
                    act_self_veh = act_self_veh.lower() in ('true', 'yes', '1')

                act_kwargs = {
                    'user': request.user,
                    'activity_date': plan_date,
                    'name': name or f"Activity for {plan.type or 'Plan'}",
                    'notes': act_data.get('notes') or request.data.get('notes', ''),
                    'plan': plan,
                    'status': act_data.get('status') or ('cancelled' if plan.status == 'cancelled' else 'pending'),
                    'students_expected': None if s_exp in ('', None, 'null', 'undefined') else s_exp,
                    'students_attended': None if s_att in ('', None, 'null', 'undefined') else s_att,
                    'self_vehicle': bool(act_self_veh),
                }
                if standard is not None and standard not in ('null', 'undefined'):
                    act_kwargs['standard'] = standard
                if board is not None and board not in ('null', 'undefined'):
                    act_kwargs['board'] = board
                if medium is not None and medium not in ('null', 'undefined'):
                    act_kwargs['medium'] = medium
                if seminar_reference_by is not None and seminar_reference_by not in ('null', 'undefined'):
                    act_kwargs['seminar_reference_by'] = seminar_reference_by
                if seminar_given_by is not None and seminar_given_by not in ('null', 'undefined'):
                    act_kwargs['seminar_given_by'] = seminar_given_by
                if target_name is not None and target_name not in ('null', 'undefined'):
                    act_kwargs['target_name'] = target_name
                if target_number is not None and target_number not in ('null', 'undefined'):
                    act_kwargs['target_number'] = target_number
                if location_link is not None and location_link not in ('null', 'undefined'):
                    act_kwargs['location_link'] = location_link
                if from_date not in ('', None, 'null', 'undefined'):
                    act_kwargs['from_date'] = from_date
                if to_date not in ('', None, 'null', 'undefined'):
                    act_kwargs['to_date'] = to_date
                
                activity = SalesDailyActivity.objects.create(**act_kwargs)

                timings_data = act_data.get('timings') if 'timings' in act_data else request.data.get('timings', [])
                if isinstance(timings_data, list):
                    for t in timings_data:
                        SalesDailyActivityTiming.objects.create(
                            activity=activity,
                            date=t.get('date'),
                            start_time=t.get('start_time'),
                            end_time=t.get('end_time')
                        )
                inv_items = act_data.get('inventory_items') if 'inventory_items' in act_data else request.data.get('inventory_items')
                if inv_items:
                    handle_inventory_allocations(activity, inv_items)
        else:
            activity = plan.activities.first()
            if activity:
                act_data = activities_list[0] if activities_list else {}
                updated = False
                update_fields = ['updated_at']

                def get_field_val(f_name):
                    if f_name in act_data:
                        return True, act_data[f_name]
                    if f_name in request.data:
                        return True, request.data[f_name]
                    return False, None

                has_veh, val = get_field_val('self_vehicle')
                if has_veh:
                    if isinstance(val, str):
                        val = val.lower() in ('true', 'yes', '1')
                    activity.self_vehicle = bool(val)
                    update_fields.append('self_vehicle')
                    updated = True
                else:
                    if activity.self_vehicle != self_vehicle:
                        activity.self_vehicle = self_vehicle
                        update_fields.append('self_vehicle')
                        updated = True

                has_exp, val = get_field_val('students_expected')
                if has_exp:
                    activity.students_expected = None if val in ('', None, 'null', 'undefined') else val
                    update_fields.append('students_expected')
                    updated = True

                has_att, val = get_field_val('students_attended')
                if has_att:
                    activity.students_attended = None if val in ('', None, 'null', 'undefined') else val
                    update_fields.append('students_attended')
                    updated = True

                for str_field in ['standard', 'board', 'medium', 'seminar_reference_by', 'seminar_given_by', 'target_name', 'target_number', 'location_link']:
                    has_f, val = get_field_val(str_field)
                    if has_f:
                        setattr(activity, str_field, '' if val in (None, 'null', 'undefined') else val)
                        update_fields.append(str_field)
                        updated = True

                for date_field in ['from_date', 'to_date']:
                    has_d, val = get_field_val(date_field)
                    if has_d:
                        setattr(activity, date_field, None if val in ('', None, 'null', 'undefined') else val)
                        update_fields.append(date_field)
                        updated = True

                has_status, val = get_field_val('status')
                if has_status and val:
                    activity.status = val
                    update_fields.append('status')
                    updated = True
                elif plan.status == 'cancelled' and activity.status != 'cancelled':
                    activity.status = 'cancelled'
                    update_fields.append('status')
                    updated = True

                if updated:
                    activity.save(update_fields=update_fields)

                has_timings, timings_data = get_field_val('timings')
                if has_timings and isinstance(timings_data, list):
                    activity.timings.all().delete()
                    for t in timings_data:
                        SalesDailyActivityTiming.objects.create(
                            activity=activity,
                            date=t.get('date'),
                            start_time=t.get('start_time'),
                            end_time=t.get('end_time')
                        )

                has_inv, inv_items = get_field_val('inventory_items')
                if has_inv and isinstance(inv_items, list):
                    handle_inventory_allocations(activity, inv_items)

        # Cascade plan status if plan was created/updated as cancelled or rejected
        if plan.status in ('cancelled', 'rejected'):
            plan.activities.exclude(status='cancelled').update(status='cancelled')

        # Refresh from DB to include newly created/updated nested activity
        plan = SalesDailyPlan.objects.prefetch_related('activities', 'activities__photos', 'activities__odometer_reading').get(pk=plan.pk)
        primary_activity = plan.activities.exclude(target_number='').first() or plan.activities.first()

        # On edit of an existing active plan, if ANY of the 10 seminar confirmation
        # fields changed (or resend_confirmation=true), reset status to pending_approval
        # and re-send the WhatsApp confirmation template to the target person.
        if not created and plan.status not in ('cancelled', 'completed', 'rejected'):
            from .utils import _build_seminar_template_details
            new_details = _build_seminar_template_details(plan, activity=primary_activity)
            if new_details['contact_number'] and (
                new_details['params'] != old_seminar_params or resend_flag
            ):
                _reset_plan_for_contact_reconfirmation(plan)
                should_send_contact_whatsapp = True

        if should_send_contact_whatsapp:
            try:
                from .utils import send_sales_plan_contact_approval_whatsapp
                send_sales_plan_contact_approval_whatsapp(plan, activity=primary_activity)
            except Exception as exc:
                logger.error("Failed sending sales plan contact approval WhatsApp for plan %s: %s", plan.id, exc)

        from .utils import notify_sales_event_change
        event_action = 'created' if created else ('cancelled' if plan.status == 'cancelled' else 'updated')
        notify_sales_event_change(plan=plan, action=event_action, actor=request.user)

        return Response(
            SalesDailyPlanSerializer(plan, context={'request': request}).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class SalesDailyPlanDetailView(APIView):
    """
    GET    /api/v1/sales/plans/<uuid:pk>/ — View a specific sales plan / scheduled event.
    PUT    /api/v1/sales/plans/<uuid:pk>/ — Update a specific sales plan / scheduled event.
    PATCH  /api/v1/sales/plans/<uuid:pk>/ — Partial update of a sales plan / scheduled event.
    DELETE /api/v1/sales/plans/<uuid:pk>/ — Delete a sales plan / scheduled event.
    """
    permission_classes = [IsAuthenticated]

    def get_object(self, pk, user):
        try:
            plan = SalesDailyPlan.objects.select_related('user').prefetch_related(
                'activities', 'activities__photos', 'activities__odometer_reading',
            ).get(pk=pk)
        except SalesDailyPlan.DoesNotExist:
            return None

        if user.role not in ODOMETER_APPROVER_ROLES and plan.user_id != user.id:
            return None
        return plan

    def get(self, request, pk):
        plan = self.get_object(pk, request.user)
        if not plan:
            return Response({'detail': 'Sales plan not found.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = SalesDailyPlanSerializer(plan, context={'request': request})
        return Response(serializer.data)

    def patch(self, request, pk):
        plan = self.get_object(pk, request.user)
        if not plan:
            return Response({'detail': 'Sales plan not found or permission denied.'}, status=status.HTTP_404_NOT_FOUND)

        from .utils import _build_seminar_template_details
        existing_activity = plan.activities.exclude(target_number='').first() or plan.activities.first()
        old_seminar_params = _build_seminar_template_details(plan, activity=existing_activity)['params']

        serializer = SalesDailyPlanSerializer(plan, data=request.data, partial=True, context={'request': request})
        serializer.is_valid(raise_exception=True)
        updated_plan = serializer.save()

        # Cascade plan cancellation/rejection to all activities
        if updated_plan.status in ('cancelled', 'rejected') or request.data.get('status') in ('cancelled', 'rejected'):
            updated_plan.activities.exclude(status='cancelled').update(status='cancelled')

        raw_acts = request.data.get('activities')
        act_data = {}
        if isinstance(raw_acts, list) and raw_acts and isinstance(raw_acts[0], dict):
            act_data = raw_acts[0]
        elif isinstance(raw_acts, dict):
            act_data = raw_acts

        def get_patch_val(f_name):
            if f_name in act_data:
                return True, act_data[f_name]
            if f_name in request.data:
                return True, request.data[f_name]
            return False, None

        resend_flag = str(request.data.get('resend_confirmation', '')).strip().lower() in ('1', 'true', 'yes')
        
        activity = updated_plan.activities.first()
        if activity:
            updated = False
            update_fields = ['updated_at']

            has_exp, val = get_patch_val('students_expected')
            if has_exp:
                activity.students_expected = None if val in ('', None, 'null', 'undefined') else val
                update_fields.append('students_expected')
                updated = True

            has_att, val = get_patch_val('students_attended')
            if has_att:
                activity.students_attended = None if val in ('', None, 'null', 'undefined') else val
                update_fields.append('students_attended')
                updated = True

            for str_field in ['standard', 'board', 'medium', 'seminar_reference_by', 'seminar_given_by', 'target_name', 'target_number', 'location_link']:
                has_f, val = get_patch_val(str_field)
                if has_f:
                    setattr(activity, str_field, '' if val in (None, 'null', 'undefined') else val)
                    update_fields.append(str_field)
                    updated = True

            for date_field in ['from_date', 'to_date']:
                has_d, val = get_patch_val(date_field)
                if has_d:
                    setattr(activity, date_field, None if val in ('', None, 'null', 'undefined') else val)
                    update_fields.append(date_field)
                    updated = True

            has_status, val = get_patch_val('status')
            if has_status and val:
                activity.status = val
                update_fields.append('status')
                updated = True

            if updated:
                activity.save(update_fields=update_fields)

            has_timings, timings_data = get_patch_val('timings')
            if has_timings and isinstance(timings_data, list):
                activity.timings.all().delete()
                for t in timings_data:
                    SalesDailyActivityTiming.objects.create(
                        activity=activity,
                        date=t.get('date'),
                        start_time=t.get('start_time'),
                        end_time=t.get('end_time')
                    )

            # Handle inventory mapping
            has_inv, inv_items = get_patch_val('inventory_items')
            if has_inv and isinstance(inv_items, list):
                handle_inventory_allocations(activity, inv_items)

        # Refresh to include updated nested activity in response
        updated_plan = self.get_object(updated_plan.pk, request.user)
        if updated_plan and updated_plan.status not in ('cancelled', 'completed', 'rejected'):
            primary_activity = updated_plan.activities.exclude(target_number='').first() or updated_plan.activities.first()
            new_details = _build_seminar_template_details(updated_plan, activity=primary_activity)
            if new_details['contact_number'] and (
                new_details['params'] != old_seminar_params or resend_flag
            ):
                _reset_plan_for_contact_reconfirmation(updated_plan)
                try:
                    from .utils import send_sales_plan_contact_approval_whatsapp
                    send_sales_plan_contact_approval_whatsapp(updated_plan, activity=primary_activity)
                except Exception as exc:
                    logger.error("Failed sending sales plan contact approval WhatsApp on patch for plan %s: %s", updated_plan.id, exc)
        from .utils import notify_sales_event_change
        event_action = 'cancelled' if updated_plan.status == 'cancelled' else 'updated'
        notify_sales_event_change(plan=updated_plan, action=event_action, actor=request.user)
        return Response(SalesDailyPlanSerializer(updated_plan, context={'request': request}).data)

    def put(self, request, pk):
        return self.patch(request, pk)

    def delete(self, request, pk):
        plan = self.get_object(pk, request.user)
        if not plan:
            return Response({'detail': 'Sales plan not found or permission denied.'}, status=status.HTTP_404_NOT_FOUND)
        plan.status = 'cancelled'
        plan.save()
        plan.activities.update(status='cancelled')
        from .utils import notify_sales_event_change
        notify_sales_event_change(plan=plan, action='cancelled', actor=request.user)
        return Response({'success': True, 'message': 'Sales plan cancelled successfully.'}, status=status.HTTP_200_OK)


class SalesUserActivityStatsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, user_id):
        # Basic permissions: only the user themselves or an admin/manager can view stats
        role = getattr(request.user, 'role', None)
        from .models import ODOMETER_APPROVER_ROLES
        if str(request.user.id) != str(user_id) and role not in ODOMETER_APPROVER_ROLES:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
            
        activities = SalesDailyActivity.objects.filter(user_id=user_id)
        
        from django.db.models import Sum, Q
        
        count_seminars = activities.filter(plan__type__icontains='seminar').count()
        count_fair = activities.filter(Q(plan__type__icontains='fair') | Q(plan__type__icontains='exhibition')).count()
        total_events = count_seminars + count_fair
        
        stats = activities.aggregate(
            total_students_connected=Sum('students_attended'),
            
            students_seminars=Sum('students_attended', filter=Q(plan__type__icontains='seminar')),
            students_fair=Sum('students_attended', filter=Q(plan__type__icontains='fair') | Q(plan__type__icontains='exhibition')),
            
            std_11=Sum('students_attended', filter=Q(standard='11th')),
            std_12=Sum('students_attended', filter=Q(standard='12th')),
            std_11_12=Sum('students_attended', filter=Q(standard='11th_12th')),
            std_10=Sum('students_attended', filter=Q(standard='10th')),
            std_not_mentioned=Sum('students_attended', filter=Q(standard__isnull=True) | Q(standard='')),
            
            cbse_board=Sum('students_attended', filter=Q(board='cbse')),
            gseb_board=Sum('students_attended', filter=Q(board='gseb')),
            
            english_medium=Sum('students_attended', filter=Q(medium='english')),
            gujarati_medium=Sum('students_attended', filter=Q(medium='gujarati')),
            hindi_medium=Sum('students_attended', filter=Q(medium='hindi')),
            blank_medium=Sum('students_attended', filter=Q(medium__isnull=True) | Q(medium='')),
        )
        
        for key in stats:
            if stats[key] is None:
                stats[key] = 0
                
        # To avoid double counting 11th_12th for total students connected if standard counts are used,
        # note that standard sum does not affect total_students_connected direct sum.
        
        response_data = {
            "total_seminars": total_events,
            "total_students_connected": stats['total_students_connected'],
            "events_through_seminars": count_seminars,
            "events_through_education_fair": count_fair,
            "students_through_seminars": stats['students_seminars'],
            "students_through_education_fair": stats['students_fair'],
            "std": {
                "total_11th_standard": stats['std_11'],
                "total_12th_standard": stats['std_12'],
                "total_11th_12th_standard": stats.get('std_11_12', 0),
                "total_10th_standard": stats['std_10'],
                "not_mentioned": stats['std_not_mentioned'],
            },
            "total_cbse_students": stats['cbse_board'],
            "total_gseb_students": stats['gseb_board'],
            "total_english_medium_students": stats['english_medium'],
            "total_gujarati_medium_students": stats['gujarati_medium'],
            "total_hindi_medium_students": stats['hindi_medium'],
            "total_blank_medium": stats['blank_medium']
        }
        
        return Response(response_data)


class SalesActivityPhotoView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, activity_id=None):
        queryset = SalesActivityPhoto.objects.select_related('activity', 'activity__user')

        if activity_id:
            queryset = queryset.filter(activity_id=activity_id)
        else:
            # If hit generally, only return photos from the auto-created general container
            queryset = queryset.filter(activity__name="Daily Field Operations")

        role = getattr(request.user, 'role', None)
        if role not in ODOMETER_APPROVER_ROLES:
            queryset = queryset.filter(activity__user=request.user)
        elif role == 'branch_manager':
            from core.utils import get_user_branch_ids
            branch_ids = get_user_branch_ids(request.user)
            if branch_ids:
                queryset = queryset.filter(activity__user__branch_id__in=branch_ids)

        photo_type = request.query_params.get('photo_type')
        if photo_type:
            queryset = queryset.filter(photo_type=photo_type)

        date_param = request.query_params.get('date')
        if date_param:
            if date_param.lower() == 'today':
                queryset = queryset.filter(activity__activity_date=timezone.localdate())
            else:
                try:
                    parsed_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                    queryset = queryset.filter(activity__activity_date=parsed_date)
                except ValueError:
                    return Response({'detail': 'Invalid date format. Use YYYY-MM-DD or "today".'}, status=status.HTTP_400_BAD_REQUEST)

        queryset = queryset.order_by('-captured_at', '-created_at').distinct()
        serializer = SalesActivityPhotoSerializer(queryset, many=True, context={'request': request})
        seen_ids = set()
        distinct_photos = []
        for item in serializer.data:
            key = item.get('id') or item.get('photo')
            if key and key in seen_ids:
                continue
            if key:
                seen_ids.add(key)
            distinct_photos.append(item)
        return Response(distinct_photos)

    def post(self, request, activity_id=None):
        if activity_id:
            try:
                activity = SalesDailyActivity.objects.select_related('user').get(id=activity_id)
            except SalesDailyActivity.DoesNotExist:
                return Response({'detail': 'Sales activity not found.'}, status=status.HTTP_404_NOT_FOUND)

            if not _sales_activity_access(request.user, activity):
                return Response({'detail': 'You cannot upload photos for this activity.'}, status=status.HTTP_403_FORBIDDEN)

            photo_type = request.data.get('photo_type')
            
            # ── Check if activity is ended (after end_time on last day) ──
            if activity.plan:
                last_date = None
                end_time = None
                last_timing = activity.timings.order_by('-date').first()
                if last_timing:
                    last_date = last_timing.date
                    end_time = last_timing.end_time
                else:
                    last_date = activity.to_date or activity.activity_date or activity.plan.plan_date
                    end_time = activity.plan.end_time
                
                if last_date and end_time:
                    from datetime import datetime, timedelta
                    end_datetime = datetime.combine(last_date, end_time)
                    if timezone.is_naive(end_datetime):
                        end_datetime = timezone.make_aware(end_datetime)
                    
                    now = timezone.now()
                    grace_period_end = end_datetime + timedelta(minutes=30)
                    if now > grace_period_end:
                        return Response({'detail': 'This activity is already ended.'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            # Auto-create or fetch a general daily container for today
            today = timezone.localdate()
            activity, created = SalesDailyActivity.objects.get_or_create(
                user=request.user,
                activity_date=today,
                name="Daily Field Operations"
            )

        photo_type = request.data.get('photo_type')
        
        # ── Dynamic limit for exhibition photos ──
        if photo_type == 'exhibition':
            from datetime import datetime
            today_date = activity.activity_date or timezone.localdate()
            duration_hours = 0
            
            # Get duration from today's timing or plan
            timing = activity.timings.filter(date=today_date).first()
            if timing and timing.start_time and timing.end_time:
                start_dt = datetime.combine(today_date, timing.start_time)
                end_dt = datetime.combine(today_date, timing.end_time)
                duration_hours = (end_dt - start_dt).total_seconds() / 3600
            elif activity.plan and hasattr(activity.plan, 'start_time') and activity.plan.start_time and activity.plan.end_time:
                start_dt = datetime.combine(today_date, activity.plan.start_time)
                end_dt = datetime.combine(today_date, activity.plan.end_time)
                duration_hours = (end_dt - start_dt).total_seconds() / 3600
                
            # If duration is 3 hours, 3 slots total (1 start, 1 end, 1 exhibition). 
            # So exhibition allowed = duration_hours - 2 (minimum 0).
            # If no time is set, fallback to 6.
            if duration_hours > 0:
                max_photos = max(0, int(duration_hours) - 2)
            else:
                max_photos = 6
                
            if activity.photos.filter(photo_type='exhibition', captured_at__date=timezone.localdate()).count() >= max_photos:
                return Response({'detail': f'A maximum of {max_photos} exhibition photos is allowed for today based on this event duration.'}, status=status.HTTP_400_BAD_REQUEST)

        # ── Pre-check for event_start_selfie and event_end_selfie ──
        if photo_type == 'event_start_selfie' and activity.photos.filter(photo_type='event_start_selfie', captured_at__date=timezone.localdate()).exists():
            return Response({'detail': 'Event start selfie already exists for today.'}, status=status.HTTP_400_BAD_REQUEST)
            
        if photo_type == 'event_end_selfie' and activity.photos.filter(photo_type='event_end_selfie', captured_at__date=timezone.localdate()).exists():
            return Response({'detail': 'Event end selfie already exists for today.'}, status=status.HTTP_400_BAD_REQUEST)

        # ── Pre-check for start_selfie, end_selfie, and other photos ──
        from attendance.models import EmployeeAttendanceRecord
        from .models import SalesAttendanceApproval
        today = timezone.localdate()
        
        already_checked_in = EmployeeAttendanceRecord.objects.filter(
            user=activity.user,
            date=today,
            checked_in_at__isnull=False,
        ).exists()

        start_selfie_submitted = activity.photos.filter(
            photo_type='start_selfie', captured_at__date=today
        ).exists() or SalesAttendanceApproval.objects.filter(
            user=activity.user, date=today, approval_type='check_in'
        ).exists()

        if photo_type == 'start_selfie':
            if already_checked_in:
                # Check-in is already recorded for today (e.g. via QR scan). No photo check-in required.
                existing_record = EmployeeAttendanceRecord.objects.filter(
                    user=activity.user,
                    date=today,
                    checked_in_at__isnull=False,
                ).order_by('-checked_in_at').first()
                method = existing_record.check_in_method if existing_record else 'qr'
                method_display = (
                    existing_record.get_check_in_method_display()
                    if existing_record and hasattr(existing_record, 'get_check_in_method_display') and existing_record.check_in_method
                    else ('QR Scan' if method == 'qr' else method.title())
                )

                # If a photo was supplied, save it to the activity so the photo history is preserved
                photo_file = request.FILES.get('photo')
                if photo_file:
                    serializer = SalesActivityPhotoSerializer(data={
                        'photo_type': photo_type,
                        'photo': photo_file,
                        'name': request.data.get('name', ''),
                        'latitude': request.data.get('latitude'),
                        'longitude': request.data.get('longitude'),
                        'odometer_kms': request.data.get('odometer_kms') or None,
                        'captured_at': request.data.get('captured_at') or timezone.now(),
                    })
                    serializer.is_valid(raise_exception=True)
                    saved_photo = serializer.save(activity=activity)
                    resp_data = SalesActivityPhotoSerializer(saved_photo, context={'request': request}).data
                else:
                    resp_data = {}

                resp_data['success'] = True
                resp_data['already_checked_in'] = True
                resp_data['check_in_method'] = method
                resp_data['detail'] = f'Check-in is already recorded for today via {method_display}. Photo check-in is not required.'
                resp_data['attendance'] = {
                    'record_id': str(existing_record.id) if existing_record else None,
                    'checked_in_at': existing_record.checked_in_at.isoformat() if existing_record and existing_record.checked_in_at else None,
                    'check_in_method': method,
                    'status': existing_record.status if existing_record else 'present',
                }
                return Response(resp_data, status=status.HTTP_200_OK)

            if SalesAttendanceApproval.objects.filter(
                user=activity.user, date=today, approval_type='check_in', status__in=['pending', 'approved']
            ).exists():
                return Response({'detail': 'Start selfie check-in has already been submitted for today.'}, status=status.HTTP_400_BAD_REQUEST)

        if photo_type != 'start_selfie':
            if not already_checked_in and not start_selfie_submitted:
                return Response({'detail': 'You must check in (upload a start selfie) before uploading activity photos.'}, status=status.HTTP_403_FORBIDDEN)
                
        already_checked_out = EmployeeAttendanceRecord.objects.filter(
            user=activity.user,
            date=today,
            checked_out_at__isnull=False,
        ).exists()

        end_selfie_submitted = activity.photos.filter(
            photo_type='end_selfie', captured_at__date=today
        ).exists() or SalesAttendanceApproval.objects.filter(
            user=activity.user, date=today, approval_type='check_out'
        ).exists()

        if photo_type == 'end_selfie':
            if already_checked_out or SalesAttendanceApproval.objects.filter(
                user=activity.user, date=today, approval_type='check_out', status__in=['pending', 'approved']
            ).exists():
                return Response({'detail': 'End selfie check-out has already been submitted for today.'}, status=status.HTTP_400_BAD_REQUEST)

        if (already_checked_out or end_selfie_submitted) and photo_type != 'end_selfie':
            return Response({'detail': 'You have already checked out for today. You cannot upload more photos.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = SalesActivityPhotoSerializer(data={
            'photo_type': photo_type,
            'photo': request.FILES.get('photo'),
            'name': request.data.get('name', ''),
            'latitude': request.data.get('latitude'),
            'longitude': request.data.get('longitude'),
            'odometer_kms': request.data.get('odometer_kms') or None,
            'captured_at': request.data.get('captured_at') or timezone.now(),
        })
        serializer.is_valid(raise_exception=True)
        photo = serializer.save(activity=activity)
        
        # Change activity status to ongoing if it is currently pending
        if activity.status == 'pending':
            activity.status = 'ongoing'
            activity.save(update_fields=['status'])

        # ── Attendance Check-in / Check-out on Start and End Selfies (Approval Required) ──
        attendance_info = None
        if photo_type == 'start_selfie' and not already_checked_in:
            try:
                from .models import SalesAttendanceApproval
                from .utils import send_sales_attendance_approval_requests
                today = timezone.localdate()

                approval, _ = SalesAttendanceApproval.objects.get_or_create(
                    user=activity.user,
                    date=today,
                    approval_type='check_in',
                    defaults={
                        'activity': activity,
                        'photo': photo,
                        'captured_at': photo.captured_at or timezone.now(),
                        'latitude': photo.latitude,
                        'longitude': photo.longitude,
                        'status': 'pending',
                    }
                )
                # Send approval notifications to CMO and Super Admin (WhatsApp & In-App)
                send_sales_attendance_approval_requests(approval)

                attendance_info = {
                    'action': 'check_in',
                    'approval_id': str(approval.id),
                    'status': 'approval_pending',
                    'message': 'Check-in request sent to CMO and Super Admin for approval. Attendance entry will arrive upon approval.',
                    'check_in_method': 'selfie',
                }
            except Exception as e:
                logger.error(f"Check-in approval request on start_selfie failed: {e}", exc_info=True)

        elif photo_type == 'end_selfie' and not already_checked_out:
            try:
                from .models import SalesAttendanceApproval
                from .utils import send_sales_attendance_approval_requests
                today = timezone.localdate()

                approval, _ = SalesAttendanceApproval.objects.get_or_create(
                    user=activity.user,
                    date=today,
                    approval_type='check_out',
                    defaults={
                        'activity': activity,
                        'photo': photo,
                        'captured_at': photo.captured_at or timezone.now(),
                        'latitude': photo.latitude,
                        'longitude': photo.longitude,
                        'status': 'pending',
                    }
                )
                # Send approval notifications to CMO and Super Admin (WhatsApp & In-App)
                send_sales_attendance_approval_requests(approval)

                attendance_info = {
                    'action': 'check_out',
                    'approval_id': str(approval.id),
                    'status': 'approval_pending',
                    'message': 'Check-out request sent to CMO and Super Admin for approval. Attendance entry will arrive upon approval.',
                    'check_out_method': 'selfie',
                }
            except Exception as e:
                logger.error(f"Check-out approval request on end_selfie failed: {e}", exc_info=True)

        # ── Auto-sync Odometer Reading ──
        if photo_type in {'start_odometer', 'end_odometer'}:
            start_photo = activity.photos.filter(photo_type='start_odometer').first()
            end_photo = activity.photos.filter(photo_type='end_odometer').first()

            start_kms = start_photo.odometer_kms if start_photo else None
            end_kms = end_photo.odometer_kms if end_photo else None
            vehicle_type = request.data.get('vehicle_type')

            reading_defaults = {
                'user': activity.user,
                'start_kms': start_kms,
                'end_kms': end_kms,
            }
            if vehicle_type:
                reading_defaults['vehicle_type'] = vehicle_type

            reading, created = OdometerReading.objects.get_or_create(
                activity=activity,
                defaults=reading_defaults
            )
            if not created:
                if vehicle_type:
                    reading.vehicle_type = vehicle_type
                if start_kms is not None:
                    reading.start_kms = start_kms
                if end_kms is not None:
                    reading.end_kms = end_kms
                reading.save()
            else:
                reading.save()

            # Odometer reading approval submission notification disabled per user request.

        resp_data = SalesActivityPhotoSerializer(photo, context={'request': request}).data
        if attendance_info:
            resp_data['attendance'] = attendance_info
        return Response(resp_data, status=status.HTTP_201_CREATED)


class OdometerReadingListView(APIView):
    """
    GET /api/sales/odometer-readings/
    List odometer readings.
    - Admins/managers see all (or branch-scoped).
    - Sales staff see only their own.
    Supports query params:
    - ?status=pending|approved|rejected
    - ?user_id=<uuid>
    - ?search=<name/email/phone>
    - ?date=YYYY-MM-DD|today
    - ?from_date=YYYY-MM-DD
    - ?to_date=YYYY-MM-DD
    - ?is_paid=true|false
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, 'role', None)
        is_approver = role in ODOMETER_APPROVER_ROLES

        if not is_approver and role not in SALES_ROLES:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        queryset = OdometerReading.objects.select_related(
            'activity', 'activity__plan', 'user', 'approved_by', 'rejected_by', 'payroll_run', 'payslip'
        ).prefetch_related('activity__photos')

        if not is_approver:
            queryset = queryset.filter(user=user)
        elif role == 'branch_manager':
            branch_ids = get_user_branch_ids(user)
            if branch_ids:
                queryset = queryset.filter(user__branch_id__in=branch_ids)

        # Filters
        status_filter = request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        user_id = request.query_params.get('user_id')
        if user_id:
            if is_approver or str(user.id) == str(user_id):
                queryset = queryset.filter(user_id=user_id)
            else:
                return Response({'detail': 'You can only view your own odometer readings.'}, status=status.HTTP_403_FORBIDDEN)

        search = request.query_params.get('search') or request.query_params.get('name')
        if search:
            queryset = queryset.filter(
                Q(user__name__icontains=search) |
                Q(user__email__icontains=search) |
                Q(user__phone__icontains=search)
            )

        date_param = request.query_params.get('date')
        if date_param:
            if date_param.lower() == 'today':
                queryset = queryset.filter(activity__activity_date=timezone.localdate())
            else:
                try:
                    parsed_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                    queryset = queryset.filter(activity__activity_date=parsed_date)
                except ValueError:
                    return Response({'detail': 'Invalid date format. Use YYYY-MM-DD or "today".'}, status=status.HTTP_400_BAD_REQUEST)

        from_date = request.query_params.get('from_date')
        if from_date:
            try:
                parsed_from = datetime.strptime(from_date, '%Y-%m-%d').date()
                queryset = queryset.filter(activity__activity_date__gte=parsed_from)
            except ValueError:
                return Response({'detail': 'Invalid from_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        to_date = request.query_params.get('to_date')
        if to_date:
            try:
                parsed_to = datetime.strptime(to_date, '%Y-%m-%d').date()
                queryset = queryset.filter(activity__activity_date__lte=parsed_to)
            except ValueError:
                return Response({'detail': 'Invalid to_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        is_paid = request.query_params.get('is_paid')
        if is_paid is not None:
            queryset = queryset.filter(is_paid=is_paid.lower() in ('true', '1'))

        queryset = queryset.order_by('-activity__activity_date', '-created_at')
        serializer = OdometerReadingSerializer(queryset, many=True, context={'request': request})
        return Response(serializer.data)


class OdometerReadingDetailView(APIView):
    """
    GET /api/sales/odometer-readings/<uuid:pk>/
    Fetch a single odometer reading.
    PATCH /api/sales/odometer-readings/<uuid:pk>/
    Update vehicle_type or details on a pending odometer reading.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            reading = OdometerReading.objects.select_related(
                'activity', 'activity__plan', 'user', 'approved_by', 'rejected_by', 'payroll_run', 'payslip'
            ).prefetch_related('activity__photos').get(pk=pk)
        except OdometerReading.DoesNotExist:
            return Response({'detail': 'Odometer reading not found.'}, status=status.HTTP_404_NOT_FOUND)

        role = getattr(request.user, 'role', None)
        is_approver = role in ODOMETER_APPROVER_ROLES

        if not is_approver and reading.user_id != request.user.id:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = OdometerReadingSerializer(reading, context={'request': request})
        return Response(serializer.data)

    def patch(self, request, pk):
        try:
            reading = OdometerReading.objects.select_related('activity', 'user').get(pk=pk)
        except OdometerReading.DoesNotExist:
            return Response({'detail': 'Odometer reading not found.'}, status=status.HTTP_404_NOT_FOUND)

        role = getattr(request.user, 'role', None)
        is_approver = role in ODOMETER_APPROVER_ROLES

        if not is_approver and reading.user_id != request.user.id:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        if reading.is_paid:
            return Response({'detail': 'Cannot modify an odometer reading that has already been paid.'}, status=status.HTTP_400_BAD_REQUEST)

        if reading.status != 'pending' and not is_approver:
            return Response({'detail': 'Cannot modify an approved or rejected odometer reading.'}, status=status.HTTP_400_BAD_REQUEST)

        vehicle_type = request.data.get('vehicle_type')
        if vehicle_type:
            reading.vehicle_type = vehicle_type
            reading.save()  # triggers calculate_totals() using new vehicle_type rate

        serializer = OdometerReadingSerializer(reading, context={'request': request})
        return Response(serializer.data)


class OdometerReadingApproveView(APIView):
    """
    POST /api/sales/odometer-readings/<uuid:pk>/approve/
    Body: {"expense_per_km": 5.00} (Optional)
    Approves the reading, calculates total_expense using vehicle_type rate if omitted, and sends a 'sales' notification.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        role = getattr(request.user, 'role', None)
        if role not in ODOMETER_APPROVER_ROLES:
            return Response({'detail': 'Permission denied. Only managers/admins can approve odometer readings.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            reading = OdometerReading.objects.select_related('activity', 'user').get(pk=pk)
        except OdometerReading.DoesNotExist:
            return Response({'detail': 'Odometer reading not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'branch_manager' and reading.user.branch_id:
            if not has_user_branch_access(request.user, reading.user.branch_id):
                return Response({'detail': 'Permission denied. Branch managers can only approve readings for their branch.'}, status=status.HTTP_403_FORBIDDEN)

        if reading.is_paid:
            return Response({'detail': 'Cannot modify an odometer reading that has already been paid in payroll.'}, status=status.HTTP_400_BAD_REQUEST)

        if reading.start_kms is None or reading.end_kms is None:
            return Response({'detail': 'Cannot approve odometer reading: both start and end odometer readings are required.'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = OdometerApproveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        expense_per_km = serializer.validated_data.get('expense_per_km')
        total_kms = serializer.validated_data.get('total_kms')
        minus_kms = serializer.validated_data.get('minus_kms')
        adjustment_reason = serializer.validated_data.get('adjustment_reason', '')

        if minus_kms is not None:
            base_kms = total_kms if total_kms is not None else (
                reading.total_kms if reading.total_kms is not None and reading.total_kms != Decimal('0.00') else (
                    Decimal(str(reading.end_kms)) - Decimal(str(reading.start_kms)) if reading.start_kms is not None and reading.end_kms is not None else Decimal('0.00')
                )
            )
            total_kms = Decimal(str(base_kms)) - abs(Decimal(str(minus_kms)))

        reading.status = 'approved'
        reading.approved_by = request.user
        reading.approved_at = timezone.now()
        reading.rejected_by = None
        reading.rejected_at = None
        reading.rejection_reason = ''
        reading.adjustment_reason = adjustment_reason
        # save with optional overrides; updates totals via calculate_totals
        reading.save(override_expense_per_km=expense_per_km, override_total_kms=total_kms)

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='odometer',
                record_id=reading.id,
                is_final=True,
                exclude_user=reading.user,
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error(f"Failed to mark odometer approval notification as read: {notif_e}")

        # Send in-app notification to employee
        try:
            send_system_notification(
                user_id=str(reading.user.id),
                title='Odometer Reading Approved',
                body=f"Your odometer reading for {reading.activity.activity_date} ({reading.total_kms} km @ ₹{reading.expense_per_km}/km = ₹{reading.total_expense}) has been approved.",
                metadata={
                    'odometer_reading_id': str(reading.id),
                    'sales_activity_id': str(reading.activity_id),
                    'type': 'odometer_approved',
                    'route': f"/sales/odometer-readings/{reading.id}",
                },
                notification_type='sales',
            )
        except Exception as e:
            logger.error(f"Failed to notify user for approved odometer reading {reading.id}: {e}")

        return Response({
            'success': True,
            'message': f"Odometer reading approved ({reading.total_kms} km @ ₹{reading.expense_per_km}/km = ₹{reading.total_expense}). Added to upcoming payslip.",
            'data': OdometerReadingSerializer(reading, context={'request': request}).data
        }, status=status.HTTP_200_OK)


class OdometerReadingRejectView(APIView):
    """
    POST /api/sales/odometer-readings/<uuid:pk>/reject/
    Body: {"rejection_reason": "Distance does not match logs"}
    Rejects the reading and sends a 'sales' notification.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        role = getattr(request.user, 'role', None)
        if role not in ODOMETER_APPROVER_ROLES:
            return Response({'detail': 'Permission denied. Only managers/admins can reject odometer readings.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            reading = OdometerReading.objects.select_related('activity', 'user').get(pk=pk)
        except OdometerReading.DoesNotExist:
            return Response({'detail': 'Odometer reading not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'branch_manager' and reading.user.branch_id:
            if not has_user_branch_access(request.user, reading.user.branch_id):
                return Response({'detail': 'Permission denied. Branch managers can only reject readings for their branch.'}, status=status.HTTP_403_FORBIDDEN)

        if reading.is_paid:
            return Response({'detail': 'Cannot modify an odometer reading that has already been paid in payroll.'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = OdometerRejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        reason = serializer.validated_data.get('rejection_reason', '')
        reading.status = 'rejected'
        reading.rejected_by = request.user
        reading.rejected_at = timezone.now()
        reading.rejection_reason = reason
        reading.approved_by = None
        reading.approved_at = None
        reading.save()

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='odometer',
                record_id=reading.id,
                is_final=True,
                exclude_user=reading.user,
                action_status='rejected',
            )
        except Exception as notif_e:
            logger.error(f"Failed to mark odometer rejection notification as read: {notif_e}")

        # Send in-app notification to employee
        try:
            send_system_notification(
                user_id=str(reading.user.id),
                title='Odometer Reading Rejected',
                body=f"Your odometer reading for {reading.activity.activity_date} has been rejected." + (f" Reason: {reason}" if reason else ""),
                metadata={
                    'odometer_reading_id': str(reading.id),
                    'sales_activity_id': str(reading.activity_id),
                    'type': 'odometer_rejected',
                    'route': f"/sales/odometer-readings/{reading.id}",
                },
                notification_type='sales',
            )
        except Exception as e:
            logger.error(f"Failed to notify user for rejected odometer reading {reading.id}: {e}")

        return Response({
            'success': True,
            'message': 'Odometer reading rejected.',
            'data': OdometerReadingSerializer(reading, context={'request': request}).data
        }, status=status.HTTP_200_OK)


class MonthlyOdometerApproveView(APIView):
    """
    POST /api/sales/odometer/monthly/approve/
    Body: {
        "user_id": "uuid",
        "month": 10,
        "year": 2024,
        "expense_per_km": 6.00  (optional override for all readings this month)
    }

    Approves ALL pending odometer readings for the user in that month at once.

    Payroll Integration (new):
    - If a PaySlip already exists for this user/month (draft or pending_approval),
      the total approved travel expense is IMMEDIATELY added to payslip.reimbursements_amount
      and net_salary, and each OdometerReading is linked (payslip + payroll_run).
    - If no payslip exists yet, the readings remain approved (is_paid=False) and are
      automatically picked up when the monthly payroll run is generated.

    Sends a single aggregated notification to the employee.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        role = getattr(request.user, 'role', None)
        if role not in ODOMETER_APPROVER_ROLES:
            return Response({'detail': 'Permission denied. Only managers/admins can approve odometer readings.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = MonthlyOdometerApproveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_id = serializer.validated_data['user_id']
        month = serializer.validated_data['month']
        year = serializer.validated_data['year']
        expense_per_km = serializer.validated_data.get('expense_per_km')
        override_total_kms = serializer.validated_data.get('total_kms')
        minus_kms = serializer.validated_data.get('minus_kms')
        adjustment_reason = serializer.validated_data.get('adjustment_reason', '')

        try:
            from auth_user.models import User
            target_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({'detail': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'branch_manager' and getattr(target_user, 'branch_id', None):
            if not has_user_branch_access(request.user, target_user.branch_id):
                return Response({'detail': 'Permission denied. Branch managers can only approve for their branch.'}, status=status.HTTP_403_FORBIDDEN)

        # Get all pending readings for the month
        readings = OdometerReading.objects.filter(
            user=target_user,
            activity__activity_date__year=year,
            activity__activity_date__month=month,
            status='pending',
        ).select_related('activity', 'user')

        if not readings.exists():
            return Response({'detail': 'No pending odometer readings found for this user/month.'}, status=status.HTTP_400_BAD_REQUEST)

        from decimal import Decimal
        total_kms_sum = Decimal('0')
        total_expense = Decimal('0')
        updated_count = 0

        readings_list = list(readings)

        # ── Step 1: Approve all pending readings with minus_kms / total_kms adjustment ──
        deduct_remaining = abs(Decimal(str(minus_kms))) if minus_kms is not None else Decimal('0.00')

        if override_total_kms is not None and len(readings_list) == 1:
            readings_list[0].total_kms = Decimal(str(override_total_kms))
        else:
            for r in readings_list:
                if r.start_kms is not None and r.end_kms is not None and (r.total_kms in (None, Decimal('0.00')) or r.status != 'approved'):
                    r.total_kms = Decimal(str(r.end_kms)) - Decimal(str(r.start_kms))

        if deduct_remaining > 0:
            for r in reversed(readings_list):
                if deduct_remaining <= 0:
                    break
                if r.total_kms > 0:
                    d = min(r.total_kms, deduct_remaining)
                    r.total_kms -= d
                    deduct_remaining -= d
            if deduct_remaining > 0:
                # Deduct remaining kms directly from the last reading (allows negative km)
                readings_list[-1].total_kms -= deduct_remaining
                deduct_remaining = Decimal('0.00')
        elif override_total_kms is not None and len(readings_list) > 1:
            current_sum = sum(r.total_kms for r in readings_list)
            diff = Decimal(str(override_total_kms)) - current_sum
            readings_list[-1].total_kms += diff

        for reading in readings_list:
            reading.status = 'approved'
            reading.approved_by = request.user
            reading.approved_at = timezone.now()
            reading.rejected_by = None
            reading.rejected_at = None
            reading.rejection_reason = ''
            reading.adjustment_reason = adjustment_reason
            reading.save(override_expense_per_km=expense_per_km, override_total_kms=reading.total_kms)
            total_kms_sum += reading.total_kms
            total_expense += reading.total_expense
            updated_count += 1

        try:
            from chat.notifications import mark_approval_notification_as_read
            for reading in readings_list:
                mark_approval_notification_as_read(
                    approval_type='odometer',
                    record_id=reading.id,
                    is_final=True,
                    exclude_user=target_user,
                    action_status='approved',
                )
        except Exception as notif_e:
            logger.error(f"Failed to mark monthly odometer approval notifications as read: {notif_e}")

        # ── Step 2: Link expense to existing PaySlip if one exists ────────────
        payslip_linked = False
        payslip_id = None
        payroll_run_id = None

        try:
            from payroll.models import PaySlip

            # Find an existing draft/pending_approval payslip for this user/month
            existing_payslip = PaySlip.objects.filter(
                user=target_user,
                payroll_run__month=month,
                payroll_run__year=year,
                payroll_run__status__in=['draft', 'pending_approval'],
            ).select_related('payroll_run').first()

            if existing_payslip:
                payroll_run = existing_payslip.payroll_run

                # NOTE: Odometer travel expense is kept separate from general reimbursements_amount
                # Net salary updates by total_expense
                existing_payslip.net_salary = max(
                    Decimal('0.00'),
                    existing_payslip.net_salary + total_expense
                )
                existing_payslip.save(update_fields=['net_salary'])

                # Link each newly approved reading (unlinked ones only) to this payslip
                OdometerReading.objects.filter(
                    user=target_user,
                    activity__activity_date__year=year,
                    activity__activity_date__month=month,
                    status='approved',
                    payslip__isnull=True,
                ).update(
                    payslip=existing_payslip,
                    payroll_run=payroll_run,
                )

                payslip_linked = True
                payslip_id = str(existing_payslip.id)
                payroll_run_id = str(payroll_run.id)
                logger.info(
                    f"[ODOMETER MONTHLY] Linked ₹{total_expense} travel expense to "
                    f"payslip {existing_payslip.id} for user {target_user.id} ({month}/{year})."
                )
            else:
                logger.info(
                    f"[ODOMETER MONTHLY] No active payslip found for user {target_user.id} "
                    f"({month}/{year}). Expense will be included at payroll generation."
                )
        except Exception as e:
            logger.error(
                f"[ODOMETER MONTHLY] Payslip link failed for user {target_user.id} "
                f"({month}/{year}): {e}",
                exc_info=True,
            )

        # ── Step 3: Notify employee ───────────────────────────────────────────
        staff_name = target_user.name or target_user.email
        payroll_note = (
            "Amount added to your current payslip." if payslip_linked
            else "Will be included in your upcoming payroll."
        )
        try:
            send_system_notification(
                user_id=str(target_user.id),
                title='Monthly Travel Expense Approved',
                body=(
                    f"Your travel expense for {month}/{year} has been approved — "
                    f"{total_kms_sum} km = \u20b9{total_expense}. {payroll_note}"
                ),
                metadata={
                    'user_id': str(target_user.id),
                    'month': month,
                    'year': year,
                    'total_kms': float(total_kms_sum),
                    'total_expense': float(total_expense),
                    'payslip_id': payslip_id,
                    'payroll_run_id': payroll_run_id,
                    'type': 'monthly_odometer_approved',
                },
                notification_type='sales',
            )
        except Exception as e:
            logger.error(f"Failed to send monthly odometer approval notification: {e}")

        return Response({
            'success': True,
            'message': (
                f"Monthly travel expense approved for {staff_name} ({month}/{year}). "
                f"Approved {updated_count} daily records — {total_kms_sum} km = \u20b9{total_expense}. "
                f"{payroll_note}"
            ),
            'data': {
                'user_id': str(target_user.id),
                'user_name': staff_name,
                'month': month,
                'year': year,
                'records_approved': updated_count,
                'total_kms': float(total_kms_sum),
                'total_expense': float(total_expense),
                'payslip_linked': payslip_linked,
                'payslip_id': payslip_id,
                'payroll_run_id': payroll_run_id,
            }
        }, status=status.HTTP_200_OK)




class MonthlyOdometerRejectView(APIView):
    """
    POST /api/sales/odometer/monthly/reject/
    Body: {
        "user_id": "uuid",
        "month": 10,
        "year": 2024,
        "rejection_reason": "Invalid claims"
    }
    Rejects ALL pending odometer readings for the user in that month at once.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        role = getattr(request.user, 'role', None)
        if role not in ODOMETER_APPROVER_ROLES:
            return Response({'detail': 'Permission denied. Only managers/admins can reject odometer readings.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = MonthlyOdometerRejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_id = serializer.validated_data['user_id']
        month = serializer.validated_data['month']
        year = serializer.validated_data['year']
        reason = serializer.validated_data.get('rejection_reason', '')

        try:
            from auth_user.models import User
            target_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({'detail': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'branch_manager' and getattr(target_user, 'branch_id', None):
            if not has_user_branch_access(request.user, target_user.branch_id):
                return Response({'detail': 'Permission denied. Branch managers can only reject for their branch.'}, status=status.HTTP_403_FORBIDDEN)

        readings = OdometerReading.objects.filter(
            user=target_user,
            activity__activity_date__year=year,
            activity__activity_date__month=month,
            status='pending',
        ).select_related('activity', 'user')

        if not readings.exists():
            return Response({'detail': 'No pending odometer readings found for this user/month.'}, status=status.HTTP_400_BAD_REQUEST)

        updated_count = 0
        rejected_ids = []
        for reading in readings:
            reading.status = 'rejected'
            reading.rejected_by = request.user
            reading.rejected_at = timezone.now()
            reading.rejection_reason = reason
            reading.approved_by = None
            reading.approved_at = None
            reading.save()
            rejected_ids.append(reading.id)
            updated_count += 1

        try:
            from chat.notifications import mark_approval_notification_as_read
            for rid in rejected_ids:
                mark_approval_notification_as_read(
                    approval_type='odometer',
                    record_id=rid,
                    is_final=True,
                    exclude_user=target_user,
                    action_status='rejected',
                )
        except Exception as notif_e:
            logger.error(f"Failed to mark monthly odometer rejection notifications as read: {notif_e}")

        # Single notification for monthly rejection
        try:
            staff_name = target_user.name or target_user.email
            send_system_notification(
                user_id=str(target_user.id),
                title='Monthly Odometer Rejected',
                body=f"Your odometer readings for {month}/{year} have been rejected." + (f" Reason: {reason}" if reason else ""),
                metadata={
                    'user_id': str(target_user.id),
                    'month': month,
                    'year': year,
                    'type': 'monthly_odometer_rejected',
                    'rejection_reason': reason,
                },
                notification_type='sales',
            )
        except Exception as e:
            logger.error(f"Failed to send monthly odometer rejection notification: {e}")

        return Response({
            'success': True,
            'message': f"Monthly odometer rejected for {staff_name} ({month}/{year}). Updated {updated_count} daily records.",
            'data': {
                'user_id': str(target_user.id),
                'user_name': staff_name,
                'month': month,
                'year': year,
                'records_rejected': updated_count,
                'rejection_reason': reason,
            }
        }, status=status.HTTP_200_OK)


class TriggerSalesRemindersView(APIView):
    """
    POST /api/v1/sales/plans/send-reminders/
    Manually evaluate and trigger sales event reminders (1 day before and day of event).
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not _sales_activity_access(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        from .tasks import send_sales_plan_reminders
        stats = send_sales_plan_reminders()
        return Response({
            'success': True,
            'message': 'Sales plan reminders evaluated and sent successfully.',
            'data': stats,
        }, status=status.HTTP_200_OK)


def get_lead_queryset(request):
    """
    Unified Lead queryset using centralized get_lead_filter_q(user) from core.utils.
    Guarantees identical scoping (incl. front_desk full org+unassigned access,
    restricted roles = assigned_to=self only, super_admin = org + unassigned)
    with reports/services/leads.py, dashboard/services.py and tests.
    """
    user = request.user
    if not getattr(user, 'is_authenticated', False):
        # Public form POSTs (AllowAny) see nothing in list view; creation is separate.
        return Lead.objects.none()

    q = get_lead_filter_q(user)
    return Lead.objects.filter(q).select_related(
        'assigned_to', 'branch', 'updated_by'
    ).order_by("-created_at")


class LeadListView(APIView):
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['current_stage', 'course', 'form_type']
    search_fields = ['first_name', 'surname', 'email', 'phone_student']
    ordering_fields = '__all__'

    def get_permissions(self):
        if self.request.method == 'POST':
            return [AllowAny()]
        return [IsAuthenticated()]

    permission_classes=[AllowAny]

    def post(self, request):

        form_type = request.data.get('form_type')

        if not form_type:
            return Response(
                {
                    "success": False,
                    "message": "form_type is required.",
                    "errors": {"form_type": ["This field is required."]}
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            serializer = get_lead_serializer(
                form_type=form_type,
                data=request.data,
                files=request.FILES or None
            )
        except ValidationError as e:
            return Response(
                {
                    "success": False,
                    "message": "Invalid form type.",
                    "form_type": form_type,
                    "form_type_display": FORM_TYPE_DISPLAY.get(form_type),
                    "valid_form_types": [
                        {"value": key, "display": label}
                        for key, label in FORM_TYPE_CHOICES
                        if key in SERIALIZER_MAP
                    ],
                    "errors": e.detail
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        if not serializer.is_valid():
            logger.warning(
                f"Lead validation failed — form_type: {form_type} | "
                f"errors: {serializer.errors}"
            )
            return Response(
                {
                    "success": False,
                    "message": "Please fix the errors below.",
                    "errors": serializer.errors
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        validated_data = serializer.validated_data

        first_name = validated_data.get("first_name", "").strip()
        surname = validated_data.get("surname", "").strip()

        email = validated_data.get("email", "")
        email = email.strip().lower() if email else ""

        phone_student = validated_data.get("phone_student", "")
        phone_student = re.sub(r"\D", "", phone_student)

        course = validated_data.get("course")

        duplicate_lead = Lead.objects.filter(
            first_name__iexact=first_name,
            surname__iexact=surname,
            course=course
        ).filter(
            Q(email__iexact=email) |
            Q(phone_student=phone_student)
        ).first()

        try:
            lead = LeadService.create_lead(
                validated_data=validated_data,
                user=request.user if request.user.is_authenticated else None,
            )
        except Exception as e:
            logger.error(f"Lead creation error — {str(e)}")
            return Response(
                {
                    "success": False,
                    "message": "Something went wrong. Please try again.",
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        tag = "duplicate" if duplicate_lead else "new"

        # For non-inquiry forms, send standard "New Lead Received" notification.
        # Inquiry forms arrive in 'visited' status and have already dispatched
        # dedicated system and WhatsApp notifications in auto_create_admission_for_lead.
        if lead.form_type != 'inquiry':
            from core.utils import notify_users_by_role
            notify_users_by_role(
                roles=['super_admin', 'branch_manager', 'front_desk', 'admin_executive'],
                title='New Lead Received',
                body=f"A new lead ({lead.first_name} {lead.surname or ''}) has submitted a {FORM_TYPE_DISPLAY.get(lead.form_type, lead.form_type)}.",
                organization=lead.branch.organization if getattr(lead, 'branch', None) else None,
                branch=lead.branch if getattr(lead, 'branch', None) else None,
            )

        return Response(
            {
                "success": True,
                "message": "Thank you! Your inquiry has been received. We will contact you shortly.",
                "tag": tag,
                "data": {
                    "lead_id":             lead.id,
                    "branch":              str(lead.branch.id) if lead.branch else None,
                    "branch_id":           str(lead.branch.id) if lead.branch else None,
                    "branch_name":         lead.branch.name if lead.branch else None,
                    "form_type":           lead.form_type,
                    "form_type_display":   FORM_TYPE_DISPLAY.get(lead.form_type),
                    "course":              lead.course,
                    "course_display":      COURSE_DISPLAY.get(lead.course),
                    "group_module":        lead.group_module,
                    "group_module_display": GROUP_MODULE_DISPLAY.get(lead.group_module),
                    "batch_attempt":       lead.batch_attempt,
                    "batch_attempt_display": ATTEMPT_DISPLAY.get(lead.batch_attempt),
                    "name":                lead.first_name,
                    "stage":               lead.current_stage,
                    "stage_display":       STAGE_DISPLAY.get(lead.current_stage),
                    "assigned_to_id":      str(lead.assigned_to.id) if lead.assigned_to else None,
                    "assigned_to_name":    lead.assigned_to.name if lead.assigned_to else None,
                }
            },
            status=status.HTTP_201_CREATED
        )

    def get(self, request):

        queryset = get_lead_queryset(request)

        # Optional filters
        stage = request.GET.get("stage")
        course = request.GET.get("course")
        form_type = request.GET.get("form_type")

        if stage:
            queryset = queryset.filter(current_stage=stage)

        if course:
            queryset = queryset.filter(course=course)

        if form_type:
            queryset = queryset.filter(form_type=form_type)

        queryset = apply_filters(self, request, queryset)

        return paginate_queryset(queryset, request, LeadListSerializer)


class LeadFeedbackListView(APIView):
    """
    GET /api/v1/leads/feedbacks/
    Lists stored WhatsApp Flow feedback responses (`counselling_feedback`)
    scoped to leads visible to the authenticated user, with summary stats.
    Supports query params: lead_id, rating, feedback_by, course, counsellor,
    recommend, search, from_date, to_date.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.db.models import Avg

        visible_leads = get_lead_queryset(request)
        user_role = get_user_role(request.user)
        if user_role in FULL_LEAD_ACCESS_ROLES or getattr(request.user, 'is_superuser', False):
            qs = LeadFeedback.objects.filter(
                Q(lead__in=visible_leads) | Q(lead__isnull=True)
            )
        else:
            qs = LeadFeedback.objects.filter(lead__in=visible_leads)

        qs = qs.select_related('lead', 'lead__counsellor', 'lead__assigned_to').order_by('-submitted_at')

        lead_id = request.query_params.get('lead_id')
        if lead_id:
            qs = qs.filter(lead_id=lead_id)

        counsellor_id = request.query_params.get('counsellor_id')
        if counsellor_id:
            qs = qs.filter(
                Q(lead__counsellor_id=counsellor_id)
                | Q(lead__assigned_to_id=counsellor_id)
            )

        rating = request.query_params.get('rating')
        if rating:
            try:
                qs = qs.filter(rating=int(rating))
            except ValueError:
                return Response({'detail': 'rating must be an integer between 1 and 5.'}, status=status.HTTP_400_BAD_REQUEST)

        feedback_by = request.query_params.get('feedback_by')
        if feedback_by in ('student', 'parent', 'both'):
            qs = qs.filter(feedback_by=feedback_by)

        course = request.query_params.get('course')
        if course in ('cseet', 'executive', 'professional', 'other'):
            qs = qs.filter(course=course)

        counsellor = request.query_params.get('counsellor')
        if counsellor:
            qs = qs.filter(
                Q(counsellor_name__icontains=counsellor)
                | Q(lead__counsellor__name__icontains=counsellor)
                | Q(lead__assigned_to__name__icontains=counsellor)
            )

        recommend = request.query_params.get('recommend')
        if recommend in ('yes', 'no'):
            qs = qs.filter(recommend=recommend)

        search = request.query_params.get('search')
        if search:
            qs = qs.filter(
                Q(student_name__icontains=search)
                | Q(mobile__icontains=search)
                | Q(counsellor_name__icontains=search)
                | Q(lead__counsellor__name__icontains=search)
                | Q(lead__assigned_to__name__icontains=search)
                | Q(lead__first_name__icontains=search)
                | Q(lead__surname__icontains=search)
                | Q(sender_name__icontains=search)
                | Q(sender_wa_id__icontains=search)
                | Q(suggestion__icontains=search)
            )

        from_date = request.query_params.get('from_date')
        if from_date:
            try:
                parsed_from = datetime.strptime(from_date, '%Y-%m-%d').date()
                qs = qs.filter(submitted_at__date__gte=parsed_from)
            except ValueError:
                return Response({'detail': 'Invalid from_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        to_date = request.query_params.get('to_date')
        if to_date:
            try:
                parsed_to = datetime.strptime(to_date, '%Y-%m-%d').date()
                qs = qs.filter(submitted_at__date__lte=parsed_to)
            except ValueError:
                return Response({'detail': 'Invalid to_date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        aggs = qs.aggregate(
            avg_overall=Avg('rating'),
            avg_knowledge=Avg('knowledge_rating'),
            avg_clarity=Avg('clarity_rating'),
            avg_fees=Avg('fees_rating'),
            avg_communication=Avg('communication_rating'),
            avg_doubts=Avg('doubts_rating'),
        )

        def _r(val):
            return round(float(val), 2) if val is not None else None

        summary = {
            'total_count': qs.count(),
            'average_rating': _r(aggs['avg_overall']),
            'average_knowledge_rating': _r(aggs['avg_knowledge']),
            'average_clarity_rating': _r(aggs['avg_clarity']),
            'average_fees_rating': _r(aggs['avg_fees']),
            'average_communication_rating': _r(aggs['avg_communication']),
            'average_doubts_rating': _r(aggs['avg_doubts']),
            'recommend_yes': qs.filter(recommend='yes').count(),
            'recommend_no': qs.filter(recommend='no').count(),
        }

        serializer = LeadFeedbackSerializer(qs, many=True, context={'request': request})
        return Response({
            'success': True,
            'summary': summary,
            'data': serializer.data,
        }, status=status.HTTP_200_OK)


class LeadStatusUpdateView(APIView):
    permission_classes=[AllowAny]
    def patch(self, request, lead_id):
        # Find lead
        try:
            lead = Lead.objects.get(id=lead_id)
        except Lead.DoesNotExist:
            return Response(
                {
                    "success": False,
                    "message": "Lead not found."
                },
                status=status.HTTP_404_NOT_FOUND
            )

        # Cross-organization check (skip for super_admin / superuser)
        user = request.user
        if user.is_authenticated and not (getattr(user, 'is_superuser', False) or getattr(user, 'role', None) == 'super_admin'):
            user_org = getattr(user, 'organization', None)
            lead_org = lead.branch.organization if getattr(lead, 'branch', None) else None
            if user_org and lead_org and user_org != lead_org:
                return Response(
                    {
                        "success": False,
                        "message": "Lead not found."
                    },
                    status=status.HTTP_404_NOT_FOUND
                )
        # Check modify permission: Front Desk and restricted roles can only update assigned leads
        if not _can_modify_lead(request.user, lead):
            return Response(
                {
                    "success": False,
                    "message": "Permission denied. You can only view this lead; status updates are restricted to assigned leads."
                },
                status=status.HTTP_403_FORBIDDEN
            )

        # Validate input
        serializer = LeadStageUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {
                    "success": False,
                    "errors": serializer.errors
                },
                status=status.HTTP_400_BAD_REQUEST
            )
        new_stage = serializer.validated_data["stage"]
        note = serializer.validated_data.get("note", "")
        has_scholarship = serializer.validated_data.get("has_scholarship", False)

        # Prevent overwriting an already-approved scholarship via status update
        if new_stage == 'converted' and has_scholarship:
            existing_approved = LeadScholarship.objects.filter(lead=lead, status='approved').first()
            if existing_approved is not None:
                return Response(
                    {
                        "success": False,
                        "message": "This lead already has an approved scholarship and cannot be modified here.",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        old_stage = lead.current_stage

        # ── Handle conversion: auto-create Admission record (no WhatsApp on stage change) ──
        admission_created = False
        admission = None
        assigned_counsellor = None
        if new_stage == 'converted' and old_stage != 'converted':
            try:
                from .utils import LeadService as _LS
                _adm = _LS.auto_create_admission_for_lead(
                    lead,
                    changed_by=request.user if request.user.is_authenticated else None,
                    send_whatsapp=False,
                )
                if _adm is not None:
                    admission = _adm
                    assigned_counsellor = getattr(_adm, 'assigned_counsellor', None)
                    admission_created = True
            except Exception as e:
                logger.error(f"Error creating admission for lead {lead.id}: {str(e)}")
                return Response(
                    {
                        "success": False,
                        "message": f"Error creating admission record: {str(e)}"
                    },
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )

        # Update lead current stage and note
        lead.current_stage = new_stage
        lead.note = note
        today = timezone.now().date()

        print(serializer.validated_data)
        
        if new_stage == "contacted":
            lead.contacted_at = today

        elif new_stage == "interested":
            lead.interested_at = today

        elif new_stage == "follow_up":
            lead.followup_set_at = today
            lead.followup_date = serializer.validated_data.get("followup_date")

        elif new_stage == "converted":
            lead.converted_at = today

        elif new_stage == "lost":
            lead.lost_at = today

        elif new_stage == "visit":
            lead.visit_set_at = today
            lead.visit_date = serializer.validated_data.get("visit_date")

        elif new_stage == "visited":
            lead.is_visited = True

        if "is_visited" in serializer.validated_data:
            lead.is_visited = serializer.validated_data["is_visited"]

        lead.updated_by = request.user

        lead.save()

        # Create stage history
        LeadStage.objects.create(
            lead=lead,
            stage=new_stage,
            changed_by=request.user if request.user.is_authenticated else None,
            note=note
        )

        # ── Save pending scholarship request if counsellor provided scholarship on conversion ──
        scholarship_obj = None
        scholarship_submitted = False
        if new_stage == 'converted' and has_scholarship:
            actor = request.user if request.user.is_authenticated else None
            scholarship_obj, _created = LeadScholarship.objects.update_or_create(
                lead=lead,
                defaults={
                    'scholarship_1_criteria': serializer.validated_data.get('scholarship_1_criteria', ''),
                    'scholarship_1_amount': serializer.validated_data.get('scholarship_1_amount', Decimal('0.00')),
                    'scholarship_2_criteria': serializer.validated_data.get('scholarship_2_criteria', ''),
                    'scholarship_2_amount': serializer.validated_data.get('scholarship_2_amount', Decimal('0.00')),
                    'student_reference_name': serializer.validated_data.get('student_reference_name', ''),
                    'status': 'pending',
                    'note': note or '',
                    'requested_by': actor,
                    'reviewed_by': None,
                    'reviewed_at': None,
                    'review_note': '',
                },
            )
            scholarship_submitted = True

            # Notify Super Admin for scholarship approval
            try:
                from core.utils import notify_users_by_role
                lead_full_name = f"{lead.first_name} {lead.surname or ''}".strip() or f"Lead #{lead.id}"
                actor_name = getattr(actor, 'name', None) or getattr(actor, 'email', None) or 'Counsellor'
                org = lead.branch.organization if getattr(lead, 'branch', None) else getattr(actor, 'organization', None)
                notify_users_by_role(
                    roles=['super_admin'],
                    title=f"Scholarship Approval Required: {lead_full_name}",
                    body=(
                        f"{actor_name} requested a scholarship of ₹{scholarship_obj.total_scholarship_amount} "
                        f"({scholarship_obj.discount_reason_text}) for {lead_full_name}. "
                        f"Please review and approve or reject."
                    ),
                    organization=org,
                    branch=getattr(lead, 'branch', None),
                    metadata={
                        'type': 'scholarship_approval_pending',
                        'scholarship_id': str(scholarship_obj.id),
                        'lead_id': str(lead.id),
                        'total_scholarship_amount': str(scholarship_obj.total_scholarship_amount),
                        'route': f"/leads/scholarships/{scholarship_obj.id}",
                    },
                    notification_type='leads',
                    action_required=True,
                )
            except Exception as sch_notif_exc:
                logger.error(
                    f"Failed sending Super Admin notification for scholarship {scholarship_obj.id}: {sch_notif_exc}"
                )
        else:
            scholarship_obj = LeadScholarship.objects.filter(lead=lead).first()

        # Send counselling feedback WhatsApp once when status changes to
        # follow_up or converted (for any lead with an assigned counsellor).
        if new_stage in ('follow_up', 'converted'):
            try:
                from .utils import LeadService as _LS
                _LS.send_feedback_whatsapp_once(lead, delay_seconds=0)
            except Exception as _fb_exc:
                logger.error(
                    f"Failed sending feedback WhatsApp for lead {lead.id} on stage {new_stage}: {_fb_exc}"
                )

        message = "Lead status updated successfully."
        response_data = {
            "lead_id": lead.id,
            "current_stage": lead.current_stage,
            "note": lead.note,
        }

        if scholarship_obj is not None:
            response_data["scholarship"] = LeadScholarshipSerializer(scholarship_obj).data
            if scholarship_submitted:
                message += " Scholarship request submitted for Super Admin approval."

        if admission_created and admission:
            message += " Admission record created and assigned for counsellor review."
            counsellor_info = None
            if assigned_counsellor:
                counsellor_info = {
                    "id":    str(assigned_counsellor.id),
                    "name":  assigned_counsellor.name,
                    "email": assigned_counsellor.email,
                }
            response_data["admission"] = {
                "admission_id": admission.id,
                "admission_code": getattr(admission, 'admission_code', None),
                "status": admission.status,
                "assigned_counsellor": counsellor_info,
            }

        return Response(
            {
                "success": True,
                "message": message,
                "data": response_data,
            },
            status=status.HTTP_200_OK
        )



class LeadDetailView(APIView):
    permission_classes=[AllowAny]

    """
    GET    /leads/<id>/   — retrieve a single lead (full detail)
    PUT    /leads/<id>/   — full update
    PATCH  /leads/<id>/   — partial update
    DELETE /leads/<id>/   — soft-delete / hard-delete
    """

    def _get_lead(self, request, lead_id):
        try:
            return get_lead_queryset(request).get(id=lead_id)
        except Lead.DoesNotExist:
            return None

    # ── GET ────────────────────────────────────────────────────────────
    def get(self, request, lead_id):
        lead = self._get_lead(request, lead_id)
        if lead is None:
            return Response(
                {"success": False, "message": "Lead not found."},
                status=status.HTTP_404_NOT_FOUND
            )
        serializer = LeadDetailSerializer(lead, context={'request': request})
        return Response(
            {"success": True, "data": serializer.data},
            status=status.HTTP_200_OK
        )

    # ── PUT / PATCH ───────────────────────────────────────────────
    def _update(self, request, lead_id, partial: bool):
        lead = self._get_lead(request, lead_id)
        if lead is None:
            return Response(
                {"success": False, "message": "Lead not found."},
                status=status.HTTP_404_NOT_FOUND
            )

        # Front Desk and restricted roles can only edit assigned leads
        if not _can_modify_lead(request.user, lead):
            return Response(
                {
                    "success": False,
                    "message": "Permission denied. You can only view this lead; edit access is restricted to assigned leads."
                },
                status=status.HTTP_403_FORBIDDEN
            )

        serializer = LeadUpdateSerializer(lead, data=request.data, partial=partial)
        if not serializer.is_valid():
            logger.warning(
                f"Lead update validation failed — lead_id: {lead_id} | "
                f"errors: {serializer.errors}"
            )
            return Response(
                {
                    "success": False,
                    "message": "Please fix the errors below.",
                    "errors": serializer.errors
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer.save()
        return Response(
            {
                "success": True,
                "message": "Lead updated successfully.",
                "data": LeadDetailSerializer(lead).data
            },
            status=status.HTTP_200_OK
        )

    def put(self, request, lead_id):
        return self._update(request, lead_id, partial=False)

    def patch(self, request, lead_id):
        return self._update(request, lead_id, partial=True)

    # ── DELETE ───────────────────────────────────────────────────
    def delete(self, request, lead_id):
        lead = self._get_lead(request, lead_id)
        if lead is None:
            return Response(
                {"success": False, "message": "Lead not found."},
                status=status.HTTP_404_NOT_FOUND
            )

        user_role = getattr(request.user, 'role', None)
        if user_role in ('front_desk', 'receptionist') or not _can_modify_lead(request.user, lead):
            return Response(
                {
                    "success": False,
                    "message": "Permission denied. You do not have permission to delete this lead."
                },
                status=status.HTTP_403_FORBIDDEN
            )

        lead.delete()
        return Response(
            {"success": True, "message": f"Lead {lead_id} deleted successfully."},
            status=status.HTTP_200_OK
        )


def _send_lead_reassignment_notifications(lead, old_assignee, new_assignee, user, reason=None):
    """
    Sends in-app system notifications for direct lead reassignment / transfer:
    - New assignee (if assigned and not self-assigned)
    - Previous assignee (if previously assigned to someone else)
    - Super admins (organization/system-wide, never excluded by branch filter)
    - Branch manager (for the lead's branch, if not the actor)
    """
    from chat.notifications import send_system_notification
    from core.utils import notify_users_by_role

    lead_name = f"{lead.first_name} {lead.surname or ''}".strip()
    reason_str = f" Reason: {reason}" if reason else ""
    route = f"/leads/{lead.id}"
    meta = {
        'type': 'lead_reassigned',
        'lead_id': str(lead.id),
        'route': route,
    }

    # 1. Notify new assignee
    if new_assignee:
        try:
            send_system_notification(
                user_id=str(new_assignee.id),
                title='Lead Assigned to You',
                body=(
                    f"Lead for {lead_name} has been assigned to you"
                    f"{f' by {user.name}' if user != new_assignee else ''}."
                    + reason_str
                ),
                metadata=meta,
                route=route,
                notification_type='leads',
            )
            logger.info(f"Notified new assignee {new_assignee.id} for lead {lead.id}")
        except Exception as exc:
            logger.error(f"Failed to notify new assignee {new_assignee.id} for lead {lead.id}: {exc}")

    # 2. Notify previous assignee (if exists and different from current user and new assignee)
    if old_assignee and old_assignee != user and old_assignee != new_assignee:
        try:
            send_system_notification(
                user_id=str(old_assignee.id),
                title='Lead Reassigned',
                body=(
                    f"Lead [{lead_name}] previously assigned to you was reassigned to "
                    f"{new_assignee.name if new_assignee else 'Unassigned'} by {user.name}."
                    + reason_str
                ),
                metadata=meta,
                route=route,
                notification_type='leads',
            )
            logger.info(f"Notified previous assignee {old_assignee.id} for lead {lead.id}")
        except Exception as exc:
            logger.error(f"Failed to notify previous assignee {old_assignee.id} for lead {lead.id}: {exc}")

    # 3. Notify Super Admins (organization/system-wide)
    try:
        notify_users_by_role(
            roles=['super_admin'],
            title='Lead Reassigned',
            body=(
                f"Lead [{lead_name}] (ID: {lead.id}) was reassigned "
                f"from {old_assignee.name if old_assignee else 'Unassigned'} "
                f"to {new_assignee.name if new_assignee else 'Unassigned'} by {user.name}."
                + reason_str
            ),
            organization=lead.branch.organization if getattr(lead, 'branch', None) else None,
            branch=None,
            metadata=meta,
            notification_type='leads',
        )
        logger.info(f"Notified super admins of lead {lead.id} reassignment")
    except Exception as exc:
        logger.error(f"Failed to notify super admins of lead {lead.id} reassignment: {exc}")

    # 4. Notify Branch Manager of the lead's branch (if different from actor)
    if getattr(lead, 'branch', None) and getattr(user, 'role', None) != 'branch_manager':
        try:
            notify_users_by_role(
                roles=['branch_manager'],
                title='Lead Reassigned',
                body=(
                    f"Lead [{lead_name}] (ID: {lead.id}) was reassigned "
                    f"from {old_assignee.name if old_assignee else 'Unassigned'} "
                    f"to {new_assignee.name if new_assignee else 'Unassigned'} by {user.name}."
                    + reason_str
                ),
                organization=lead.branch.organization if getattr(lead, 'branch', None) else None,
                branch=lead.branch,
                metadata=meta,
                notification_type='leads',
            )
            logger.info(f"Notified branch manager of lead {lead.id} reassignment")
        except Exception as exc:
            logger.error(f"Failed to notify branch manager of lead {lead.id} reassignment: {exc}")


# ── Lead Reassign View ──────────────────────────────────────────────────────

class LeadReassignView(APIView):
    """
    PATCH /leads/<lead_id>/reassign/

    Manually reassign a lead to a different Counsellor / Sales Executive.
    Restricted to: Sales Senior Executive, Branch Manager, Super Admin.

    Request body:
        {
            "assigned_to": "<user-uuid>",   # required; pass null to unassign
            "note": "Reason for reassignment"  # optional
        }
    """
    permission_classes = [AllowAny]

    # Roles permitted to reassign leads
    ALLOWED_ROLES = {'front_desk', 'receptionist', 'sales_senior_executive', 'branch_manager', 'super_admin'}

    def patch(self, request, lead_id):
        # ── Role check (soft — returns 403 without changing permission_classes) ──
        user = request.user
        if not user.is_authenticated:
            return Response(
                {"success": False, "message": "Authentication required to reassign leads."},
                status=status.HTTP_403_FORBIDDEN,
            )
        user_role = getattr(user, 'role', None)
        if user_role not in self.ALLOWED_ROLES:
            return Response(
                {
                    "success": False,
                    "message": (
                        "Only Front Desk, Sales Senior Executives, Branch Managers, and "
                        "Super Admins can reassign leads."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        # ── Fetch lead (all leads visible to senior roles) ──────────────────
        try:
            lead = Lead.objects.get(id=lead_id)
        except Lead.DoesNotExist:
            return Response(
                {"success": False, "message": "Lead not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if user.is_authenticated and not (getattr(user, 'is_superuser', False) or getattr(user, 'role', None) == 'super_admin'):
            user_org = getattr(user, 'organization', None)
            lead_org = lead.branch.organization if getattr(lead, 'branch', None) else None
            if user_org and lead_org and user_org != lead_org:
                return Response(
                    {"success": False, "message": "Lead not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        # ── Validate input ─────────────────────────────────────────────
        serializer = LeadReassignSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_assignee = serializer.validated_data['assigned_to']  # User instance or None
        note = serializer.validated_data.get('note', '')

        # ── Audit log ──────────────────────────────────────────────────
        previous_assignee = lead.assigned_to  # capture before update

        LeadAssignmentLog.objects.create(
            lead=lead,
            assigned_from=previous_assignee,
            assigned_to=new_assignee,
            changed_by=user,
            note=note or (
                f"Reassigned from "
                f"{'Unassigned' if not previous_assignee else previous_assignee.name} "
                f"to "
                f"{'Unassigned' if not new_assignee else new_assignee.name} "
                f"by {user.name}."
            ),
        )

        # ── Apply reassignment ───────────────────────────────────────────
        lead.assigned_to = new_assignee
        lead.updated_by = user
        update_fields = ['assigned_to', 'updated_by', 'updated_at']
        if new_assignee is not None:
            from incentives.services import infer_role_bucket_for_user
            bucket = infer_role_bucket_for_user(new_assignee)
            if bucket in ('tele_caller', 'counsellor', 'sales_person', 'front_desk'):
                setattr(lead, bucket, new_assignee)
                update_fields.append(bucket)
            if getattr(new_assignee, 'role', None):
                attrs_map = dict(lead.role_attributions or {})
                attrs_map[new_assignee.role] = str(new_assignee.id)
                lead.role_attributions = attrs_map
                update_fields.append('role_attributions')
        lead.save(update_fields=update_fields)
        LeadService.sync_lead_to_admission(lead, new_assignee=new_assignee, acting_user=user)

        logger.info(
            f"Lead {lead.id} reassigned: "
            f"{previous_assignee} → {new_assignee} by {user}"
        )

        _send_lead_reassignment_notifications(
            lead=lead,
            old_assignee=previous_assignee,
            new_assignee=new_assignee,
            user=user,
            reason=note,
        )

        # ── Response ───────────────────────────────────────────────────
        return Response(
            {
                "success": True,
                "message": "Lead reassigned successfully.",
                "data": {
                    "lead_id":            lead.id,
                    "assigned_from_id":   str(previous_assignee.id)   if previous_assignee else None,
                    "assigned_from_name": previous_assignee.name       if previous_assignee else None,
                    "assigned_to_id":     str(new_assignee.id)         if new_assignee       else None,
                    "assigned_to_name":   new_assignee.name            if new_assignee       else None,
                    "reassigned_by":      user.name,
                    "note":               note,
                },
            },
            status=status.HTTP_200_OK,
        )


# ── Lead Assign View ────────────────────────────────────────────────────────

class LeadAssignView(APIView):
    """
    PATCH /leads/<lead_id>/assign/

    Assign an UNASSIGNED lead to a Counsellor / Sales Executive.
    Use this when a lead was created without an assignee and you want to
    assign it for the first time.

    Allowed roles: front_desk, sales_senior_executive, branch_manager, super_admin.

    To CHANGE an existing assignment use /leads/<id>/reassign/ instead
    (restricted to senior roles only).

    Request body:
        {
            "assigned_to": "<user-uuid>",       # required — cannot be null
            "note": "Assigning to Jane Smith"   # optional
        }
    """
    permission_classes = [AllowAny]

    # Roles permitted to do the initial assignment
    ALLOWED_ROLES = {'front_desk', 'sales_senior_executive', 'branch_manager', 'super_admin'}

    def patch(self, request, lead_id):
        # ── Auth + role check ────────────────────────────────────────────────
        user = request.user
        if not user.is_authenticated:
            return Response(
                {"success": False, "message": "Authentication required to assign leads."},
                status=status.HTTP_403_FORBIDDEN,
            )

        user_role = getattr(user, 'role', None)
        if user_role not in self.ALLOWED_ROLES:
            return Response(
                {
                    "success": False,
                    "message": (
                        "Only Front Desk Executives, Sales Senior Executives, "
                        "Branch Managers, and Super Admins can assign leads."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        # ── Fetch lead ───────────────────────────────────────────────────────
        try:
            lead = Lead.objects.get(id=lead_id)
        except Lead.DoesNotExist:
            return Response(
                {"success": False, "message": "Lead not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if user.is_authenticated and not (getattr(user, 'is_superuser', False) or getattr(user, 'role', None) == 'super_admin'):
            user_org = getattr(user, 'organization', None)
            lead_org = lead.branch.organization if getattr(lead, 'branch', None) else None
            if user_org and lead_org and user_org != lead_org:
                return Response(
                    {"success": False, "message": "Lead not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        # ── Guard: already assigned — use /reassign/ instead ─────────────────
        if lead.assigned_to is not None:
            return Response(
                {
                    "success": False,
                    "message": (
                        f"This lead is already assigned to {lead.assigned_to.name}. "
                        "Use PATCH /leads/{id}/reassign/ to change the assignment "
                        "(requires Senior Executive / Manager role)."
                    ),
                    "current_assignee_id":   str(lead.assigned_to.id),
                    "current_assignee_name": lead.assigned_to.name,
                },
                status=status.HTTP_409_CONFLICT,
            )

        # ── Validate input ───────────────────────────────────────────────────
        # Re-use LeadReassignSerializer but override assigned_to to be non-nullable
        serializer = LeadReassignSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"success": False, "errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_assignee = serializer.validated_data['assigned_to']  # User instance
        note = serializer.validated_data.get('note', '')

        if new_assignee is None:
            return Response(
                {
                    "success": False,
                    "message": "assigned_to cannot be null for initial assignment. "
                               "Provide a valid user UUID.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ── Audit log ────────────────────────────────────────────────────────
        LeadAssignmentLog.objects.create(
            lead=lead,
            assigned_from=None,   # was unassigned
            assigned_to=new_assignee,
            changed_by=user,
            note=note or f"Assigned to {new_assignee.name} by {user.name}.",
        )

        # ── Apply assignment ─────────────────────────────────────────────────
        lead.assigned_to = new_assignee
        lead.updated_by = user
        update_fields = ['assigned_to', 'updated_by', 'updated_at']
        if new_assignee is not None:
            from incentives.services import infer_role_bucket_for_user
            bucket = infer_role_bucket_for_user(new_assignee)
            if bucket in ('tele_caller', 'counsellor', 'sales_person', 'front_desk'):
                setattr(lead, bucket, new_assignee)
                update_fields.append(bucket)
            if getattr(new_assignee, 'role', None):
                attrs_map = dict(lead.role_attributions or {})
                attrs_map[new_assignee.role] = str(new_assignee.id)
                lead.role_attributions = attrs_map
                update_fields.append('role_attributions')
        lead.save(update_fields=update_fields)
        LeadService.sync_lead_to_admission(lead, new_assignee=new_assignee, acting_user=user)

        logger.info(
            f"Lead {lead.id} assigned to {new_assignee} by {user}"
        )

        if new_assignee:
            from chat.notifications import send_system_notification
            send_system_notification(
                user_id=str(new_assignee.id),
                title='Lead Assigned',
                body=f"You have been assigned a new lead: {lead.first_name} {lead.surname or ''}.",
                metadata={'type': 'lead_assigned', 'lead_id': str(lead.id), 'route': f"/leads/{lead.id}"},
                route=f"/leads/{lead.id}",
                notification_type='leads',
            )

        # ── Response ─────────────────────────────────────────────────────────
        return Response(
            {
                "success": True,
                "message": f"Lead successfully assigned to {new_assignee.name}.",
                "data": {
                    "lead_id":          lead.id,
                    "assigned_to_id":   str(new_assignee.id),
                    "assigned_to_name": new_assignee.name,
                    "assigned_by":      user.name,
                    "note":             note,
                },
            },
            status=status.HTTP_200_OK,
        )


from .serializers import LeadTransferRequestSerializer, LeadTransferApprovalSerializer, LeadAssignmentLogSerializer
from .models import LeadTransferRequest
from auth_user.models import User

# class LeadTransferRequestListCreateView(APIView):
#     permission_classes = [IsAuthenticated]
# 
#     def get(self, request):
#         if request.user.role not in SENIOR_ROLES:
#             return Response({"error": "Permission denied. Only senior roles can view transfer requests."}, status=status.HTTP_403_FORBIDDEN)
#         
#         status_filter = request.query_params.get('status')
#         queryset = LeadTransferRequest.objects.all()
#         if status_filter:
#             queryset = queryset.filter(status=status_filter)
#             
#         return paginate_queryset(queryset, request, LeadTransferRequestSerializer)
# 
#     def post(self, request):
#         lead_id = request.data.get('lead_id')
#         try:
#             lead = Lead.objects.get(id=lead_id)
#         except Lead.DoesNotExist:
#             return Response({"error": "Lead not found."}, status=status.HTTP_404_NOT_FOUND)
#         
#         if lead.assigned_to != request.user:
#             return Response({"error": "You can only request transfer for leads assigned to you."}, status=status.HTTP_403_FORBIDDEN)
#             
#         reason = request.data.get('reason', '')
#         
#         transfer_request = LeadTransferRequest.objects.create(
#             lead=lead,
#             requested_by=request.user,
#             reason=reason
#         )
#         
#         serializer = LeadTransferRequestSerializer(transfer_request)
#         return Response(serializer.data, status=status.HTTP_201_CREATED)
# 
# 
# class LeadTransferRequestReviewView(APIView):
#     permission_classes = [IsAuthenticated]
# 
#     def patch(self, request, pk):
#         if request.user.role not in SENIOR_ROLES:
#             return Response({"error": "Permission denied. Only senior roles can review transfer requests."}, status=status.HTTP_403_FORBIDDEN)
#             
#         try:
#             transfer_request = LeadTransferRequest.objects.get(id=pk)
#         except LeadTransferRequest.DoesNotExist:
#             return Response({"error": "Request not found."}, status=status.HTTP_404_NOT_FOUND)
#             
#         if transfer_request.status != 'pending':
#             return Response({"error": "Only pending requests can be reviewed."}, status=status.HTTP_400_BAD_REQUEST)
#             
#         serializer = LeadTransferApprovalSerializer(data=request.data)
#         if serializer.is_valid():
#             status_decision = serializer.validated_data['status']
#             assigned_to_id = serializer.validated_data.get('assigned_to')
#             
#             transfer_request.status = status_decision
#             transfer_request.reviewed_by = request.user
#             
#             if status_decision == 'approved':
#                 lead = transfer_request.lead
#                 old_assignee = lead.assigned_to
#                 try:
#                     new_assignee = User.objects.get(id=assigned_to_id)
#                 except User.DoesNotExist:
#                     return Response({"error": "Counsellor not found."}, status=status.HTTP_404_NOT_FOUND)
#                     
#                 lead.assigned_to = new_assignee
#                 lead.save()
#                 
#                 LeadAssignmentLog.objects.create(
#                     lead=lead,
#                     assigned_from=old_assignee,
#                     assigned_to=new_assignee,
#                     changed_by=request.user,
#                     note=f"Approved transfer request #{transfer_request.id}"
#                 )
#                 
#                 transfer_request.assigned_to = new_assignee
#                 
#                 from chat.notifications import send_system_notification
#                 try:
#                     send_system_notification(
#                         user_id=str(new_assignee.id),
#                         title='Lead Transferred',
#                         body=f"A lead transfer has been approved. You are now assigned to: {lead.first_name} {lead.surname or ''}.",
#                         metadata={'type': 'lead_transferred', 'lead_id': str(lead.id)},
#                     )
#                 except Exception as e:
#                     import logging
#                     logger = logging.getLogger(__name__)
#                     logger.error(f"Failed to notify new assignee on transfer for lead {lead.id}: {e}")
#             
#             transfer_request.save()
#             return Response(LeadTransferRequestSerializer(transfer_request).data)
#             
#         return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
#

class LeadTransferRequestListCreateView(APIView):
    """
    POST /api/leads/transfer-requests/
        Immediately reassign a lead to a new counsellor and notify super admins.
        No approval step is required (front desk and senior roles can reassign directly).

    GET /api/leads/transfer-requests/
        List lead reassignment history.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """List reassignment history — visible to front desk, senior roles, and admins."""
        allowed_roles = SENIOR_ROLES | {'front_desk', 'receptionist'}
        user_role = getattr(request.user, 'role', None)
        is_senior_or_fd = user_role in allowed_roles or getattr(request.user, 'is_superuser', False)

        queryset = LeadAssignmentLog.objects.select_related(
            'lead', 'assigned_from', 'assigned_to', 'changed_by'
        )

        if not is_senior_or_fd:
            # Junior roles can only view transfer history of leads assigned to or from them
            queryset = queryset.filter(
                Q(assigned_to=request.user) | Q(assigned_from=request.user) | Q(changed_by=request.user)
            )

        # Scoping by branch / organization
        if getattr(request.user, 'organization', None):
            queryset = queryset.filter(lead__branch__organization=request.user.organization)
        if user_role != 'super_admin' and getattr(request.user, 'branch_id', None):
            queryset = queryset.filter(
                Q(lead__branch__isnull=True) | Q(lead__branch_id=request.user.branch_id)
            )

        status_filter = request.query_params.get('status')
        if status_filter:
            if status_filter.lower() in ('pending', 'rejected'):
                queryset = queryset.none()

        lead_id = request.query_params.get('lead_id')
        if lead_id:
            queryset = queryset.filter(lead_id=lead_id)

        queryset = queryset.order_by('-changed_at')

        return paginate_queryset(queryset, request, LeadAssignmentLogSerializer)

    def post(self, request):
        """
        Directly reassign a lead — no approval required.
        Front desk, the current assignee, or any senior role can reassign.
        Super admins are notified immediately.

        Body:
            {
                "lead_id": <int>,
                "assigned_to": "<user-uuid>",   # new counsellor
                "reason": "Optional reason"      # optional
            }
        """
        lead_id = request.data.get('lead_id')
        new_assignee_id = request.data.get('assigned_to')
        reason = (request.data.get('reason') or '').strip()
        user = request.user

        # ── Lead lookup ────────────────────────────────────────────────────────
        try:
            lead = Lead.objects.get(id=lead_id)
        except Lead.DoesNotExist:
            return Response({"success": False, "error": "Lead not found."}, status=status.HTTP_404_NOT_FOUND)

        # ── Permission: front desk, receptionist, senior role, or current assignee ──
        is_authorized = (
            user.role in SENIOR_ROLES
            or user.role in ('front_desk', 'receptionist')
            or getattr(user, 'is_superuser', False)
        )
        if lead.assigned_to != user and not is_authorized:
            return Response(
                {"success": False, "error": "You do not have permission to reassign this lead."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # ── Resolve new assignee ───────────────────────────────────────────────
        if not new_assignee_id:
            return Response(
                {"success": False, "error": "assigned_to (user ID) is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            new_assignee = User.objects.get(id=new_assignee_id)
        except User.DoesNotExist:
            return Response(
                {"success": False, "error": "Target counsellor not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        old_assignee = lead.assigned_to
        if old_assignee == new_assignee:
            return Response(
                {"success": False, "error": "Lead is already assigned to this counsellor."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ── Apply reassignment immediately ─────────────────────────────────────
        auto_note = (
            reason
            or f"Reassignment by {user.name}: "
               f"{'Unassigned' if not old_assignee else old_assignee.name} "
               f"→ {new_assignee.name}."
        )

        lead.assigned_to = new_assignee
        lead.updated_by = user
        update_fields = ['assigned_to', 'updated_by', 'updated_at']
        if new_assignee is not None:
            from incentives.services import infer_role_bucket_for_user
            bucket = infer_role_bucket_for_user(new_assignee)
            if bucket in ('tele_caller', 'counsellor', 'sales_person', 'front_desk'):
                setattr(lead, bucket, new_assignee)
                update_fields.append(bucket)
            if getattr(new_assignee, 'role', None):
                attrs_map = dict(lead.role_attributions or {})
                attrs_map[new_assignee.role] = str(new_assignee.id)
                lead.role_attributions = attrs_map
                update_fields.append('role_attributions')
        lead.save(update_fields=update_fields)
        LeadService.sync_lead_to_admission(lead, new_assignee=new_assignee, acting_user=user)

        LeadAssignmentLog.objects.create(
            lead=lead,
            assigned_from=old_assignee,
            assigned_to=new_assignee,
            changed_by=user,
            note=auto_note,
        )

        logger.info(
            f"Lead {lead.id} directly reassigned: "
            f"{old_assignee} → {new_assignee} (by {user}). Reason: {reason or 'N/A'}"
        )

        # ── Send notifications to new assignee, previous assignee, super admins, branch manager ──
        _send_lead_reassignment_notifications(
            lead=lead,
            old_assignee=old_assignee,
            new_assignee=new_assignee,
            user=user,
            reason=reason,
        )

        return Response(
            {
                "success": True,
                "message": "Lead reassigned successfully. Super admins have been notified.",
                "data": {
                    "lead_id":            lead.id,
                    "assigned_from_id":   str(old_assignee.id)    if old_assignee    else None,
                    "assigned_from_name": old_assignee.name        if old_assignee    else "Unassigned",
                    "assigned_to_id":     str(new_assignee.id),
                    "assigned_to_name":   new_assignee.name,
                    "reassigned_by":      user.name,
                    "reason":             reason or None,
                },
            },
            status=status.HTTP_200_OK,
        )


class LeadTransferRequestReviewView(APIView):
    """
    DEPRECATED: Lead reassignment no longer requires approval.
    Use POST /api/leads/transfer-requests/ to reassign directly.
    Super admins are notified automatically.
    """
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        # Mark the super admin's lead reassignment notification as read
        # (the frontend still calls this endpoint when the admin acknowledges the notification)
        lead_id = request.data.get('lead_id') or pk
        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='lead_reassigned',
                record_id=str(lead_id),
                user=request.user,
                is_final=True,
                action_status='completed',
            )
        except Exception as exc:
            logger.error(f"Failed to mark lead reassignment notification as read: {exc}")

        return Response(
            {
                "success": True,
                "message": (
                    "Notification marked as read. "
                    "Lead transfer approval is no longer required — reassignment is immediate."
                ),
            },
            status=status.HTTP_200_OK,
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Sales Attendance Approval Views (CMO & Super Admin)
# ═══════════════════════════════════════════════════════════════════════════════

def _is_cmo_or_super_admin(user):
    """Uses RoleChecker (primary role + additional_roles) for CMO/SuperAdmin access."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    role_checker = get_user_role(user)
    return bool(
        role_checker
        and (role_checker == 'cmo' or role_checker == 'super_admin' or getattr(user, 'is_superuser', False))
    )


class SalesAttendanceApprovalListView(APIView):
    """
    GET /api/v1/sales/attendance-approvals/
    List sales attendance approvals (check-in / check-out).
    - Super Admin and CMO can view all attendance approvals for their organization.
    - Sales persons can view their own attendance approval requests.
    Supports filtering by ?status=pending|approved|rejected, ?date=YYYY-MM-DD,
    ?approval_type=check_in|check_out, and ?user_id=<uuid>.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .models import SalesAttendanceApproval
        from .serializers import SalesAttendanceApprovalSerializer

        user = request.user
        is_admin = _is_cmo_or_super_admin(user)

        if is_admin:
            qs = SalesAttendanceApproval.objects.select_related(
                'user', 'activity', 'photo', 'approved_by', 'rejected_by', 'attendance_record'
            ).all()
            if getattr(user, 'organization', None) and not user.is_superuser:
                qs = qs.filter(user__organization=user.organization)
        else:
            qs = SalesAttendanceApproval.objects.filter(user=user).select_related(
                'activity', 'photo', 'approved_by', 'rejected_by', 'attendance_record'
            )

        status_filter = request.GET.get('status')
        date_filter = request.GET.get('date')
        type_filter = request.GET.get('approval_type')
        user_id_filter = request.GET.get('user_id')

        if status_filter:
            qs = qs.filter(status=status_filter)
        if date_filter:
            qs = qs.filter(date=date_filter)
        if type_filter:
            qs = qs.filter(approval_type=type_filter)
        if user_id_filter and is_admin:
            qs = qs.filter(user_id=user_id_filter)

        return Response(SalesAttendanceApprovalSerializer(qs, many=True, context={'request': request}).data)


class SalesAttendanceApprovalApproveView(APIView):
    """
    POST /api/v1/sales/attendance-approvals/<uuid:pk>/approve/
    Approve a sales attendance check-in or check-out request.
    Only CMO or Super Admin can approve.
    If either CMO or Super Admin approves, the EmployeeAttendanceRecord arrives.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from .models import SalesAttendanceApproval
        from .serializers import SalesAttendanceApprovalSerializer
        from .utils import apply_sales_attendance_approval
        from django.shortcuts import get_object_or_404

        if not _is_cmo_or_super_admin(request.user):
            return Response(
                {'detail': 'Permission denied: Only CMO or Super Admin can approve sales attendance.'},
                status=status.HTTP_403_FORBIDDEN
            )

        approval = get_object_or_404(SalesAttendanceApproval, pk=pk)
        if approval.user_id == request.user.id:
            return Response(
                {'detail': 'You cannot approve your own attendance request.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        success, msg = apply_sales_attendance_approval(approval, request.user)
        if not success:
            return Response({'success': False, 'message': msg}, status=status.HTTP_400_BAD_REQUEST)

        is_final = (approval.status != 'cmo_approved')
        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='sales_attendance',
                record_id=approval.id,
                user=request.user if not is_final else None,
                step=1 if not is_final else None,
                is_final=is_final,
                exclude_user=approval.user,
                action_status='approved',
            )
        except Exception as notif_e:
            logger.error(f"Failed to mark sales attendance notification as read: {notif_e}")

        return Response({
            'success': True,
            'message': msg,
            'data': SalesAttendanceApprovalSerializer(approval, context={'request': request}).data
        })



class SalesAttendanceApprovalRejectView(APIView):
    """
    POST /api/v1/sales/attendance-approvals/<uuid:pk>/reject/
    Reject a sales attendance check-in or check-out request.
    Only CMO or Super Admin can reject.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from .models import SalesAttendanceApproval
        from .serializers import SalesAttendanceApprovalSerializer
        from .utils import apply_sales_attendance_rejection
        from django.shortcuts import get_object_or_404

        if not _is_cmo_or_super_admin(request.user):
            return Response(
                {'detail': 'Permission denied: Only CMO or Super Admin can reject sales attendance.'},
                status=status.HTTP_403_FORBIDDEN
            )

        approval = get_object_or_404(SalesAttendanceApproval, pk=pk)
        reason = request.data.get('reason') or request.data.get('rejection_reason') or ''

        success, msg = apply_sales_attendance_rejection(approval, request.user, reason=reason)
        if not success:
            return Response({'success': False, 'message': msg}, status=status.HTTP_400_BAD_REQUEST)

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='sales_attendance',
                record_id=approval.id,
                is_final=True,
                exclude_user=approval.user,
                action_status='rejected',
            )
        except Exception as notif_e:
            logger.error(f"Failed to mark sales attendance rejection notification as read: {notif_e}")

        return Response({
            'success': True,
            'message': msg,
            'data': SalesAttendanceApprovalSerializer(approval, context={'request': request}).data
        })


# ═══════════════════════════════════════════════════════════════════════════════
# Sales Events Calendar Views (Monthly Overview + Date Detail)
# ═══════════════════════════════════════════════════════════════════════════════

SALES_CALENDAR_DETAIL_ROLES = {
    'super_admin',
    'cmo',
    'branch_manager',
}

SALES_CALENDAR_INVENTORY_ROLES = SALES_CALENDAR_DETAIL_ROLES | {
    'front_desk',
    'receptionist',
}

SALES_CALENDAR_VIEWER_ROLES = (
    SALES_ROLES
    | ODOMETER_APPROVER_ROLES
    | SALES_CALENDAR_DETAIL_ROLES
    | {'admin_senior_executive', 'admin_executive'}
)


def _get_user_all_roles(user):
    roles = set()
    primary = getattr(user, 'role', None)
    if primary:
        roles.add(primary)
    additional = getattr(user, 'additional_roles', None) or []
    for r in additional:
        if r:
            roles.add(r)
    return roles


def _iter_date_range(start_date, end_date, max_days=366):
    from datetime import timedelta

    if not start_date:
        return
    if not end_date or end_date < start_date:
        yield start_date
        return
    total_days = min((end_date - start_date).days + 1, max_days)
    for offset in range(total_days):
        yield start_date + timedelta(days=offset)


def _format_time_value(value):
    if value is None:
        return None
    if hasattr(value, 'strftime'):
        return value.strftime('%H:%M:%S')
    return str(value)


def _get_plan_occurrences(plan):
    """
    Resolve all calendar dates a SalesDailyPlan spans (single-day or multi-day via
    linked activities' from_date/to_date or per-day timings) along with each day's
    effective (start_time, end_time).
    """
    occurrences = {}
    activities = list(plan.activities.all())

    for act in activities:
        timings = list(act.timings.all())
        if timings:
            for t in timings:
                if t.date:
                    occurrences[t.date] = (t.start_time, t.end_time)

        if act.from_date or act.to_date:
            rng_start = act.from_date or act.to_date
            rng_end = act.to_date or act.from_date
            for d in _iter_date_range(rng_start, rng_end):
                occurrences.setdefault(d, (plan.start_time, plan.end_time))
        elif not timings and act.activity_date:
            occurrences.setdefault(act.activity_date, (plan.start_time, plan.end_time))

    if plan.plan_date:
        occurrences.setdefault(plan.plan_date, (plan.start_time, plan.end_time))

    sorted_dates = sorted(occurrences.keys())
    min_date = sorted_dates[0] if sorted_dates else plan.plan_date
    max_date = sorted_dates[-1] if sorted_dates else plan.plan_date
    return occurrences, min_date, max_date


def _get_standalone_activity_occurrences(activity):
    """
    Resolve all calendar dates a standalone SalesDailyActivity (plan=None) spans.
    """
    occurrences = {}
    timings = list(activity.timings.all())
    if timings:
        for t in timings:
            if t.date:
                occurrences[t.date] = (t.start_time, t.end_time)

    if activity.from_date or activity.to_date:
        rng_start = activity.from_date or activity.to_date
        rng_end = activity.to_date or activity.from_date
        for d in _iter_date_range(rng_start, rng_end):
            occurrences.setdefault(d, (None, None))

    if not occurrences and activity.activity_date:
        occurrences[activity.activity_date] = (None, None)

    sorted_dates = sorted(occurrences.keys())
    min_date = sorted_dates[0] if sorted_dates else activity.activity_date
    max_date = sorted_dates[-1] if sorted_dates else activity.activity_date
    return occurrences, min_date, max_date


def _extract_seminar_details(activity):
    if not activity:
        return None
    return {
        'standard': activity.standard,
        'board': activity.board,
        'medium': activity.medium,
        'seminar_reference_by': activity.seminar_reference_by or '',
        'seminar_given_by': activity.seminar_given_by or '',
        'students_expected': activity.students_expected,
        'students_attended': activity.students_attended,
        'target_name': activity.target_name or '',
        'target_number': activity.target_number or '',
        'location_link': activity.location_link or '',
        'notes': activity.notes or '',
    }


def _build_event_title(event_type, name, place, include_place=True):
    primary = (event_type or name or 'Sales Event').strip()
    if include_place:
        place_clean = (place or '').strip()
        if place_clean and place_clean.lower() not in primary.lower():
            return f"{primary} - {place_clean}"
    return primary


def _serialize_plan_inventory_data(plan):
    """Build inventory items and front-desk readiness info for a SalesDailyPlan."""
    items = []
    seen_alloc_ids = set()
    for act in plan.activities.all():
        for alloc in act.inventory_allocations.all():
            if alloc.id in seen_alloc_ids:
                continue
            seen_alloc_ids.add(alloc.id)
            items.append({
                'allocation_id': str(alloc.id),
                'item_id': str(alloc.item_id),
                'item_name': alloc.item.name if getattr(alloc, 'item', None) else '',
                'item_category': (
                    alloc.item.category.name
                    if getattr(alloc, 'item', None) and getattr(alloc.item, 'category', None)
                    else ''
                ),
                'quantity': alloc.quantity,
                'allocation_status': alloc.status,
                'notes': alloc.notes or '',
            })

    updated_by = getattr(plan, 'inventory_updated_by', None)
    return {
        'has_inventory': bool(items),
        'inventory_status': plan.inventory_status,
        'inventory_status_display': plan.get_inventory_status_display(),
        'inventory_notes': plan.inventory_notes or '',
        'inventory_updated_by': str(plan.inventory_updated_by_id) if plan.inventory_updated_by_id else None,
        'inventory_updated_by_name': (
            (getattr(updated_by, 'name', '') or getattr(updated_by, 'email', ''))
            if updated_by
            else ''
        ),
        'inventory_updated_at': plan.inventory_updated_at.isoformat() if plan.inventory_updated_at else None,
        'inventory_24h_reminder_sent': bool(plan.inventory_24h_reminder_sent),
        'inventory_items': items,
    }


def _serialize_activity_inventory_data(activity):
    """Build inventory items for a standalone SalesDailyActivity (plan=None)."""
    items = []
    for alloc in activity.inventory_allocations.all():
        items.append({
            'allocation_id': str(alloc.id),
            'item_id': str(alloc.item_id),
            'item_name': alloc.item.name if getattr(alloc, 'item', None) else '',
            'item_category': (
                alloc.item.category.name
                if getattr(alloc, 'item', None) and getattr(alloc.item, 'category', None)
                else ''
            ),
            'quantity': alloc.quantity,
            'allocation_status': alloc.status,
            'notes': alloc.notes or '',
        })
    return {
        'has_inventory': bool(items),
        'inventory_status': None,
        'inventory_status_display': None,
        'inventory_notes': '',
        'inventory_updated_by': None,
        'inventory_updated_by_name': '',
        'inventory_updated_at': None,
        'inventory_24h_reminder_sent': False,
        'inventory_items': items,
    }


def _build_restricted_calendar_event(
    *,
    event_id,
    source,
    event_type,
    name,
    date_key,
    min_date,
    max_date,
    is_multi_day,
    occ_start,
    occ_end,
    event_status,
    user_id,
    user_name,
    created_at,
    selected_date=None,
    inventory_data=None,
    can_view_inventory=False,
    can_update_inventory=False,
):
    """
    Restricted event representation for calendar viewers without full detail access:
      - Regular sales roles: event name/type, timing, dates, status, creator name.
      - Front Desk (`can_view_inventory=True`): same non-sensitive schedule fields
        PLUS inventory items & readiness status (`inventory_status`, `inventory_items`,
        `can_update_inventory`), keeping all private/contact/seminar details hidden.
    """
    payload = {
        'id': str(event_id),
        'source': source,
        'title': _build_event_title(event_type, name, '', include_place=False),
        'type': event_type or '',
        'name': name or (event_type or ''),
        'date': date_key,
        'from_date': min_date.isoformat() if min_date else None,
        'to_date': max_date.isoformat() if max_date else None,
        'is_multi_day': is_multi_day,
        'start_time': _format_time_value(occ_start),
        'end_time': _format_time_value(occ_end),
        'status': event_status,
        'user': str(user_id),
        'user_name': user_name,
        'can_view_details': False,
        'can_view_inventory': can_view_inventory,
        'can_update_inventory': can_update_inventory,
        'created_at': created_at.isoformat() if created_at else None,
    }
    if can_view_inventory and inventory_data is not None:
        payload.update(inventory_data)
    if selected_date is not None:
        payload['selected_date'] = selected_date
        payload['day_start_time'] = _format_time_value(occ_start)
        payload['day_end_time'] = _format_time_value(occ_end)
    return payload


def _user_has_calendar_module(user):
    """
    Returns True if the user has access to the `calendar` RBAC module:
      - Superusers & super_admin always have access.
      - If `user.accessible_modules` is explicitly set (e.g., ticked/unticked on
        Add User / Update User), honors `'calendar' in user.accessible_modules`.
      - Otherwise falls back to merged default modules for primary + additional roles.
    """
    if getattr(user, 'is_superuser', False):
        return True
    roles = _get_user_all_roles(user)
    if 'super_admin' in roles:
        return True

    from auth_user.permissions import get_user_modules, merge_modules_from_roles
    if getattr(user, 'accessible_modules', None) is not None:
        return 'calendar' in get_user_modules(user)

    merged = merge_modules_from_roles(
        getattr(user, 'role', ''),
        getattr(user, 'additional_roles', None) or [],
    )
    return 'calendar' in merged


def _get_scoped_sales_calendar_querysets(request, window_start, window_end):
    """
    Returns (plans_qs, standalone_activities_qs, can_view_details, can_view_inventory, error_response).

    Visibility rules:
      - Access requires the `'calendar'` module (default for sales roles +
        `super_admin`, `cmo`, `branch_manager`, `front_desk`, or explicitly
        ticked in `accessible_modules` during Add User / Update User).
      - All authorized calendar users see the FULL organization calendar,
        including events created by other salespersons.
      - `super_admin`, `cmo`, and `branch_manager` (plus superusers) have
        `can_view_details = True` AND `can_view_inventory = True`.
      - `front_desk` / `receptionist` have `can_view_details = False` and
        `can_view_inventory = True` (see event name + timing + inventory items
        & readiness status, and can mark inventory ready/not_ready).
      - All other roles have `can_view_details = False` and
        `can_view_inventory = False` (only event name + timing).
    """
    user = request.user
    roles = _get_user_all_roles(user)
    is_superuser = bool(getattr(user, 'is_superuser', False))

    if not _user_has_calendar_module(user):
        return None, None, False, False, Response(
            {'detail': 'Access denied. You do not have access to the calendar module.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    can_view_details = is_superuser or bool(roles & SALES_CALENDAR_DETAIL_ROLES)
    can_view_inventory = can_view_details or bool(roles & SALES_CALENDAR_INVENTORY_ROLES)

    plans_qs = SalesDailyPlan.objects.select_related(
        'user', 'user__branch', 'inventory_updated_by'
    ).prefetch_related(
        'activities',
        'activities__timings',
    )
    activities_qs = SalesDailyActivity.objects.filter(
        plan__isnull=True,
    ).exclude(
        name='Daily Field Operations',
    ).select_related('user', 'user__branch').prefetch_related(
        'timings',
    )

    if can_view_inventory:
        plans_qs = plans_qs.prefetch_related('activities__inventory_allocations__item__category')
        activities_qs = activities_qs.prefetch_related('inventory_allocations__item__category')

    if can_view_details:
        plans_qs = plans_qs.prefetch_related(
            'activities__photos',
            'activities__odometer_reading',
            'activities__attendance_approvals',
            'custom_reminders',
        )
        activities_qs = activities_qs.select_related('odometer_reading').prefetch_related(
            'photos',
            'attendance_approvals',
        )

    # ── Organization Scoping (Full Team Calendar) ────────────────────────────
    org = getattr(user, 'organization', None)
    if org and not is_superuser:
        plans_qs = plans_qs.filter(Q(user__organization=org) | Q(user=user))
        activities_qs = activities_qs.filter(Q(user__organization=org) | Q(user=user))

    # ── Optional Filters ─────────────────────────────────────────────────────
    user_id = request.query_params.get('user_id')
    if user_id:
        plans_qs = plans_qs.filter(user_id=user_id)
        activities_qs = activities_qs.filter(user_id=user_id)

    branch_id = request.query_params.get('branch_id')
    if branch_id:
        plans_qs = plans_qs.filter(user__branch_id=branch_id)
        activities_qs = activities_qs.filter(user__branch_id=branch_id)

    event_type = (request.query_params.get('type') or '').strip()
    if event_type:
        plans_qs = plans_qs.filter(
            Q(type__icontains=event_type) | Q(activities__name__icontains=event_type)
        )
        activities_qs = activities_qs.filter(name__icontains=event_type)

    status_param = (request.query_params.get('status') or '').strip().lower()
    include_cancelled = (request.query_params.get('include_cancelled') or '').strip().lower() in ('1', 'true', 'yes')
    if status_param:
        plans_qs = plans_qs.filter(Q(status__iexact=status_param) | Q(activities__status__iexact=status_param))
        activities_qs = activities_qs.filter(status__iexact=status_param)
    elif not include_cancelled:
        plans_qs = plans_qs.exclude(status__in=['cancelled', 'rejected'])
        activities_qs = activities_qs.exclude(status__in=['cancelled', 'rejected'])

    search = (request.query_params.get('search') or '').strip()
    if search:
        if can_view_details:
            plans_qs = plans_qs.filter(
                Q(type__icontains=search)
                | Q(place__icontains=search)
                | Q(description__icontains=search)
                | Q(user__name__icontains=search)
                | Q(user__email__icontains=search)
                | Q(activities__name__icontains=search)
                | Q(activities__target_name__icontains=search)
                | Q(activities__seminar_given_by__icontains=search)
                | Q(activities__seminar_reference_by__icontains=search)
                | Q(activities__notes__icontains=search)
            )
            activities_qs = activities_qs.filter(
                Q(name__icontains=search)
                | Q(notes__icontains=search)
                | Q(target_name__icontains=search)
                | Q(seminar_given_by__icontains=search)
                | Q(seminar_reference_by__icontains=search)
                | Q(user__name__icontains=search)
                | Q(user__email__icontains=search)
            )
        else:
            # Restricted sales users can only search visible fields (name, type, creator name)
            plans_qs = plans_qs.filter(
                Q(type__icontains=search)
                | Q(activities__name__icontains=search)
                | Q(user__name__icontains=search)
            )
            activities_qs = activities_qs.filter(
                Q(name__icontains=search)
                | Q(user__name__icontains=search)
            )

    # ── Date Window Overlap Filter ───────────────────────────────────────────
    plans_qs = plans_qs.filter(
        Q(plan_date__range=(window_start, window_end))
        | Q(activities__activity_date__range=(window_start, window_end))
        | Q(activities__timings__date__range=(window_start, window_end))
        | Q(activities__from_date__lte=window_end, activities__to_date__gte=window_start)
        | Q(activities__from_date__range=(window_start, window_end), activities__to_date__isnull=True)
        | Q(activities__to_date__range=(window_start, window_end), activities__from_date__isnull=True)
    ).distinct()

    activities_qs = activities_qs.filter(
        Q(activity_date__range=(window_start, window_end))
        | Q(timings__date__range=(window_start, window_end))
        | Q(from_date__lte=window_end, to_date__gte=window_start)
        | Q(from_date__range=(window_start, window_end), to_date__isnull=True)
        | Q(to_date__range=(window_start, window_end), from_date__isnull=True)
    ).distinct()

    return plans_qs, activities_qs, can_view_details, can_view_inventory, None


def _event_sort_key(item):
    st = item.get('day_start_time') or item.get('start_time')
    return (st is None, st or '99:99:99', str(item.get('created_at') or ''))


class SalesEventsCalendarView(APIView):
    """
    GET /api/v1/sales/calendar/
    Returns all scheduled sales events/seminars/activities for a given month,
    grouped by date for rendering a monthly calendar view.

    Query params:
      - month: 'YYYY-MM' (e.g. '2026-12') OR integer 1..12 (paired with year)
      - year: 4-digit year (defaults to current year)
      - user_id: filter by salesperson UUID (managers or self)
      - branch_id: filter by branch UUID (managers only)
      - type: filter by event type / name (e.g. 'seminar', 'exhibition', 'school')
      - status: filter by status ('scheduled', 'completed', 'cancelled', 'pending', 'ongoing')
      - include_cancelled: 'true' to include cancelled events (excluded by default)
      - search: free-text search across title, venue, speaker, target, salesperson
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        import calendar as py_calendar
        from datetime import date as date_cls

        today = timezone.localdate()
        month_param = (request.query_params.get('month') or '').strip()
        year_param = (request.query_params.get('year') or '').strip()

        try:
            if month_param and '-' in month_param:
                parts = month_param.split('-')
                if len(parts) != 2:
                    raise ValueError('Invalid YYYY-MM format')
                year = int(parts[0])
                month = int(parts[1])
            else:
                year = int(year_param) if year_param else today.year
                month = int(month_param) if month_param else today.month

            if not (1 <= month <= 12) or not (1900 <= year <= 2200):
                raise ValueError('Year or month out of range')
        except ValueError:
            return Response(
                {'detail': 'Invalid month/year. Use ?year=2026&month=12 or ?month=2026-12.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        _, last_day = py_calendar.monthrange(year, month)
        month_start = date_cls(year, month, 1)
        month_end = date_cls(year, month, last_day)

        plans_qs, activities_qs, can_view_details, can_view_inventory, err = _get_scoped_sales_calendar_querysets(
            request, month_start, month_end
        )
        if err is not None:
            return err

        days_map = {}
        unique_event_keys = set()

        for plan in plans_qs:
            occurrences, min_date, max_date = _get_plan_occurrences(plan)
            primary_activity = next(iter(plan.activities.all()), None)
            is_multi_day = bool(min_date and max_date and max_date > min_date)
            user_name = getattr(plan.user, 'name', '') or getattr(plan.user, 'email', '')
            activity_name = primary_activity.name if primary_activity else (plan.type or '')
            event_title = _build_event_title(
                plan.type,
                primary_activity.name if primary_activity else '',
                plan.place,
                include_place=can_view_details,
            )
            plan_inventory = _serialize_plan_inventory_data(plan) if can_view_inventory else None

            for occ_date, (occ_start, occ_end) in occurrences.items():
                if not (month_start <= occ_date <= month_end):
                    continue
                date_key = occ_date.isoformat()
                unique_event_keys.add(('plan', str(plan.id)))

                if not can_view_details:
                    days_map.setdefault(date_key, []).append(
                        _build_restricted_calendar_event(
                            event_id=plan.id,
                            source='plan',
                            event_type=plan.type or '',
                            name=activity_name,
                            date_key=date_key,
                            min_date=min_date,
                            max_date=max_date,
                            is_multi_day=is_multi_day,
                            occ_start=occ_start,
                            occ_end=occ_end,
                            event_status=plan.status,
                            user_id=plan.user_id,
                            user_name=user_name,
                            created_at=plan.created_at,
                            inventory_data=plan_inventory,
                            can_view_inventory=can_view_inventory,
                            can_update_inventory=can_view_inventory,
                        )
                    )
                    continue

                entry = {
                    'id': str(plan.id),
                    'source': 'plan',
                    'plan_id': str(plan.id),
                    'activity_id': str(primary_activity.id) if primary_activity else None,
                    'title': event_title,
                    'type': plan.type or '',
                    'name': activity_name,
                    'date': date_key,
                    'plan_date': plan.plan_date.isoformat() if plan.plan_date else None,
                    'from_date': min_date.isoformat() if min_date else None,
                    'to_date': max_date.isoformat() if max_date else None,
                    'is_multi_day': is_multi_day,
                    'start_time': _format_time_value(occ_start),
                    'end_time': _format_time_value(occ_end),
                    'place': plan.place or '',
                    'location_link': (primary_activity.location_link or '') if primary_activity else '',
                    'description': plan.description or '',
                    'status': plan.status,
                    'activity_status': primary_activity.status if primary_activity else None,
                    'user': str(plan.user_id),
                    'user_name': user_name,
                    'students_expected': primary_activity.students_expected if primary_activity else None,
                    'students_attended': primary_activity.students_attended if primary_activity else None,
                    'standard': primary_activity.standard if primary_activity else None,
                    'board': primary_activity.board if primary_activity else None,
                    'medium': primary_activity.medium if primary_activity else None,
                    'seminar_given_by': (primary_activity.seminar_given_by or '') if primary_activity else '',
                    'seminar_reference_by': (primary_activity.seminar_reference_by or '') if primary_activity else '',
                    'target_name': (primary_activity.target_name or '') if primary_activity else '',
                    'target_number': (primary_activity.target_number or '') if primary_activity else '',
                    'contact_approval_status': plan.contact_approval_status,
                    'contact_responded_at': plan.contact_responded_at.isoformat() if plan.contact_responded_at else None,
                    'can_view_details': True,
                    'can_view_inventory': True,
                    'can_update_inventory': True,
                    'created_at': plan.created_at.isoformat() if plan.created_at else None,
                }
                if plan_inventory:
                    entry.update(plan_inventory)
                days_map.setdefault(date_key, []).append(entry)

        for activity in activities_qs:
            occurrences, min_date, max_date = _get_standalone_activity_occurrences(activity)
            is_multi_day = bool(min_date and max_date and max_date > min_date)
            user_name = getattr(activity.user, 'name', '') or getattr(activity.user, 'email', '')
            event_title = _build_event_title('', activity.name, '', include_place=False)
            act_inventory = _serialize_activity_inventory_data(activity) if can_view_inventory else None

            for occ_date, (occ_start, occ_end) in occurrences.items():
                if not (month_start <= occ_date <= month_end):
                    continue
                date_key = occ_date.isoformat()
                unique_event_keys.add(('activity', str(activity.id)))

                if not can_view_details:
                    days_map.setdefault(date_key, []).append(
                        _build_restricted_calendar_event(
                            event_id=activity.id,
                            source='activity',
                            event_type=activity.name or 'Activity',
                            name=activity.name or '',
                            date_key=date_key,
                            min_date=min_date,
                            max_date=max_date,
                            is_multi_day=is_multi_day,
                            occ_start=occ_start,
                            occ_end=occ_end,
                            event_status=activity.status,
                            user_id=activity.user_id,
                            user_name=user_name,
                            created_at=activity.created_at,
                            inventory_data=act_inventory,
                            can_view_inventory=can_view_inventory,
                            can_update_inventory=False,
                        )
                    )
                    continue

                entry = {
                    'id': str(activity.id),
                    'source': 'activity',
                    'plan_id': None,
                    'activity_id': str(activity.id),
                    'title': event_title,
                    'type': activity.name or 'Activity',
                    'name': activity.name or '',
                    'date': date_key,
                    'plan_date': None,
                    'from_date': min_date.isoformat() if min_date else None,
                    'to_date': max_date.isoformat() if max_date else None,
                    'is_multi_day': is_multi_day,
                    'start_time': _format_time_value(occ_start),
                    'end_time': _format_time_value(occ_end),
                    'place': '',
                    'location_link': activity.location_link or '',
                    'description': activity.notes or '',
                    'status': activity.status,
                    'activity_status': activity.status,
                    'user': str(activity.user_id),
                    'user_name': user_name,
                    'students_expected': activity.students_expected,
                    'students_attended': activity.students_attended,
                    'standard': activity.standard,
                    'board': activity.board,
                    'medium': activity.medium,
                    'seminar_given_by': activity.seminar_given_by or '',
                    'seminar_reference_by': activity.seminar_reference_by or '',
                    'target_name': activity.target_name or '',
                    'can_view_details': True,
                    'can_view_inventory': True,
                    'can_update_inventory': False,
                    'created_at': activity.created_at.isoformat() if activity.created_at else None,
                }
                if act_inventory:
                    entry.update(act_inventory)
                days_map.setdefault(date_key, []).append(entry)

        sorted_dates = sorted(days_map.keys())
        calendar_list = []
        days_dict = {}

        for date_key in sorted_dates:
            events_for_day = sorted(days_map[date_key], key=_event_sort_key)
            day_entry = {
                'date': date_key,
                'event_count': len(events_for_day),
                'events': events_for_day,
            }
            calendar_list.append(day_entry)
            days_dict[date_key] = day_entry

        return Response({
            'year': year,
            'month': month,
            'month_name': py_calendar.month_name[month],
            'start_date': month_start.isoformat(),
            'end_date': month_end.isoformat(),
            'can_view_details': can_view_details,
            'can_view_inventory': can_view_inventory,
            'can_update_inventory': can_view_inventory,
            'total_events': len(unique_event_keys),
            'total_event_days': len(sorted_dates),
            'dates_with_events': sorted_dates,
            'calendar': calendar_list,
            'days': days_dict,
        })


class SalesEventsByDateView(APIView):
    """
    GET /api/v1/sales/calendar/<YYYY-MM-DD>/
    GET /api/v1/sales/calendar/day/?date=YYYY-MM-DD

    - For `super_admin`, `cmo`, and `branch_manager`: returns full detailed
      information for every scheduled event, seminar, exhibition, or sales
      activity occurring on the specified date.
    - For all other sales roles: returns `200 OK` with all scheduled events for
      that date (including events created by other salespersons) containing ONLY
      non-sensitive schedule fields (event name/type, timing, dates, status,
      creator name, and `can_view_details: false`).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, date_str=None):
        raw_date = (date_str or request.query_params.get('date') or 'today').strip()
        if raw_date.lower() == 'today':
            target_date = timezone.localdate()
        else:
            try:
                target_date = datetime.strptime(raw_date, '%Y-%m-%d').date()
            except ValueError:
                return Response(
                    {'detail': 'Invalid date format. Use YYYY-MM-DD or "today".'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        plans_qs, activities_qs, can_view_details, can_view_inventory, err = _get_scoped_sales_calendar_querysets(
            request, target_date, target_date
        )
        if err is not None:
            return err

        detailed_events = []

        for plan in plans_qs:
            occurrences, min_date, max_date = _get_plan_occurrences(plan)
            if target_date not in occurrences:
                continue

            occ_start, occ_end = occurrences[target_date]
            primary_activity = next(iter(plan.activities.all()), None)
            is_multi_day = bool(min_date and max_date and max_date > min_date)
            user_name = getattr(plan.user, 'name', '') or getattr(plan.user, 'email', '')
            plan_inventory = _serialize_plan_inventory_data(plan) if can_view_inventory else None

            if not can_view_details:
                detailed_events.append(
                    _build_restricted_calendar_event(
                        event_id=plan.id,
                        source='plan',
                        event_type=plan.type or '',
                        name=primary_activity.name if primary_activity else (plan.type or ''),
                        date_key=target_date.isoformat(),
                        min_date=min_date,
                        max_date=max_date,
                        is_multi_day=is_multi_day,
                        occ_start=occ_start,
                        occ_end=occ_end,
                        event_status=plan.status,
                        user_id=plan.user_id,
                        user_name=user_name,
                        created_at=plan.created_at,
                        selected_date=target_date.isoformat(),
                        inventory_data=plan_inventory,
                        can_view_inventory=can_view_inventory,
                        can_update_inventory=can_view_inventory,
                    )
                )
                continue

            serialized = SalesDailyPlanSerializer(plan, context={'request': request}).data
            serialized.update({
                'source': 'plan',
                'plan_id': str(plan.id),
                'title': _build_event_title(
                    plan.type,
                    primary_activity.name if primary_activity else '',
                    plan.place,
                ),
                'selected_date': target_date.isoformat(),
                'day_start_time': _format_time_value(occ_start),
                'day_end_time': _format_time_value(occ_end),
                'from_date': min_date.isoformat() if min_date else None,
                'to_date': max_date.isoformat() if max_date else None,
                'is_multi_day': is_multi_day,
                'user_email': getattr(plan.user, 'email', '') or '',
                'user_phone': getattr(plan.user, 'phone', '') or '',
                'seminar_details': _extract_seminar_details(primary_activity),
                'can_view_details': True,
                'can_view_inventory': True,
                'can_update_inventory': True,
            })
            if plan_inventory:
                serialized.update(plan_inventory)
            detailed_events.append(serialized)

        for activity in activities_qs:
            occurrences, min_date, max_date = _get_standalone_activity_occurrences(activity)
            if target_date not in occurrences:
                continue

            occ_start, occ_end = occurrences[target_date]
            is_multi_day = bool(min_date and max_date and max_date > min_date)
            user_name = getattr(activity.user, 'name', '') or getattr(activity.user, 'email', '')
            act_inventory = _serialize_activity_inventory_data(activity) if can_view_inventory else None

            if not can_view_details:
                detailed_events.append(
                    _build_restricted_calendar_event(
                        event_id=activity.id,
                        source='activity',
                        event_type=activity.name or 'Activity',
                        name=activity.name or '',
                        date_key=target_date.isoformat(),
                        min_date=min_date,
                        max_date=max_date,
                        is_multi_day=is_multi_day,
                        occ_start=occ_start,
                        occ_end=occ_end,
                        event_status=activity.status,
                        user_id=activity.user_id,
                        user_name=user_name,
                        created_at=activity.created_at,
                        selected_date=target_date.isoformat(),
                        inventory_data=act_inventory,
                        can_view_inventory=can_view_inventory,
                        can_update_inventory=False,
                    )
                )
                continue

            act_data = SalesDailyActivitySerializer(activity, context={'request': request}).data
            act_entry = {
                'id': str(activity.id),
                'source': 'activity',
                'plan_id': None,
                'activity_id': str(activity.id),
                'title': _build_event_title('', activity.name, ''),
                'type': activity.name or 'Activity',
                'plan_date': None,
                'date': activity.activity_date.isoformat() if activity.activity_date else None,
                'selected_date': target_date.isoformat(),
                'start_time': _format_time_value(occ_start),
                'end_time': _format_time_value(occ_end),
                'day_start_time': _format_time_value(occ_start),
                'day_end_time': _format_time_value(occ_end),
                'from_date': min_date.isoformat() if min_date else None,
                'to_date': max_date.isoformat() if max_date else None,
                'is_multi_day': is_multi_day,
                'place': '',
                'description': activity.notes or '',
                'status': activity.status,
                'self_vehicle': activity.self_vehicle,
                'user': str(activity.user_id),
                'user_name': act_data.get('user_name') or user_name,
                'user_email': getattr(activity.user, 'email', '') or '',
                'user_phone': getattr(activity.user, 'phone', '') or '',
                'seminar_details': _extract_seminar_details(activity),
                'activities': [act_data],
                'custom_reminders': [],
                'photos': act_data.get('photos', []),
                'attendance': act_data.get('attendance'),
                'is_checked_in': act_data.get('is_checked_in', False),
                'check_in_method': act_data.get('check_in_method'),
                'check_in_required': act_data.get('check_in_required', True),
                'can_view_details': True,
                'can_view_inventory': True,
                'can_update_inventory': False,
                'created_at': act_data.get('created_at'),
                'updated_at': act_data.get('updated_at'),
            }
            if act_inventory:
                act_entry.update(act_inventory)
            detailed_events.append(act_entry)

        detailed_events.sort(key=_event_sort_key)

        return Response({
            'date': target_date.isoformat(),
            'day_of_week': target_date.strftime('%A'),
            'can_view_details': can_view_details,
            'can_view_inventory': can_view_inventory,
            'can_update_inventory': can_view_inventory,
            'total_events': len(detailed_events),
            'events': detailed_events,
        })


class SalesPlanInventoryStatusView(APIView):
    """
    POST / PATCH /api/v1/sales/plans/<uuid:pk>/inventory-status/

    Allows Front Desk (and Super Admin / CMO / Branch Manager) to mark the
    inventory requested for a scheduled SalesDailyPlan as 'ready' or 'not_ready'.

    Request Body:
      - inventory_status (or status): 'ready' | 'not_ready'  (required)
      - notes (or inventory_notes): optional remarks
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def _handle_update(self, request, pk):
        user = request.user
        roles = _get_user_all_roles(user)
        is_superuser = bool(getattr(user, 'is_superuser', False))

        if not (is_superuser or bool(roles & SALES_CALENDAR_INVENTORY_ROLES)):
            return Response(
                {'detail': 'Permission denied. Only Front Desk or managers can update inventory readiness.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            plan = SalesDailyPlan.objects.select_related(
                'user', 'user__branch', 'inventory_updated_by'
            ).prefetch_related(
                'activities', 'activities__inventory_allocations__item__category'
            ).get(pk=pk)
        except SalesDailyPlan.DoesNotExist:
            return Response({'detail': 'Sales plan not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Organization scope check
        user_org = getattr(user, 'organization_id', None)
        plan_org = getattr(plan.user, 'organization_id', None)
        if user_org and plan_org and user_org != plan_org and not is_superuser:
            return Response({'detail': 'Sales plan not found.'}, status=status.HTTP_404_NOT_FOUND)

        if plan.status in ('cancelled', 'rejected'):
            return Response(
                {'detail': f'Cannot update inventory readiness for a {plan.status} plan.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        inv_data = _serialize_plan_inventory_data(plan)
        if not inv_data['has_inventory']:
            return Response(
                {'detail': 'This plan does not have any inventory items attached.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_status = (
            request.data.get('inventory_status')
            or request.data.get('status')
            or ''
        ).strip().lower()
        if raw_status not in ('ready', 'not_ready'):
            return Response(
                {'detail': "Invalid inventory_status. Must be 'ready' or 'not_ready'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        notes = request.data.get('notes')
        if notes is None:
            notes = request.data.get('inventory_notes', '')
        notes = str(notes or '').strip()

        plan.inventory_status = raw_status
        plan.inventory_notes = notes
        plan.inventory_updated_by = user
        plan.inventory_updated_at = timezone.now()
        plan.save(update_fields=[
            'inventory_status', 'inventory_notes',
            'inventory_updated_by', 'inventory_updated_at', 'updated_at',
        ])

        # Notify the salesperson who created the plan (in-app + WhatsApp)
        event_label = plan.type or 'Sales Event'
        date_str = plan.plan_date.strftime('%d %b %Y') if plan.plan_date else ''
        actor_name = getattr(user, 'name', None) or getattr(user, 'email', None) or 'Front Desk'
        status_label = 'Ready' if raw_status == 'ready' else 'Not Ready'
        items_summary = ', '.join(
            f"{i['item_name']} (x{i['quantity']})" for i in inv_data['inventory_items']
        )
        notes_line = f"\nNote: {notes}" if notes else ""

        if plan.user_id and plan.user_id != user.id:
            try:
                send_system_notification(
                    user_id=str(plan.user_id),
                    title=f"Event Inventory {status_label}: {event_label}",
                    body=(
                        f"{actor_name} marked inventory for {event_label} on {date_str} "
                        f"as {status_label}. Items: {items_summary}.{notes_line}"
                    ),
                    metadata={
                        'module': 'sales',
                        'type': f'sales_plan_inventory_{raw_status}',
                        'plan_id': str(plan.id),
                        'inventory_status': raw_status,
                        'plan_date': str(plan.plan_date),
                        'skip_whatsapp': True,
                    },
                    notification_type='inventory',
                )
            except Exception as exc:
                logger.error("Failed sending inventory readiness in-app notification for plan %s: %s", plan.id, exc)

            if getattr(plan.user, 'phone', None):
                try:
                    from chat.notifications import send_whatsapp_text
                    wa_body = (
                        f"Hello {getattr(plan.user, 'name', '') or 'Team'},\n\n"
                        f"Inventory update for your scheduled *{event_label}* ({date_str}):\n"
                        f"Status: *{status_label}* (updated by {actor_name})\n"
                        f"Items: {items_summary}{notes_line}"
                    )
                    send_whatsapp_text(to=plan.user.phone, body=wa_body, user_id=str(plan.user_id))
                except Exception as exc:
                    logger.error("Failed sending inventory readiness WhatsApp for plan %s: %s", plan.id, exc)

        updated_inv = _serialize_plan_inventory_data(plan)
        return Response({
            'success': True,
            'message': f'Inventory status marked as {status_label.lower()}.',
            'plan_id': str(plan.id),
            'plan_date': plan.plan_date.isoformat() if plan.plan_date else None,
            'type': plan.type or '',
            **updated_inv,
        }, status=status.HTTP_200_OK)

    def post(self, request, pk):
        return self._handle_update(request, pk)

    def patch(self, request, pk):
        return self._handle_update(request, pk)


# ═══════════════════════════════════════════════════════════════════════════════
# Lead Scholarship Criteria & Super Admin Approval Views
# ═══════════════════════════════════════════════════════════════════════════════

def _is_super_admin_user(user) -> bool:
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    role_checker = get_user_role(user)
    if role_checker and role_checker == 'super_admin':
        return True
    return getattr(user, 'role', None) == 'super_admin'


def _get_scholarship_queryset(request):
    qs = LeadScholarship.objects.select_related(
        'lead', 'lead__branch', 'lead__admission', 'requested_by', 'reviewed_by',
    ).all()
    user = request.user
    if not user or not user.is_authenticated:
        return qs.none()

    if not getattr(user, 'is_superuser', False):
        user_org = getattr(user, 'organization', None)
        if user_org is not None:
            qs = qs.filter(Q(lead__branch__organization=user_org) | Q(lead__branch__isnull=True))

    if _is_super_admin_user(user):
        return qs

    role_checker = get_user_role(user)
    if role_checker and (role_checker in FULL_LEAD_ACCESS_ROLES):
        branch_ids = get_user_branch_ids(user)
        if branch_ids is not None:
            qs = qs.filter(Q(lead__branch_id__in=branch_ids) | Q(lead__branch__isnull=True))
        return qs

    return qs.filter(
        Q(requested_by=user) | Q(lead__assigned_to=user) | Q(lead__counsellor=user)
    )


class ScholarshipCriteriaListView(APIView):
    """
    GET /api/v1/leads/scholarships/criteria/
    Returns the 5 predefined scholarship criteria choices for dropdowns.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        criteria = [
            {
                'value': key,
                'label': label,
                'requires_student_name': key == 'student_reference',
            }
            for key, label in SCHOLARSHIP_CRITERIA_CHOICES
        ]
        return Response(
            {
                'success': True,
                'max_selectable': 2,
                'data': criteria,
            },
            status=status.HTTP_200_OK,
        )


class LeadScholarshipListView(APIView):
    """
    GET /api/v1/leads/scholarships/
    Lists lead scholarship requests. Super Admin sees all organization requests;
    counsellors see requests they initiated or leads assigned to them.
    Supports query params: ?status=pending|approved|rejected, ?lead_id=<id>, ?search=<q>
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = _get_scholarship_queryset(request)

        status_filter = (request.GET.get('status') or '').strip().lower()
        if status_filter in ('pending', 'approved', 'rejected'):
            qs = qs.filter(status=status_filter)

        lead_id = request.GET.get('lead_id')
        if lead_id and str(lead_id).isdigit():
            qs = qs.filter(lead_id=int(lead_id))

        search = (request.GET.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(lead__first_name__icontains=search)
                | Q(lead__surname__icontains=search)
                | Q(lead__phone_student__icontains=search)
                | Q(student_reference_name__icontains=search)
                | Q(note__icontains=search)
                | Q(review_note__icontains=search)
            )

        summary = {
            'total': qs.count(),
            'pending': qs.filter(status='pending').count(),
            'approved': qs.filter(status='approved').count(),
            'rejected': qs.filter(status='rejected').count(),
        }

        serializer = LeadScholarshipSerializer(qs, many=True)
        return Response(
            {
                'success': True,
                'summary': summary,
                'data': serializer.data,
            },
            status=status.HTTP_200_OK,
        )


class LeadScholarshipDetailView(APIView):
    """
    GET /api/v1/leads/scholarships/<pk>/
    Retrieve a single lead scholarship request.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        scholarship = _get_scholarship_queryset(request).filter(pk=pk).first()
        if scholarship is None:
            return Response(
                {'success': False, 'message': 'Scholarship request not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(
            {
                'success': True,
                'data': LeadScholarshipSerializer(scholarship).data,
            },
            status=status.HTTP_200_OK,
        )


class LeadScholarshipApproveView(APIView):
    """
    POST / PATCH /api/v1/leads/scholarships/<pk>/approve/
    Super Admin approves a pending scholarship request (optionally adjusting
    criteria/amounts and adding a review_note) and automatically applies it
    to the lead, its admission, and any existing StudentFee.
    """
    permission_classes = [IsAuthenticated]

    def _approve(self, request, pk):
        if not _is_super_admin_user(request.user):
            return Response(
                {
                    'success': False,
                    'message': 'Permission denied. Only Super Admin can approve scholarship requests.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        scholarship = _get_scholarship_queryset(request).filter(pk=pk).first()
        if scholarship is None:
            return Response(
                {'success': False, 'message': 'Scholarship request not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if scholarship.status != 'pending':
            return Response(
                {
                    'success': False,
                    'message': f"Only pending scholarship requests can be approved. Current status: '{scholarship.status}'.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = LeadScholarshipApproveSerializer(
            data=request.data,
            context={'scholarship': scholarship},
        )
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if serializer.validated_data.get('has_adjustments'):
            scholarship.scholarship_1_criteria = serializer.validated_data['scholarship_1_criteria']
            scholarship.scholarship_1_amount = serializer.validated_data['scholarship_1_amount']
            scholarship.scholarship_2_criteria = serializer.validated_data['scholarship_2_criteria']
            scholarship.scholarship_2_amount = serializer.validated_data['scholarship_2_amount']
            scholarship.student_reference_name = serializer.validated_data.get('student_reference_name', '')

        scholarship.status = 'approved'
        scholarship.reviewed_by = request.user
        scholarship.reviewed_at = timezone.now()
        scholarship.review_note = serializer.validated_data.get('review_note', '') or ''
        scholarship.save()

        # Sync approved scholarship to linked Admission & StudentFee (if present)
        apply_approved_scholarship_to_admission_and_fees(scholarship, acting_user=request.user)

        # Mark approval notifications read & notify requesting counsellor
        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='scholarship',
                record_id=scholarship.id,
                user=request.user,
                is_final=True,
                action_status='approved',
            )
        except Exception as exc:
            logger.warning(f"Failed marking scholarship approval notification read: {exc}")

        if scholarship.requested_by_id and scholarship.requested_by_id != request.user.id:
            try:
                lead = scholarship.lead
                lead_name = f"{lead.first_name} {lead.surname or ''}".strip() or f"Lead #{lead.id}"
                send_system_notification(
                    user_id=str(scholarship.requested_by_id),
                    title=f"Scholarship Approved: {lead_name}",
                    body=(
                        f"Your scholarship request of ₹{scholarship.total_scholarship_amount} "
                        f"for {lead_name} has been approved by {request.user.name or 'Super Admin'}."
                    ),
                    metadata={
                        'type': 'scholarship_approved',
                        'scholarship_id': str(scholarship.id),
                        'lead_id': str(lead.id),
                        'total_scholarship_amount': str(scholarship.total_scholarship_amount),
                    },
                    notification_type='leads',
                )
            except Exception as notif_exc:
                logger.error(f"Failed notifying counsellor on scholarship approval {scholarship.id}: {notif_exc}")

        scholarship.refresh_from_db()
        return Response(
            {
                'success': True,
                'message': 'Scholarship approved and applied to the lead successfully.',
                'data': LeadScholarshipSerializer(scholarship).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, pk):
        return self._approve(request, pk)

    def patch(self, request, pk):
        return self._approve(request, pk)


class LeadScholarshipRejectView(APIView):
    """
    POST / PATCH /api/v1/leads/scholarships/<pk>/reject/
    Super Admin rejects a pending scholarship request with an optional review_note.
    """
    permission_classes = [IsAuthenticated]

    def _reject(self, request, pk):
        if not _is_super_admin_user(request.user):
            return Response(
                {
                    'success': False,
                    'message': 'Permission denied. Only Super Admin can reject scholarship requests.',
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        scholarship = _get_scholarship_queryset(request).filter(pk=pk).first()
        if scholarship is None:
            return Response(
                {'success': False, 'message': 'Scholarship request not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if scholarship.status != 'pending':
            return Response(
                {
                    'success': False,
                    'message': f"Only pending scholarship requests can be rejected. Current status: '{scholarship.status}'.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = LeadScholarshipRejectSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'errors': serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        scholarship.status = 'rejected'
        scholarship.reviewed_by = request.user
        scholarship.reviewed_at = timezone.now()
        scholarship.review_note = serializer.validated_data.get('review_note', '') or ''
        scholarship.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_note', 'updated_at'])

        try:
            from chat.notifications import mark_approval_notification_as_read
            mark_approval_notification_as_read(
                approval_type='scholarship',
                record_id=scholarship.id,
                user=request.user,
                is_final=True,
                action_status='rejected',
            )
        except Exception as exc:
            logger.warning(f"Failed marking scholarship rejection notification read: {exc}")

        if scholarship.requested_by_id and scholarship.requested_by_id != request.user.id:
            try:
                lead = scholarship.lead
                lead_name = f"{lead.first_name} {lead.surname or ''}".strip() or f"Lead #{lead.id}"
                reason_suffix = f" Reason: {scholarship.review_note}" if scholarship.review_note else ""
                send_system_notification(
                    user_id=str(scholarship.requested_by_id),
                    title=f"Scholarship Rejected: {lead_name}",
                    body=(
                        f"Your scholarship request of ₹{scholarship.total_scholarship_amount} "
                        f"for {lead_name} was rejected by {request.user.name or 'Super Admin'}.{reason_suffix}"
                    ),
                    metadata={
                        'type': 'scholarship_rejected',
                        'scholarship_id': str(scholarship.id),
                        'lead_id': str(lead.id),
                    },
                    notification_type='leads',
                )
            except Exception as notif_exc:
                logger.error(f"Failed notifying counsellor on scholarship rejection {scholarship.id}: {notif_exc}")

        return Response(
            {
                'success': True,
                'message': 'Scholarship request rejected.',
                'data': LeadScholarshipSerializer(scholarship).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, pk):
        return self._reject(request, pk)

    def patch(self, request, pk):
        return self._reject(request, pk)
