import calendar
from decimal import Decimal
from rest_framework import serializers

from auth_user.models import User
from incentives.models import (
    School,
    IncentiveSource,
    IncentiveSourceRoleRule,
    IncentiveEntry,
    NO_SCHOOL_SOURCE_TYPES,
    ALWAYS_SCHOOL_SOURCE_TYPES,
    NON_STAFF_ROLES,
    get_role_display_name,
)


class SchoolSerializer(serializers.ModelSerializer):
    branch_name = serializers.CharField(source='branch.name', read_only=True, allow_null=True)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, allow_null=True)

    class Meta:
        model = School
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'name', 'city', 'address',
            'contact_person', 'contact_phone', 'contact_email',
            'is_active', 'created_by', 'created_by_name',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'organization', 'created_by', 'created_at', 'updated_at']


class PublicSchoolSerializer(serializers.ModelSerializer):
    class Meta:
        model = School
        fields = ['id', 'name', 'city', 'branch']


class IncentiveSourceRoleRuleSerializer(serializers.ModelSerializer):
    role_label = serializers.CharField(max_length=100, required=False, allow_blank=True)

    class Meta:
        model = IncentiveSourceRoleRule
        fields = ['id', 'role', 'role_label', 'percentage']
        read_only_fields = ['id']

    def validate_role(self, value):
        code = (value or '').strip().lower()
        if not code:
            raise serializers.ValidationError("Role is required.")
        if code == 'school':
            raise serializers.ValidationError(
                "School percentage is a static field on the source; pass it via 'school_percentage' instead of 'role_distributions'."
            )
        if code in NON_STAFF_ROLES:
            raise serializers.ValidationError(f"Role '{code}' is not eligible for staff incentives.")
        valid_roles = {r[0] for r in User.ROLE_CHOICES} | {'sales_person'}
        if code not in valid_roles:
            raise serializers.ValidationError(
                f"Invalid role '{code}'. Choose a valid role from the roles API."
            )
        return code


class IncentiveSourceSerializer(serializers.ModelSerializer):
    source_type_display = serializers.CharField(source='get_source_type_display', read_only=True)
    school_name = serializers.CharField(source='school.name', read_only=True, allow_null=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True, allow_null=True)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, allow_null=True)
    total_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True)
    distributable_incentive_amount = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    role_distributions = IncentiveSourceRoleRuleSerializer(
        source='role_rules', many=True, required=False
    )

    class Meta:
        model = IncentiveSource
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'name', 'source_type', 'source_type_display',
            'requires_school', 'school', 'school_name',
            'total_incentive_amount', 'commission_amount', 'distributable_incentive_amount',
            'school_percentage',
            'role_distributions',
            'tele_caller_percentage', 'counsellor_percentage',
            'sales_person_percentage', 'front_desk_percentage',
            'total_percentage',
            'description', 'is_active',
            'created_by', 'created_by_name',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'organization', 'created_by', 'created_at', 'updated_at']

    def validate(self, attrs):
        instance = self.instance
        source_type = attrs.get('source_type', instance.source_type if instance else None)
        requires_school = attrs.get('requires_school', instance.requires_school if instance else False)

        # Enforce mermaid flowchart source type -> school requirement rules
        if source_type in NO_SCHOOL_SOURCE_TYPES:
            attrs['requires_school'] = False
            attrs['school'] = None
            requires_school = False
        elif source_type in ALWAYS_SCHOOL_SOURCE_TYPES:
            attrs['requires_school'] = True
            requires_school = True

        school_pct = attrs.get('school_percentage', instance.school_percentage if instance else Decimal('0.00'))
        if not requires_school and (school_pct or Decimal('0.00')) > Decimal('0.00'):
            raise serializers.ValidationError({
                'school_percentage': 'School percentage must be 0 when this source does not require a school.'
            })

        total_incentive = attrs.get(
            'total_incentive_amount',
            instance.total_incentive_amount if instance else Decimal('0.00'),
        ) or Decimal('0.00')
        commission = attrs.get(
            'commission_amount',
            instance.commission_amount if instance else Decimal('0.00'),
        ) or Decimal('0.00')
        if commission > total_incentive:
            raise serializers.ValidationError({
                'commission_amount': (
                    f"Commission amount ({commission}) cannot exceed total incentive amount ({total_incentive})."
                )
            })

        # Validate dynamic role_distributions if supplied (or existing rules on partial update)
        if 'role_rules' in attrs:
            rules_data = attrs.get('role_rules') or []
            seen_roles = set()
            staff_total_pct = Decimal('0.00')
            for item in rules_data:
                role_code = item['role']
                if role_code in seen_roles:
                    raise serializers.ValidationError({
                        'role_distributions': f"Duplicate role '{role_code}' in role_distributions."
                    })
                seen_roles.add(role_code)
                staff_total_pct += (item.get('percentage') or Decimal('0.00'))
        elif instance is not None and instance.role_rules.exists():
            staff_total_pct = sum(
                (r.percentage or Decimal('0.00') for r in instance.role_rules.all()),
                Decimal('0.00'),
            )
        else:
            # Backward-compatible fallback if legacy fixed staff percentage fields are used
            tele_pct = attrs.get('tele_caller_percentage', instance.tele_caller_percentage if instance else Decimal('0.00'))
            couns_pct = attrs.get('counsellor_percentage', instance.counsellor_percentage if instance else Decimal('0.00'))
            sales_pct = attrs.get('sales_person_percentage', instance.sales_person_percentage if instance else Decimal('0.00'))
            front_pct = attrs.get('front_desk_percentage', instance.front_desk_percentage if instance else Decimal('0.00'))
            staff_total_pct = (
                (tele_pct or Decimal('0.00'))
                + (couns_pct or Decimal('0.00'))
                + (sales_pct or Decimal('0.00'))
                + (front_pct or Decimal('0.00'))
            )

        total_pct = (school_pct or Decimal('0.00')) + staff_total_pct
        if total_pct > Decimal('100.00'):
            raise serializers.ValidationError({
                'non_field_errors': [
                    f"Total percentage distribution (school + roles) cannot exceed 100% (got {total_pct}%)."
                ]
            })

        return attrs

    def _sync_role_rules(self, source, rules_data):
        source.role_rules.all().delete()
        legacy_sync = {
            'tele_caller_percentage': Decimal('0.00'),
            'counsellor_percentage': Decimal('0.00'),
            'sales_person_percentage': Decimal('0.00'),
            'front_desk_percentage': Decimal('0.00'),
        }
        for item in rules_data:
            role_code = item['role']
            pct = item.get('percentage') or Decimal('0.00')
            label = (item.get('role_label') or '').strip() or get_role_display_name(role_code)
            IncentiveSourceRoleRule.objects.create(
                source=source,
                role=role_code,
                role_label=label,
                percentage=pct,
            )
            if role_code == 'tele_caller':
                legacy_sync['tele_caller_percentage'] = pct
            elif role_code == 'counsellor':
                legacy_sync['counsellor_percentage'] = pct
            elif role_code in ('sales_person', 'sales_executive'):
                legacy_sync['sales_person_percentage'] = pct
            elif role_code == 'front_desk':
                legacy_sync['front_desk_percentage'] = pct
        IncentiveSource.objects.filter(pk=source.pk).update(**legacy_sync)
        source.refresh_from_db()

    def create(self, validated_data):
        rules_data = validated_data.pop('role_rules', None)
        source = super().create(validated_data)
        if rules_data is not None:
            self._sync_role_rules(source, rules_data)
        else:
            # Auto-populate role_rules from any legacy percentage fields passed
            fallback_rules = []
            for code, field in (
                ('tele_caller', 'tele_caller_percentage'),
                ('counsellor', 'counsellor_percentage'),
                ('sales_person', 'sales_person_percentage'),
                ('front_desk', 'front_desk_percentage'),
            ):
                val = getattr(source, field, Decimal('0.00')) or Decimal('0.00')
                if val > Decimal('0.00'):
                    fallback_rules.append({'role': code, 'percentage': val})
            if fallback_rules:
                self._sync_role_rules(source, fallback_rules)
        return source

    def update(self, instance, validated_data):
        rules_data = validated_data.pop('role_rules', None)
        source = super().update(instance, validated_data)
        if rules_data is not None:
            self._sync_role_rules(source, rules_data)
        return source


class PublicIncentiveSourceSerializer(serializers.ModelSerializer):
    source_type_display = serializers.CharField(source='get_source_type_display', read_only=True)
    school_name = serializers.CharField(source='school.name', read_only=True, allow_null=True)

    class Meta:
        model = IncentiveSource
        fields = [
            'id', 'name', 'source_type', 'source_type_display',
            'requires_school', 'school', 'school_name', 'branch',
        ]


class IncentiveEntrySerializer(serializers.ModelSerializer):
    role_type_display = serializers.CharField(source='role_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    source_name = serializers.CharField(source='source.name', read_only=True, allow_null=True)
    source_type = serializers.CharField(source='source.source_type', read_only=True, allow_null=True)
    student_name = serializers.CharField(source='student.full_name', read_only=True)
    admission_number = serializers.CharField(source='student.admission_number', read_only=True)
    admission_code = serializers.CharField(source='admission.admission_code', read_only=True, allow_null=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True, allow_null=True)
    recipient_user_name = serializers.CharField(source='recipient_user.name', read_only=True, allow_null=True)
    recipient_user_email = serializers.CharField(source='recipient_user.email', read_only=True, allow_null=True)
    recipient_user_role = serializers.CharField(source='recipient_user.role', read_only=True, allow_null=True)
    recipient_joining_date = serializers.DateField(source='recipient_user.joining_date', read_only=True, allow_null=True)
    school_name = serializers.CharField(source='school.name', read_only=True, allow_null=True)
    recipient_display_name = serializers.CharField(read_only=True)
    reviewed_by_name = serializers.CharField(source='reviewed_by.name', read_only=True, allow_null=True)
    payout_month_label = serializers.SerializerMethodField()

    class Meta:
        model = IncentiveEntry
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'source', 'source_name', 'source_type',
            'lead', 'admission', 'admission_code',
            'student', 'student_name', 'admission_number',
            'role_type', 'role_type_display',
            'recipient_user', 'recipient_user_name', 'recipient_user_email',
            'recipient_user_role', 'recipient_joining_date',
            'school', 'school_name', 'school_name_manual',
            'recipient_display_name',
            'total_incentive_amount', 'commission_amount', 'distributable_amount',
            'percentage', 'amount',
            'status', 'status_display',
            'reviewed_by', 'reviewed_by_name', 'reviewed_at',
            'review_notes', 'rejection_reason',
            'earned_date', 'cycle_start_date', 'cycle_end_date',
            'payout_month', 'payout_year', 'payout_month_label',
            'released_at', 'payroll_run', 'payslip',
            'is_paid', 'paid_at', 'payment_reference',
            'whatsapp_notified_at',
            'created_at', 'updated_at',
        ]
        read_only_fields = fields

    def get_payout_month_label(self, obj):
        if obj.payout_month and obj.payout_year:
            return f"{calendar.month_name[obj.payout_month]} {obj.payout_year}"
        return None


class IncentiveEntryUpdateSerializer(serializers.Serializer):
    """Super Admin override of recipient / school / amount while entry is pending approval."""
    recipient_user = serializers.UUIDField(required=False, allow_null=True)
    school = serializers.UUIDField(required=False, allow_null=True)
    school_name_manual = serializers.CharField(max_length=255, required=False, allow_blank=True)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.00'), required=False)
    review_notes = serializers.CharField(required=False, allow_blank=True)

    def validate_recipient_user(self, value):
        if value is None:
            return None
        try:
            return User.objects.get(id=value)
        except User.DoesNotExist:
            raise serializers.ValidationError("User not found.")

    def validate_school(self, value):
        if value is None:
            return None
        try:
            return School.objects.get(id=value)
        except School.DoesNotExist:
            raise serializers.ValidationError("School not found.")


class IncentiveApproveSerializer(IncentiveEntryUpdateSerializer):
    pass


class IncentiveRejectSerializer(serializers.Serializer):
    rejection_reason = serializers.CharField(required=False, allow_blank=True, default='')


class IncentiveBulkReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=['approve', 'reject'])
    entry_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, allow_empty=True
    )
    student_id = serializers.UUIDField(required=False, allow_null=True)
    review_notes = serializers.CharField(required=False, allow_blank=True, default='')
    rejection_reason = serializers.CharField(required=False, allow_blank=True, default='')

    def validate(self, attrs):
        if not attrs.get('entry_ids') and not attrs.get('student_id'):
            raise serializers.ValidationError("Provide either 'entry_ids' or 'student_id'.")
        return attrs


class SchoolPayoutMarkPaidSerializer(serializers.Serializer):
    payment_reference = serializers.CharField(max_length=150, required=False, allow_blank=True, default='')
    review_notes = serializers.CharField(required=False, allow_blank=True, default='')
