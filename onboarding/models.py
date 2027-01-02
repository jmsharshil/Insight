from decimal import Decimal
from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator
from django.conf import settings


# ── Re-use choice constants from leads (or duplicate them here if leads app is separate) ──
from leads.models import (
    COURSE_TYPE_CHOICES,
    GROUP_MODULE_CHOICES,
    ATTEMPT_TYPE_CHOICES,
    QUALIFICATION_TYPE_CHOICES,
    BOARD_TYPE_CHOICES,
    MEDIUM_TYPE_CHOICES,
    CATEGORY_TYPE_CHOICES,
    REFERENCE_TYPE_CHOICES,
)

ADMISSION_STATUS_CHOICES = [
    ('form_pending',      'Form Pending'),
    ('payment_pending',   'Payment Pending'),
    ('payment_submitted', 'Payment Submitted'),
    ('rejected',          'Rejected'),
    ('enrolled',          'Enrolled'),
    ('approval_pending',  'Approval Pending'),
    ('approved',          'Approved'),
]

PAYMENT_TYPE_CHOICES = [
    ('full_payment', 'Full Payment'),
    ('token', 'Token Payment'),
    ('finance', 'Installment/Finance'),
]

PAYMENT_CHOICE_CHOICES = [
    ('online', 'Online'),
    ('cash',   'Cash'),
    ('cheque', 'Cheque'),
]

ICSI_FEES_PAYMENT_CHOICES = [
    ('pay_yourself', 'Pay Yourself'),
    ('pay_through_institute', 'Pay through Institute'),
]

GENDER_CHOICES = [
    ('male', 'Male'),
    ('female', 'Female'),
    ('other', 'Other'),
]

# ── 5 Bank Accounts (round-robin assignment) ─────────────────────────────────
BANK_ACCOUNTS = [
    {
        'id': 1,
        'bank_name': 'State Bank of India (SBI)',
        'account_holder': 'Insight Institute Pvt. Ltd.',
        'account_number': '38976542103',
        'ifsc_code': 'SBIN0001234',
        'branch': 'Ashram Road, Ahmedabad',
        'account_type': 'Current Account',
    },
    {
        'id': 2,
        'bank_name': 'HDFC Bank',
        'account_holder': 'Insight Institute Pvt. Ltd.',
        'account_number': '50200045678901',
        'ifsc_code': 'HDFC0000567',
        'branch': 'CG Road, Ahmedabad',
        'account_type': 'Current Account',
    },
    {
        'id': 3,
        'bank_name': 'ICICI Bank',
        'account_holder': 'Insight Institute Pvt. Ltd.',
        'account_number': '123405001234',
        'ifsc_code': 'ICIC0003456',
        'branch': 'Navrangpura, Ahmedabad',
        'account_type': 'Current Account',
    },
    {
        'id': 4,
        'bank_name': 'Bank of Baroda',
        'account_holder': 'Insight Institute Pvt. Ltd.',
        'account_number': '21340100045678',
        'ifsc_code': 'BARB0AHMEDA',
        'branch': 'Law Garden, Ahmedabad',
        'account_type': 'Current Account',
    },
    {
        'id': 5,
        'bank_name': 'Kotak Mahindra Bank',
        'account_holder': 'Insight Institute Pvt. Ltd.',
        'account_number': '9876543210012',
        'ifsc_code': 'KKBK0007890',
        'branch': 'Prahlad Nagar, Ahmedabad',
        'account_type': 'Current Account',
    },
]


def admission_document_path(instance, filename):
    """All admission documents stored under admissions/<id>/documents/"""
    return f"onboarding/media/{instance.id}/documents/{filename}"


class Admission(models.Model):
    admission_code = models.CharField(
        max_length=30,
        unique=True,
        editable=False,
        db_index=True,
        blank=True,
        help_text="Human-readable admission code (for example, IIPS-000001).",
    )

    # ── Optional back-link to a Lead ──────────────────────────────────────────
    # If the student had previously submitted an inquiry, link it here.
    lead = models.OneToOneField(
        'leads.Lead',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='admission',
        help_text="The inquiry lead this admission originated from, if any.",
    )

    # ── Branch Scope ──────────────────────────────────────────────────────────
    branch = models.ForeignKey('branch.Branch',null=True,blank=True,on_delete=models.SET_NULL,related_name='admissions',)

    # ── Personal Info ─────────────────────────────────────────────────────────
    first_name      = models.CharField(max_length=100)
    surname         = models.CharField(max_length=100, blank=True, null=True)
    father_name     = models.CharField(max_length=100, blank=True, null=True)
    mother_name     = models.CharField(max_length=100, blank=True, null=True)
    dob             = models.DateField(blank=True,null=True)
    gender          = models.CharField(max_length=10, choices=GENDER_CHOICES, blank=True, null=True)
    category        = models.CharField(max_length=10, choices=CATEGORY_TYPE_CHOICES, blank=True, null=True)

    # ── Contact ───────────────────────────────────────────────────────────────
    email           = models.EmailField(blank=True, null=True)
    email_parent    = models.EmailField(blank=True, null=True)
    phone_student   = models.CharField(max_length=15)
    phone_student_2 = models.CharField(max_length=15, blank=True)
    phone_father    = models.CharField(max_length=15, blank=True, null=True)
    phone_father_2  = models.CharField(max_length=15, blank=True)

    # ── Address ───────────────────────────────────────────────────────────────
    street    = models.TextField(blank=True, null=True)
    apartment = models.CharField(max_length=100, blank=True)
    city      = models.CharField(max_length=100, blank=True, null=True)
    state     = models.CharField(max_length=100, blank=True, null=True)
    pincode   = models.CharField(max_length=10, blank=True, null=True)
    country   = models.CharField(max_length=100, default='India', blank=True, null=True)

    # ── Course Details ────────────────────────────────────────────────────────
    course        = models.CharField(max_length=20, choices=COURSE_TYPE_CHOICES, blank=True, null=True)
    group_module  = models.CharField(max_length=20, choices=GROUP_MODULE_CHOICES, blank=True, null=True)
    batch_attempt = models.CharField(max_length=10, choices=ATTEMPT_TYPE_CHOICES, blank=True, null=True)
    location      = models.CharField(max_length=100, blank=True, null=True)

    # ── Qualification & Reference ─────────────────────────────────────────────
    qualification = models.CharField(max_length=20, choices=QUALIFICATION_TYPE_CHOICES, blank=True, null=True)
    reference     = models.CharField(max_length=20, choices=REFERENCE_TYPE_CHOICES, blank=True, null=True)
    consent       = models.BooleanField(default=False)
    reference_name = models.CharField(max_length=100,blank=True)

    # ── Incentive Source, School & Role Attribution ───────────────────────────
    incentive_source = models.ForeignKey(
        'incentives.IncentiveSource',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='admissions',
        help_text="Configured incentive source carried from lead or selected on admission form.",
    )
    school = models.ForeignKey(
        'incentives.School',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='admissions',
        help_text="School selected from dropdown when the source requires a school.",
    )
    school_name_manual = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Manually entered school name when the school is not in the dropdown list.",
    )
    tele_caller = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='tele_caller_admissions',
        help_text="Tele Caller attributed to this admission for incentive calculation.",
    )
    counsellor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='counsellor_admissions',
        help_text="Counsellor attributed to this admission for incentive calculation.",
    )
    sales_person = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='sales_person_admissions',
        help_text="Sales Person attributed to this admission for incentive calculation.",
    )
    front_desk = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='front_desk_admissions',
        help_text="Front Desk staff attributed to this admission for incentive calculation.",
    )
    role_attributions = models.JSONField(
        default=dict,
        blank=True,
        help_text="Dynamic mapping of {role_code: user_uuid} for incentive attribution across any staff role.",
    )

    # ── 10th Education ────────────────────────────────────────────────────────
    tenth_medium     = models.CharField(max_length=10, choices=MEDIUM_TYPE_CHOICES, blank=True, null=True)
    tenth_board      = models.CharField(max_length=10, choices=BOARD_TYPE_CHOICES, blank=True, null=True)
    tenth_school     = models.CharField(max_length=200, blank=True, null=True)
    tenth_coaching   = models.CharField(max_length=200, blank=True)
    tenth_percentage = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)
    tenth_percentile = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True)

    # ── 12th Education ────────────────────────────────────────────────────────
    twelfth_medium     = models.CharField(max_length=10, choices=MEDIUM_TYPE_CHOICES, blank=True, null=True)
    twelfth_board      = models.CharField(max_length=10, choices=BOARD_TYPE_CHOICES, blank=True, null=True)
    twelfth_school     = models.CharField(max_length=200, blank=True, null=True)
    twelfth_coaching   = models.CharField(max_length=200, blank=True)
    twelfth_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, blank=True, null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    twelfth_percentile = models.DecimalField(
        max_digits=5, decimal_places=2, blank=True, null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    cseet_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, blank=True, null=True,
        validators=[MinValueValidator(0)],
    )
    cs_executive_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, blank=True, null=True,
        validators=[MinValueValidator(0)],
    )
    cs_professional_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, blank=True, null=True,
        validators=[MinValueValidator(0)],
    )

    # ── Graduation ────────────────────────────────────────────────────────────
    grad_university = models.CharField(max_length=200, blank=True)
    grad_college    = models.CharField(max_length=200, blank=True)
    grad_last_sem   = models.CharField(max_length=200, blank=True)

    # ── Documents (Required) ──────────────────────────────────────────────────
    doc_signature       = models.FileField(upload_to=admission_document_path, blank=True, null=True)
    doc_photo           = models.FileField(upload_to=admission_document_path, blank=True, null=True)
    doc_dob_certificate = models.FileField(upload_to=admission_document_path, blank=True, null=True)
    doc_id_card         = models.FileField(upload_to=admission_document_path, blank=True, null=True)

    # ── Documents (Optional) ──────────────────────────────────────────────────
    doc_tenth_marksheet   = models.FileField(upload_to=admission_document_path, null=True, blank=True)
    doc_twelfth_receipt   = models.FileField(upload_to=admission_document_path, null=True, blank=True)
    doc_twelfth_marksheet = models.FileField(upload_to=admission_document_path, null=True, blank=True)
    doc_category_cert     = models.FileField(upload_to=admission_document_path, null=True, blank=True)
    doc_pan_card          = models.FileField(upload_to=admission_document_path, null=True, blank=True)

    # ── Counsellor Assignment ─────────────────────────────────────────────────
    assigned_counsellor = models.ForeignKey(settings.AUTH_USER_MODEL,null=True,blank=True,on_delete=models.SET_NULL,related_name='assigned_admissions',limit_choices_to={'role': 'counsellor'},help_text="Counsellor assigned to review this admission.",)

    # ── Batch Attempt Year (for auto batch assignment) ───────────────────────
    attempt_year  = models.PositiveSmallIntegerField(null=True, blank=True)
    fee_structure = models.ForeignKey(
        'fees.FeeStructure',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='admissions',
    )
    combo_offer = models.BooleanField(default=False)
    combo_future_batch = models.ForeignKey(
        'batches.Batch', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='combo_admissions',
    )
    
    # ── Payment Options ───────────────────────────────────────────────────────
    payment_type = models.CharField(max_length=20, choices=PAYMENT_TYPE_CHOICES, blank=True, null=True)
    payment_choice = models.CharField(max_length=20, choices=PAYMENT_CHOICE_CHOICES, blank=True, null=True, help_text="Choice of payment method: online, cash, or cheque.")
    icsi_fees_payment = models.CharField(max_length=30, choices=ICSI_FEES_PAYMENT_CHOICES, blank=True, null=True)

    # ── Status & Timestamps ───────────────────────────────────────────────────
    status       = models.CharField(max_length=20, choices=ADMISSION_STATUS_CHOICES, default='form_pending')
    note         = models.TextField(blank=True, help_text="Latest note added during status update.")
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at   = models.DateTimeField(auto_now=True)
    
    #Razor Pay
    razorpay_payment_link = models.URLField(blank=True, null=True)
    razorpay_payment_link_id = models.CharField(max_length=100, blank=True, null=True)
    razorpay_payment_id = models.CharField(max_length=100, blank=True, null=True)
    
    # ── Fee Payment Tracking ──────────────────────────────────────────────────
    bank_account = models.ForeignKey(
        'fees.BankAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='admissions',
        help_text="Bank account assigned for this admission's fee payment (threshold-aware selection).",
    )
    payment_screenshot    = models.FileField(upload_to=admission_document_path, null=True, blank=True)
    transaction_id        = models.CharField(max_length=100, blank=True, help_text="UPI / Bank transaction reference number.")
    payment_note          = models.TextField(blank=True, help_text="Optional note from student regarding payment.")
    payment_submitted_at  = models.DateTimeField(null=True, blank=True)
    payment_amount        = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Amount paid by the student.")
    payment_history       = models.JSONField(default=list, blank=True, help_text="Audit trail of payment links sent, payment attempts, and payments received.")

    class Meta:
        db_table = 'admissions'
        ordering = ['-submitted_at']
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['course']),
            models.Index(fields=['submitted_at']),
            models.Index(fields=['bank_account']),
        ]

    @property
    def phone_mother(self):
        """Map phone_mother to phone_father_2 stored in the database."""
        return self.phone_father_2

    @phone_mother.setter
    def phone_mother(self, value):
        self.phone_father_2 = value or ''

    def __str__(self):
        return f"{self.first_name} {self.surname} | {self.course} | {self.status}"

    def save(self, *args, **kwargs):
        if self.payment_choice == 'check':
            self.payment_choice = 'cheque'
        super().save(*args, **kwargs)

    def get_payment_choice_display(self):
        pc = self.payment_choice
        if pc in ('cheque', 'check'):
            return 'Cheque'
        return dict(PAYMENT_CHOICE_CHOICES).get(pc, str(pc).title() if pc else 'N/A')

    def assign_payment_bank_account(self, bank_account, *, status='payment_pending', note='Form submitted. Waiting for fee payment.'):
        """Assign a bank account only once so subsequent updates keep the original selection."""
        if self.bank_account:
            return False

        self.bank_account = bank_account
        self.status = status
        self.note = note
        self.save(update_fields=['bank_account', 'status', 'note', 'updated_at'])
        return True

    @property
    def is_paid(self):
        """Returns True if user has paid institute fee (via Razorpay or verified payment in Student Fees)."""
        try:
            from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
            if Payment.objects.filter(admission=self, fee_type='institute', status__in=FINAL_APPROVED_PAYMENT_STATUSES).exists():
                return True
            if Payment.objects.filter(admission=self, fee_type='institute').exists():
                return False
        except Exception as e:
            # print("PAID_AMOUNT EXC:", type(e), e)
            pass
        if bool(self.razorpay_payment_id):
            return True
        if hasattr(self, 'student_profile') and self.student_profile:
            try:
                from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
                if Payment.objects.filter(admission=self, fee_type='institute', status__in=FINAL_APPROVED_PAYMENT_STATUSES).exists():
                    return True
                if Payment.objects.filter(student=self.student_profile, fee_type='institute', status__in=FINAL_APPROVED_PAYMENT_STATUSES).exists():
                    return True
                if Payment.objects.filter(student=self.student_profile, fee_type='institute').exists():
                    return False
            except Exception:
                pass
        if self.payment_choice in ('cash', 'cheque', 'check'):
            history = self.payment_history or []
            return any(
                entry.get('event') in ('payment_approved', 'payment_verified')
                and entry.get('fee_type', 'institute') != 'icsi'
                for entry in history
            )
        if self.status in ('enrolled', 'approved') and (self.payment_amount or self.payment_submitted_at or self.transaction_id):
            return True
        return False

    @property
    def is_razorpay_paid(self):
        """Returns True if user made the payment via Razorpay payment link."""
        return bool(self.razorpay_payment_id)

    @property
    def razorpay_payment_status(self):
        """Status of Razorpay payment link: 'paid', 'pending', or 'not_created'."""
        if self.is_razorpay_paid:
            return 'paid'
        if self.razorpay_payment_link:
            return 'pending'
        return 'not_created'

    @property
    def paid_amount(self):
        """Calculates total verified institute fee paid amount for this admission (excludes ICSI fees)."""
        try:
            from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
            from django.db.models import Sum, Q
            q_filter = Q(admission=self, fee_type='institute', status__in=FINAL_APPROVED_PAYMENT_STATUSES)
            try:
                sp = getattr(self, 'student_profile', None)
                if sp:
                    q_filter |= Q(student=sp, fee_type='institute', status__in=FINAL_APPROVED_PAYMENT_STATUSES)
            except Exception:
                pass
            total_verified = Payment.objects.filter(q_filter).aggregate(total=Sum('amount'))['total']
            if total_verified is not None and Decimal(str(total_verified)) > Decimal('0'):
                return Decimal(str(total_verified))
        except Exception as e:
            # print("PAID_AMOUNT EXC:", type(e), e)
            pass

        if self.is_razorpay_paid:
            return Decimal(str(self.payment_amount or self.total_fees or 0))

        if self.is_paid:
            return Decimal(str(self.payment_amount or self.total_fees or 0))

        return Decimal('0')

    @property
    def icsi_fees_total(self):
        """Total ICSI fees payable through institute (50% for SC/ST; 0 if pay_yourself)."""
        try:
            if hasattr(self, 'student_profile') and self.student_profile:
                sf = self.student_profile.student_fees.first()
                if sf and Decimal(str(sf.icsi_total_amount or 0)) > Decimal('0'):
                    return Decimal(str(sf.icsi_total_amount))
        except Exception:
            pass
        try:
            from fees.utils import get_applicable_icsi_fee
            return get_applicable_icsi_fee(self.fee_structure, admission=self)
        except Exception:
            return Decimal('0')

    @property
    def icsi_registration_fees(self):
        """Applicable ICSI registration fees (50% for SC/ST; 0 if pay_yourself)."""
        try:
            from fees.utils import get_icsi_fee_components
            return get_icsi_fee_components(self.fee_structure, admission=self)['icsi_registration_fees']
        except Exception:
            return Decimal('0')

    @property
    def icsi_exam_fees(self):
        """Applicable ICSI exam fees (50% for SC/ST; 0 if pay_yourself)."""
        try:
            from fees.utils import get_icsi_fee_components
            return get_icsi_fee_components(self.fee_structure, admission=self)['icsi_exam_fees']
        except Exception:
            return Decimal('0')

    @property
    def icsi_discount_percent(self):
        """Concession percentage applied to ICSI fees (50 for SC/ST, 0 otherwise)."""
        try:
            from fees.utils import get_icsi_fee_components
            return int(get_icsi_fee_components(self.fee_structure, admission=self)['discount_percent'])
        except Exception:
            return 0

    @property
    def icsi_fees_paid(self):
        """Total approved/verified ICSI fee cash payments for this admission."""
        try:
            from fees.models import Payment, FINAL_APPROVED_PAYMENT_STATUSES
            from django.db.models import Sum, Q
            q_filter = Q(admission=self, fee_type='icsi', status__in=FINAL_APPROVED_PAYMENT_STATUSES)
            try:
                sp = getattr(self, 'student_profile', None)
                if sp:
                    q_filter |= Q(student=sp, fee_type='icsi', status__in=FINAL_APPROVED_PAYMENT_STATUSES)
            except Exception:
                pass
            total_paid = Payment.objects.filter(q_filter).aggregate(total=Sum('amount'))['total']
            return Decimal(str(total_paid or 0))
        except Exception:
            return Decimal('0')

    @property
    def icsi_fees_remaining(self):
        """Remaining ICSI fees payable in cash through institute."""
        return max(Decimal('0'), self.icsi_fees_total - self.icsi_fees_paid)

    @property
    def icsi_fees_status(self):
        """Current ICSI fee status: not_applicable, pending, approval_pending, received, partial, or paid."""
        total = self.icsi_fees_total
        if total <= Decimal('0'):
            return 'not_applicable'
        paid = self.icsi_fees_paid
        pending_statuses = set()
        try:
            from fees.models import Payment, PENDING_PAYMENT_STATUSES
            from django.db.models import Q
            q_filter = Q(admission=self, fee_type='icsi', status__in=PENDING_PAYMENT_STATUSES)
            try:
                sp = getattr(self, 'student_profile', None)
                if sp:
                    q_filter |= Q(student=sp, fee_type='icsi', status__in=PENDING_PAYMENT_STATUSES)
            except Exception:
                pass
            pending_statuses = set(Payment.objects.filter(q_filter).values_list('status', flat=True))
        except Exception:
            pass
        from fees.utils import compute_icsi_fee_status
        return compute_icsi_fee_status(total, paid, pending_statuses=pending_statuses)

    @property
    def scholarship(self):
        """Return the LeadScholarship linked to this admission's lead, if any."""
        if not self.lead_id:
            return None
        try:
            return self.lead.scholarship
        except Exception:
            return None

    @property
    def scholarship_amount(self):
        """Return approved scholarship amount applied to this admission (0.00 if none/pending/rejected)."""
        sch = self.scholarship
        if sch and sch.status == 'approved':
            return Decimal(str(sch.total_scholarship_amount or 0)).quantize(Decimal('0.01'))
        return Decimal('0.00')

    @property
    def scholarship_discount_reason(self):
        """Human-readable discount reason derived from approved scholarship criteria."""
        sch = self.scholarship
        if sch and sch.status == 'approved':
            return sch.discount_reason_text
        return ''

    @property
    def original_total_fees(self):
        """Gross institute fees defined for this admission BEFORE scholarship deduction.
        Resolves module-specific fees (e.g. module_1, module_2, or both/all modules) via _get_module_fee,
        falling back to FeeStructure.total_amount, StudentFee, or course defaults.
        """
        from decimal import Decimal
        if hasattr(self, 'student_profile') and self.student_profile:
            try:
                sf = self.student_profile.student_fees.select_related('fee_structure').first()
                if sf:
                    from fees.utils import sync_student_fee_after_24_hours
                    sync_student_fee_after_24_hours(sf)
                    if getattr(sf, 'after_24h_fee_applied', False) and Decimal(str(sf.total_amount or 0)) > Decimal('0'):
                        return Decimal(str(sf.total_amount))
            except Exception:
                pass

        fs = self.fee_structure
        if fs:
            from onboarding.views import _get_module_fee
            fee = _get_module_fee(
                fs,
                self.group_module,
                icsi_fees_payment=self.icsi_fees_payment,
            )
            if fee > Decimal('0'):
                return fee
            if getattr(fs, 'total_amount', None) and Decimal(str(fs.total_amount)) > Decimal('0'):
                return Decimal(str(fs.total_amount))

        if hasattr(self, 'student_profile') and self.student_profile:
            try:
                sf = self.student_profile.student_fees.first()
                if sf and Decimal(str(sf.total_amount)) > Decimal('0'):
                    return Decimal(str(sf.total_amount))
            except Exception:
                pass

        # Explicit course defaults (never ₹1)
        default_course_fees = {
            'cseet': Decimal('1000'),
            'cs_executive': Decimal('2000'),
            'cs_professional': Decimal('5000'),
        }
        normalized = (getattr(self, 'course', '') or '').strip().lower().replace(' ', '_').replace('-', '_')
        return default_course_fees.get(normalized, Decimal('1000'))

    @property
    def total_fees(self):
        """Net institute fees payable for this admission after deducting any Super Admin-approved scholarship."""
        gross = self.original_total_fees
        approved_sch = self.scholarship_amount
        if approved_sch > Decimal('0'):
            return max(Decimal('0.00'), gross - approved_sch)
        return gross

    def get_effective_payment_amount(self):
        """
        Compute the configured payable amount for this admission based on fee_structure,
        payment_type, and approved scholarship (deducted from institute fees only).
        - token: token_amount (capped at net institute fee if net fee is lower)
        - full_payment: net institute fee (gross institute fee - approved scholarship, >= 0)
        - otherwise: net institute fee
        """
        fs = getattr(self, 'fee_structure', None)
        if not fs:
            return self.total_fees

        from onboarding.views import _get_module_fee
        gross_module_fee = _get_module_fee(
            fs,
            self.group_module,
            icsi_fees_payment=getattr(self, 'icsi_fees_payment', None),
        )
        if gross_module_fee <= Decimal('0'):
            gross_module_fee = Decimal(str(fs.total_amount or 0))
        net_fee = max(Decimal('0.00'), gross_module_fee - self.scholarship_amount)

        if self.payment_type == 'token':
            token_val = Decimal(str(fs.token_amount or 0))
            if token_val > Decimal('0') and net_fee > Decimal('0'):
                return min(token_val, net_fee)
            return Decimal('0.00') if net_fee <= Decimal('0') else token_val
        if self.payment_type == 'full_payment':
            return net_fee
        return net_fee

    @property
    def fee_breakdown(self):
        """Structured fee breakdown showing gross institute fees, scholarship details, net institute fees, and ICSI fees."""
        has_student_fee = False
        if hasattr(self, 'student_profile') and self.student_profile:
            try:
                has_student_fee = self.student_profile.student_fees.exists()
            except Exception:
                has_student_fee = False

        fee_structure_selected = bool(self.fee_structure_id) or has_student_fee
        gross = (
            Decimal(str(self.original_total_fees or 0)).quantize(Decimal('0.01'))
            if fee_structure_selected
            else Decimal('0.00')
        )
        sch = self.scholarship
        approved_sch = self.scholarship_amount
        deducted = min(gross, approved_sch).quantize(Decimal('0.01')) if gross > Decimal('0') else Decimal('0.00')
        net_inst = max(Decimal('0.00'), gross - approved_sch).quantize(Decimal('0.01')) if fee_structure_selected else Decimal('0.00')
        icsi_reg = Decimal(str(self.icsi_registration_fees or 0)).quantize(Decimal('0.01'))
        icsi_exam = Decimal(str(self.icsi_exam_fees or 0)).quantize(Decimal('0.01'))
        icsi_total = Decimal(str(self.icsi_fees_total or 0)).quantize(Decimal('0.01'))
        paid = Decimal(str(self.paid_amount or 0)).quantize(Decimal('0.01'))
        remaining = (
            Decimal(str(self.remaining_fees or 0)).quantize(Decimal('0.01'))
            if fee_structure_selected
            else Decimal('0.00')
        )

        raw_token = Decimal(str(getattr(self.fee_structure, 'token_amount', 0) or 0)).quantize(Decimal('0.01')) if self.fee_structure_id else Decimal('0.00')
        effective_token = (
            min(raw_token, net_inst).quantize(Decimal('0.01'))
            if (raw_token > Decimal('0') and net_inst > Decimal('0'))
            else (Decimal('0.00') if net_inst <= Decimal('0') else raw_token)
        )

        items = []
        if sch is not None:
            for item in sch.scholarship_items:
                entry = {
                    'slot': item['slot'],
                    'criteria': item['criteria'],
                    'criteria_display': item['criteria_display'],
                    'amount': f"{item['amount']:.2f}",
                }
                if item.get('student_reference_name'):
                    entry['student_reference_name'] = item['student_reference_name']
                items.append(entry)

        return {
            'fee_structure_selected': fee_structure_selected,
            'fee_structure_id': str(self.fee_structure_id) if self.fee_structure_id else None,
            'fee_structure_name': self.fee_structure.name if (self.fee_structure_id and self.fee_structure) else None,
            'institute_fees': f"{gross:.2f}",
            'original_total_fees': f"{gross:.2f}",
            'scholarship_status': sch.status if sch else None,
            'scholarship_status_display': sch.get_status_display() if sch else None,
            'scholarship_applied': bool(sch and sch.is_approved and approved_sch > Decimal('0')),
            'scholarship_items': items,
            'student_reference_name': (sch.student_reference_name or None) if sch else None,
            'requested_scholarship_amount': f"{Decimal(str(sch.total_scholarship_amount or 0)):.2f}" if sch else '0.00',
            'approved_scholarship_amount': f"{approved_sch:.2f}",
            'scholarship_amount': f"{approved_sch:.2f}",
            'effective_scholarship_deduction': f"{deducted:.2f}",
            'net_institute_fees': f"{net_inst:.2f}",
            'total_fees': f"{net_inst:.2f}",
            'token_amount': f"{effective_token:.2f}",
            'icsi_registration_fees': f"{icsi_reg:.2f}",
            'icsi_exam_fees': f"{icsi_exam:.2f}",
            'icsi_discount_percent': self.icsi_discount_percent,
            'icsi_fees_total': f"{icsi_total:.2f}",
            'total_payable_fees': f"{(net_inst + icsi_total):.2f}",
            'paid_amount': f"{paid:.2f}",
            'remaining_fees': f"{remaining:.2f}",
        }

    @property
    def remaining_fees(self):
        """
        Calculates remaining fee from total fees:
        - If verified payments exist (paid_amount > 0), returns max(0, total_fees - paid_amount).
        - If payment_type == 'token' (before payment is verified), returns max(0, total_fees - token_amount)
          so the remaining balance after the token payment is reflected.
        - Otherwise returns max(0, total_fees - paid_amount).
        """
        total = self.total_fees
        paid = self.paid_amount
        if paid > Decimal('0'):
            return max(Decimal('0'), total - paid)
        if self.payment_type == 'token':
            token_amt = Decimal(
                str(
                    (getattr(self.fee_structure, 'token_amount', 0) if self.fee_structure else 0)
                    or self.payment_amount
                    or 0
                )
            )
            if Decimal('0') < token_amt < total:
                return max(Decimal('0'), total - token_amt)
        return max(Decimal('0'), total - paid)

    @property
    def token_payment_terms_note(self):
        """
        Notice for token payment: remaining fees must be paid within REMAINING_FEE_WINDOW_DAYS
        or considered as Installment/Finance.
        """
        if self.payment_type == 'token':
            from fees.utils import get_fee_timing_config
            window_days = get_fee_timing_config()['remaining_fee_window_days']
            remaining = self.remaining_fees
            if remaining > 0:
                return f"In {window_days} days you have to pay remaining fees (₹{float(remaining):,.0f}) otherwise it will be considered as Installment/Finance."
            return f"In {window_days} days you have to pay remaining fees otherwise it will be considered as Installment/Finance."
        return None

    def add_payment_history_entry(self, event: str, data: dict):
        """Appends an event entry to payment_history and persists it."""
        from django.utils import timezone
        entry = {
            'event': event,
            'timestamp': timezone.now().isoformat(),
            **data
        }
        history = list(self.payment_history or [])
        history.append(entry)
        self.payment_history = history
        self.save(update_fields=['payment_history', 'updated_at'])

    def update_current_payment_history_entry(self, event: str, data: dict):
        """Update the latest active payment-cycle entry, appending only when none exists.

        Never overwrites terminal failed attempts ('payment_bounced' / 'payment_rejected')
        so that bounced cheques remain preserved in history when a student retries payment.
        """
        from django.utils import timezone

        active_payment_events = {
            'offline_payment_selected',
            'payment_submitted',
            'payment_received',
            'payment_collected',
            'payment_deposited',
            'payment_approval_pending',
            'payment_verified',
            'payment_approved',
        }
        terminal_failed_events = {
            'payment_bounced',
            'payment_rejected',
        }
        history = list(self.payment_history or [])
        match_idx = None
        target_receipt = data.get('receipt_number')
        target_fee_type = data.get('fee_type') or ('icsi' if data.get('payment_type') == 'icsi_fees' else 'institute')

        # 1) Exact match by receipt_number when available (prevents overwriting a different payment's history entry)
        if target_receipt:
            for index in range(len(history) - 1, -1, -1):
                if history[index].get('receipt_number') == target_receipt:
                    match_idx = index
                    break

        # 2) Fallback: match latest active cycle entry of the same fee_type
        if match_idx is None:
            for index in range(len(history) - 1, -1, -1):
                ev = history[index].get('event')
                st = history[index].get('status')
                item_fee_type = history[index].get('fee_type') or (
                    'icsi' if history[index].get('payment_type') == 'icsi_fees' else 'institute'
                )
                if item_fee_type != target_fee_type:
                    continue
                if ev in terminal_failed_events or st in ('bounced', 'rejected'):
                    break
                if ev in active_payment_events:
                    # Don't overwrite a different already-settled receipt when creating a brand-new payment entry
                    if target_receipt and history[index].get('receipt_number') and history[index].get('receipt_number') != target_receipt:
                        break
                    match_idx = index
                    break

        entry = {
            'event': event,
            'timestamp': timezone.now().isoformat(),
            **data,
        }

        if match_idx is None:
            history.append(entry)
        else:
            history[match_idx].update(entry)

        self.payment_history = history
        self.save(update_fields=['payment_history', 'updated_at'])

    def has_payment_history_cycle(self):
        """Return whether payment_history already contains an active (non-bounced/rejected) payment cycle."""
        active_payment_events = {
            'offline_payment_selected',
            'payment_submitted',
            'payment_received',
            'payment_collected',
            'payment_deposited',
            'payment_approval_pending',
            'payment_verified',
            'payment_approved',
        }
        terminal_failed_events = {
            'payment_bounced',
            'payment_rejected',
        }
        for item in reversed(self.payment_history or []):
            ev = item.get('event')
            st = item.get('status')
            if ev in terminal_failed_events or st in ('bounced', 'rejected'):
                return False
            if ev in active_payment_events:
                return True
        return False

    def update_payment_history_entry(self, match_event: str, updates: dict, fallback_event: str = None, fallback_data: dict = None):
        """
        Finds the LAST entry in payment_history whose 'event' matches `match_event`
        and merges `updates` into it (in-place).
        If no match is found and fallback_event + fallback_data are provided,
        appends a new entry with fallback_event instead.
        Persists to DB.
        """
        from django.utils import timezone
        history = list(self.payment_history or [])
        # find last matching entry
        match_idx = None
        for i in range(len(history) - 1, -1, -1):
            if history[i].get('event') == match_event:
                match_idx = i
                break

        if match_idx is not None:
            history[match_idx].update({
                'timestamp': timezone.now().isoformat(),
                **updates,
            })
        elif fallback_event is not None:
            history.append({
                'event': fallback_event,
                'timestamp': timezone.now().isoformat(),
                **(fallback_data or updates),
            })

        self.payment_history = history
        self.save(update_fields=['payment_history', 'updated_at'])

    def get_payment_history_list(self, request=None):
        """
        Returns full payment_history list including link sent events, payment transactions,
        fee breakdown (token/full_payment/finance), proof screenshots, and dates.
        """
        history = [dict(item) for item in (self.payment_history or [])]

        proof_url = None
        if self.payment_screenshot:
            try:
                raw_url = self.payment_screenshot.url
                proof_url = request.build_absolute_uri(raw_url) if request else raw_url
            except Exception:
                proof_url = str(self.payment_screenshot)

        # If payment link was generated but missing from history, synthesize it
        has_link_entry = any(
            item.get('event') == 'payment_link_created'
            or item.get('razorpay_payment_link_id')
            or item.get('razorpay_payment_link')
            for item in history
        )
        if not has_link_entry and self.razorpay_payment_link:
            expected_pay_amount = self.payment_amount
            if not expected_pay_amount or expected_pay_amount <= 0:
                if self.payment_type == 'token' and self.fee_structure and getattr(self.fee_structure, 'token_amount', None):
                    expected_pay_amount = self.fee_structure.token_amount
                else:
                    expected_pay_amount = self.total_fees or 0
            history.insert(0, {
                'event': 'payment_link_created',
                'payment_choice': self.payment_choice or 'online',
                'amount': float(expected_pay_amount),
                'razorpay_payment_link': self.razorpay_payment_link,
                'razorpay_payment_link_id': self.razorpay_payment_link_id,
                'status': 'verified' if self.is_razorpay_paid else 'payment_pending',
                'created_at': self.submitted_at.isoformat() if self.submitted_at else None,
                'date': self.submitted_at.date().isoformat() if self.submitted_at else None,
            })

        # If offline choice was made without link, synthesize offline_payment_selected if history is empty
        if not history and self.payment_choice in ('cash', 'cheque', 'check'):
            expected_pay_amount = self.payment_amount
            if not expected_pay_amount or expected_pay_amount <= 0:
                if self.payment_type == 'token' and self.fee_structure and getattr(self.fee_structure, 'token_amount', None):
                    expected_pay_amount = self.fee_structure.token_amount
                else:
                    expected_pay_amount = self.total_fees or 0
            history.append({
                'event': 'offline_payment_selected',
                'payment_choice': self.payment_choice,
                'amount_to_pay': float(expected_pay_amount),
                'status': 'payment_pending',
                'created_at': self.submitted_at.isoformat() if self.submitted_at else None,
                'date': self.submitted_at.date().isoformat() if self.submitted_at else None,
                'payment_screenshot': proof_url,
                'payment_proof': proof_url,
                'transaction_id': self.transaction_id or None,
            })

        # Check payments linked to this admission and (if enrolled) student_profile
        try:
            linked_payments = []
            seen_payment_ids = set()
            for p in self.payments.all().order_by('created_at'):
                if p.id not in seen_payment_ids:
                    seen_payment_ids.add(p.id)
                    linked_payments.append(p)
            if hasattr(self, 'student_profile') and self.student_profile:
                for p in self.student_profile.payments.all().order_by('created_at'):
                    if p.id not in seen_payment_ids:
                        seen_payment_ids.add(p.id)
                        linked_payments.append(p)

            for p in linked_payments:
                p_fee_type = getattr(p, 'fee_type', 'institute') or 'institute'
                has_entry = any(
                    (p.receipt_number and item.get('receipt_number') == p.receipt_number)
                    or (
                        p.transaction_ref
                        and (item.get('fee_type') or ('icsi' if item.get('payment_type') == 'icsi_fees' else 'institute')) == p_fee_type
                        and (
                            item.get('transaction_id') == p.transaction_ref
                            or item.get('razorpay_payment_id') == p.transaction_ref
                        )
                        and (p.status != 'bounced' or item.get('status') == 'bounced' or item.get('event') == 'payment_bounced')
                    )
                    or (
                        p.status == 'bounced'
                        and (item.get('status') == 'bounced' or item.get('event') == 'payment_bounced')
                        and not item.get('receipt_number')
                    )
                    or (
                        p.status not in ('bounced', 'rejected')
                        and not item.get('receipt_number')
                        and (item.get('fee_type') or ('icsi' if item.get('payment_type') == 'icsi_fees' else 'institute')) == p_fee_type
                        and (item.get('payment_choice') or '').lower() == (p.payment_mode or '').lower()
                        and item.get('status') not in ('bounced', 'rejected')
                    )
                    for item in history
                )
                if not has_entry:
                    p_proof = None
                    if p.payment_proof:
                        try:
                            raw_p_url = p.payment_proof.url
                            p_proof = request.build_absolute_uri(raw_p_url) if request else raw_p_url
                        except Exception:
                            p_proof = str(p.payment_proof)
                    synthesized = {
                        'event': 'payment_approved' if p.status in ('verified', 'approved', 'credited') else ('payment_bounced' if p.status == 'bounced' else ('payment_rejected' if p.status == 'rejected' else ('payment_deposited' if p.status == 'deposited' else ('payment_collected' if p.status == 'collected' else ('payment_received' if p.status == 'received' else 'payment_approval_pending'))))),
                        'fee_type': p_fee_type,
                        'fee_type_display': 'ICSI Fee' if p_fee_type == 'icsi' else 'Institute Fee',
                        'payment_choice': p.payment_mode,
                        'amount': float(p.amount),
                        'transaction_id': p.cheque_number or p.transaction_ref,
                        'receipt_number': p.receipt_number,
                        'status': p.status,
                        'date': p.payment_date.isoformat() if p.payment_date else None,
                        'created_at': p.created_at.isoformat() if p.created_at else None,
                        'payment_screenshot': p_proof,
                        'payment_proof': p_proof,
                        'note': p.note or None,
                    }
                    if p_fee_type == 'icsi':
                        synthesized['payment_type'] = 'icsi_fees'
                        synthesized['payment_type_display'] = 'ICSI Fees'
                        synthesized['amount_to_pay'] = float(p.amount)
                    if p.status == 'bounced':
                        synthesized['cheque_number'] = p.cheque_number or ''
                        synthesized['payer_bank_name'] = p.payer_bank_name or ''
                        synthesized['name_on_cheque'] = p.name_on_cheque or ''
                        synthesized['bounce_reason'] = p.bounce_reason or ''
                        if p.bounced_at:
                            synthesized['bounced_at'] = p.bounced_at.isoformat()
                    history.append(synthesized)
        except Exception:
            pass

        # If payment was submitted/received but missing from history, synthesize it
        has_payment_entry = any(
            item.get('event') in ('payment_received', 'payment_submitted', 'payment_verified', 'payment_approved', 'payment_approval_pending')
            or item.get('transaction_id')
            or item.get('razorpay_payment_id')
            for item in history
        )
        if not has_payment_entry and (self.razorpay_payment_id or self.payment_submitted_at or self.transaction_id or self.payment_screenshot):
            expected_pay_amount = self.payment_amount
            if not expected_pay_amount or expected_pay_amount <= 0:
                if self.payment_type == 'token' and self.fee_structure and getattr(self.fee_structure, 'token_amount', None):
                    expected_pay_amount = self.fee_structure.token_amount
                else:
                    expected_pay_amount = self.total_fees or 0
            history.append({
                'event': 'payment_received' if self.razorpay_payment_id else 'payment_submitted',
                'payment_choice': self.payment_choice or ('online' if self.razorpay_payment_id else 'offline'),
                'amount': float(expected_pay_amount),
                'transaction_id': self.transaction_id or self.razorpay_payment_id,
                'razorpay_payment_id': self.razorpay_payment_id,
                'payment_screenshot': proof_url,
                'payment_proof': proof_url,
                'payment_note': self.payment_note or None,
                'status': 'paid' if (self.is_razorpay_paid or self.status in ('enrolled', 'approved')) else 'approval_pending',
                'paid_at': self.payment_submitted_at.isoformat() if self.payment_submitted_at else (self.updated_at.isoformat() if self.updated_at else None),
                'date': self.payment_submitted_at.date().isoformat() if self.payment_submitted_at else (self.updated_at.date().isoformat() if self.updated_at else None),
            })

        token_amt = float(getattr(self.fee_structure, 'token_amount', 0) or 0) if self.fee_structure else 0.0
        total_fee = float(self.total_fees or 0)
        paid_amt = float(self.paid_amount or 0)
        rem_fee = float(self.remaining_fees or 0)
        icsi_total = float(self.icsi_fees_total or 0)
        icsi_paid = float(self.icsi_fees_paid or 0)
        icsi_rem = float(self.icsi_fees_remaining or 0)
        p_type = self.payment_type or 'full_payment'
        p_type_display = self.get_payment_type_display() if hasattr(self, 'get_payment_type_display') else p_type.replace('_', ' ').title()

        # Enrich every history object with complete fee details, proof, and dates
        for item in history:
            is_icsi_item = (
                item.get('fee_type') == 'icsi'
                or item.get('payment_type') in ('icsi', 'icsi_fee', 'icsi_fees')
            )
            if is_icsi_item:
                item['fee_type'] = 'icsi'
                item['fee_type_display'] = 'ICSI Fee'
                item['payment_type'] = 'icsi_fees'
                item['payment_type_display'] = 'ICSI Fees'
                item['icsi_fees_total'] = icsi_total
                item['icsi_fees_paid'] = icsi_paid
                item['icsi_fees_remaining'] = icsi_rem
                # Sync amount / amount_to_pay from whichever is set, never overwrite with institute token amount
                icsi_amt = item.get('amount') or item.get('amount_to_pay') or icsi_total
                if icsi_amt:
                    item['amount'] = float(icsi_amt)
                    item['amount_to_pay'] = float(icsi_amt)
            else:
                item.setdefault('fee_type', 'institute')
                item.setdefault('fee_type_display', 'Institute Fee')
                item.setdefault('payment_type', p_type)
                item.setdefault('payment_type_display', p_type_display)
                item['total_fees'] = total_fee
                item['token_amount'] = token_amt
                item['paid_amount'] = paid_amt
                item['remaining_fees'] = rem_fee
                item['terms_note'] = self.token_payment_terms_note
                item['fee_terms_note'] = self.token_payment_terms_note

                is_terminal_history_entry = (
                    item.get('status') in ('cancelled', 'expired', 'paid', 'verified', 'approved', 'bounced', 'rejected')
                    or item.get('event') in ('payment_approved', 'payment_verified', 'payment_received', 'payment_bounced', 'payment_rejected')
                )
                expected_amount = Decimal(str(self.payment_amount or 0))
                if expected_amount <= 0 or (p_type == 'token' and total_fee > 0 and expected_amount >= Decimal(str(total_fee)) and token_amt > 0):
                    if p_type == 'token' and token_amt > 0:
                        expected_amount = Decimal(str(token_amt))
                    else:
                        expected_amount = Decimal(str(total_fee))
                if expected_amount > 0:
                    for amount_key in ('amount', 'amount_to_pay'):
                        try:
                            curr_val = Decimal(str(item.get(amount_key) or 0))
                            if curr_val <= 0 or (
                                not is_terminal_history_entry
                                and p_type == 'token'
                                and total_fee > 0
                                and curr_val >= Decimal(str(total_fee))
                                and token_amt > 0
                            ):
                                item[amount_key] = float(expected_amount)
                        except (TypeError, ValueError):
                            item[amount_key] = float(expected_amount)

            # Dates
            item_date = item.get('date') or (item.get('timestamp')[:10] if item.get('timestamp') else None) or (item.get('created_at')[:10] if item.get('created_at') else None) or (item.get('paid_at')[:10] if item.get('paid_at') else None)
            if not item_date and self.submitted_at:
                item_date = self.submitted_at.date().isoformat()
            item['date'] = item_date
            if not item.get('created_at') and item.get('timestamp'):
                item['created_at'] = item['timestamp']
            elif not item.get('created_at') and self.submitted_at:
                item['created_at'] = self.submitted_at.isoformat()

            # Proof / screenshots for offline or submitted payments
            choice = item.get('payment_choice') or ('cash' if is_icsi_item else self.payment_choice)
            item['payment_choice'] = choice
            item['payment_choice_display'] = 'Cheque' if choice in ('cheque', 'check') else dict(PAYMENT_CHOICE_CHOICES).get(choice, str(choice).title() if choice else 'N/A')

            if not is_icsi_item and proof_url and item.get('status') not in ('bounced', 'rejected') and item.get('event') not in ('payment_bounced', 'payment_rejected') and (choice in ('cash', 'cheque', 'check', 'offline') or item.get('event') in ('payment_submitted', 'offline_payment_selected') or not item.get('payment_screenshot')):
                item.setdefault('payment_screenshot', proof_url)
                item.setdefault('payment_proof', proof_url)
            else:
                item.setdefault('payment_screenshot', None)
                item.setdefault('payment_proof', None)

        # Deduplicate history: ensure only ONE entry per payment link / transaction.
        # If both 'payment_link_created' and 'payment_approved' exist for the same link,
        # keep the verified 'payment_approved' entry so only 1 entry is returned.
        # Bounced/rejected attempts use distinct keys so a retry payment never hides them.
        deduped = []
        seen_keys = set()
        for item in reversed(history):
            if item.get('event') == 'payment_bounced' or item.get('status') == 'bounced':
                key = ('bounced', item.get('receipt_number') or item.get('cheque_number') or item.get('transaction_id') or id(item))
            elif item.get('razorpay_payment_link_id'):
                key = item.get('razorpay_payment_link_id')
            else:
                key = item.get('receipt_number') or item.get('razorpay_payment_id') or item.get('transaction_id')
            if key:
                if key in seen_keys:
                    continue
                seen_keys.add(key)
            deduped.append(item)
        history = list(reversed(deduped))

        return history

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

        if not self.admission_code:
            sequence = self.pk
            code = f"IIPS-{sequence:06d}"
            while Admission.objects.filter(admission_code=code).exclude(pk=self.pk).exists():
                sequence += 1
                code = f"IIPS-{sequence:06d}"

            Admission.objects.filter(pk=self.pk).update(admission_code=code)
            self.admission_code = code


class AdmissionStatusHistory(models.Model):
    """Tracks every status change on an Admission."""
    admission  = models.ForeignKey(Admission, on_delete=models.CASCADE, related_name='status_history')
    status     = models.CharField(max_length=20, choices=ADMISSION_STATUS_CHOICES)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        on_delete=models.SET_NULL,
    )
    note       = models.TextField(blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'admission_status_history'
        ordering = ['changed_at']

    def __str__(self):
        changed_by = self.changed_by.get_username() if self.changed_by else 'System'
        return f"{self.admission} → {self.status} by {changed_by}"