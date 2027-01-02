from rest_framework import serializers
from students.models import Student
from .models import (
    FeeStructure, FeeStructureMonthPlan, StudentFee,
    InstallmentPlan, InstallmentItem,
    Payment, Refund, BankAccount,
    PAYMENT_MODE_CHOICES, PAYMENT_STATUS_CHOICES,
    FEE_STATUS_CHOICES, INSTALLMENT_PLAN_STATUS_CHOICES,
    REFUND_STATUS_CHOICES,
)
from .utils import (
    get_installment_plan_status, get_refund_policy, get_applicable_icsi_fee,
    sync_student_fee_after_24_hours, normalize_installment_months,
    sync_fee_structure_month_plans,
)
from decimal import Decimal



# ═══════════════════════════════════════════════════════════════════════════════
#  Fee Structure
# ═══════════════════════════════════════════════════════════════════════════════

class FeeStructureMonthPlanSerializer(serializers.ModelSerializer):
    schofee_sync_status_display = serializers.CharField(
        source='get_schofee_sync_status_display', read_only=True
    )

    class Meta:
        model = FeeStructureMonthPlan
        fields = [
            'id', 'months', 'name', 'course_code',
            'institute_base_amount', 'installment_charge_percent',
            'institute_per_installment_amount', 'institute_total_amount',
            'icsi_fees_amount', 'schofee_base_amount',
            'schofee_processing_fee_percent', 'schofee_processing_fee_amount',
            'schofee_per_installment_amount', 'schofee_total_amount',
            'schofee_course_id', 'schofee_sync_status', 'schofee_sync_status_display',
            'schofee_synced_at', 'schofee_sync_error',
            'is_active', 'created_at', 'updated_at',
        ]
        read_only_fields = fields


class FeeStructureListSerializer(serializers.ModelSerializer):
    course_name = serializers.CharField(source='course.name', read_only=True, default=None)
    batch_name = serializers.CharField(source='batch.name', read_only=True, default=None)
    level_name = serializers.CharField(source='level.name', read_only=True, default=None)
    syllabus_name = serializers.CharField(source='syllabus.name', read_only=True, default=None)
    modules_count = serializers.IntegerField(read_only=True)
    modules = serializers.SerializerMethodField(read_only=True)
    month_plans = serializers.SerializerMethodField(read_only=True)
    attempt_display = serializers.CharField(source='get_attempt_display', read_only=True)

    class Meta:
        model = FeeStructure
        fields = ['id', 'name', 'course', 'course_name', 'batch', 'batch_name',
                  'level', 'level_name', 'syllabus', 'syllabus_name', 'modules_count', 'modules',
                  'attempt', 'attempt_display', 'group_module', 'year', 'total_amount', 'icsi_registration_fees',
                  'icsi_exam_fees', 'token_amount', 'icsi_registration_fees_via_cseet',
                  'icsi_registration_fees_direct', 'institute_fees_all_modules',
                  'institute_fees_module_1', 'institute_fees_module_2',
                  'institute_fees_module_3', 'institute_fees_module_4',
                  'institute_fees_module_5',
                  'after_24_hours_till_15_days_amount',
                  'installment_months', 'installment_charge_percent',
                  'schofee_processing_fee_percent', 'course_tenure', 'month_plans',
                  'is_active', 'is_combo', 'created_at']

    def get_modules(self, obj):
        return obj.syllabus_modules

    def get_month_plans(self, obj):
        qs = obj.month_plans.filter(is_active=True).order_by('months')
        return FeeStructureMonthPlanSerializer(qs, many=True).data


class FeeStructureDetailSerializer(serializers.ModelSerializer):
    course_name = serializers.CharField(source='course.name', read_only=True, default=None)
    batch_name = serializers.CharField(source='batch.name', read_only=True, default=None)
    level_name = serializers.CharField(source='level.name', read_only=True, default=None)
    syllabus_name = serializers.CharField(source='syllabus.name', read_only=True, default=None)
    modules_count = serializers.IntegerField(read_only=True)
    modules = serializers.SerializerMethodField(read_only=True)
    month_plans = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = FeeStructure
        fields = '__all__'

    def get_modules(self, obj):
        return obj.syllabus_modules

    def get_month_plans(self, obj):
        qs = obj.month_plans.filter(is_active=True).order_by('months')
        return FeeStructureMonthPlanSerializer(qs, many=True).data


class FeeStructureCreateUpdateSerializer(serializers.ModelSerializer):
    name = serializers.CharField(max_length=200, required=False, allow_blank=True)
    installment_months = serializers.JSONField(required=False, allow_null=True)
    installment_charge_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, default=Decimal('1.00')
    )
    schofee_processing_fee_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, default=Decimal('1.00')
    )
    course_tenure = serializers.IntegerField(required=False, allow_null=True, min_value=1)

    class Meta:
        model = FeeStructure
        fields = ['name', 'course', 'batch', 'level', 'syllabus', 'attempt', 'group_module', 'year', 'total_amount', 'icsi_registration_fees',
                  'icsi_exam_fees', 'token_amount', 'icsi_registration_fees_via_cseet',
                  'icsi_registration_fees_direct', 'institute_fees_all_modules',
                  'institute_fees_module_1', 'institute_fees_module_2',
                  'institute_fees_module_3', 'institute_fees_module_4',
                  'institute_fees_module_5',
                  'after_24_hours_till_15_days_amount',
                  'installment_months', 'installment_charge_percent',
                  'schofee_processing_fee_percent', 'course_tenure',
                  'description', 'is_active', 'is_combo']

    def validate_installment_months(self, value):
        try:
            return normalize_installment_months(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate(self, data):
        """Ensure total_amount is consistent with fee breakdown components.
        total_amount is now always auto-set by model (defaults to 0).
        """
        reg = data.get('icsi_registration_fees') or 0
        exam = data.get('icsi_exam_fees') or 0
        token = data.get('token_amount') or 0
        reg_cseet = data.get('icsi_registration_fees_via_cseet') or 0
        reg_direct = data.get('icsi_registration_fees_direct') or 0
        inst_all = data.get('institute_fees_all_modules') or 0
        inst_mod1 = data.get('institute_fees_module_1') or 0
        inst_mod2 = data.get('institute_fees_module_2') or 0
        inst_mod3 = data.get('institute_fees_module_3') or 0
        inst_mod4 = data.get('institute_fees_module_4') or 0
        inst_mod5 = data.get('institute_fees_module_5') or 0
        
        course = data.get('course')
        if not course and self.instance:
            course = self.instance.course

        level = data.get('level')
        if not level and self.instance:
            level = self.instance.level
            
        level_name = level.name.upper().replace(' ', '').replace('_', '') if level and level.name else ''
        course_name = course.name.upper().replace(' ', '').replace('_', '') if course and course.name else ''
        
        has_module_breakdown = bool(inst_all or inst_mod1 or inst_mod2 or inst_mod3 or inst_mod4 or inst_mod5)

        if 'CSEET' in level_name or 'CSEET' in course_name or not has_module_breakdown:
            # For CSEET or when module breakdown is not provided, respect total_amount directly
            if 'total_amount' not in data or data['total_amount'] is None:
                if self.instance and self.instance.total_amount:
                    data['total_amount'] = self.instance.total_amount
                else:
                    data['total_amount'] = reg + exam + token + reg_cseet + reg_direct + inst_all + inst_mod1 + inst_mod2 + inst_mod3 + inst_mod4 + inst_mod5
        else:
            # For CS Executive and CS Professional, calculate based on modules
            # If all_modules is not provided, calculate it as sum of module 1 to 5
            if not inst_all and (inst_mod1 or inst_mod2 or inst_mod3 or inst_mod4 or inst_mod5):
                inst_all = inst_mod1 + inst_mod2 + inst_mod3 + inst_mod4 + inst_mod5
                data['institute_fees_all_modules'] = inst_all
    
            # total_amount is equal to all_modules
            data['total_amount'] = inst_all

        # Validate token_amount constraints
        if token < 0:
            raise serializers.ValidationError({'token_amount': 'Token amount cannot be negative.'})
        computed_total = data.get('total_amount')
        if computed_total is not None and token > computed_total:
            raise serializers.ValidationError({'token_amount': 'Token amount cannot exceed total amount.'})

        # Validate standalone optional amount/charge fields (non-negative)
        optional_errors = {}
        after_24h = data.get('after_24_hours_till_15_days_amount')
        if after_24h is not None and after_24h < 0:
            optional_errors['after_24_hours_till_15_days_amount'] = 'After 24 hours till 15 days amount cannot be negative.'
        charge_pct = data.get('installment_charge_percent')
        if charge_pct is not None and charge_pct < 0:
            optional_errors['installment_charge_percent'] = 'Installment charge percent cannot be negative.'
        proc_pct = data.get('schofee_processing_fee_percent')
        if proc_pct is not None and proc_pct < 0:
            optional_errors['schofee_processing_fee_percent'] = 'SchoFee processing fee percent cannot be negative.'
        if optional_errors:
            raise serializers.ValidationError(optional_errors)

        return data

    def create(self, validated_data):
        # Do not pop total_amount; let serializer pass it, but model.save() will
        # recompute it from components to ensure consistency.
        fee_structure = super().create(validated_data)
        
        # Refresh to get final computed values
        fee_structure.refresh_from_db()

        # Auto-generate month-wise sub fee structures (Institute + SchoFee calculations)
        sync_fee_structure_month_plans(fee_structure)
        try:
            from schofee_finance.services.course_sync import sync_fee_structure_courses_to_schofee
            sync_fee_structure_courses_to_schofee(fee_structure)
        except Exception:
            pass
        
        # Auto-assign the fee to students. Use level name mapping (CSEET, CSExecutive,
        # CS Professional) to match admission.course since course_type on levels is deprecated.
        from students.models import Student
        
        students_to_assign = set()
        
        if fee_structure.level:
            # Map level name to student's course field value
            level_name = fee_structure.level.name or ''
            level_upper = level_name.upper().replace(' ', '')
            if 'CSEET' in level_upper:
                course_val = 'cseet'
            elif 'EXECUTIVE' in level_upper:
                course_val = 'cs_executive'
            elif 'PROFESSIONAL' in level_upper:
                course_val = 'cs_professional'
            else:
                course_val = None
            if course_val:
                # Match students whose course matches the level (from admission)
                students = Student.objects.filter(
                    course=course_val, is_active=True
                )
                for s in students:
                    students_to_assign.add(s)
            else:
                # Fallback to level's related batches
                students = Student.objects.filter(
                    batch__course__levels=fee_structure.level,
                    is_active=True
                )
                for s in students:
                    students_to_assign.add(s)
        elif fee_structure.batch:
            students = Student.objects.filter(batch=fee_structure.batch, is_active=True)
            for s in students:
                students_to_assign.add(s)
        elif fee_structure.course:
            # Fallback to course if no specific batch or level
            students = Student.objects.filter(
                batch__course=fee_structure.course, is_active=True
            )
            for s in students:
                students_to_assign.add(s)

        # Create StudentFee for each student (skip students who already have one)
        existing_student_ids = set(
            StudentFee.objects.filter(
                student__in=students_to_assign
            ).values_list('student_id', flat=True)
        )
        student_fees_to_create = []
        for student in students_to_assign:
            if student.id in existing_student_ids:
                continue
            adm = getattr(student, 'admission', None)
            icsi_total = get_applicable_icsi_fee(fee_structure, admission=adm)
            student_fees_to_create.append(
                StudentFee(
                    student=student,
                    fee_structure=fee_structure,
                    total_amount=fee_structure.total_amount,
                    discount=Decimal('0'),
                    amount_paid=Decimal('0'),
                    status='approval_pending',
                    icsi_total_amount=icsi_total,
                    icsi_amount_paid=Decimal('0'),
                    icsi_status='pending' if icsi_total > Decimal('0') else 'not_applicable',
                )
            )

        if student_fees_to_create:
            StudentFee.objects.bulk_create(student_fees_to_create)
            
            # Re-fetch the created StudentFees (bulk_create doesn't populate PKs on instances)
            # Auto-create basic InstallmentPlan + item for each. When student pays,
            # update_student_fee_status() directly "cuts" the paid amount from the
            # next unpaid installment item(s) by marking them paid sequentially.
            created_student_fees = StudentFee.objects.filter(
                student__in=[s.id for s in students_to_assign],
                fee_structure=fee_structure,
            )
            from .models import InstallmentPlan, InstallmentItem
            from django.utils import timezone
            for sf in created_student_fees:
                # Default single lumpsum item; FeeStructure installment_1..4_amount
                # plans are opt-in (not auto-assigned directly).
                num_items = 1
                plan_status = get_installment_plan_status(
                    getattr(fee_structure.level, 'name', ''), num_items
                )
                plan = InstallmentPlan.objects.create(
                    student_fee=sf,
                    created_by=fee_structure.created_by,
                    status=plan_status,
                )
                InstallmentItem.objects.create(
                    plan=plan,
                    amount=sf.total_amount,
                    due_date=timezone.now().date() + timezone.timedelta(days=30),
                    is_paid=False,
                )

        return fee_structure

    def update(self, instance, validated_data):
        fee_structure = super().update(instance, validated_data)
        fee_structure.refresh_from_db()
        sync_fee_structure_month_plans(fee_structure)
        try:
            from schofee_finance.services.course_sync import sync_fee_structure_courses_to_schofee
            sync_fee_structure_courses_to_schofee(fee_structure)
        except Exception:
            pass
        return fee_structure


# ═══════════════════════════════════════════════════════════════════════════════
#  Student Fee
# ═══════════════════════════════════════════════════════════════════════════════

class StudentFeeListSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    icsi_status_display = serializers.CharField(source='get_icsi_status_display', read_only=True)
    student_name = serializers.SerializerMethodField()
    fee_name = serializers.CharField(source='fee_structure.name', read_only=True)
    amount_due = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    net_amount = serializers.SerializerMethodField()
    scholarship = serializers.SerializerMethodField()
    icsi_amount_due = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_payment = serializers.SerializerMethodField()
    course_name = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()

    def get_net_amount(self, obj):
        total = Decimal(str(obj.total_amount or 0))
        disc = Decimal(str(obj.discount or 0))
        return f"{max(Decimal('0.00'), total - disc):.2f}"

    def get_scholarship(self, obj):
        adm = getattr(getattr(obj, 'student', None), 'admission', None)
        sch = adm.scholarship if adm is not None else None
        if sch is None:
            return None
        from leads.serializers import LeadScholarshipSerializer
        return LeadScholarshipSerializer(sch).data

    def get_student_name(self, obj):
        return obj.student.full_name if obj.student else ''

    def get_icsi_fees_payment(self, obj):
        adm = getattr(getattr(obj, 'student', None), 'admission', None)
        return getattr(adm, 'icsi_fees_payment', None) if adm else None

    def get_course_name(self, obj):
        fs_course = obj.fee_structure.course if getattr(obj, 'fee_structure', None) else None
        if fs_course:
            return fs_course.name
        return None

    def get_batch_name(self, obj):
        fs_batch = obj.fee_structure.batch
        return fs_batch.name if fs_batch else None

    class Meta:
        model = StudentFee
        fields = ['id', 'student', 'student_name', 'fee_structure', 'fee_name',
                  'total_amount', 'original_total_amount', 'total_fees_after_installment',
                  'after_24h_fee_applied', 'after_24h_fee_applied_at', 'token_paid_at',
                  'discount', 'discount_reason', 'net_amount', 'scholarship',
                  'amount_paid', 'amount_due',
                  'status', 'status_display',
                  'icsi_fees_payment', 'icsi_total_amount', 'icsi_amount_paid', 'icsi_amount_due',
                  'icsi_status', 'icsi_status_display',
                  'due_date', 'created_at',
                  'course_name', 'batch_name']


class StudentFeeDetailSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    student_email = serializers.CharField(source='student.email', read_only=True)
    fee_name = serializers.CharField(source='fee_structure.name', read_only=True)
    amount_due = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    net_amount = serializers.SerializerMethodField()
    scholarship = serializers.SerializerMethodField()
    icsi_amount_due = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_payment = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    icsi_status_display = serializers.CharField(source='get_icsi_status_display', read_only=True)
    payments = serializers.SerializerMethodField()
    installment_plans = serializers.SerializerMethodField()

    def get_net_amount(self, obj):
        total = Decimal(str(obj.total_amount or 0))
        disc = Decimal(str(obj.discount or 0))
        return f"{max(Decimal('0.00'), total - disc):.2f}"

    def get_scholarship(self, obj):
        adm = getattr(getattr(obj, 'student', None), 'admission', None)
        sch = adm.scholarship if adm is not None else None
        if sch is None:
            return None
        from leads.serializers import LeadScholarshipSerializer
        return LeadScholarshipSerializer(sch).data

    def get_student_name(self, obj):
        return obj.student.full_name if obj.student else ''

    def get_icsi_fees_payment(self, obj):
        adm = getattr(getattr(obj, 'student', None), 'admission', None)
        return getattr(adm, 'icsi_fees_payment', None) if adm else None

    class Meta:
        model = StudentFee
        fields = '__all__'

    def get_payments(self, obj):
        qs = obj.payments.all().order_by('-created_at')
        return PaymentListSerializer(qs, many=True).data

    def get_installment_plans(self, obj):
        qs = obj.installment_plans.all()
        return InstallmentPlanListSerializer(qs, many=True).data


class StudentFeeCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudentFee
        fields = ['student', 'fee_structure', 'total_amount', 'discount',
                  'discount_reason', 'due_date']

    def validate(self, data):
        discount = data.get('discount', 0) or 0
        total = data.get('total_amount', 0) or 0

        # For partial updates, use instance values if not in data
        if self.instance and not total:
            total = self.instance.total_amount
        if self.instance and 'discount' not in data:
            discount = self.instance.discount or 0

        if discount > total:
            raise serializers.ValidationError(
                {'discount': 'Discount cannot exceed total amount.'}
            )

        # Enforce one StudentFee per student (skip check on update for same student)
        student = data.get('student')
        if student:
            qs = StudentFee.objects.filter(student=student)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    {'student': 'A fee record already exists for this student. Each student can only have one fee.'}
                )

        return data


# ═══════════════════════════════════════════════════════════════════════════════
#  Installment Plan
# ═══════════════════════════════════════════════════════════════════════════════

class InstallmentItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = InstallmentItem
        fields = ['id', 'original_amount', 'token_deducted', 'amount', 'due_date', 'is_paid', 'paid_at']


class InstallmentPlanListSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    items = InstallmentItemSerializer(many=True, read_only=True)
    student_name = serializers.SerializerMethodField()

    def get_student_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'student', None):
            return obj.student_fee.student.full_name
        return ''

    class Meta:
        model = InstallmentPlan
        fields = ['id', 'student_fee', 'student_name',
                  'installment_months', 'charge_percentage', 'base_amount',
                  'per_installment_amount', 'token_deducted', 'total_amount_after_installment',
                  'status', 'status_display',
                  'created_by', 'approved_by', 'approved_at', 'rejection_reason',
                  'created_at', 'items']


class InstallmentPlanCreateSerializer(serializers.Serializer):
    student_fee_id = serializers.UUIDField()
    installment_months = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=60)
    items = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        allow_empty=True,
        allow_null=True,
    )
    start_date = serializers.DateField(required=False, allow_null=True)

    def validate_items(self, value):
        if not value:
            return value
        for item in value:
            if 'amount' not in item or 'due_date' not in item:
                raise serializers.ValidationError(
                    "Each item must have 'amount' and 'due_date'."
                )
        return value


class InstallmentPlanApproveSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=['approved', 'rejected'])
    rejection_reason = serializers.CharField(required=False, allow_blank=True)


# ═══════════════════════════════════════════════════════════════════════════════
#  Payment
# ═══════════════════════════════════════════════════════════════════════════════

def _resolve_payment_type_and_display(obj):
    """
    Resolve `(payment_type, payment_type_display)` for a Payment record so
    installment payments display their actual installment label (e.g.
    '1st Installment (1 of 4)', '2nd Installment (2 of 4)') instead of
    inheriting admission.payment_type ('Token Payment').
    """
    if getattr(obj, 'fee_type', 'institute') == 'icsi':
        return 'icsi_fees', 'ICSI Fees'

    inst_item = getattr(obj, 'installment_item', None)
    if inst_item is not None and getattr(inst_item, 'plan_id', None):
        plan = getattr(inst_item, 'plan', None)
        is_multi_plan = False
        if plan is not None:
            if getattr(plan, 'installment_months', None) is not None:
                is_multi_plan = True
            else:
                try:
                    is_multi_plan = plan.items.count() > 1
                except Exception:
                    is_multi_plan = False
        if is_multi_plan:
            try:
                from .pdf_services import resolve_receipt_payment_type_and_installment
                adm = getattr(obj, 'admission', None) or (
                    getattr(obj.student, 'admission', None) if getattr(obj, 'student', None) else None
                )
                pt_code, inst_info = resolve_receipt_payment_type_and_installment(obj, admission=adm)
                if pt_code == 'installment':
                    label = (inst_info.get('installment_label') or '').strip()
                    if not label:
                        ordinal = (inst_info.get('installment_ordinal') or '').strip()
                        label = f"{ordinal} Installment" if ordinal else 'Installment'
                    return 'installment', label
                if pt_code == 'token':
                    return 'token', 'Token Payment'
                if pt_code == 'full':
                    return 'full_payment', 'Full Payment'
            except Exception:
                return 'installment', 'Installment'

    note = (obj.note or '').lower()
    if 'token' in note:
        pt = 'token'
    elif 'finance' in note:
        pt = 'finance'
    elif 'remaining' in note:
        pt = 'full_payment'
    elif obj.admission and getattr(obj.admission, 'payment_type', None):
        pt = obj.admission.payment_type
    elif getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
        token_amt = obj.student_fee.fee_structure.token_amount
        if token_amt and abs(float(obj.amount) - float(token_amt)) < 1.0:
            pt = 'token'
        else:
            pt = 'full_payment'
    else:
        pt = 'full_payment'

    mapping = {
        'token': 'Token Payment',
        'full_payment': 'Full Payment',
        'finance': 'Finance',
        'icsi_fees': 'ICSI Fees',
        'installment': 'Installment',
    }
    return pt, mapping.get(pt, 'Fee Payment')


class PaymentListSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    fee_type_display = serializers.CharField(source='get_fee_type_display', read_only=True)
    student_name = serializers.SerializerMethodField()
    student_email = serializers.SerializerMethodField()
    student_phone = serializers.SerializerMethodField()
    admission_id = serializers.SerializerMethodField()
    course_name = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()
    payment_mode_display = serializers.CharField(source="get_payment_mode_display", read_only=True)
    fee_structure_name = serializers.SerializerMethodField()
    payment_proof_url = serializers.SerializerMethodField()
    payment_type = serializers.SerializerMethodField()
    payment_type_display = serializers.SerializerMethodField()
    payment_label = serializers.SerializerMethodField()
    deposit_bank_account_name = serializers.SerializerMethodField()
    deposit_slip_url = serializers.SerializerMethodField()

    def get_deposit_bank_account_name(self, obj):
        bank = getattr(obj, 'deposit_bank_account', None)
        if bank:
            return f"{bank.name} — {bank.bank_name} ({bank.account_number})"
        return None

    def get_deposit_slip_url(self, obj):
        request = self.context.get('request') if hasattr(self, 'context') else None
        slip = getattr(obj, 'deposit_slip', None)
        if slip:
            try:
                url = slip.url
                return request.build_absolute_uri(url) if request else url
            except Exception:
                return str(slip)
        return None

    def get_payment_proof_url(self, obj):
        request = self.context.get('request') if hasattr(self, 'context') else None
        proof = obj.payment_proof or obj.payment_document
        if not proof and getattr(obj, 'fee_type', 'institute') != 'icsi' and obj.admission and obj.admission.payment_screenshot:
            proof = obj.admission.payment_screenshot
        if proof:
            try:
                url = proof.url
                if request:
                    return request.build_absolute_uri(url)
                return url
            except Exception:
                return str(proof)
        return None

    def get_payment_type(self, obj):
        return _resolve_payment_type_and_display(obj)[0]

    def get_payment_type_display(self, obj):
        return _resolve_payment_type_and_display(obj)[1]

    def get_payment_label(self, obj):
        return self.get_payment_type_display(obj)

    def get_student_name(self, obj):
        if obj.student:
            return obj.student.full_name
        if obj.admission:
            return f"{obj.admission.first_name} {obj.admission.surname}".strip()
        return ''

    def get_student_email(self, obj):
        if obj.student and getattr(obj.student, 'email', None):
            return obj.student.email
        if obj.admission:
            return obj.admission.email or ''
        return ''

    def get_student_phone(self, obj):
        if obj.student and getattr(obj.student, 'phone_student', None):
            return obj.student.phone_student
        if obj.admission:
            return obj.admission.phone_student or ''
        return ''

    def get_admission_id(self, obj):
        if obj.admission_id:
            return obj.admission_id
        if obj.student and getattr(obj.student, 'admission_id', None):
            return obj.student.admission_id
        return None

    def get_course_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
            fs_course = obj.student_fee.fee_structure.course
            if fs_course and fs_course.name:
                return fs_course.name
        if obj.admission and obj.admission.course:
            return obj.admission.get_course_display() if hasattr(obj.admission, 'get_course_display') else str(obj.admission.course)
        return None

    def get_batch_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
            fs_batch = obj.student_fee.fee_structure.batch
            if fs_batch and fs_batch.name:
                return fs_batch.name
        if obj.admission:
            if hasattr(obj.admission, 'get_batch_attempt_display') and obj.admission.batch_attempt:
                return f"{obj.admission.get_batch_attempt_display()} {obj.admission.attempt_year or ''}".strip()
            if getattr(obj.admission, 'batch_attempt', None):
                return str(obj.admission.batch_attempt)
        return None

    def get_fee_structure_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
            return obj.student_fee.fee_structure.name
        if obj.admission and obj.admission.fee_structure:
            return obj.admission.fee_structure.name
        return None

    class Meta:
        model = Payment
        fields = ['id', 'student', 'student_name', 'student_email', 'student_phone',
                  'admission', 'admission_id', 'student_fee',
                  'installment_item', 'amount', 'fee_type', 'fee_type_display', 'payment_mode',
                  'transaction_ref', 'payment_proof', 'payment_proof_url', 'payment_document',
                  'payment_type', 'payment_type_display', 'payment_label',
                  'status', 'status_display', 'receipt_number',
                  'payment_date', 'created_at', 'payment_mode_display',
                  'course_name', 'batch_name', 'fee_structure_name', 'note', 'verified_at',
                  'payer_bank_name', 'cheque_number', 'name_on_cheque', 'cheque_date',
                  'deposited_amount', 'deposit_bank_account', 'deposit_bank_account_name',
                  'deposit_date', 'deposit_slip', 'deposit_slip_url',
                  'collected_at', 'deposited_at', 'credited_at', 'bounced_at', 'bounce_reason']


class GroupedStudentPaymentSummarySerializer(serializers.Serializer):
    """Represents a single student/admission payment summary row (without nested payments)."""
    admission_id = serializers.IntegerField(allow_null=True)
    admission_code = serializers.CharField(allow_null=True)
    student_id = serializers.UUIDField(allow_null=True)
    admission_number = serializers.CharField(allow_null=True)
    student_name = serializers.CharField(allow_blank=True)
    student_email = serializers.CharField(allow_blank=True)
    student_phone = serializers.CharField(allow_blank=True)
    course_name = serializers.CharField(allow_null=True)
    batch_name = serializers.CharField(allow_null=True)
    fee_structure_name = serializers.CharField(allow_null=True)
    original_total_fees = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    discount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    scholarship_amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    scholarship = serializers.DictField(allow_null=True, required=False)
    net_total_fees = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    total_fees = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_paid = serializers.DecimalField(max_digits=12, decimal_places=2)
    remaining_fees = serializers.DecimalField(max_digits=12, decimal_places=2)
    icsi_fees_payment = serializers.CharField(allow_null=True, required=False)
    icsi_fees_total = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    icsi_fees_paid = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    icsi_fees_remaining = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    icsi_fees_status = serializers.CharField(required=False)
    total_remaining_fees = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    payment_count = serializers.IntegerField()
    latest_payment_date = serializers.DateField(allow_null=True)


class GroupedStudentPaymentSerializer(GroupedStudentPaymentSummarySerializer):
    """Represents a single student/admission entry with all nested payment records."""
    payments = PaymentListSerializer(many=True)


class PaymentDetailSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    student_email = serializers.SerializerMethodField()
    student_phone = serializers.SerializerMethodField()
    course_name = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()
    fee_structure_name = serializers.SerializerMethodField()
    refunds = serializers.SerializerMethodField()
    payment_mode_display = serializers.CharField(source="get_payment_mode_display", read_only=True)
    fee_type_display = serializers.CharField(source='get_fee_type_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    payment_type = serializers.SerializerMethodField()
    payment_type_display = serializers.SerializerMethodField()
    payment_proof_url = serializers.SerializerMethodField()
    deposit_bank_account_name = serializers.SerializerMethodField()
    deposit_slip_url = serializers.SerializerMethodField()

    def get_payment_type(self, obj):
        return _resolve_payment_type_and_display(obj)[0]

    def get_payment_type_display(self, obj):
        return _resolve_payment_type_and_display(obj)[1]

    def get_payment_proof_url(self, obj):
        request = self.context.get('request') if hasattr(self, 'context') else None
        proof = obj.payment_proof or obj.payment_document
        if not proof and getattr(obj, 'fee_type', 'institute') != 'icsi' and obj.admission and obj.admission.payment_screenshot:
            proof = obj.admission.payment_screenshot
        if proof:
            try:
                url = proof.url
                return request.build_absolute_uri(url) if request else url
            except Exception:
                return str(proof)
        return None

    def get_deposit_bank_account_name(self, obj):
        bank = getattr(obj, 'deposit_bank_account', None)
        if bank:
            return f"{bank.name} — {bank.bank_name} ({bank.account_number})"
        return None

    def get_deposit_slip_url(self, obj):
        request = self.context.get('request') if hasattr(self, 'context') else None
        slip = getattr(obj, 'deposit_slip', None)
        if slip:
            try:
                url = slip.url
                return request.build_absolute_uri(url) if request else url
            except Exception:
                return str(slip)
        return None

    def get_student_name(self, obj):
        if obj.student:
            return obj.student.full_name
        if obj.admission:
            return f"{obj.admission.first_name} {obj.admission.surname}".strip()
        return ''

    def get_student_email(self, obj):
        if obj.student and getattr(obj.student, 'email', None):
            return obj.student.email
        if obj.admission:
            return obj.admission.email or ''
        return ''

    def get_student_phone(self, obj):
        if obj.student and getattr(obj.student, 'phone_student', None):
            return obj.student.phone_student
        if obj.admission:
            return obj.admission.phone_student or ''
        return ''

    def get_course_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
            fs_course = obj.student_fee.fee_structure.course
            if fs_course and fs_course.name:
                return fs_course.name
        if obj.admission and obj.admission.course:
            return obj.admission.get_course_display() if hasattr(obj.admission, 'get_course_display') else str(obj.admission.course)
        return None

    def get_batch_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
            fs_batch = obj.student_fee.fee_structure.batch
            if fs_batch and fs_batch.name:
                return fs_batch.name
        if obj.admission:
            if hasattr(obj.admission, 'get_batch_attempt_display') and obj.admission.batch_attempt:
                return f"{obj.admission.get_batch_attempt_display()} {obj.admission.attempt_year or ''}".strip()
            if getattr(obj.admission, 'batch_attempt', None):
                return str(obj.admission.batch_attempt)
        return None

    def get_fee_structure_name(self, obj):
        if getattr(obj, 'student_fee', None) and getattr(obj.student_fee, 'fee_structure', None):
            return obj.student_fee.fee_structure.name
        if obj.admission and obj.admission.fee_structure:
            return obj.admission.fee_structure.name
        return None

    class Meta:
        model = Payment
        fields = '__all__'

    def get_refunds(self, obj):
        qs = obj.refunds.all().order_by('-created_at')
        return RefundListSerializer(qs, many=True).data


class PaymentCreateSerializer(serializers.ModelSerializer):
    student = serializers.PrimaryKeyRelatedField(
        queryset=Payment._meta.get_field('student').related_model.objects.all(),
        required=False, allow_null=True,
    )
    student_fee = serializers.PrimaryKeyRelatedField(
        queryset=Payment._meta.get_field('student_fee').related_model.objects.all(),
        required=False, allow_null=True,
    )
    admission = serializers.PrimaryKeyRelatedField(
        queryset=Payment._meta.get_field('admission').related_model.objects.all(),
        required=False, allow_null=True,
    )

    class Meta:
        model = Payment
        fields = ['student', 'admission', 'student_fee', 'installment_item',
                  'amount', 'fee_type', 'payment_mode', 'transaction_ref',
                  'payment_proof', 'payment_document', 'payment_date', 'note']

    def validate_payment_proof(self, value):
        if value:
            max_size_mb = 5
            if value.size > max_size_mb * 1024 * 1024:
                raise serializers.ValidationError(
                    f"File size must be under {max_size_mb}MB."
                )
        return value

    def validate_payment_document(self, value):
        if value:
            max_size_mb = 5
            if value.size > max_size_mb * 1024 * 1024:
                raise serializers.ValidationError(
                    f"File size must be under {max_size_mb}MB."
                )
        return value

    def validate(self, data):
        student_fee = data.get('student_fee')
        amount = data.get('amount')
        installment_item = data.get('installment_item')
        fee_type = data.get('fee_type') or 'institute'
        payment_mode = (data.get('payment_mode') or '').strip().lower()

        if fee_type == 'icsi':
            if payment_mode != 'cash':
                raise serializers.ValidationError({
                    "payment_mode": "ICSI fees can only be paid via cash."
                })
            if installment_item is not None:
                raise serializers.ValidationError({
                    "installment_item": "ICSI fees cannot be linked to an installment item."
                })
            if student_fee and amount:
                from django.db.models import Sum
                from decimal import Decimal
                from .models import Payment, PENDING_PAYMENT_STATUSES

                adm = getattr(getattr(student_fee, 'student', None), 'admission', None)
                icsi_total = Decimal(str(student_fee.icsi_total_amount or 0))
                if icsi_total <= Decimal('0') and adm is not None:
                    icsi_total = get_applicable_icsi_fee(student_fee.fee_structure, admission=adm)
                if icsi_total <= Decimal('0'):
                    raise serializers.ValidationError({
                        "fee_type": "No ICSI fees are payable through the institute for this student."
                    })

                pending_icsi = Payment.objects.filter(
                    student_fee=student_fee,
                    fee_type='icsi',
                    status__in=PENDING_PAYMENT_STATUSES,
                ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

                icsi_due = icsi_total - Decimal(str(student_fee.icsi_amount_paid or 0))
                remaining_icsi = max(Decimal('0'), icsi_due - Decimal(str(pending_icsi)))
                if Decimal(str(amount)) > remaining_icsi:
                    raise serializers.ValidationError({
                        "amount": f"ICSI payment amount (₹{amount}) exceeds the remaining ICSI fee due (₹{remaining_icsi})."
                    })
            return data

        if student_fee and amount:
            from django.db.models import Sum
            from decimal import Decimal
            from .models import Payment, FINAL_APPROVED_PAYMENT_STATUSES, PENDING_PAYMENT_STATUSES

            # If paying against a specific installment item, validate against the item's remaining balance
            # (handles FeeStructure installment totals that include installment surcharges > total_amount).
            if installment_item is not None:
                if installment_item.plan.student_fee_id != student_fee.id:
                    raise serializers.ValidationError({
                        "installment_item": "Installment item does not belong to the specified student fee."
                    })
                item_paid = Payment.objects.filter(
                    installment_item=installment_item,
                    fee_type='institute',
                    status__in=FINAL_APPROVED_PAYMENT_STATUSES,
                ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
                item_pending = Payment.objects.filter(
                    installment_item=installment_item,
                    fee_type='institute',
                    status__in=PENDING_PAYMENT_STATUSES,
                ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
                item_remaining = Decimal(str(installment_item.amount)) - Decimal(str(item_paid)) - Decimal(str(item_pending))
                if Decimal(str(amount)) > item_remaining + Decimal('0.01'):
                    raise serializers.ValidationError({
                        "amount": f"Payment amount (₹{amount}) exceeds the remaining installment amount (₹{max(Decimal('0'), item_remaining)})."
                    })
                return data

            # Ensure 24-hour escalation is applied before validating remaining balance
            sync_student_fee_after_24_hours(student_fee)

            # Calculate the sum of pending institute payments
            pending_payments = Payment.objects.filter(
                student_fee=student_fee,
                fee_type='institute',
                status__in=PENDING_PAYMENT_STATUSES,
            ).aggregate(total=Sum('amount'))['total'] or 0

            pending_payments = Decimal(str(pending_payments))

            amount_due = student_fee.total_amount - student_fee.discount - student_fee.amount_paid
            remaining_to_pay = amount_due - pending_payments

            if amount > remaining_to_pay:
                raise serializers.ValidationError({
                    "amount": f"Payment amount (₹{amount}) exceeds the remaining fee due (₹{remaining_to_pay})."
                })

        return data


class PaymentVerifySerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=['received', 'collected', 'deposited', 'credited', 'bounced', 'approved', 'verified', 'rejected']
    )
    note = serializers.CharField(required=False, allow_blank=True)

    # Cheque deposit / clearance fields (required when status == 'deposited')
    payer_bank_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    cheque_number = serializers.CharField(required=False, allow_blank=True, max_length=100)
    name_on_cheque = serializers.CharField(required=False, allow_blank=True, max_length=200)
    cheque_date = serializers.DateField(required=False, allow_null=True)
    deposited_amount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, allow_null=True)
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, allow_null=True)
    deposit_bank_account = serializers.UUIDField(required=False, allow_null=True)
    bank_account = serializers.UUIDField(required=False, allow_null=True)
    deposit_date = serializers.DateField(required=False, allow_null=True)
    deposit_slip = serializers.FileField(required=False, allow_null=True)
    bounce_reason = serializers.CharField(required=False, allow_blank=True)


# ═══════════════════════════════════════════════════════════════════════════════
#  Refund
# ═══════════════════════════════════════════════════════════════════════════════

class RefundListSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    class Meta:
        model = Refund
        fields = ['id', 'payment', 'amount', 'reason', 'status', 'status_display', 'created_at']


class RefundCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Refund
        fields = ['payment', 'amount', 'reason']

    def validate(self, data):
        payment = data.get('payment')
        amount = data.get('amount')
        if payment and amount:
            already_refunded = sum(
                r.amount for r in payment.refunds.filter(status='completed')
            )
            if amount > (payment.amount - already_refunded):
                raise serializers.ValidationError(
                    {'amount': 'Refund amount exceeds payment balance.'}
                )

            policy = get_refund_policy(payment, amount)
            if not policy['eligible']:
                raise serializers.ValidationError(
                    {'amount': policy['reason']}
                )

            if amount > policy['max_refundable_amount']:
                raise serializers.ValidationError(
                    {'amount': f'Refund amount exceeds the allowed maximum of {policy["max_refundable_amount"]}.'}
                )
        return data


# ═══════════════════════════════════════════════════════════════════════════════
#  Bank Account
# ═══════════════════════════════════════════════════════════════════════════════

class BankAccountListSerializer(serializers.ModelSerializer):
    is_limit_reached = serializers.BooleanField(read_only=True)
    is_available_for_credit = serializers.BooleanField(read_only=True)

    class Meta:
        model = BankAccount
        fields = ['id', 'name', 'bank_name', 'account_number',
                  'ifsc_code', 'branch_name', 'm_id', 'razorpay_account_id',
                  'razorpay_account_key',
                  'is_active', 'has_limit', 'max_payment_amount',
                  'credited_amount', 'total_credited_amount', 'remaining_capacity',
                  'is_limit_reached', 'is_available_for_credit', 'last_reset_at']


class BankAccountCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankAccount
        fields = ['name', 'bank_name', 'account_number',
                  'ifsc_code', 'branch_name', 'm_id', 'razorpay_account_id',
                  'razorpay_account_key',
                  'is_active', 'has_limit', 'max_payment_amount']

    def validate(self, data):
        has_limit_provided = 'has_limit' in data
        max_provided = 'max_payment_amount' in data

        if has_limit_provided:
            has_limit = data['has_limit']
        elif max_provided and data['max_payment_amount'] is not None:
            # Backwards compatibility: setting a limit amount without specifying has_limit enables it
            has_limit = True
            data['has_limit'] = True
        elif self.instance is not None:
            has_limit = self.instance.has_limit
        else:
            has_limit = False

        if has_limit:
            effective_max = (
                data['max_payment_amount']
                if max_provided
                else (self.instance.max_payment_amount if self.instance is not None else None)
            )
            if effective_max is None or effective_max <= Decimal('0'):
                raise serializers.ValidationError({
                    'max_payment_amount': 'Max payment amount is required and must be greater than 0 when limit is enabled.'
                })
        else:
            data['max_payment_amount'] = None

        return data


# ═══════════════════════════════════════════════════════════════════════════════
#  Fee Report Serializer
# ═══════════════════════════════════════════════════════════════════════════════

class FeeReportSerializer(serializers.Serializer):
    """Used for the fee collection report endpoint."""
    total_billed = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_collected = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_pending = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_overdue = serializers.DecimalField(max_digits=12, decimal_places=2)
    collection_by_mode = serializers.DictField()
    monthly_trend = serializers.ListField()
