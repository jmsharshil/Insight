from decimal import Decimal
from django.db import models
from django.conf import settings
import uuid
from leads.models import ATTEMPT_TYPE_CHOICES, GROUP_MODULE_CHOICES

# ── Choice constants ────────────────────────────────────────────────────────────
PAYMENT_MODE_CHOICES = [
    ('cash',    'Cash'),
    ('online',  'Online Transfer'),
    ('cheque',  'Cheque'),
    ('dd',      'Demand Draft'),
    ('upi',     'UPI'),
]

PAYMENT_STATUS_CHOICES = [
    ('approval_pending', 'Approval Pending'),
    ('received', 'Received'),
    ('collected', 'Collected'),
    ('deposited', 'Deposited'),
    ('credited', 'Credited'),
    ('bounced', 'Bounced'),
    ('level_1_approved', 'Level 1 Approved'),
    ('approved', 'Approved'),
    ('verified', 'Verified'),
    ('rejected', 'Rejected'),
]

FINAL_APPROVED_PAYMENT_STATUSES = ('verified', 'approved', 'credited')
PENDING_PAYMENT_STATUSES = ('approval_pending', 'received', 'collected', 'deposited', 'level_1_approved')

FEE_STATUS_CHOICES = [
    ('approval_pending', 'Approval Pending'),
    ('partial', 'Partial'),
    ('paid',    'Paid'),
    ('overdue', 'Overdue'),
]

ICSI_FEE_STATUS_CHOICES = [
    ('not_applicable', 'Not Applicable'),
    ('pending', 'Pending'),
    ('partial', 'Partial'),
    ('paid', 'Paid'),
]

PAYMENT_FEE_TYPE_CHOICES = [
    ('institute', 'Institute Fee'),
    ('icsi', 'ICSI Fee'),
]

INSTALLMENT_PLAN_STATUS_CHOICES = [
    ('pending_approval', 'Pending Approval'),
    ('approved',        'Approved'),
    ('rejected',        'Rejected'),
    ('active',          'Active'),
    ('completed',       'Completed'),
]

REFUND_STATUS_CHOICES = [
    ('approval_pending', 'Approval Pending'),
    ('completed', 'Completed'),
    ('rejected',  'Rejected'),
]


# ═══════════════════════════════════════════════════════════════════════════════
#  Fee Structure
# ═══════════════════════════════════════════════════════════════════════════════

class FeeStructure(models.Model):
    """Defines the fee for a particular course/batch."""
    id          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name        = models.CharField(max_length=200, blank=True)
    course      = models.ForeignKey(
        'batches.Course', on_delete=models.CASCADE,
        related_name='fee_structures', null=True, blank=True,
    )
    batch       = models.ForeignKey(
        'batches.Batch', on_delete=models.CASCADE,
        related_name='fee_structures', null=True, blank=True,
    )
    level       = models.ForeignKey(
        'batches.CourseLevel', on_delete=models.CASCADE,
        related_name='fee_structures', null=True, blank=True,
    )
    syllabus    = models.ForeignKey(
        'batches.Syllabus', on_delete=models.SET_NULL,
        related_name='fee_structures', null=True, blank=True,
        verbose_name='Syllabus'
    )
    attempt     = models.CharField(max_length=10, choices=ATTEMPT_TYPE_CHOICES, blank=True,null=True)
    # Only for CS Executive / CS Professional
    group_module = models.CharField(max_length=20, choices=GROUP_MODULE_CHOICES, blank=True,null=True)
    year        = models.PositiveSmallIntegerField(null=True, blank=True)
    total_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text='Auto-calculated as sum of components below'
    )
    # Fee type breakdown (total_amount is auto-calculated as sum of these)
    icsi_registration_fees = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='ICSI Registration Fees'
    )
    icsi_exam_fees = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='ICSI Exam Fees'
    )
    token_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Token Amount'
    )
    icsi_registration_fees_via_cseet = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='ICSI Registration Fees via CSEET'
    )
    icsi_registration_fees_direct = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='ICSI Registration Fees Direct'
    )
    institute_fees_all_modules = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Institute Fees for All Modules'
    )
    institute_fees_module_1 = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Institute Fees for Module 1'
    )
    institute_fees_module_2 = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Institute Fees for Module 2'
    )
    institute_fees_module_3 = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Institute Fees for Module 3'
    )
    institute_fees_module_4 = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Institute Fees for Module 4'
    )
    institute_fees_module_5 = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name='Institute Fees for Module 5'
    )
    after_24_hours_till_15_days_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='After 24 Hours Till 15 Days Amount'
    )
    installment_months = models.JSONField(
        default=list, blank=True,
        verbose_name='Installment Months Options',
        help_text='List of allowed installment month durations, e.g. [2, 4, 6].',
    )
    installment_charge_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('1.00'),
        verbose_name='Per-Installment Charge (%)',
        help_text='Percentage charge of base amount added per installment (default 1.00%).',
    )
    schofee_processing_fee_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('1.00'),
        verbose_name='SchoFee Processing Fee (%)',
        help_text='Overall SchoFee processing fee percentage applied on base (Institute Fee + ICSI Fees). Default 1.00%.',
    )
    course_tenure = models.PositiveSmallIntegerField(
        null=True, blank=True,
        verbose_name='Course Tenure (Months)',
        help_text='Course duration in months sent as courseTenure to all SchoFee courses created from this fee structure.',
    )
    description = models.TextField(blank=True)
    is_active   = models.BooleanField(default=True)
    is_combo = models.BooleanField(
        default=False,
        help_text='Use this fee structure for CSEET + CS Executive combo admissions.',
    )
    created_by  = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='created_fee_structures',
    )
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        db_table  = 'fee_structures'
        ordering  = ['-created_at']
        indexes = [
            models.Index(fields=['course', 'is_active']),
            models.Index(fields=['batch', 'is_active']),
        ]

    def __str__(self):
        return f"{self.name} — ₹{self.total_amount}"

    @property
    def modules_count(self):
        """Count of active modules belonging to this fee structure's syllabus."""
        if self.syllabus_id and self.syllabus:
            return self.syllabus.modules.filter(is_active=True).count()
        return 0

    @property
    def syllabus_modules(self):
        """List of active module summaries for this fee structure's syllabus."""
        if self.syllabus_id and self.syllabus:
            return list(self.syllabus.modules.filter(is_active=True).order_by('order', 'name').values('id', 'name', 'order', 'description'))
        return []

    def save(self, *args, **kwargs):
        # Auto-sync level and course from syllabus if missing
        if self.syllabus_id and self.syllabus:
            if not self.level_id and self.syllabus.level_id:
                self.level = self.syllabus.level
            if not self.course_id and self.syllabus.level and self.syllabus.level.course_id:
                self.course = self.syllabus.level.course

        # Auto-sync course from level if missing
        if not self.course_id and self.level_id and self.level:
            self.course = self.level.course

        # Auto-generate name if not explicitly provided (matching Batch name logic)
        if not self.name:
            from django.utils import timezone

            # Resolve year
            year = self.year
            if not year and self.batch_id and self.batch:
                year = getattr(self.batch, 'attempt_year', None) or (self.batch.start_date.year if self.batch.start_date else None)
            if not year and self.attempt:
                try:
                    from batches.services import get_exam_attempt_year
                    course_type_for_year = 'cseet'
                    if self.level_id and self.level and self.level.name:
                        course_type_for_year = self.level.name.strip().replace(' ', '_').lower()
                    elif self.course_id and self.course:
                        course_type_for_year = getattr(self.course, 'course_type', None) or 'cseet'
                    year = get_exam_attempt_year(
                        course=course_type_for_year,
                        batch_attempt=self.attempt,
                        group_module=self.group_module or '',
                        form_date=timezone.now().date(),
                    )
                except Exception:
                    year = timezone.now().year
            if not year:
                year = timezone.now().year

            if not self.year:
                self.year = year

            # Resolve course_type
            course_type = None
            if self.level_id and self.level and self.level.name:
                course_type = self.level.name.strip().replace(' ', '_')
            if not course_type and self.course:
                course_type = getattr(self.course, 'course_type', None)
            if not course_type and self.course:
                first_level = self.course.levels.filter(is_active=True).first()
                if first_level:
                    course_type = first_level.name.strip().replace(' ', '_')
            if not course_type and self.course and self.course.name:
                course_type = self.course.name.strip().replace(' ', '_')
            if not course_type and self.batch_id and self.batch and self.batch.course:
                course_type = getattr(self.batch.course, 'course_type', None) or self.batch.course.name.strip().replace(' ', '_')
            if not course_type:
                course_type = 'standard'

            # Group module & attempt
            group_module = (self.group_module or (self.batch.group_module if self.batch_id and self.batch else '')) or ''
            attempt = (self.attempt or (self.batch.batch_attempt if self.batch_id and self.batch else '')) or ''

            # Branch (if batch has branch or created_by has branch)
            branch = None
            if self.batch_id and self.batch and self.batch.branch:
                branch = self.batch.branch
            elif self.created_by_id and hasattr(self.created_by, 'branch') and self.created_by.branch:
                branch = self.created_by.branch

            branch_prefix = ''
            if branch and getattr(branch, 'name', None):
                try:
                    parts = branch.name.split('-')
                    if len(parts) >= 2:
                        bseq = parts[-1]
                        branch_prefix = f"{bseq.lstrip('0') or '0'}".upper()
                    else:
                        branch_prefix = f"{branch.name[:4]}".upper()
                except Exception:
                    branch_prefix = 'BXX'

            ct_upper = str(course_type).upper() if course_type else ""
            attempt_upper = str(attempt).upper() if attempt and attempt.lower() != 'unknown' else ""
            year_str = str(year)[-2:] if year else ""
            gm_upper = str(group_module).upper() if group_module else ""
            branch_prefix = branch_prefix.strip()

            base_parts = [branch_prefix, ct_upper, attempt_upper, year_str, gm_upper]
            base_prefix = '_'.join(p for p in base_parts if p)
            if self.is_combo and 'COMBO' not in base_parts:
                base_prefix = '_'.join(p for p in [base_prefix, 'COMBO'] if p)

            # Use base_prefix directly as the name (no sequence number suffix).
            # Only add a numeric suffix (_2, _3, ...) if the name already exists.
            candidate_name = base_prefix if base_prefix else 'FEE'
            if FeeStructure.objects.filter(name=candidate_name).exclude(pk=self.pk).exists():
                suffix = 2
                while FeeStructure.objects.filter(name=f"{candidate_name}_{suffix}").exclude(pk=self.pk).exists():
                    suffix += 1
                candidate_name = f"{candidate_name}_{suffix}"

            self.name = candidate_name

        super().save(*args, **kwargs)


SCHOFEE_COURSE_SYNC_STATUS_CHOICES = [
    ('pending', 'Pending Sync'),
    ('synced', 'Synced to SchoFee'),
    ('failed', 'Sync Failed'),
]


class FeeStructureMonthPlan(models.Model):
    """
    Auto-generated month-wise sub fee structure for each month selected in
    `FeeStructure.installment_months` (e.g. [2, 4] -> 2 sub-structures: 2M and 4M).

    Stores both:
      - Institute installment totals (based on institute fee only)
      - SchoFee course totals (based on institute fee + ICSI fees + 1% per installment
        on base + 1% overall processing fee on base)
      - SchoFee course creation / sync metadata so each selected month creates its
        corresponding course on SchoFee via a single sync call.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    fee_structure = models.ForeignKey(
        FeeStructure,
        on_delete=models.CASCADE,
        related_name='month_plans',
    )
    months = models.PositiveSmallIntegerField(
        help_text='Installment tenure in months (e.g. 2, 4, 6).',
    )
    name = models.CharField(
        max_length=240,
        blank=True,
        help_text='Auto-generated month-wise sub-structure / SchoFee course name (e.g. CSEET_JUNE_27_2M).',
    )
    course_code = models.CharField(
        max_length=100,
        blank=True,
        help_text='Course code used when creating this month-wise course on SchoFee.',
    )

    # Institute installment breakdown (institute fee only, ICSI kept separate)
    institute_base_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    installment_charge_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('1.00'))
    institute_per_installment_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    institute_total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))

    # SchoFee breakdown (includes ICSI fees + 1% per installment on base + 1% processing fee on base)
    icsi_fees_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    schofee_base_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    schofee_processing_fee_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('1.00'))
    schofee_processing_fee_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    schofee_per_installment_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    schofee_total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))

    # SchoFee Create Course sync state
    schofee_course_id = models.CharField(
        max_length=64, blank=True, null=True, db_index=True,
        help_text='Course UUID returned by SchoFee Create Course API.',
    )
    schofee_sync_status = models.CharField(
        max_length=20,
        choices=SCHOFEE_COURSE_SYNC_STATUS_CHOICES,
        default='pending',
    )
    schofee_synced_at = models.DateTimeField(null=True, blank=True)
    schofee_sync_error = models.TextField(blank=True, default='')

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'fee_structure_month_plans'
        ordering = ['months']
        unique_together = ('fee_structure', 'months')
        indexes = [
            models.Index(fields=['fee_structure', 'is_active']),
            models.Index(fields=['schofee_sync_status']),
        ]

    def __str__(self):
        return f"{self.name or self.fee_structure.name} ({self.months}M) — SchoFee ₹{self.schofee_total_amount}"


# ═══════════════════════════════════════════════════════════════════════════════
#  Student Fee (instance of a fee structure applied to a student)
# ═══════════════════════════════════════════════════════════════════════════════

class StudentFee(models.Model):
    """Links a student to a fee structure with computed amounts."""
    id             = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student        = models.ForeignKey(
        'students.Student', on_delete=models.CASCADE,
        related_name='student_fees',
    )
    fee_structure  = models.ForeignKey(
        FeeStructure, on_delete=models.CASCADE,
        related_name='student_fees',
    )
    total_amount   = models.DecimalField(max_digits=10, decimal_places=2)
    discount       = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount_reason = models.CharField(max_length=255, blank=True)
    amount_paid    = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    status         = models.CharField(max_length=20, choices=FEE_STATUS_CHOICES, default='approval_pending')
    icsi_total_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text='Total ICSI fees payable through institute (registration + exam fees). Kept separate from institute fees.',
    )
    icsi_amount_paid = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text='Approved/verified ICSI fees paid in cash.',
    )
    icsi_status = models.CharField(
        max_length=20, choices=ICSI_FEE_STATUS_CHOICES, default='not_applicable',
    )
    token_paid_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Timestamp when the initial token payment was approved / student enrolled (24-hour fee window starts here).',
    )
    original_total_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Original total_amount before 24-hour fee escalation or installment charges were applied.',
    )
    total_fees_after_installment = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Final total institute fees stored after an approved institute installment plan is applied.',
    )
    after_24h_fee_applied = models.BooleanField(
        default=False,
        help_text='True once total_amount has been escalated to FeeStructure.after_24_hours_till_15_days_amount after 24 hours.',
    )
    after_24h_fee_applied_at = models.DateTimeField(null=True, blank=True)
    due_date       = models.DateField(null=True, blank=True)
    created_at     = models.DateTimeField(auto_now_add=True)
    updated_at     = models.DateTimeField(auto_now=True)

    class Meta:
        db_table  = 'student_fees'
        ordering  = ['-created_at']
        indexes   = [
            models.Index(fields=['student', 'status']),
            models.Index(fields=['status', 'due_date']),
            models.Index(fields=['-created_at']),
        ]

    def __str__(self):
        return f"{self.student.full_name} — {self.fee_structure.name} — {self.status}"

    @property
    def amount_due(self):
        return self.total_amount - self.discount - self.amount_paid

    @property
    def icsi_amount_due(self):
        return max(Decimal('0'), Decimal(str(self.icsi_total_amount or 0)) - Decimal(str(self.icsi_amount_paid or 0)))


# ═══════════════════════════════════════════════════════════════════════════════
#  Installment Plan & Items
# ═══════════════════════════════════════════════════════════════════════════════

class InstallmentPlan(models.Model):
    id               = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student_fee      = models.ForeignKey(
        StudentFee, on_delete=models.CASCADE,
        related_name='installment_plans',
    )
    installment_months = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text='Number of monthly installments selected from FeeStructure.installment_months.',
    )
    charge_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        help_text='Percentage charge applied per installment (e.g. 1.00 for 1%).',
    )
    base_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Institute fee amount before installment charges.',
    )
    per_installment_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Rounded gross amount per installment before token deduction.',
    )
    token_deducted = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        help_text='Admission token amount deducted from the 1st installment (with overflow carried to subsequent installments).',
    )
    total_amount_after_installment = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Total institute fees after applying installment charges.',
    )
    created_by       = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='created_installment_plans',
    )
    status           = models.CharField(
        max_length=20, choices=INSTALLMENT_PLAN_STATUS_CHOICES,
        default='pending_approval',
    )
    approved_by      = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='approved_installment_plans',
    )
    approved_at      = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    created_at       = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table  = 'installment_plans'
        ordering  = ['-created_at']
        indexes = [
            models.Index(fields=['student_fee', 'status']),
            models.Index(fields=['-created_at']),
        ]

    def __str__(self):
        return f"Plan for {self.student_fee} — {self.status}"


class InstallmentItem(models.Model):
    id              = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan            = models.ForeignKey(
        InstallmentPlan, on_delete=models.CASCADE,
        related_name='items',
    )
    original_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Gross installment amount before token deduction.',
    )
    token_deducted  = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0.00'),
        help_text='Token amount deducted from this installment item.',
    )
    amount          = models.DecimalField(max_digits=10, decimal_places=2)
    due_date        = models.DateField()
    is_paid         = models.BooleanField(default=False)
    paid_at         = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table  = 'installment_items'
        ordering  = ['due_date']
        indexes = [
            models.Index(fields=['plan', 'is_paid']),
            models.Index(fields=['due_date', 'is_paid']),
        ]

    def __str__(self):
        return f"{self.plan} — ₹{self.amount} due {self.due_date}"


# ═══════════════════════════════════════════════════════════════════════════════
#  Payment
# ═══════════════════════════════════════════════════════════════════════════════

def generate_receipt_number():
    """Auto-generate a unique receipt number: RCT-{YYYY}{MM}-{seq}."""
    from django.utils import timezone
    now = timezone.now()
    prefix = f"RCT-{now.strftime('%Y%m')}"
    last = Payment.objects.filter(
        receipt_number__startswith=prefix
    ).order_by('-receipt_number').first()
    if last and last.receipt_number:
        try:
            seq = int(last.receipt_number.split('-')[-1]) + 1
        except (ValueError, IndexError):
            seq = 1
    else:
        seq = 1
    return f"{prefix}-{seq:04d}"


class Payment(models.Model):
    id                = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    student           = models.ForeignKey(
        'students.Student', on_delete=models.CASCADE,
        related_name='payments',
        null=True, blank=True,
    )
    admission         = models.ForeignKey(
        'onboarding.Admission', on_delete=models.CASCADE,
        null=True, blank=True, related_name='payments',
    )
    student_fee       = models.ForeignKey(
        StudentFee, on_delete=models.CASCADE,
        related_name='payments',
        null=True, blank=True,
    )
    installment_item  = models.ForeignKey(
        InstallmentItem, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='payments',
    )
    amount            = models.DecimalField(max_digits=10, decimal_places=2)
    fee_type          = models.CharField(
        max_length=20, choices=PAYMENT_FEE_TYPE_CHOICES, default='institute',
        db_index=True,
        help_text="Distinguishes regular institute fee payments from separate ICSI fee payments.",
    )
    payment_mode      = models.CharField(max_length=20, choices=PAYMENT_MODE_CHOICES)
    transaction_ref   = models.CharField(max_length=100, blank=True)
    payment_proof     = models.FileField(
        upload_to='payments/proofs/', null=True, blank=True,
    )
    payment_document  = models.FileField(
        upload_to='payments/documents/', null=True, blank=True,
    )
    status            = models.CharField(
        max_length=20, choices=PAYMENT_STATUS_CHOICES, default='approval_pending',
    )
    receipt_number    = models.CharField(
        max_length=50, unique=True, blank=True,
    )
    recorded_by       = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='recorded_payments',
    )
    verified_by       = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='verified_payments',
    )
    verified_at       = models.DateTimeField(null=True, blank=True)
    payment_date      = models.DateField()
    note              = models.TextField(blank=True)

    # ── Cheque Lifecycle Details ─────────────────────────────────────────────
    payer_bank_name      = models.CharField(max_length=200, blank=True, help_text="Payer's bank name printed on the cheque.")
    cheque_number        = models.CharField(max_length=100, blank=True, help_text="Cheque number.")
    name_on_cheque       = models.CharField(max_length=200, blank=True, help_text="Account holder / drawer name on the cheque.")
    cheque_date          = models.DateField(null=True, blank=True, help_text="Date written on the cheque.")
    deposited_amount     = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Amount deposited via cheque.")
    deposit_bank_account = models.ForeignKey(
        'BankAccount', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='deposited_cheque_payments',
        help_text="Institute bank account where the cheque was deposited.",
    )
    deposit_date         = models.DateField(null=True, blank=True, help_text="Date the cheque was deposited in bank.")
    deposit_slip         = models.FileField(upload_to='payments/deposit_slips/', null=True, blank=True)
    collected_at         = models.DateTimeField(null=True, blank=True)
    deposited_at         = models.DateTimeField(null=True, blank=True)
    credited_at          = models.DateTimeField(null=True, blank=True)
    bounced_at           = models.DateTimeField(null=True, blank=True)
    bounce_reason        = models.TextField(blank=True)

    created_at        = models.DateTimeField(auto_now_add=True)
    updated_at        = models.DateTimeField(auto_now=True)

    class Meta:
        db_table  = 'payments'
        ordering  = ['-created_at']
        indexes   = [
            models.Index(fields=['student', 'status']),
            models.Index(fields=['admission', 'status']),
            models.Index(fields=['payment_date']),
            models.Index(fields=['receipt_number']),
            models.Index(fields=['status', 'payment_date']),
            models.Index(fields=['student_fee', 'status']),
            models.Index(fields=['student_fee', 'fee_type', 'status']),
        ]

    def __str__(self):
        name = self.student.full_name if self.student else (f"{self.admission.first_name} {self.admission.surname}".strip() if self.admission else "Applicant")
        return f"{self.receipt_number} — {name} — ₹{self.amount}"

    def save(self, *args, **kwargs):
        is_new = self._state.adding
        old_status = None
        if not is_new:
            try:
                old_status = Payment.objects.get(pk=self.pk).status
            except Payment.DoesNotExist:
                old_status = None
        
        if not self.receipt_number:
            self.receipt_number = generate_receipt_number()
        super().save(*args, **kwargs)
        
        # Auto-update student fee status when payment is created or status changes
        if self.student_fee_id:
            from fees.utils import update_student_fee_status
            update_student_fee_status(self.student_fee_id)


# ═══════════════════════════════════════════════════════════════════════════════
#  Refund
# ═══════════════════════════════════════════════════════════════════════════════

class Refund(models.Model):
    id            = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payment       = models.ForeignKey(
        Payment, on_delete=models.CASCADE,
        related_name='refunds',
    )
    amount        = models.DecimalField(max_digits=10, decimal_places=2)
    reason        = models.TextField()
    processed_by  = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='processed_refunds',
    )
    status        = models.CharField(
        max_length=20, choices=REFUND_STATUS_CHOICES, default='approval_pending',
    )
    created_at    = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table  = 'refunds'
        ordering  = ['-created_at']
        indexes = [
            models.Index(fields=['payment', 'status']),
            models.Index(fields=['-created_at']),
        ]

    def __str__(self):
        return f"Refund ₹{self.amount} for {self.payment.receipt_number} — {self.status}"


# ═══════════════════════════════════════════════════════════════════════════════
#  Fee Timing Config (Singleton — editable from Django Admin for testing & prod)
# ═══════════════════════════════════════════════════════════════════════════════

class FeeTimingConfig(models.Model):
    """
    Singleton configuration editable in Django Admin to control Razorpay link expiry
    and the post-token fee escalation window (e.g. 24h / 15d in prod, 16 min / 1h for testing).
    """
    admission_link_expiry_minutes = models.PositiveIntegerField(
        default=1440,
        help_text="Expiry in minutes for Admission Form Razorpay links (default: 1440 = 24 hours; testing: 16). Razorpay minimum is 15 min.",
    )
    fee_escalation_after_minutes = models.PositiveIntegerField(
        default=1440,
        help_text="Minutes after token payment before fee escalates to 'after_24_hours_till_15_days_amount' (default: 1440 = 24 hours; testing: 16).",
    )
    first_remaining_link_expiry_minutes = models.PositiveIntegerField(
        default=1440,
        help_text="Expiry in minutes for the 1st post-token remaining-fee Razorpay link (default: 1440 = 24 hours; testing: 16). Razorpay minimum is 15 min.",
    )
    second_remaining_link_expiry_minutes = models.PositiveIntegerField(
        default=21600,
        help_text="Expiry in minutes for the 2nd post-escalation & installment Razorpay links (default: 21600 = 15 days; testing: 60 = 1 hour). Razorpay minimum is 15 min.",
    )
    remaining_fee_window_days = models.PositiveIntegerField(
        default=15,
        help_text="Days shown in the finance-rule notice & token terms note (default: 15).",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'fee_timing_config'
        verbose_name = 'Fee Timing & Link Expiry Config'
        verbose_name_plural = 'Fee Timing & Link Expiry Config'

    def __str__(self):
        return (
            f"Fee Timing Config (Escalation: {self.fee_escalation_after_minutes}m | "
            f"1st Link: {self.first_remaining_link_expiry_minutes}m | "
            f"2nd Link: {self.second_remaining_link_expiry_minutes}m)"
        )

    def clean(self):
        from django.core.exceptions import ValidationError
        errors = {}
        for field in (
            'admission_link_expiry_minutes',
            'first_remaining_link_expiry_minutes',
            'second_remaining_link_expiry_minutes',
        ):
            val = getattr(self, field, None)
            if val is not None and val < 16:
                errors[field] = 'Must be at least 16 minutes (Razorpay requires expire_by >= 15 minutes in the future).'
        if self.fee_escalation_after_minutes is not None and self.fee_escalation_after_minutes < 1:
            errors['fee_escalation_after_minutes'] = 'Must be at least 1 minute.'
        if self.remaining_fee_window_days is not None and self.remaining_fee_window_days < 1:
            errors['remaining_fee_window_days'] = 'Must be at least 1 day.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


# ═══════════════════════════════════════════════════════════════════════════════
#  Bank Account (for fee category mapping)
# ═══════════════════════════════════════════════════════════════════════════════

class BankAccount(models.Model):
    """Bank accounts that can be mapped to fee structures for payment tracking."""
    id               = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name        = models.CharField(max_length=200)
    bank_name   = models.CharField(max_length=200)
    account_number = models.CharField(max_length=50)
    ifsc_code   = models.CharField(max_length=15)
    branch_name = models.CharField(max_length=200, blank=True)
    m_id      = models.CharField(max_length=100, blank=True, null=True, help_text="UPI ID for generating UPI payment links")
    razorpay_account_id = models.CharField(max_length=100, blank=True, null=True, help_text="Razorpay Linked Account ID (e.g. acc_...) for Route transfers")
    razorpay_account_key = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="Razorpay account alias in .env/settings (e.g. 'acc1', 'acc2', 'acc3', 'acc4') for direct multi-account links",
    )
    is_active   = models.BooleanField(default=True)
    has_limit   = models.BooleanField(
        default=False,
        help_text="Whether a payment limit is enforced on this bank account.",
    )
    max_payment_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Total account limit (remains unchanged as cheques are credited).",
    )
    credited_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        help_text="Amount credited into this bank account in the current limit cycle.",
    )
    total_credited_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal('0.00'),
        help_text="Lifetime total amount credited into this bank account across all cycles.",
    )
    remaining_capacity = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Remaining account capacity (max_payment_amount - credited_amount).",
    )
    last_reset_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Timestamp when this account's limit cycle was last auto-reset.",
    )
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table  = 'bank_accounts'
        ordering  = ['name']
        indexes = [
            models.Index(fields=['is_active']),
        ]

    def __str__(self):
        return f"{self.name} — {self.bank_name} ({self.account_number})"

    @property
    def is_limit_reached(self):
        """Return True if a limit is enabled and remaining capacity is exhausted (<= 0)."""
        if not self.has_limit or self.max_payment_amount is None:
            return False
        if self.remaining_capacity is not None:
            return Decimal(str(self.remaining_capacity)) <= Decimal('0.00')
        return Decimal(str(self.credited_amount or 0)) >= Decimal(str(self.max_payment_amount))

    @property
    def is_available_for_credit(self):
        """Return True if this account is active and still has open capacity for credit."""
        return bool(self.is_active) and not self.is_limit_reached

    def save(self, *args, **kwargs):
        if not self.has_limit:
            self.max_payment_amount = None
            self.remaining_capacity = None
        elif self.max_payment_amount is not None:
            credited = Decimal(str(self.credited_amount or 0))
            self.remaining_capacity = max(
                Decimal('0.00'),
                Decimal(str(self.max_payment_amount)) - credited,
            )
        else:
            self.remaining_capacity = None
        super().save(*args, **kwargs)

    @classmethod
    def reset_all_limited_accounts_if_exhausted(cls):
        """
        If all active bank accounts with has_limit=True have reached capacity
        (remaining_capacity <= 0), reset credited_amount to 0 and restore
        remaining_capacity to max_payment_amount for all of them.

        Must be called inside a transaction.atomic() block.
        Returns True if a cycle reset was performed, False otherwise.
        """
        from django.utils import timezone

        limited_accounts = list(
            cls.objects.select_for_update().filter(
                is_active=True,
                has_limit=True,
                max_payment_amount__isnull=False,
            )
        )
        if not limited_accounts:
            return False

        if not all(acc.is_limit_reached for acc in limited_accounts):
            return False

        now = timezone.now()
        for acc in limited_accounts:
            acc.credited_amount = Decimal('0.00')
            acc.remaining_capacity = acc.max_payment_amount
            acc.last_reset_at = now
            acc.save(update_fields=['credited_amount', 'remaining_capacity', 'last_reset_at'])
        return True

    def is_under_threshold(self, amount):
        """Return True if no limit is enabled or credited/verified payments in the current cycle plus amount is <= max_payment_amount."""
        if not self.has_limit or self.max_payment_amount is None:
            return True
        if self.is_limit_reached:
            return False

        from django.utils import timezone
        from .models import Payment
        from django.db.models import Sum

        now = timezone.now()
        if now.month >= 4:
            start_date = now.replace(month=4, day=1, hour=0, minute=0, second=0, microsecond=0)
            end_date = now.replace(year=now.year + 1, month=4, day=1, hour=0, minute=0, second=0, microsecond=0)
        else:
            start_date = now.replace(year=now.year - 1, month=4, day=1, hour=0, minute=0, second=0, microsecond=0)
            end_date = now.replace(month=4, day=1, hour=0, minute=0, second=0, microsecond=0)

        non_cheque_qs = Payment.objects.filter(
            student__admission__bank_account=self,
            payment_date__gte=start_date.date(),
            payment_date__lt=end_date.date(),
            status__in=FINAL_APPROVED_PAYMENT_STATUSES,
        ).exclude(
            deposit_bank_account__isnull=False,
            status='credited',
        ).exclude(
            deposit_bank_account__isnull=False,
            payment_mode='online',
            status='verified',
        )
        if self.last_reset_at:
            non_cheque_qs = non_cheque_qs.filter(created_at__gte=self.last_reset_at)

        non_cheque_paid = non_cheque_qs.aggregate(total=Sum('amount'))['total'] or Decimal('0')

        total_used = Decimal(str(non_cheque_paid)) + Decimal(str(self.credited_amount or 0))
        return (total_used + Decimal(str(amount))) <= Decimal(str(self.max_payment_amount))
