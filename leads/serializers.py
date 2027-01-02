# leads/serializers.py

from decimal import Decimal
from rest_framework import serializers
from .models import (Lead, LeadAssignmentLog, LeadTransferRequest, LeadFeedback, LeadScholarship, SalesDailyPlan, SalesDailyActivity, SalesActivityPhoto, OdometerReading, SalesPlanReminder, SalesDailyActivityTiming, SalesAttendanceApproval, FORM_TYPE_CHOICES, COURSE_TYPE_CHOICES, GROUP_MODULE_CHOICES,
                     ATTEMPT_TYPE_CHOICES, STAGE_CHOICES, QUALIFICATION_TYPE_CHOICES,
                     BOARD_TYPE_CHOICES, REFERENCE_TYPE_CHOICES, MEDIUM_TYPE_CHOICES,
                     SCHOLARSHIP_CRITERIA_CHOICES, SCHOLARSHIP_STATUS_CHOICES,)
from auth_user.models import User
from dateutil import parser
from django.utils import timezone

# ── Helpers ───────────────────────────────────────────────────────────────────

def validate_phone(value):
    digits = value.replace('+', '').replace(' ', '').replace('-', '')
    if not digits.isdigit():
        raise serializers.ValidationError("Phone number must contain only digits.")
    if not (10 <= len(digits) <= 15):
        raise serializers.ValidationError("Phone number must be between 10 and 15 digits.")
    return value


def validate_percentage(value):
    if value is not None and not (0 <= value <= 100):
        raise serializers.ValidationError("Percentage must be between 0 and 100.")
    return value


VALID_COMBINATIONS = {
    'cseet': {
        'group_module':  ['full'],
        'batch_attempt': ['june', 'oct', 'feb'],
    },
    'cs_executive': {
        'group_module':  ['both', 'module_1', 'module_2'],
        'batch_attempt': ['june', 'dec'],
    },
    'cs_professional': {
        'group_module':  ['both', 'module_1', 'module_2', 'module_3'],
        'batch_attempt': ['june', 'dec'],
    },
}

class FlexibleDateTimeField(serializers.DateTimeField):
    """
    Accepts multiple datetime formats automatically.
    """

    def to_internal_value(self, value):
        if value in (None, ''):
            return None

        try:
            # Unix timestamp support
            if isinstance(value, (int, float)):
                dt = timezone.datetime.fromtimestamp(value)

            elif str(value).isdigit():
                dt = timezone.datetime.fromtimestamp(int(value))

            else:
                dt = parser.parse(str(value))

            if timezone.is_naive(dt):
                dt = timezone.make_aware(
                    dt,
                    timezone.get_current_timezone()
                )

            return dt

        except Exception:
            raise serializers.ValidationError(
                "Invalid datetime format."
            )

class SalesDailyActivityTimingSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesDailyActivityTiming
        fields = ['id', 'date', 'start_time', 'end_time']
        read_only_fields = ['id']

class SalesActivityPhotoSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesActivityPhoto
        fields = [
            'id', 'activity', 'photo_type', 'name', 'photo',
            'latitude', 'longitude', 'odometer_kms', 'captured_at', 'created_at',
        ]
        read_only_fields = ['id', 'activity', 'created_at']

    def validate(self, attrs):
        photo_type = attrs.get('photo_type')
        odometer_kms = attrs.get('odometer_kms')
        if photo_type in {'start_odometer', 'end_odometer'} and odometer_kms is None:
            raise serializers.ValidationError({'odometer_kms': 'Required for odometer photos.'})
        if photo_type not in {'start_odometer', 'end_odometer'} and odometer_kms is not None:
            raise serializers.ValidationError({'odometer_kms': 'Only valid for odometer photos.'})
        return attrs

class OdometerReadingSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source='user.name', read_only=True)
    user_email = serializers.CharField(source='user.email', read_only=True)
    activity_date = serializers.DateField(source='activity.activity_date', read_only=True)
    event_name = serializers.SerializerMethodField()
    vehicle_type_display = serializers.CharField(source='get_vehicle_type_display', read_only=True)
    approved_by_name = serializers.CharField(source='approved_by.name', read_only=True, default=None)
    rejected_by_name = serializers.CharField(source='rejected_by.name', read_only=True, default=None)
    start_odometer_photo = serializers.SerializerMethodField()
    end_odometer_photo = serializers.SerializerMethodField()
    start_photo_coordinates = serializers.SerializerMethodField()
    end_photo_coordinates = serializers.SerializerMethodField()

    class Meta:
        model = OdometerReading
        fields = [
            'id', 'activity', 'activity_date', 'event_name', 'user', 'user_name', 'user_email',
            'vehicle_type', 'vehicle_type_display',
            'start_kms', 'end_kms', 'total_kms', 'expense_per_km', 'total_expense',
            'status', 'approved_by', 'approved_by_name', 'approved_at',
            'rejected_by', 'rejected_by_name', 'rejected_at', 'rejection_reason',
            'adjustment_reason',
            'payroll_run', 'payslip', 'is_paid',
            'start_odometer_photo', 'end_odometer_photo',
            'start_photo_coordinates', 'end_photo_coordinates',
            'created_at', 'updated_at'
        ]
        read_only_fields = fields

    def _get_photo_by_type(self, obj, photo_type):
        activity = getattr(obj, 'activity', None)
        if not activity:
            return None
        for photo in activity.photos.all():
            if photo.photo_type == photo_type:
                return photo
        return None

    def get_event_name(self, obj):
        activity = getattr(obj, 'activity', None)
        if not activity:
            return None
        if activity.name:
            return activity.name
        if activity.plan and activity.plan.type:
            return activity.plan.type
        return None

    def get_start_odometer_photo(self, obj):
        photo = self._get_photo_by_type(obj, 'start_odometer')
        if photo and photo.photo:
            request = self.context.get('request')
            return request.build_absolute_uri(photo.photo.url) if request else photo.photo.url
        return None

    def get_end_odometer_photo(self, obj):
        photo = self._get_photo_by_type(obj, 'end_odometer')
        if photo and photo.photo:
            request = self.context.get('request')
            return request.build_absolute_uri(photo.photo.url) if request else photo.photo.url
        return None

    def _get_photo_coordinates(self, obj, photo_type):
        photo = self._get_photo_by_type(obj, photo_type)
        if photo and photo.latitude is not None and photo.longitude is not None:
            return {
                'latitude': str(photo.latitude),
                'longitude': str(photo.longitude),
            }
        return None

    def get_start_photo_coordinates(self, obj):
        return self._get_photo_coordinates(obj, 'start_odometer')

    def get_end_photo_coordinates(self, obj):
        return self._get_photo_coordinates(obj, 'end_odometer')


class OdometerApproveSerializer(serializers.Serializer):
    expense_per_km = serializers.DecimalField(
        max_digits=8, decimal_places=2, min_value=Decimal('0.00'), required=False, allow_null=True,
        help_text="Optional reimbursement rate override per kilometer (defaults to vehicle_type rate: ₹5/km for bike, ₹12/km for car)."
    )
    total_kms = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True,
        help_text="Optional override for the total kilometers traveled (supports negative values)."
    )
    minus_kms = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True,
        help_text="Optional kilometers to deduct (minus km) from this reading."
    )
    adjustment_reason = serializers.CharField(
        required=False, allow_blank=True, default="",
        help_text="Reason for km adjustment (e.g. why minus kms were deducted)."
    )


class OdometerRejectSerializer(serializers.Serializer):
    rejection_reason = serializers.CharField(
        required=False, allow_blank=True, default="",
        help_text="Reason for rejecting the odometer reading."
    )


class MonthlyOdometerApproveSerializer(serializers.Serializer):
    """Serializer for approving ALL pending odometer readings for a user in a given month."""
    user_id = serializers.UUIDField(required=True, help_text="UUID of the sales user")
    month = serializers.IntegerField(min_value=1, max_value=12, required=True)
    year = serializers.IntegerField(min_value=2020, max_value=2100, required=True)
    expense_per_km = serializers.DecimalField(
        max_digits=8, decimal_places=2, min_value=Decimal('0.00'), required=False, allow_null=True,
        help_text="Optional reimbursement rate override per kilometer for ALL daily readings in the month (defaults to vehicle_type rate)."
    )
    total_kms = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True,
        help_text="Optional override for the total kilometers traveled for daily readings in the month."
    )
    minus_kms = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True,
        help_text="Optional kilometers to deduct (minus km) across pending readings in the month."
    )
    adjustment_reason = serializers.CharField(
        required=False, allow_blank=True, default="",
        help_text="Reason for km adjustment (e.g. why minus kms were deducted)."
    )


class MonthlyOdometerRejectSerializer(serializers.Serializer):
    """Serializer for rejecting ALL pending odometer readings for a user in a given month."""
    user_id = serializers.UUIDField(required=True, help_text="UUID of the sales user")
    month = serializers.IntegerField(min_value=1, max_value=12, required=True)
    year = serializers.IntegerField(min_value=2020, max_value=2100, required=True)
    rejection_reason = serializers.CharField(
        required=False, allow_blank=True, default="",
        help_text="Reason for rejecting the monthly odometer claim."
    )


class SalesAttendanceApprovalSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source='user.name', read_only=True)
    user_email = serializers.CharField(source='user.email', read_only=True)
    user_phone = serializers.CharField(source='user.phone', read_only=True)
    cmo_approved_by_name = serializers.CharField(source='cmo_approved_by.name', read_only=True)
    approved_by_name = serializers.CharField(source='approved_by.name', read_only=True)
    rejected_by_name = serializers.CharField(source='rejected_by.name', read_only=True)
    approval_type_display = serializers.CharField(source='get_approval_type_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    photo_url = serializers.SerializerMethodField()

    class Meta:
        model = SalesAttendanceApproval
        fields = [
            'id', 'user', 'user_name', 'user_email', 'user_phone',
            'activity', 'photo', 'photo_url',
            'approval_type', 'approval_type_display',
            'date', 'captured_at', 'latitude', 'longitude',
            'status', 'status_display',
            'cmo_approved_by', 'cmo_approved_by_name', 'cmo_approved_at',
            'approved_by', 'approved_by_name', 'approved_at',
            'rejected_by', 'rejected_by_name', 'rejected_at', 'rejection_reason',
            'attendance_record',
            'created_at', 'updated_at',
        ]
        read_only_fields = fields

    def get_photo_url(self, obj):
        if obj.photo and getattr(obj.photo, 'photo', None):
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.photo.photo.url)
            return getattr(obj.photo.photo, 'url', None)
        return None


class SalesDailyActivitySerializer(serializers.ModelSerializer):
    photos = serializers.SerializerMethodField()
    user_name = serializers.CharField(source='user.name', read_only=True)
    odometer_reading = OdometerReadingSerializer(read_only=True)
    timings = SalesDailyActivityTimingSerializer(many=True, required=False)
    event_photo_slots = serializers.SerializerMethodField()
    inventory_items = serializers.ListField(
        child=serializers.DictField(),
        write_only=True,
        required=False,
        help_text="List of items to allocate: [{'item_id': '<uuid>', 'quantity': 1}]"
    )
    allocations = serializers.SerializerMethodField()
    violations = serializers.SerializerMethodField()
    attendance = serializers.SerializerMethodField()
    attendance_approvals = serializers.SerializerMethodField()
    is_checked_in = serializers.SerializerMethodField()
    check_in_method = serializers.SerializerMethodField()
    check_in_required = serializers.SerializerMethodField()

    class Meta:
        model = SalesDailyActivity
        fields = [
            'id', 'name', 'user', 'user_name', 'plan',
            'activity_date', 'status', 'notes', 'students_expected', 'students_attended',
            'standard', 'board', 'medium',
            'seminar_reference_by', 'seminar_given_by',
            'target_name', 'target_number',
            'location_link', 'from_date', 'to_date',
            'self_vehicle',
            'photos', 'odometer_reading', 'timings', 'event_photo_slots', 'inventory_items', 'allocations', 'violations', 'attendance', 'attendance_approvals', 'is_checked_in', 'check_in_method', 'check_in_required',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'user', 'user_name', 'photos', 'odometer_reading', 'event_photo_slots', 'violations', 'attendance', 'attendance_approvals', 'is_checked_in', 'check_in_method', 'check_in_required', 'created_at', 'updated_at']

    def get_photos(self, obj):
        photos_qs = obj.photos.all().order_by('-captured_at', '-created_at').distinct()
        serializer = SalesActivityPhotoSerializer(photos_qs, many=True, context=self.context)
        seen = set()
        unique_photos = []
        for item in serializer.data:
            key = item.get('id') or item.get('photo')
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            unique_photos.append(item)
        return unique_photos

    def get_attendance_approvals(self, obj):
        approvals = obj.attendance_approvals.all()
        return SalesAttendanceApprovalSerializer(approvals, many=True, context=self.context).data


    def get_is_checked_in(self, obj):
        from attendance.models import EmployeeAttendanceRecord
        date = obj.activity_date or timezone.localdate()
        return EmployeeAttendanceRecord.objects.filter(
            user=obj.user,
            date=date,
            checked_in_at__isnull=False,
        ).exists()

    def get_check_in_method(self, obj):
        from attendance.models import EmployeeAttendanceRecord
        date = obj.activity_date or timezone.localdate()
        record = EmployeeAttendanceRecord.objects.filter(
            user=obj.user,
            date=date,
            checked_in_at__isnull=False,
        ).order_by('-checked_in_at').first()
        return record.check_in_method if record else None

    def get_check_in_required(self, obj):
        return not self.get_is_checked_in(obj)

    def get_attendance(self, obj):
        from attendance.models import EmployeeAttendanceRecord
        date = obj.activity_date or timezone.localdate()
        record = EmployeeAttendanceRecord.objects.filter(
            user=obj.user,
            date=date,
        ).order_by('-checked_in_at').first()
        if not record:
            return None
        return {
            'record_id': str(record.id),
            'status': record.status,
            'status_display': record.get_status_display(),
            'checked_in_at': record.checked_in_at.isoformat() if record.checked_in_at else None,
            'checked_out_at': record.checked_out_at.isoformat() if record.checked_out_at else None,
            'check_in_method': record.check_in_method,
            'check_in_method_display': record.get_check_in_method_display() if record.check_in_method else None,
            'check_out_method': record.check_out_method,
            'check_out_method_display': record.get_check_out_method_display() if record.check_out_method else None,
        }

    def get_allocations(self, obj):
        from inventory.serializers import ItemAllocationSerializer
        return ItemAllocationSerializer(obj.inventory_allocations.all(), many=True).data

    def get_violations(self, obj):
        from datetime import datetime, timedelta, time
        from django.utils import timezone
        
        violations = []
        
        last_date = None
        end_time = None
        
        if obj.plan:
            last_timing = obj.timings.order_by('-date').first()
            if last_timing:
                last_date = last_timing.date
                end_time = last_timing.end_time
            else:
                last_date = obj.to_date or obj.activity_date or obj.plan.plan_date
                end_time = obj.plan.end_time
        elif obj.name == "Daily Field Operations":
            last_date = obj.activity_date
            end_time = time(23, 59, 59)
            
        if not (last_date and end_time):
            return violations
            
        end_datetime = datetime.combine(last_date, end_time)
        if timezone.is_naive(end_datetime):
            end_datetime = timezone.make_aware(end_datetime)
            
        grace_period_end = end_datetime + timedelta(minutes=30)
        
        if timezone.now() > grace_period_end:
            photos = list(obj.photos.all())
            photo_types = [p.photo_type for p in photos]
            
            if obj.name == "Daily Field Operations":
                start_selfie_photo = next((p for p in photos if p.photo_type == 'start_selfie'), None)
                from attendance.models import EmployeeAttendanceRecord
                attendance_rec = EmployeeAttendanceRecord.objects.filter(
                    user=obj.user,
                    date=last_date,
                    checked_in_at__isnull=False,
                ).order_by('-checked_in_at').first()

                if start_selfie_photo:
                    # If they checked in via QR, attendance record's checked_in_at will be BEFORE the selfie capture time
                    is_qr_checkin = (attendance_rec and attendance_rec.check_in_method == 'qr' and attendance_rec.checked_in_at < start_selfie_photo.captured_at)
                    if not is_qr_checkin:
                        violations.append({'type': 'sales_check_in_selfie', 'description': 'Checked in with start selfie instead of QR code.'})
                else:
                    # Only flag missing start selfie if employee has not checked in at all
                    if not (attendance_rec and attendance_rec.checked_in_at):
                        violations.append({'type': 'sales_missing_photo', 'description': 'Missing start_selfie photo.'})
                    
                if 'end_selfie' not in photo_types:
                    violations.append({'type': 'sales_missing_photo', 'description': 'Missing end_selfie photo (did not check out).'})
            elif obj.plan:
                slots_by_date = self.get_event_photo_slots(obj)
                for day_slots in slots_by_date:
                    for slot in day_slots["slots"]:
                        if not slot["is_filled"]:
                            violations.append({'type': 'sales_missing_photo', 'description': f'Missing {slot["type"]} photo for slot {slot["slot"]} on {day_slots["date"]}.'})
                    
        return violations

    def create(self, validated_data):
        inventory_items_data = validated_data.pop('inventory_items', [])
        activity = super().create(validated_data)
        self._handle_inventory_allocations(activity, inventory_items_data)
        return activity
        
    def update(self, instance, validated_data):
        inventory_items_data = validated_data.pop('inventory_items', None)
        activity = super().update(instance, validated_data)
        if inventory_items_data is not None:
            self._handle_inventory_allocations(activity, inventory_items_data)
        return activity
        
    def _handle_inventory_allocations(self, activity, inventory_items_data):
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
            except Item.DoesNotExist:
                pass
            except Exception as e:
                raise ValidationError({"inventory_items": str(e)})

    def get_event_photo_slots(self, obj):
        from datetime import datetime
        from django.utils import timezone
        
        from datetime import timedelta
        
        start_date = obj.from_date or obj.activity_date or timezone.localdate()
        end_date = obj.to_date or obj.activity_date or timezone.localdate()
        
        if isinstance(start_date, str):
            start_date = datetime.strptime(start_date, '%Y-%m-%d').date()
        if isinstance(end_date, str):
            end_date = datetime.strptime(end_date, '%Y-%m-%d').date()
            
        if end_date < start_date:
            end_date = start_date
            
        num_days = (end_date - start_date).days + 1
        
        all_photos = list(obj.photos.all())
        exhibition_photos = sorted([p for p in all_photos if p.photo_type == 'exhibition'], key=lambda x: x.captured_at)
        
        all_slots_by_date = []
        request = self.context.get('request')
        
        for d in range(num_days):
            current_date = start_date + timedelta(days=d)
            
            duration_hours = 0
            start_dt = None
            end_dt = None
            
            timing = obj.timings.filter(date=current_date).first()
            if timing and timing.start_time and timing.end_time:
                start_dt = datetime.combine(current_date, timing.start_time)
                end_dt = datetime.combine(current_date, timing.end_time)
                duration_hours = (end_dt - start_dt).total_seconds() / 3600
            elif obj.plan and hasattr(obj.plan, 'start_time') and obj.plan.start_time and obj.plan.end_time:
                start_dt = datetime.combine(current_date, obj.plan.start_time)
                end_dt = datetime.combine(current_date, obj.plan.end_time)
                duration_hours = (end_dt - start_dt).total_seconds() / 3600
                
            total_slots = max(2, int(duration_hours)) if duration_hours > 0 else 8
            
            start_selfie = next((p for p in all_photos if p.photo_type == 'event_start_selfie' and timezone.localtime(p.captured_at).date() == current_date), None)
            end_selfie = next((p for p in all_photos if p.photo_type == 'event_end_selfie' and timezone.localtime(p.captured_at).date() == current_date), None)
            
            slots = []
            for i in range(total_slots):
                if i == 0:
                    slot_type = "event_start_selfie"
                    photo = start_selfie
                elif i == total_slots - 1 and total_slots > 1:
                    slot_type = "event_end_selfie"
                    photo = end_selfie
                else:
                    slot_type = "exhibition"
                    date_exhibition_photos = [p for p in exhibition_photos if timezone.localtime(p.captured_at).date() == current_date]
                    if date_exhibition_photos:
                        photo = date_exhibition_photos[0]
                        exhibition_photos.remove(photo)
                    else:
                        photo = None
                    
                slot_timing_str = None
                if start_dt and end_dt:
                    if i == total_slots - 1 and total_slots > 1:
                        slot_end = end_dt
                        slot_start = max(start_dt, end_dt - timedelta(hours=1))
                    else:
                        slot_start = start_dt + timedelta(hours=i)
                        slot_end = min(slot_start + timedelta(hours=1), end_dt)
                        
                    slot_timing_str = f"{slot_start.strftime('%I:%M %p').lstrip('0')} to {slot_end.strftime('%I:%M %p').lstrip('0')}"
                    
                slot_data = {
                    "slot": i + 1,
                    "type": slot_type,
                    "photo_id": photo.id if photo else None,
                    "photo_url": None,
                    "is_filled": bool(photo),
                    "timing": slot_timing_str
                }
                if photo and photo.photo:
                    slot_data['photo_url'] = request.build_absolute_uri(photo.photo.url) if request else photo.photo.url
                slots.append(slot_data)
                
            all_slots_by_date.append({
                "date": current_date.strftime("%Y-%m-%d"),
                "slots": slots
            })
            
        return all_slots_by_date


class SalesPlanReminderSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesPlanReminder
        fields = ['id', 'reminder_time', 'purpose', 'is_sent']
        read_only_fields = ['id', 'is_sent']


class SalesDailyPlanSerializer(serializers.ModelSerializer):
    """
    Parent serializer — daily plan / scheduled event.
    Activities for the day are nested inside.
    Validates that new/updated events do not time-conflict with existing events
    for the same user on the same date.
    """
    user_name = serializers.CharField(source='user.name', read_only=True)
    inventory_updated_by_name = serializers.CharField(source='inventory_updated_by.name', read_only=True, default='')
    activities = SalesDailyActivitySerializer(many=True, read_only=True)
    date = serializers.DateField(source='plan_date', required=False)
    photos = serializers.SerializerMethodField()
    attendance = serializers.SerializerMethodField()
    is_checked_in = serializers.SerializerMethodField()
    check_in_method = serializers.SerializerMethodField()
    check_in_required = serializers.SerializerMethodField()
    custom_reminders = SalesPlanReminderSerializer(many=True, required=False)

    class Meta:
        model = SalesDailyPlan
        fields = [
            'id', 'user', 'user_name', 'plan_date', 'date', 'type',
            'start_time', 'end_time', 'place', 'description', 'status', 'self_vehicle',
            'contact_approval_status', 'contact_responded_at', 'contact_rejection_reason',
            'contact_reminder_3d_sent', 'contact_reminder_2d_sent', 'contact_reminder_1d_sent',
            'contact_confirmed_reminder_7d_sent', 'contact_confirmed_reminder_3d_sent',
            'contact_1d_reconfirm_sent', 'contact_1d_reconfirm_status', 'contact_1d_responded_at',
            'inventory_status', 'inventory_notes', 'inventory_updated_by',
            'inventory_updated_by_name', 'inventory_updated_at',
            'inventory_24h_reminder_sent', 'inventory_24h_reminder_sent_at',
            'photos', 'attendance', 'is_checked_in', 'check_in_method', 'check_in_required',
            'reminder_two_days_before_sent',
            'reminder_one_day_before_sent', 'reminder_day_of_event_sent',
            'activities', 'custom_reminders', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'id', 'user', 'user_name', 'contact_approval_status', 'contact_responded_at',
            'contact_rejection_reason',
            'contact_reminder_3d_sent', 'contact_reminder_2d_sent', 'contact_reminder_1d_sent',
            'contact_confirmed_reminder_7d_sent', 'contact_confirmed_reminder_3d_sent',
            'contact_1d_reconfirm_sent', 'contact_1d_reconfirm_status', 'contact_1d_responded_at',
            'inventory_status', 'inventory_notes', 'inventory_updated_by',
            'inventory_updated_by_name', 'inventory_updated_at',
            'inventory_24h_reminder_sent', 'inventory_24h_reminder_sent_at',
            'photos', 'attendance', 'is_checked_in', 'check_in_method', 'check_in_required', 'activities',
            'reminder_two_days_before_sent',
            'reminder_one_day_before_sent', 'reminder_day_of_event_sent',
            'created_at', 'updated_at'
        ]

    def get_attendance(self, obj):
        from attendance.models import EmployeeAttendanceRecord
        date = obj.plan_date or timezone.localdate()
        record = EmployeeAttendanceRecord.objects.filter(
            user=obj.user,
            date=date,
        ).order_by('-checked_in_at').first()
        if not record:
            return None
        return {
            'record_id': str(record.id),
            'status': record.status,
            'status_display': record.get_status_display(),
            'checked_in_at': record.checked_in_at.isoformat() if record.checked_in_at else None,
            'checked_out_at': record.checked_out_at.isoformat() if record.checked_out_at else None,
            'check_in_method': record.check_in_method,
            'check_in_method_display': record.get_check_in_method_display() if record.check_in_method else None,
            'check_out_method': record.check_out_method,
            'check_out_method_display': record.get_check_out_method_display() if record.check_out_method else None,
        }

    def get_is_checked_in(self, obj):
        from attendance.models import EmployeeAttendanceRecord
        date = obj.plan_date or timezone.localdate()
        return EmployeeAttendanceRecord.objects.filter(
            user=obj.user,
            date=date,
            checked_in_at__isnull=False,
        ).exists()

    def get_check_in_method(self, obj):
        from attendance.models import EmployeeAttendanceRecord
        date = obj.plan_date or timezone.localdate()
        record = EmployeeAttendanceRecord.objects.filter(
            user=obj.user,
            date=date,
            checked_in_at__isnull=False,
        ).order_by('-checked_in_at').first()
        return record.check_in_method if record else None

    def get_check_in_required(self, obj):
        return not self.get_is_checked_in(obj)

    def get_photos(self, obj):
        try:
            activities = SalesDailyActivity.objects.filter(
                user=obj.user,
                activity_date=obj.plan_date,
                name="Daily Field Operations"
            )
            photos = SalesActivityPhoto.objects.filter(
                activity__in=activities,
                photo_type__in=['start_selfie', 'end_selfie']
            ).order_by('-captured_at', '-created_at').distinct()
            serializer = SalesActivityPhotoSerializer(photos, many=True, context=self.context)
            seen = set()
            unique_photos = []
            for item in serializer.data:
                key = item.get('id') or item.get('photo')
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                unique_photos.append(item)
            return unique_photos
        except Exception:
            return []

    def to_internal_value(self, data):
        mutable_data = data.copy() if hasattr(data, 'copy') else dict(data)
        if 'date' in mutable_data and 'plan_date' not in mutable_data:
            mutable_data['plan_date'] = mutable_data['date']
        return super().to_internal_value(mutable_data)

    def create(self, validated_data):
        reminders_data = validated_data.pop('custom_reminders', [])
        plan = super().create(validated_data)
        
        # Auto-create the linked SalesDailyActivity container with nested/initial attributes if provided
        initial = getattr(self, 'initial_data', {}) if hasattr(self, 'initial_data') and isinstance(self.initial_data, dict) else {}
        raw_acts = initial.get('activities')
        act_data = {}
        if isinstance(raw_acts, list) and raw_acts and isinstance(raw_acts[0], dict):
            act_data = raw_acts[0]
        elif isinstance(raw_acts, dict):
            act_data = raw_acts

        act_kwargs = {
            'user': plan.user,
            'plan': plan,
            'activity_date': plan.plan_date,
            'status': act_data.get('status') or ('cancelled' if plan.status == 'cancelled' else 'pending'),
            'name': act_data.get('name') or act_data.get('activity_name') or (plan.type if plan.type else 'Sales Activity'),
        }
        for field in ['standard', 'board', 'medium', 'seminar_reference_by', 'seminar_given_by', 'target_name', 'target_number', 'location_link']:
            val = act_data.get(field) if field in act_data else initial.get(field)
            if val is not None and val not in ('null', 'undefined'):
                act_kwargs[field] = val
        for num_field in ['students_expected', 'students_attended']:
            val = act_data.get(num_field) if num_field in act_data else initial.get(num_field)
            if val not in ('', None, 'null', 'undefined'):
                act_kwargs[num_field] = val
        for date_field in ['from_date', 'to_date']:
            val = act_data.get(date_field) if date_field in act_data else initial.get(date_field)
            if val not in ('', None, 'null', 'undefined'):
                act_kwargs[date_field] = val
        if 'self_vehicle' in act_data or 'self_vehicle' in initial:
            v = act_data.get('self_vehicle') if 'self_vehicle' in act_data else initial.get('self_vehicle')
            if isinstance(v, str): v = v.lower() in ('true', 'yes', '1')
            act_kwargs['self_vehicle'] = bool(v)

        SalesDailyActivity.objects.create(**act_kwargs)
        
        for reminder_data in reminders_data:
            SalesPlanReminder.objects.create(
                plan=plan, 
                reminder_time=reminder_data['reminder_time'],
                purpose=reminder_data.get('purpose', '')
            )
        return plan

    def update(self, instance, validated_data):
        reminders_data = validated_data.pop('custom_reminders', None)
        
        old_date = instance.plan_date
        plan = super().update(instance, validated_data)
        
        # Cascade plan status updates (e.g. cancellation)
        if 'status' in validated_data and validated_data['status'] == 'cancelled':
            plan.activities.exclude(status='cancelled').update(status='cancelled')

        # Sync updates to linked pending activities
        if old_date != plan.plan_date or 'type' in validated_data:
            pending_activities = plan.activities.filter(status='pending')
            for act in pending_activities:
                if old_date != plan.plan_date:
                    act.activity_date = plan.plan_date
                if 'type' in validated_data:
                    act.name = plan.type if plan.type else 'Sales Activity'
                act.save(update_fields=['activity_date', 'name'])
                
        if reminders_data is not None:
            # Delete existing unsent reminders and recreate them
            instance.custom_reminders.filter(is_sent=False).delete()
            for reminder_data in reminders_data:
                SalesPlanReminder.objects.create(
                    plan=plan, 
                    reminder_time=reminder_data['reminder_time'],
                    purpose=reminder_data.get('purpose', '')
                )
                
        return plan

    def validate(self, attrs):
        """
        Run model-level time-conflict validation via model.clean().
        Builds a temporary (unsaved) model instance populated with the
        validated data merged over any existing instance fields.
        """
        from django.core.exceptions import ValidationError as DjangoValidationError

        instance = self.instance  # None on create, existing plan on update
        request = self.context.get('request')

        # Build a scratch instance to run clean() against
        if instance:
            # Merge incoming attrs over existing fields
            user = instance.user
            plan_date = attrs.get('plan_date', instance.plan_date)
            start_time = attrs.get('start_time', instance.start_time)
            end_time = attrs.get('end_time', instance.end_time)
            plan_status = attrs.get('status', instance.status)
            scratch_pk = instance.pk
        else:
            user = request.user if request else getattr(instance, 'user', None)
            plan_date = attrs.get('plan_date') or timezone.localdate()
            start_time = attrs.get('start_time')
            end_time = attrs.get('end_time')
            plan_status = attrs.get('status', 'scheduled')
            scratch_pk = None

        scratch = SalesDailyPlan(
            pk=scratch_pk,
            user=user,
            plan_date=plan_date,
            start_time=start_time,
            end_time=end_time,
            status=plan_status,
        )
        try:
            scratch.clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'non_field_errors': exc.messages})

        return attrs


# ── Contact Serializer ────────────────────────────────────────────────────────

class ContactSerializer(serializers.Serializer):
    branch        = serializers.UUIDField(required=False, allow_null=True)
    form_type     = serializers.ChoiceField(choices=FORM_TYPE_CHOICES)
    first_name    = serializers.CharField(max_length=100)
    email         = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    phone_student = serializers.CharField(max_length=15)
    course        = serializers.ChoiceField(choices=COURSE_TYPE_CHOICES)
    consent       = serializers.BooleanField()

    # ── Manual assignment (optional at creation; only honoured for authenticated users) ─
    assigned_to   = serializers.UUIDField(
        required=False, allow_null=True,
        help_text="UUID of the User (Counsellor/Sales Executive) to assign this lead to."
    )

    # ── Incentive Source, School & Staff Attribution ──────────────────────────
    incentive_source = serializers.UUIDField(
        required=False, allow_null=True,
        help_text="UUID of the configured IncentiveSource selected from dropdown."
    )
    school = serializers.UUIDField(
        required=False, allow_null=True,
        help_text="UUID of the School selected from dropdown (when source requires school)."
    )
    school_name_manual = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default='',
        help_text="Manual school name when the school is not in the dropdown list."
    )
    tele_caller  = serializers.UUIDField(required=False, allow_null=True)
    counsellor   = serializers.UUIDField(required=False, allow_null=True)
    sales_person = serializers.UUIDField(required=False, allow_null=True)
    front_desk   = serializers.UUIDField(required=False, allow_null=True)
    role_attributions = serializers.DictField(
        child=serializers.UUIDField(),
        required=False,
        default=dict,
        help_text="Optional dynamic mapping of {role_code: user_uuid} for any staff role.",
    )

    def validate_role_attributions(self, value):
        if not value:
            return {}
        return {str(k).strip().lower(): str(v) for k, v in value.items() if v}

    def _resolve_user_uuid(self, value, field_name):
        if value is None:
            return None
        try:
            return User.objects.get(id=value)
        except User.DoesNotExist:
            raise serializers.ValidationError(f"User not found for {field_name}.")

    def validate_incentive_source(self, value):
        if value is None:
            return None
        from incentives.models import IncentiveSource
        try:
            return IncentiveSource.objects.get(id=value, is_active=True)
        except IncentiveSource.DoesNotExist:
            raise serializers.ValidationError("Active incentive source not found.")

    def validate_school(self, value):
        if value is None:
            return None
        from incentives.models import School
        try:
            return School.objects.get(id=value, is_active=True)
        except School.DoesNotExist:
            raise serializers.ValidationError("Active school not found.")

    def validate_tele_caller(self, value):
        return self._resolve_user_uuid(value, 'tele_caller')

    def validate_counsellor(self, value):
        return self._resolve_user_uuid(value, 'counsellor')

    def validate_sales_person(self, value):
        return self._resolve_user_uuid(value, 'sales_person')

    def validate_front_desk(self, value):
        return self._resolve_user_uuid(value, 'front_desk')

    def validate(self, data):
        source = data.get('incentive_source')
        school = data.get('school')
        school_name_manual = (data.get('school_name_manual') or '').strip()
        if source and source.requires_school:
            if not school and not school_name_manual:
                if source.school:
                    data['school'] = source.school
                else:
                    raise serializers.ValidationError({
                        'school': 'This source requires a school. Select a school from the dropdown or enter school_name_manual.'
                    })
        data['school_name_manual'] = school_name_manual
        return data

    def to_internal_value(self, data):
        mutable = data.dict() if hasattr(data, 'dict') else dict(data)
        raw_branch = mutable.get('branch')
        if raw_branch in (None, '', 'null', 'undefined') and 'branch_id' in mutable:
            raw_branch = mutable.get('branch_id')
        if isinstance(raw_branch, dict):
            raw_branch = raw_branch.get('id')
        if raw_branch in ('', 'null', 'undefined'):
            mutable['branch'] = None
        elif raw_branch is not None:
            mutable['branch'] = raw_branch
        mutable.pop('branch_id', None)
        return super().to_internal_value(mutable)

    def validate_branch(self, value):
        if value:
            from branch.models import Branch
            try:
                return Branch.objects.get(id=value, is_deleted=False)
            except Branch.DoesNotExist:
                raise serializers.ValidationError("Branch not found.")
        return value

    def validate_assigned_to(self, value):
        """Resolve UUID → User instance, or return None."""
        if value is None:
            return None
        try:
            return User.objects.get(id=value)
        except User.DoesNotExist:
            raise serializers.ValidationError("User not found for the given assigned_to UUID.")

    def validate_phone_student(self, value):
        return validate_phone(value)

    def validate_consent(self, value):
        if not value:
            raise serializers.ValidationError("You must agree to the consent to proceed.")
        return value


# ── Inquiry Serializer ────────────────────────────────────────────────────────

class InquirySerializer(ContactSerializer):

    email = serializers.EmailField(required=False, allow_blank=True)

    group_module  = serializers.ChoiceField(choices=GROUP_MODULE_CHOICES)
    batch_attempt = serializers.ChoiceField(choices=ATTEMPT_TYPE_CHOICES)

    surname      = serializers.CharField(max_length=100)
    father_name  = serializers.CharField(max_length=100)
    street       = serializers.CharField()
    apartment    = serializers.CharField(max_length=100, required=False, allow_blank=True)
    city         = serializers.CharField(max_length=100)
    state        = serializers.CharField(max_length=100)
    phone_father = serializers.CharField(max_length=15)
    qualification = serializers.ChoiceField(
        choices=QUALIFICATION_TYPE_CHOICES,
        required=False,
        allow_blank=True,
    )
    reference    = serializers.ChoiceField(choices=REFERENCE_TYPE_CHOICES)
    location     = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    inquiry_date = serializers.DateField()
    reference_name = serializers.CharField(max_length=100,required=False,allow_blank=True)

    tenth_medium     = serializers.ChoiceField(choices=MEDIUM_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    tenth_board      = serializers.ChoiceField(choices=BOARD_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    tenth_school     = serializers.CharField(max_length=200)
    tenth_coaching   = serializers.CharField(max_length=200, required=False, allow_blank=True)
    tenth_percentage = serializers.DecimalField(max_digits=5, decimal_places=2)
    tenth_percentile = serializers.DecimalField(max_digits=5, decimal_places=2)

    twelfth_medium     = serializers.ChoiceField(choices=MEDIUM_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    twelfth_board      = serializers.ChoiceField(choices=BOARD_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    twelfth_school     = serializers.CharField(max_length=200, required=False, allow_blank=True)
    twelfth_coaching   = serializers.CharField(max_length=200, required=False, allow_blank=True)
    twelfth_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True)
    twelfth_percentile = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True)

    grad_university = serializers.CharField(max_length=200, required=False, allow_blank=True)
    grad_college    = serializers.CharField(max_length=200, required=False, allow_blank=True)
    grad_last_sem   = serializers.CharField(max_length=200, required=False, allow_blank=True)

    def validate_phone_father(self, value):
        return validate_phone(value)

    def validate_tenth_percentage(self, value):
        return validate_percentage(value)

    def validate_twelfth_percentage(self, value):
        return validate_percentage(value)

    def validate(self, data):
        data = super().validate(data)
        course        = data.get('course')
        group_module  = data.get('group_module')
        batch_attempt = data.get('batch_attempt')
        qualification = data.get('qualification')

        if course in VALID_COMBINATIONS:
            valid = VALID_COMBINATIONS[course]
            if group_module not in valid['group_module']:
                raise serializers.ValidationError({
                    'group_module': (
                        f"'{group_module}' is not valid for {course}. "
                        f"Valid options: {valid['group_module']}"
                    )
                })
            if batch_attempt not in valid['batch_attempt']:
                raise serializers.ValidationError({
                    'batch_attempt': (
                        f"'{batch_attempt}' is not valid for {course}. "
                        f"Valid options: {valid['batch_attempt']}"
                    )
                })


        if not qualification or qualification == 'appearing_12':
            return data

        errors = {}
        TWELFTH_REQUIRED = {
            'twelfth_medium':     '12th medium is required.',
            'twelfth_school':     '12th school name is required.',
            'twelfth_percentage': '12th percentage is required.',
            'twelfth_percentile': '12th percentile is required.',
        }
        for field, message in TWELFTH_REQUIRED.items():
            if not data.get(field):
                errors[field] = message
        if errors:
            raise serializers.ValidationError(errors)

        GRADUATION_REQUIRED = ['pass_12', 'cseet_pass', 'post_graduate']
        if qualification in GRADUATION_REQUIRED:
            grad_errors = {}
            if not data.get('grad_university'):
                grad_errors['grad_university'] = 'University name is required.'
            if not data.get('grad_college'):
                grad_errors['grad_college'] = 'College name is required.'
            if not data.get('grad_last_sem'):
                grad_errors['grad_last_sem'] = 'Last semester detail is required.'
            if grad_errors:
                raise serializers.ValidationError(grad_errors)

        return data


# ── Serializer Dispatcher ─────────────────────────────────────────────────────

SERIALIZER_MAP = {
    'contact': ContactSerializer,
    'inquiry': InquirySerializer,
}


def get_lead_serializer(form_type: str, data, files=None):
    serializer_class = SERIALIZER_MAP.get(form_type)

    if not serializer_class:
        raise serializers.ValidationError({
            'form_type': (
                f"Invalid form_type '{form_type}'. "
                f"Must be one of: {list(SERIALIZER_MAP.keys())}"
            )
        })

    if files:
        merged = data.dict() if hasattr(data, 'dict') else dict(data)
        merged.update({k: v for k, v in files.items()})
        return serializer_class(data=merged)

    return serializer_class(data=data)


# ── Stage / List / Detail / Update Serializers ───────────────────────────────

SCHOLARSHIP_CRITERIA_ALIASES = {
    '90_and_above': '90_and_above',
    '90% & above': '90_and_above',
    '90% and above': '90_and_above',
    '90 & above': '90_and_above',
    '90 and above': '90_and_above',
    '85_and_above': '85_and_above',
    '85% & above': '85_and_above',
    '85% and above': '85_and_above',
    '85 & above': '85_and_above',
    '85 and above': '85_and_above',
    'twelfth_tutor_reference': 'twelfth_tutor_reference',
    '12th tutor reference': 'twelfth_tutor_reference',
    '12th_tutor_reference': 'twelfth_tutor_reference',
    'student_reference': 'student_reference',
    "student's reference": 'student_reference',
    'students reference': 'student_reference',
    'student reference': 'student_reference',
    'cash_discount': 'cash_discount',
    'cash discount': 'cash_discount',
}


def normalize_scholarship_criteria(value):
    """Normalize either canonical key or display label to a valid criteria key."""
    if value in (None, ''):
        return ''
    cleaned = str(value).strip().replace('\u2019', "'").replace('\u2018', "'")
    lowered = ' '.join(cleaned.lower().split())
    return SCHOLARSHIP_CRITERIA_ALIASES.get(lowered, cleaned)


def _normalize_scholarship_input_dict(data):
    mutable = data.dict() if hasattr(data, 'dict') else dict(data)
    for key in ('scholarship_1_criteria', 'scholarship_2_criteria'):
        if key in mutable:
            val = mutable.get(key)
            if val in (None, ''):
                mutable[key] = ''
            else:
                mutable[key] = normalize_scholarship_criteria(val)
    for key in ('scholarship_1_amount', 'scholarship_2_amount'):
        if key in mutable and mutable.get(key) in ('', None):
            mutable[key] = None
    if 'student_reference_name' not in mutable and 'reference_student_name' in mutable:
        mutable['student_reference_name'] = mutable.get('reference_student_name')
    return mutable


def _validate_scholarship_slots(attrs, require_at_least_one=False):
    c1 = (attrs.get('scholarship_1_criteria') or '').strip()
    a1 = attrs.get('scholarship_1_amount')
    c2 = (attrs.get('scholarship_2_criteria') or '').strip()
    a2 = attrs.get('scholarship_2_amount')

    errors = {}

    if c1:
        if a1 is None or Decimal(str(a1)) <= Decimal('0'):
            errors['scholarship_1_amount'] = 'Scholarship 1 amount must be greater than 0 when criteria is selected.'
    elif a1 is not None and Decimal(str(a1)) > Decimal('0'):
        errors['scholarship_1_criteria'] = 'Scholarship 1 criteria is required when scholarship 1 amount is provided.'

    if c2:
        if a2 is None or Decimal(str(a2)) <= Decimal('0'):
            errors['scholarship_2_amount'] = 'Scholarship 2 amount must be greater than 0 when criteria is selected.'
    elif a2 is not None and Decimal(str(a2)) > Decimal('0'):
        errors['scholarship_2_criteria'] = 'Scholarship 2 criteria is required when scholarship 2 amount is provided.'

    if errors:
        raise serializers.ValidationError(errors)

    amt1 = Decimal(str(a1)).quantize(Decimal('0.01')) if (c1 and a1 is not None) else Decimal('0.00')
    amt2 = Decimal(str(a2)).quantize(Decimal('0.01')) if (c2 and a2 is not None) else Decimal('0.00')

    # Promote slot 2 to slot 1 if only slot 2 was supplied
    if not c1 and c2:
        c1, amt1 = c2, amt2
        c2, amt2 = '', Decimal('0.00')

    if c1 and c2 and c1 == c2:
        raise serializers.ValidationError({
            'scholarship_2_criteria': 'Scholarship 1 and Scholarship 2 must use two different criteria.'
        })

    student_ref_name = (attrs.get('student_reference_name') or '').strip()
    uses_student_ref = 'student_reference' in (c1, c2)
    if uses_student_ref and not student_ref_name:
        raise serializers.ValidationError({
            'student_reference_name': "Referring student's name is required when 'Student's Reference' scholarship criterion is selected."
        })
    if not uses_student_ref:
        student_ref_name = ''

    has_scholarship = bool(c1)
    if require_at_least_one and not has_scholarship:
        raise serializers.ValidationError({
            'scholarship_1_criteria': 'At least one scholarship criterion and positive amount is required.'
        })

    attrs['has_scholarship'] = has_scholarship
    attrs['scholarship_1_criteria'] = c1
    attrs['scholarship_1_amount'] = amt1
    attrs['scholarship_2_criteria'] = c2
    attrs['scholarship_2_amount'] = amt2
    attrs['student_reference_name'] = student_ref_name
    attrs['total_scholarship_amount'] = (amt1 + amt2).quantize(Decimal('0.01'))
    return attrs


class LeadScholarshipSerializer(serializers.ModelSerializer):
    lead_name = serializers.SerializerMethodField()
    lead_phone = serializers.CharField(source='lead.phone_student', read_only=True, allow_null=True)
    lead_course = serializers.CharField(source='lead.course', read_only=True, allow_null=True)
    lead_course_display = serializers.CharField(source='lead.get_course_display', read_only=True, allow_null=True)
    lead_branch_id = serializers.SerializerMethodField()
    lead_branch_name = serializers.SerializerMethodField()
    admission_id = serializers.SerializerMethodField()
    admission_code = serializers.SerializerMethodField()
    scholarship_1_criteria_display = serializers.SerializerMethodField()
    scholarship_2_criteria_display = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    is_approved = serializers.BooleanField(read_only=True)
    applied_scholarship_amount = serializers.DecimalField(
        source='applied_amount', max_digits=10, decimal_places=2, read_only=True
    )
    items = serializers.SerializerMethodField()
    requested_by_id = serializers.UUIDField(source='requested_by.id', read_only=True, allow_null=True)
    requested_by_name = serializers.CharField(source='requested_by.name', read_only=True, allow_null=True)
    reviewed_by_id = serializers.UUIDField(source='reviewed_by.id', read_only=True, allow_null=True)
    reviewed_by_name = serializers.CharField(source='reviewed_by.name', read_only=True, allow_null=True)

    def get_lead_name(self, obj):
        if not obj.lead:
            return None
        return f"{obj.lead.first_name} {obj.lead.surname or ''}".strip() or f"Lead #{obj.lead_id}"

    def get_lead_branch_id(self, obj):
        return str(obj.lead.branch_id) if (obj.lead and obj.lead.branch_id) else None

    def get_lead_branch_name(self, obj):
        return obj.lead.branch.name if (obj.lead and obj.lead.branch_id and obj.lead.branch) else None

    def _get_admission(self, obj):
        try:
            return obj.lead.admission if obj.lead else None
        except Exception:
            return None

    def get_admission_id(self, obj):
        adm = self._get_admission(obj)
        return adm.id if adm else None

    def get_admission_code(self, obj):
        adm = self._get_admission(obj)
        return adm.admission_code if adm else None

    def get_scholarship_1_criteria_display(self, obj):
        return obj.get_scholarship_1_criteria_display() if obj.scholarship_1_criteria else None

    def get_scholarship_2_criteria_display(self, obj):
        return obj.get_scholarship_2_criteria_display() if obj.scholarship_2_criteria else None

    def get_items(self, obj):
        result = []
        for item in obj.scholarship_items:
            entry = {
                'slot': item['slot'],
                'criteria': item['criteria'],
                'criteria_display': item['criteria_display'],
                'amount': f"{item['amount']:.2f}",
            }
            if item.get('student_reference_name'):
                entry['student_reference_name'] = item['student_reference_name']
            result.append(entry)
        return result

    class Meta:
        model = LeadScholarship
        fields = [
            'id', 'lead', 'lead_name', 'lead_phone', 'lead_course', 'lead_course_display',
            'lead_branch_id', 'lead_branch_name', 'admission_id', 'admission_code',
            'scholarship_1_criteria', 'scholarship_1_criteria_display', 'scholarship_1_amount',
            'scholarship_2_criteria', 'scholarship_2_criteria_display', 'scholarship_2_amount',
            'student_reference_name',
            'total_scholarship_amount', 'applied_scholarship_amount', 'items',
            'status', 'status_display', 'is_approved',
            'note', 'review_note',
            'requested_by_id', 'requested_by_name',
            'reviewed_by_id', 'reviewed_by_name', 'reviewed_at',
            'created_at', 'updated_at',
        ]
        read_only_fields = fields


class LeadScholarshipApproveSerializer(serializers.Serializer):
    scholarship_1_criteria = serializers.ChoiceField(
        choices=SCHOLARSHIP_CRITERIA_CHOICES, required=False, allow_blank=True, allow_null=True
    )
    scholarship_1_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, min_value=Decimal('0.00')
    )
    scholarship_2_criteria = serializers.ChoiceField(
        choices=SCHOLARSHIP_CRITERIA_CHOICES, required=False, allow_blank=True, allow_null=True
    )
    scholarship_2_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, min_value=Decimal('0.00')
    )
    student_reference_name = serializers.CharField(
        max_length=150, required=False, allow_blank=True, allow_null=True
    )
    review_note = serializers.CharField(required=False, allow_blank=True, default='')

    def to_internal_value(self, data):
        mutable = _normalize_scholarship_input_dict(data or {})
        if 'review_note' not in mutable and 'note' in mutable:
            mutable['review_note'] = mutable.get('note') or ''
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        adjustment_keys = (
            'scholarship_1_criteria', 'scholarship_1_amount',
            'scholarship_2_criteria', 'scholarship_2_amount',
            'student_reference_name',
        )
        if any(k in attrs for k in adjustment_keys):
            instance = self.context.get('scholarship')
            merged = {
                'scholarship_1_criteria': attrs.get(
                    'scholarship_1_criteria',
                    instance.scholarship_1_criteria if instance else '',
                ),
                'scholarship_1_amount': attrs.get(
                    'scholarship_1_amount',
                    instance.scholarship_1_amount if instance else None,
                ),
                'scholarship_2_criteria': attrs.get(
                    'scholarship_2_criteria',
                    instance.scholarship_2_criteria if instance else '',
                ),
                'scholarship_2_amount': attrs.get(
                    'scholarship_2_amount',
                    instance.scholarship_2_amount if instance else None,
                ),
                'student_reference_name': attrs.get(
                    'student_reference_name',
                    instance.student_reference_name if instance else '',
                ),
            }
            validated_slots = _validate_scholarship_slots(merged, require_at_least_one=True)
            attrs.update(validated_slots)
            attrs['has_adjustments'] = True
        else:
            attrs['has_adjustments'] = False
        return attrs


class LeadScholarshipRejectSerializer(serializers.Serializer):
    review_note = serializers.CharField(required=False, allow_blank=True, default='')

    def to_internal_value(self, data):
        mutable = data.dict() if hasattr(data, 'dict') else dict(data or {})
        if 'review_note' not in mutable:
            mutable['review_note'] = mutable.get('reason') or mutable.get('note') or ''
        return super().to_internal_value(mutable)


class LeadStageUpdateSerializer(serializers.Serializer):
    stage = serializers.ChoiceField(choices=STAGE_CHOICES)
    note = serializers.CharField(required=False, allow_blank=True)

    followup_date = FlexibleDateTimeField(
        required=False,
        allow_null=True
    )

    visit_date = FlexibleDateTimeField(
        required=False,
        allow_null=True
    )

    is_visited = serializers.BooleanField(
        required=False
    )

    scholarship_1_criteria = serializers.ChoiceField(
        choices=SCHOLARSHIP_CRITERIA_CHOICES,
        required=False,
        allow_blank=True,
        allow_null=True,
    )
    scholarship_1_amount = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
        allow_null=True,
        min_value=Decimal('0.00'),
    )
    scholarship_2_criteria = serializers.ChoiceField(
        choices=SCHOLARSHIP_CRITERIA_CHOICES,
        required=False,
        allow_blank=True,
        allow_null=True,
    )
    scholarship_2_amount = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
        allow_null=True,
        min_value=Decimal('0.00'),
    )
    student_reference_name = serializers.CharField(
        max_length=150,
        required=False,
        allow_blank=True,
        allow_null=True,
    )

    def to_internal_value(self, data):
        mutable = _normalize_scholarship_input_dict(data or {})
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        stage = attrs.get("stage")

        if stage == "follow_up" and not attrs.get("followup_date"):
            print("followup validation error raised.")
            raise serializers.ValidationError({
                "followup_date": "Follow-up date is required for follow-up stage."
            })

        if stage == "visit" and not attrs.get("visit_date"):
            print("visit validation error raised.")
            raise serializers.ValidationError({
                "visit_date": "Visit date is required for visit stage."
            })

        scholarship_supplied = any(
            attrs.get(k) not in (None, '', Decimal('0'), Decimal('0.00'))
            for k in (
                'scholarship_1_criteria', 'scholarship_1_amount',
                'scholarship_2_criteria', 'scholarship_2_amount',
                'student_reference_name',
            )
        )
        if scholarship_supplied and stage != 'converted':
            raise serializers.ValidationError({
                'scholarship_1_criteria': "Scholarship can only be given when changing lead status to 'converted'."
            })

        _validate_scholarship_slots(attrs, require_at_least_one=False)

        return attrs

class LeadListSerializer(serializers.ModelSerializer):
    current_stage_display = serializers.CharField(source='get_current_stage_display', read_only=True)
    form_type_display = serializers.CharField(source='get_form_type_display', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    course_display = serializers.CharField(source="get_course_display", read_only=True)
    group_module_display = serializers.CharField(source="get_group_module_display", read_only=True)
    batch_attempt_display = serializers.CharField(source="get_batch_attempt_display", read_only=True)
    current_stage_display = serializers.CharField(source="get_current_stage_display", read_only=True)
    qualification_display = serializers.CharField(source="get_qualification_display", read_only=True)
    reference_display = serializers.CharField(source="get_reference_display", read_only=True)
    tenth_medium_display = serializers.CharField(source="get_tenth_medium_display", read_only=True)
    tenth_board_display = serializers.CharField(source="get_tenth_board_display", read_only=True)
    twelfth_medium_display = serializers.CharField(source="get_twelfth_medium_display", read_only=True)
    twelfth_board_display = serializers.CharField(source="get_twelfth_board_display", read_only=True)
    stage_display = serializers.CharField(source="get_stage_display", read_only=True)
    # ── Assignment display ───────────────────────────────────────────────
    assigned_to_id   = serializers.UUIDField(source='assigned_to.id',   read_only=True, allow_null=True)
    assigned_to_name = serializers.CharField(source='assigned_to.name', read_only=True, allow_null=True)
    incentive_source_name = serializers.CharField(source='incentive_source.name', read_only=True, allow_null=True)
    school_name = serializers.SerializerMethodField()
    can_edit         = serializers.SerializerMethodField()
    scholarship      = serializers.SerializerMethodField()
    approved_scholarship_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)

    def get_scholarship(self, obj):
        try:
            scholarship = obj.scholarship
        except LeadScholarship.DoesNotExist:
            return None
        return LeadScholarshipSerializer(scholarship).data

    def get_school_name(self, obj):
        if obj.school_id and obj.school:
            return obj.school.name
        return obj.school_name_manual or None

    def get_can_edit(self, obj):
        request = self.context.get('request')
        if not request or not getattr(request, 'user', None) or not request.user.is_authenticated:
            return False
        user_role = getattr(request.user, 'role', None)
        if user_role in {'sales_senior_executive', 'branch_manager', 'super_admin'}:
            return True
        if user_role in {'front_desk', 'receptionist', 'counsellor', 'tele_caller', 'sales_executive'}:
            return bool(obj.assigned_to_id == request.user.id)
        return False

    class Meta:
        model = Lead
        fields = [
            'id', 'branch', 'branch_name', 'form_type', 'form_type_display', 'first_name', 'surname', 'email',
            'phone_student', 'course', 'current_stage', 'current_stage_display', 'location', 'note', 'created_at',
            'contacted_at', 'interested_at', 'followup_set_at', 'converted_at', 'lost_at', 'followup_date', 'visit_date', 'is_visited', 'visit_set_at',
            'course_display', 'group_module_display', 'batch_attempt_display', 'qualification_display', 'reference_display', 'tenth_medium_display', 'tenth_board_display', 'twelfth_medium_display', 'twelfth_board_display', 'stage_display',
            'assigned_to_id', 'assigned_to_name', 'can_edit',
            'incentive_source', 'incentive_source_name', 'school', 'school_name', 'school_name_manual',
            'scholarship', 'approved_scholarship_amount',
        ]


class LeadAssignmentLogSerializer(serializers.ModelSerializer):
    assigned_from = serializers.SerializerMethodField()
    assigned_to = serializers.SerializerMethodField()
    changed_by = serializers.SerializerMethodField()
    assigned_from_id = serializers.SerializerMethodField()
    assigned_from_name = serializers.SerializerMethodField()
    assigned_to_id = serializers.SerializerMethodField()
    assigned_to_name = serializers.SerializerMethodField()
    changed_by_name = serializers.SerializerMethodField()
    requested_by = serializers.SerializerMethodField()
    requested_by_name = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()
    reviewed_by_name = serializers.SerializerMethodField()
    lead_name = serializers.SerializerMethodField()
    reason = serializers.CharField(source='note', read_only=True)
    status = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(source='changed_at', read_only=True)
    updated_at = serializers.DateTimeField(source='changed_at', read_only=True)

    @staticmethod
    def _user_details(user):
        if not user:
            return None
        return {
            'id': str(user.id),
            'name': user.name,
            'email': user.email,
            'phone': getattr(user, 'phone', None),
            'role': user.role,
            'additional_roles': user.additional_roles or [],
        }

    def get_assigned_from(self, obj):
        return self._user_details(obj.assigned_from)

    def get_assigned_to(self, obj):
        return self._user_details(obj.assigned_to)

    def get_changed_by(self, obj):
        return self._user_details(obj.changed_by)

    def get_assigned_from_id(self, obj):
        return str(obj.assigned_from.id) if obj.assigned_from else None

    def get_assigned_from_name(self, obj):
        return obj.assigned_from.name if obj.assigned_from else "Unassigned"

    def get_assigned_to_id(self, obj):
        return str(obj.assigned_to.id) if obj.assigned_to else None

    def get_assigned_to_name(self, obj):
        return obj.assigned_to.name if obj.assigned_to else "Unassigned"

    def get_changed_by_name(self, obj):
        return obj.changed_by.name if obj.changed_by else None

    def get_requested_by(self, obj):
        return str(obj.changed_by.id) if obj.changed_by else None

    def get_requested_by_name(self, obj):
        return obj.changed_by.name if obj.changed_by else None

    def get_reviewed_by(self, obj):
        return str(obj.changed_by.id) if obj.changed_by else None

    def get_reviewed_by_name(self, obj):
        return obj.changed_by.name if obj.changed_by else None

    def get_lead_name(self, obj):
        if not obj.lead:
            return None
        name = f"{obj.lead.first_name} {obj.lead.surname or ''}".strip()
        return name or f"Lead #{obj.lead_id}"

    def get_status(self, obj):
        return 'approved'

    class Meta:
        model = LeadAssignmentLog
        fields = [
            'id', 'lead', 'lead_name',
            'assigned_from', 'assigned_from_id', 'assigned_from_name',
            'assigned_to', 'assigned_to_id', 'assigned_to_name',
            'changed_by', 'changed_by_name',
            'requested_by', 'requested_by_name',
            'reviewed_by', 'reviewed_by_name',
            'note', 'reason', 'status',
            'changed_at', 'created_at', 'updated_at',
        ]


class LeadFeedbackSerializer(serializers.ModelSerializer):
    lead_id = serializers.IntegerField(source='lead.id', read_only=True, allow_null=True)
    lead_name = serializers.SerializerMethodField()
    lead_phone = serializers.CharField(source='lead.phone_student', read_only=True, allow_null=True)
    lead_course = serializers.CharField(source='lead.course', read_only=True, allow_null=True)
    counsellor_id = serializers.SerializerMethodField()
    counsellor_name = serializers.SerializerMethodField()
    feedback_by_display = serializers.CharField(source='get_feedback_by_display', read_only=True)
    course_display = serializers.CharField(source='get_course_display', read_only=True)
    recommend_display = serializers.CharField(source='get_recommend_display', read_only=True)
    overall_rating = serializers.IntegerField(source='rating', read_only=True, allow_null=True)
    remarks = serializers.CharField(source='suggestion', read_only=True)

    @staticmethod
    def _resolve_counsellor_user(obj):
        lead = getattr(obj, 'lead', None)
        if not lead:
            return None
        return getattr(lead, 'counsellor', None) or getattr(lead, 'assigned_to', None)

    def get_lead_name(self, obj):
        if obj.lead:
            name = f"{obj.lead.first_name or ''} {obj.lead.surname or ''}".strip()
            if name:
                return name
            return f"Lead #{obj.lead_id}"
        return obj.student_name or obj.sender_name or None

    def get_counsellor_id(self, obj):
        user = self._resolve_counsellor_user(obj)
        return str(user.id) if user else None

    def get_counsellor_name(self, obj):
        if obj.counsellor_name:
            return obj.counsellor_name
        user = self._resolve_counsellor_user(obj)
        if not user:
            return ''
        return (
            getattr(user, 'name', None)
            or f"{getattr(user, 'first_name', '')} {getattr(user, 'last_name', '')}".strip()
            or getattr(user, 'email', '')
            or ''
        ).strip()

    class Meta:
        model = LeadFeedback
        fields = [
            'id', 'lead', 'lead_id', 'lead_name', 'lead_phone', 'lead_course',
            'counsellor_id', 'counsellor_name',
            'sender_wa_id', 'sender_name', 'wa_message_id', 'flow_token',
            'student_name', 'mobile', 'feedback_by', 'feedback_by_display',
            'course', 'course_display',
            'knowledge_rating', 'clarity_rating', 'fees_rating',
            'communication_rating', 'doubts_rating',
            'rating', 'overall_rating', 'remarks', 'suggestion',
            'recommend', 'recommend_display',
            'raw_response', 'submitted_at',
        ]
        read_only_fields = fields


class LeadDetailSerializer(serializers.ModelSerializer):
    form_type_display = serializers.CharField(source='get_form_type_display', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    course_display = serializers.CharField(source="get_course_display", read_only=True)
    group_module_display = serializers.CharField(source="get_group_module_display", read_only=True)
    batch_attempt_display = serializers.CharField(source="get_batch_attempt_display", read_only=True)
    current_stage_display = serializers.CharField(source="get_current_stage_display", read_only=True)
    qualification_display = serializers.CharField(source="get_qualification_display", read_only=True)
    reference_display = serializers.CharField(source="get_reference_display", read_only=True)
    tenth_medium_display = serializers.CharField(source="get_tenth_medium_display", read_only=True)
    tenth_board_display = serializers.CharField(source="get_tenth_board_display", read_only=True)
    twelfth_medium_display = serializers.CharField(source="get_twelfth_medium_display", read_only=True)
    twelfth_board_display = serializers.CharField(source="get_twelfth_board_display", read_only=True)
    stage_display = serializers.CharField(source="get_stage_display", read_only=True)
    # ── Assignment display ───────────────────────────────────────────────
    assigned_to_id   = serializers.UUIDField(source='assigned_to.id',   read_only=True, allow_null=True)
    assigned_to_name = serializers.CharField(source='assigned_to.name', read_only=True, allow_null=True)
    incentive_source_name = serializers.CharField(source='incentive_source.name', read_only=True, allow_null=True)
    school_name = serializers.SerializerMethodField()
    assigned_counsellor = serializers.SerializerMethodField()
    assigned_telecaller = serializers.SerializerMethodField()
    assignment_history = LeadAssignmentLogSerializer(source='assignment_logs', many=True, read_only=True)
    feedbacks = LeadFeedbackSerializer(many=True, read_only=True)
    scholarship = serializers.SerializerMethodField()
    approved_scholarship_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    can_edit         = serializers.SerializerMethodField()

    def get_scholarship(self, obj):
        try:
            scholarship = obj.scholarship
        except LeadScholarship.DoesNotExist:
            return None
        return LeadScholarshipSerializer(scholarship).data

    def get_school_name(self, obj):
        if obj.school_id and obj.school:
            return obj.school.name
        return obj.school_name_manual or None

    @staticmethod
    def _assignment_user_details(user, expected_role):
        if not user:
            return None
        roles = set(user.additional_roles or [])
        roles.add(user.role)
        role_aliases = {'tele_caller', 'telecaller'} if expected_role == 'tele_caller' else {'counsellor'}
        if not roles.intersection(role_aliases):
            return None
        return {
            'id': str(user.id),
            'name': user.name,
            'email': user.email,
            'phone': getattr(user, 'phone', None),
            'role': user.role,
            'additional_roles': user.additional_roles or [],
        }

    def get_assigned_counsellor(self, obj):
        return self._assignment_user_details(obj.assigned_to, 'counsellor')

    def get_assigned_telecaller(self, obj):
        return self._assignment_user_details(obj.assigned_to, 'tele_caller')

    def get_can_edit(self, obj):
        request = self.context.get('request')
        if not request or not getattr(request, 'user', None) or not request.user.is_authenticated:
            return False
        user_role = getattr(request.user, 'role', None)
        if user_role in {'sales_senior_executive', 'branch_manager', 'super_admin'}:
            return True
        if user_role in {'front_desk', 'receptionist', 'counsellor', 'tele_caller', 'sales_executive'}:
            return bool(obj.assigned_to_id == request.user.id)
        return False

    class Meta:
        model = Lead
        fields = '__all__'


class LeadUpdateSerializer(serializers.ModelSerializer):

    followup_date = FlexibleDateTimeField(
        required=False,
        allow_null=True
    )

    visit_date = FlexibleDateTimeField(
        required=False,
        allow_null=True
    )

    is_visited = serializers.BooleanField(
        required=False
    )
    
    class Meta:
        model = Lead
        exclude = ['created_at', 'updated_at']
        read_only_fields = ['id', 'form_type']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False


# ── Reassign Serializer (for PATCH /leads/<id>/reassign/) ──────────────────

class LeadReassignSerializer(serializers.Serializer):
    """
    Accepts a new assignee UUID and an optional reassignment note.
    Restricted to Sales Senior Executive / Branch Manager / Super Admin.
    """
    assigned_to = serializers.UUIDField(
        required=True,
        allow_null=True,
        help_text="UUID of the new assignee. Pass null to unassign the lead."
    )
    note = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_assigned_to(self, value):
        """Resolve UUID → User instance, or return None (unassign)."""
        if value is None:
            return None
        try:
            return User.objects.get(id=value)
        except User.DoesNotExist:
            raise serializers.ValidationError("User not found for the given assigned_to UUID.")


class LeadTransferRequestSerializer(serializers.ModelSerializer):
    requested_by_name = serializers.CharField(source='requested_by.name', read_only=True)
    reviewed_by_name = serializers.CharField(source='reviewed_by.name', read_only=True)
    assigned_to_name = serializers.CharField(source='assigned_to.name', read_only=True)
    lead_name = serializers.CharField(source='lead.first_name', read_only=True)
    
    class Meta:
        model = LeadTransferRequest
        fields = '__all__'
        read_only_fields = ['requested_by', 'status', 'reviewed_by', 'assigned_to']


class LeadTransferApprovalSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[('approved', 'Approved'), ('rejected', 'Rejected')])
    assigned_to = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        status = attrs.get('status')
        assigned_to = attrs.get('assigned_to')
        if status == 'approved' and not assigned_to:
            raise serializers.ValidationError({"assigned_to": "assigned_to is required when approving a transfer request."})
        return attrs
