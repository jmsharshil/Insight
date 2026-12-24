import calendar
from decimal import Decimal
from rest_framework import serializers

from auth_user.models import User
from incentives.models import (
    School,
    SchoolContactPerson,
    IncentiveBreakdown,
    IncentiveBreakdownRoleRule,
    IncentiveSource,
    IncentiveSourceRoleRule,
    IncentiveEntry,
    NO_SCHOOL_SOURCE_TYPES,
    ALWAYS_SCHOOL_SOURCE_TYPES,
    NON_STAFF_ROLES,
    SEMINAR_ATTRIBUTION_ROLES,
    get_role_display_name,
)


class SchoolContactPersonSerializer(serializers.ModelSerializer):
    class Meta:
        model = SchoolContactPerson
        fields = ['id', 'name', 'phone', 'email']
        read_only_fields = ['id']

    def to_internal_value(self, data):
        # Accept both {name, phone, email} and {contact_person, contact_phone, contact_email}
        if isinstance(data, dict):
            normalized = dict(data)
            if 'name' not in normalized and 'contact_person' in normalized:
                normalized['name'] = normalized.get('contact_person')
            if 'phone' not in normalized and 'contact_phone' in normalized:
                normalized['phone'] = normalized.get('contact_phone')
            if 'email' not in normalized and 'contact_email' in normalized:
                normalized['email'] = normalized.get('contact_email')
            data = normalized
        return super().to_internal_value(data)


class SchoolSerializer(serializers.ModelSerializer):
    branch_name = serializers.CharField(source='branch.name', read_only=True, allow_null=True)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, allow_null=True)
    payout_to_display = serializers.CharField(source='get_payout_to_display', read_only=True)
    seminar_taken_by_name = serializers.CharField(source='seminar_taken_by.name', read_only=True, allow_null=True)
    seminar_reference_by_name = serializers.CharField(source='seminar_reference_by.name', read_only=True, allow_null=True)
    contact_persons = SchoolContactPersonSerializer(many=True, required=False)

    class Meta:
        model = School
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'name', 'city', 'address', 'google_map_link',
            'contact_person', 'contact_phone', 'contact_email',
            'contact_persons',
            'agent_name', 'agent_contact', 'payout_to', 'payout_to_display',
            'seminar_taken_by', 'seminar_taken_by_name',
            'seminar_reference_by', 'seminar_reference_by_name',
            'commission_slab_1_to_5', 'commission_slab_6_to_10', 'commission_slab_above_10',
            'bonus_pct_twelfth_90_plus', 'bonus_pct_twelfth_80_to_90',
            'bonus_pct_cbse', 'bonus_pct_english_medium',
            'is_active', 'created_by', 'created_by_name',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'organization', 'created_by', 'created_at', 'updated_at']

    def validate(self, attrs):
        instance = self.instance
        payout_to = attrs.get('payout_to', instance.payout_to if instance else 'school')
        agent_name = (attrs.get('agent_name', instance.agent_name if instance else '') or '').strip()
        if payout_to == 'agent' and not agent_name:
            raise serializers.ValidationError({
                'agent_name': "Agent name is required when payout_to is set to 'agent'."
            })
        for field in ('seminar_taken_by', 'seminar_reference_by'):
            u = attrs.get(field)
            if u is not None and getattr(u, 'role', None) in NON_STAFF_ROLES:
                raise serializers.ValidationError({
                    field: "Must be an internal ERP staff/faculty user (not a student or parent)."
                })
        return attrs

    def _sync_contact_persons(self, school, contacts_data):
        school.contact_persons.all().delete()
        created = []
        for idx, item in enumerate(contacts_data, start=1):
            name = (item.get('name') or '').strip()
            phone = (item.get('phone') or '').strip()[:20]
            email = (item.get('email') or '').strip()
            if not (name or phone or email):
                continue
            created.append(
                SchoolContactPerson.objects.create(
                    school=school,
                    name=name,
                    phone=phone,
                    email=email,
                    order=idx,
                )
            )
        if created:
            first = created[0]
            school.contact_person = first.name
            school.contact_phone = first.phone
            school.contact_email = first.email
        else:
            school.contact_person = ''
            school.contact_phone = ''
            school.contact_email = ''
        school.save(update_fields=['contact_person', 'contact_phone', 'contact_email'])

    def create(self, validated_data):
        contacts_data = validated_data.pop('contact_persons', None)
        school = super().create(validated_data)
        if contacts_data is not None:
            self._sync_contact_persons(school, contacts_data)
        elif school.contact_person or school.contact_phone or school.contact_email:
            SchoolContactPerson.objects.create(
                school=school,
                name=(school.contact_person or 'Primary Contact').strip(),
                phone=(school.contact_phone or '').strip()[:20],
                email=(school.contact_email or '').strip(),
            )
        return school

    def update(self, instance, validated_data):
        contacts_data = validated_data.pop('contact_persons', None)
        legacy_contact_updated = any(
            k in validated_data for k in ('contact_person', 'contact_phone', 'contact_email')
        )
        school = super().update(instance, validated_data)
        if contacts_data is not None:
            self._sync_contact_persons(school, contacts_data)
        elif legacy_contact_updated:
            first_cp = school.contact_persons.first()
            if first_cp:
                first_cp.name = (school.contact_person or first_cp.name).strip()
                first_cp.phone = (school.contact_phone or '').strip()[:20]
                first_cp.email = (school.contact_email or '').strip()
                first_cp.save(update_fields=['name', 'phone', 'email', 'updated_at'])
            elif school.contact_person or school.contact_phone or school.contact_email:
                SchoolContactPerson.objects.create(
                    school=school,
                    name=(school.contact_person or 'Primary Contact').strip(),
                    phone=(school.contact_phone or '').strip()[:20],
                    email=(school.contact_email or '').strip(),
                )
        return school

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not data.get('contact_persons') and (
            instance.contact_person or instance.contact_phone or instance.contact_email
        ):
            data['contact_persons'] = [{
                'id': None,
                'name': instance.contact_person,
                'phone': instance.contact_phone,
                'email': instance.contact_email,
            }]
        return data


class PublicSchoolSerializer(serializers.ModelSerializer):
    payout_to_display = serializers.CharField(source='get_payout_to_display', read_only=True)

    class Meta:
        model = School
        fields = ['id', 'name', 'city', 'google_map_link', 'branch', 'payout_to', 'payout_to_display', 'agent_name']


class IncentiveBreakdownRoleRuleSerializer(serializers.ModelSerializer):
    role_label = serializers.CharField(max_length=100, required=False, allow_blank=True)

    class Meta:
        model = IncentiveBreakdownRoleRule
        fields = ['id', 'role', 'role_label', 'percentage']
        read_only_fields = ['id']

    def validate_role(self, value):
        code = (value or '').strip().lower()
        if not code:
            raise serializers.ValidationError("Role is required.")
        if code == 'school':
            raise serializers.ValidationError(
                "Role 'school' is not allowed in role_distributions."
            )
        if code in NON_STAFF_ROLES:
            raise serializers.ValidationError(f"Role '{code}' is not eligible for staff incentives.")
        valid_roles = {r[0] for r in User.ROLE_CHOICES} | {'sales_person'} | set(SEMINAR_ATTRIBUTION_ROLES)
        if code not in valid_roles:
            raise serializers.ValidationError(
                f"Invalid role '{code}'. Choose a valid role from the roles API."
            )
        return code


class IncentiveBreakdownSerializer(serializers.ModelSerializer):
    branch_name = serializers.CharField(source='branch.name', read_only=True, allow_null=True)
    created_by_name = serializers.CharField(source='created_by.name', read_only=True, allow_null=True)
    total_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True)
    role_distributions = IncentiveBreakdownRoleRuleSerializer(
        source='role_rules', many=True, required=False
    )

    class Meta:
        model = IncentiveBreakdown
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'year',
            'total_incentive_amount',
            'role_distributions',
            'total_percentage',
            'description', 'is_active',
            'created_by', 'created_by_name',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'organization', 'created_by', 'created_at', 'updated_at']

    def validate_year(self, value):
        if value < 2000 or value > 2100:
            raise serializers.ValidationError("Year must be between 2000 and 2100.")
        return value

    def validate(self, attrs):
        instance = self.instance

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
        elif instance is not None:
            staff_total_pct = sum(
                (r.percentage or Decimal('0.00') for r in instance.role_rules.all()),
                Decimal('0.00'),
            )
        else:
            staff_total_pct = Decimal('0.00')

        if staff_total_pct > Decimal('100.00'):
            raise serializers.ValidationError({
                'non_field_errors': [
                    f"Total percentage distribution across roles cannot exceed 100% (got {staff_total_pct}%)."
                ]
            })

        # Enforce uniqueness per (organization, branch, year)
        year = attrs.get('year', instance.year if instance else None)
        branch = attrs.get('branch', instance.branch if instance else None)
        request = self.context.get('request')
        org = (
            instance.organization
            if instance
            else (getattr(request.user, 'organization', None) if request and getattr(request, 'user', None) else None)
        )
        dup_qs = IncentiveBreakdown.objects.filter(year=year, branch=branch, organization=org)
        if instance:
            dup_qs = dup_qs.exclude(pk=instance.pk)
        if dup_qs.exists():
            raise serializers.ValidationError({
                'year': f"An incentive breakdown for year {year} already exists. Please update it instead."
            })

        return attrs

    def _sync_rules(self, breakdown, rules_data):
        breakdown.role_rules.all().delete()
        for item in rules_data:
            role_code = item['role']
            pct = item.get('percentage') or Decimal('0.00')
            label = (item.get('role_label') or '').strip() or get_role_display_name(role_code)
            IncentiveBreakdownRoleRule.objects.create(
                breakdown=breakdown,
                role=role_code,
                role_label=label,
                percentage=pct,
            )

    def create(self, validated_data):
        rules_data = validated_data.pop('role_rules', None)
        breakdown = super().create(validated_data)
        if rules_data is not None:
            self._sync_rules(breakdown, rules_data)
        from incentives.services import apply_breakdown_to_sources
        breakdown._applied_sources_count = apply_breakdown_to_sources(breakdown) if breakdown.is_active else 0
        return breakdown

    def update(self, instance, validated_data):
        rules_data = validated_data.pop('role_rules', None)
        breakdown = super().update(instance, validated_data)
        if rules_data is not None:
            self._sync_rules(breakdown, rules_data)
        from incentives.services import apply_breakdown_to_sources
        breakdown._applied_sources_count = apply_breakdown_to_sources(breakdown) if breakdown.is_active else 0
        return breakdown


class IncentiveSourceRoleRuleSerializer(serializers.ModelSerializer):
    role_label = serializers.CharField(max_length=100, required=False, allow_blank=True)
    calculated_amount = serializers.SerializerMethodField()

    class Meta:
        model = IncentiveSourceRoleRule
        fields = ['id', 'role', 'role_label', 'percentage', 'calculated_amount']
        read_only_fields = ['id', 'calculated_amount']

    def get_calculated_amount(self, obj):
        if not getattr(obj, 'source_id', None) or not obj.source:
            return '0.00'
        dist = obj.source.distributable_incentive_amount
        amt = (dist * (obj.percentage or Decimal('0.00')) / Decimal('100')).quantize(Decimal('0.01'))
        return str(amt)

    def validate_role(self, value):
        code = (value or '').strip().lower()
        if not code:
            raise serializers.ValidationError("Role is required.")
        if code == 'school':
            raise serializers.ValidationError(
                "Role 'school' is not allowed in role_distributions."
            )
        if code in NON_STAFF_ROLES:
            raise serializers.ValidationError(f"Role '{code}' is not eligible for staff incentives.")
        valid_roles = {r[0] for r in User.ROLE_CHOICES} | {'sales_person'} | set(SEMINAR_ATTRIBUTION_ROLES)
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
    schools = serializers.PrimaryKeyRelatedField(
        queryset=School.objects.all(), many=True, required=False
    )
    schools_details = serializers.SerializerMethodField()

    class Meta:
        model = IncentiveSource
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'name', 'source_type', 'source_type_display',
            'requires_school', 'school', 'school_name',
            'schools', 'schools_details',
            'total_incentive_amount', 'commission_amount', 'distributable_incentive_amount',
            'role_distributions',
            'tele_caller_percentage', 'counsellor_percentage',
            'sales_person_percentage', 'front_desk_percentage',
            'total_percentage',
            'description', 'is_active',
            'created_by', 'created_by_name',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'organization', 'created_by', 'created_at', 'updated_at']

    def to_representation(self, instance):
        effective = instance.get_effective_schools()
        instance._cached_effective_schools = effective
        try:
            data = super().to_representation(instance)
        finally:
            if hasattr(instance, '_cached_effective_schools'):
                delattr(instance, '_cached_effective_schools')
        if instance.requires_school and not data.get('schools'):
            data['schools'] = [s.id for s in effective]
        return data

    def get_schools_details(self, obj):
        schools = getattr(obj, '_cached_effective_schools', None)
        if schools is None:
            schools = obj.get_effective_schools()
        return PublicSchoolSerializer(schools, many=True).data

    def _get_active_breakdown(self, attrs, instance=None):
        from django.utils import timezone as dj_tz
        from incentives.services import resolve_incentive_breakdown
        request = self.context.get('request')
        org = (
            instance.organization
            if instance
            else (getattr(request.user, 'organization', None) if request and getattr(request, 'user', None) else None)
        )
        branch = attrs.get('branch', instance.branch if instance else None)
        return resolve_incentive_breakdown(
            year=dj_tz.localdate().year,
            branch=branch,
            organization=org,
            fallback_latest=True,
        )

    def validate(self, attrs):
        instance = self.instance
        source_type = attrs.get('source_type', instance.source_type if instance else None)
        requires_school = attrs.get('requires_school', instance.requires_school if instance else False)

        # Enforce mermaid flowchart source type -> school requirement rules
        if source_type in NO_SCHOOL_SOURCE_TYPES:
            attrs['requires_school'] = False
            attrs['school'] = None
            attrs['schools'] = []
        elif source_type in ALWAYS_SCHOOL_SOURCE_TYPES:
            attrs['requires_school'] = True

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

        total_pct = staff_total_pct
        if total_pct > Decimal('100.00'):
            raise serializers.ValidationError({
                'non_field_errors': [
                    f"Total percentage distribution across roles cannot exceed 100% (got {total_pct}%)."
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
        schools_list = validated_data.pop('schools', None)
        explicit_amount = 'total_incentive_amount' in validated_data and validated_data['total_incentive_amount'] > Decimal('0.00')
        source = super().create(validated_data)
        if source.requires_school:
            if schools_list is not None:
                source.schools.set(schools_list)
            if source.school_id:
                source.schools.add(source.school)
        else:
            source.schools.clear()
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
            elif not explicit_amount:
                # Auto-apply active yearly IncentiveBreakdown (preserving this source's commission_amount)
                from django.utils import timezone as dj_tz
                from incentives.services import resolve_incentive_breakdown, apply_breakdown_to_source
                active_bd = resolve_incentive_breakdown(
                    year=dj_tz.localdate().year,
                    branch=source.branch,
                    organization=source.organization,
                    fallback_latest=True,
                )
                if active_bd:
                    apply_breakdown_to_source(active_bd, source)
        return source

    def update(self, instance, validated_data):
        rules_data = validated_data.pop('role_rules', None)
        schools_list = validated_data.pop('schools', None)
        source = super().update(instance, validated_data)
        if source.requires_school:
            if schools_list is not None:
                source.schools.set(schools_list)
            if source.school_id:
                source.schools.add(source.school)
        else:
            source.schools.clear()
        if rules_data is not None:
            self._sync_role_rules(source, rules_data)
        return source


class PublicIncentiveSourceSerializer(serializers.ModelSerializer):
    source_type_display = serializers.CharField(source='get_source_type_display', read_only=True)
    school_name = serializers.CharField(source='school.name', read_only=True, allow_null=True)
    schools = serializers.SerializerMethodField()

    class Meta:
        model = IncentiveSource
        fields = [
            'id', 'name', 'source_type', 'source_type_display',
            'requires_school', 'school', 'school_name', 'schools', 'branch',
        ]

    def get_schools(self, obj):
        return PublicSchoolSerializer(obj.get_effective_schools(), many=True).data


class IncentiveEntrySerializer(serializers.ModelSerializer):
    role_type_display = serializers.CharField(source='role_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    breakdown_year = serializers.IntegerField(source='breakdown.year', read_only=True, allow_null=True)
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
    payout_to_display = serializers.CharField(source='get_payout_to_display', read_only=True)
    recipient_display_name = serializers.CharField(read_only=True)
    reviewed_by_name = serializers.CharField(source='reviewed_by.name', read_only=True, allow_null=True)
    payout_month_label = serializers.SerializerMethodField()

    class Meta:
        model = IncentiveEntry
        fields = [
            'id', 'organization', 'branch', 'branch_name',
            'breakdown', 'breakdown_year',
            'source', 'source_name', 'source_type',
            'lead', 'admission', 'admission_code',
            'student', 'student_name', 'admission_number',
            'role_type', 'role_type_display',
            'recipient_user', 'recipient_user_name', 'recipient_user_email',
            'recipient_user_role', 'recipient_joining_date',
            'school', 'school_name', 'school_name_manual',
            'payout_to', 'payout_to_display', 'agent_name', 'agent_contact',
            'enrolled_student_count', 'commission_tier', 'commission_base_amount',
            'commission_bonus_rule', 'commission_bonus_percentage',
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
