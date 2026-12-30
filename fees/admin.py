from django.contrib import admin
from fees.models import *

class FeeStructureMonthPlanInline(admin.TabularInline):
    model = FeeStructureMonthPlan
    extra = 0
    readonly_fields = (
        'months', 'name', 'course_code',
        'institute_base_amount', 'institute_per_installment_amount', 'institute_total_amount',
        'icsi_fees_amount', 'schofee_base_amount', 'schofee_processing_fee_amount',
        'schofee_per_installment_amount', 'schofee_total_amount',
        'schofee_course_id', 'schofee_sync_status', 'schofee_synced_at', 'schofee_sync_error',
    )


@admin.register(FeeStructure)
class FeeStructureAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'course', 'level', 'syllabus', 'batch', 'total_amount', 'icsi_registration_fees',
                    'icsi_exam_fees', 'token_amount', 'after_24_hours_till_15_days_amount',
                    'installment_months', 'installment_charge_percent', 'schofee_processing_fee_percent',
                    'course_tenure',
                    'description', 'is_active',
                    'created_by', 'created_at',)
    search_fields = ('name', 'description')
    list_filter = ('course', 'level', 'syllabus', 'updated_at', 'created_by', 'batch', 'created_at', 'is_active',)
    ordering = ['-created_at']
    list_editable = ('icsi_registration_fees', 'icsi_exam_fees', 'token_amount', 'is_active',)
    readonly_fields = ('total_amount',)
    inlines = [FeeStructureMonthPlanInline]


@admin.register(FeeStructureMonthPlan)
class FeeStructureMonthPlanAdmin(admin.ModelAdmin):
    list_display = (
        'name', 'fee_structure', 'months', 'course_code',
        'institute_total_amount', 'icsi_fees_amount', 'schofee_base_amount',
        'schofee_processing_fee_amount', 'schofee_total_amount', 'schofee_per_installment_amount',
        'schofee_course_id', 'schofee_sync_status', 'is_active',
    )
    list_filter = ('months', 'schofee_sync_status', 'is_active')
    search_fields = ('name', 'course_code', 'fee_structure__name', 'schofee_course_id')


@admin.register(StudentFee)
class StudentFeeAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'student', 'fee_structure', 'total_amount', 'original_total_amount',
        'total_fees_after_installment',
        'discount', 'amount_paid', 'status',
        'icsi_total_amount', 'icsi_amount_paid', 'icsi_status',
        'token_paid_at', 'after_24h_fee_applied', 'due_date', 'created_at',
    )
    list_filter = ('due_date', 'status', 'icsi_status', 'after_24h_fee_applied', 'updated_at', 'fee_structure', 'created_at', 'student',)
    search_fields = ['student__first_name', 'student__surname', 'student__email', 'fee_structure__name']
    ordering = ['-created_at']
    date_hierarchy = 'due_date'
    list_editable = ('total_amount', 'discount', 'amount_paid', 'status', 'due_date',)
    actions = ['run_escalation_and_expiry_sweep']

    @admin.action(description='Run 24h fee escalation & expired Razorpay link check now')
    def run_escalation_and_expiry_sweep(self, request, queryset):
        from fees.tasks import process_24h_fee_escalation_and_expired_links
        result = process_24h_fee_escalation_and_expired_links()
        self.message_user(
            request,
            f"Sweep completed — Escalated: {result['escalated_count']}, Expired links processed: {result['expired_links_processed']}.",
        )


@admin.register(FeeTimingConfig)
class FeeTimingConfigAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'admission_link_expiry_minutes',
        'fee_escalation_after_minutes',
        'first_remaining_link_expiry_minutes',
        'second_remaining_link_expiry_minutes',
        'remaining_fee_window_days',
        'updated_at',
    )
    list_editable = (
        'admission_link_expiry_minutes',
        'fee_escalation_after_minutes',
        'first_remaining_link_expiry_minutes',
        'second_remaining_link_expiry_minutes',
        'remaining_fee_window_days',
    )
    actions = [
        'enable_testing_timings_16m_1h',
        'restore_production_timings_24h_15d',
        'run_escalation_and_expiry_sweep_now',
    ]

    def has_add_permission(self, request):
        return not FeeTimingConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description='Switch to Testing Mode (16 min / 1 hour)')
    def enable_testing_timings_16m_1h(self, request, queryset):
        cfg = FeeTimingConfig.get_solo()
        cfg.admission_link_expiry_minutes = 16
        cfg.fee_escalation_after_minutes = 16
        cfg.first_remaining_link_expiry_minutes = 16
        cfg.second_remaining_link_expiry_minutes = 60
        cfg.save()
        self.message_user(
            request,
            'Testing Mode enabled: Admission/1st link & escalation = 16 minutes; 2nd link = 60 minutes (1 hour).',
        )

    @admin.action(description='Restore Production Defaults (24 hours / 15 days)')
    def restore_production_timings_24h_15d(self, request, queryset):
        cfg = FeeTimingConfig.get_solo()
        cfg.admission_link_expiry_minutes = 1440
        cfg.fee_escalation_after_minutes = 1440
        cfg.first_remaining_link_expiry_minutes = 1440
        cfg.second_remaining_link_expiry_minutes = 21600
        cfg.remaining_fee_window_days = 15
        cfg.save()
        self.message_user(
            request,
            'Production defaults restored: 24 hours (1440 min) and 15 days (21600 min).',
        )

    @admin.action(description='Run expired links & fee escalation sweep now')
    def run_escalation_and_expiry_sweep_now(self, request, queryset):
        from fees.tasks import process_24h_fee_escalation_and_expired_links
        result = process_24h_fee_escalation_and_expired_links()
        self.message_user(
            request,
            f"Sweep completed — Escalated: {result['escalated_count']}, Expired links processed: {result['expired_links_processed']}.",
        )

@admin.register(InstallmentPlan)
class InstallmentPlanAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'student_fee', 'installment_months', 'charge_percentage',
        'per_installment_amount', 'token_deducted', 'total_amount_after_installment',
        'created_by', 'status', 'approved_by', 'approved_at', 'rejection_reason', 'created_at',
    )
    list_filter = ('student_fee', 'status', 'installment_months', 'approved_at', 'created_by', 'created_at', 'approved_by',)

@admin.register(InstallmentItem)
class InstallmentItemAdmin(admin.ModelAdmin):
    list_display = ('id', 'plan', 'original_amount', 'token_deducted', 'amount', 'due_date', 'is_paid', 'paid_at',)
    list_filter = ('is_paid', 'due_date', 'paid_at', 'plan',)

@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'student', 'student_fee', 'amount', 'payment_mode',
        'transaction_ref', 'status', 'receipt_number', 'payment_date',
        'payment_proof', 'payment_document', 'verified_by', 'verified_at',
        'recorded_by', 'note',
    )
    list_filter = (
        'status', 'payment_mode', 'payment_date', 'verified_at',
        'student_fee', 'recorded_by', 'verified_by',
    )
    search_fields = ('receipt_number', 'transaction_ref', 'student__first_name', 'student__surname', 'note')
    ordering = ['-created_at']
    date_hierarchy = 'payment_date'

@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    list_display = ('id', 'payment', 'amount', 'reason', 'processed_by', 'status', 'created_at',)
    list_filter = ('payment', 'created_at', 'status', 'processed_by',)

@admin.register(BankAccount)
class BankAccountAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'name', 'bank_name', 'account_number', 'ifsc_code', 'branch_name',
        'razorpay_account_key', 'razorpay_account_id', 'is_active', 'has_limit',
        'max_payment_amount', 'credited_amount', 'total_credited_amount',
        'remaining_capacity', 'last_reset_at', 'created_at',
    )
    search_fields = ('name', 'bank_name', 'account_number', 'razorpay_account_key')
    list_filter = ('created_at', 'is_active', 'has_limit', 'razorpay_account_key')
