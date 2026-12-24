import uuid
from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


SOURCE_TYPE_CHOICES = [
    ('social_media', 'Social Media'),
    ('google_ads', 'Google Ads'),
    ('existing_student', 'Existing Student'),
    ('seminar_workshop', 'Seminar / Workshop'),
    ('other', 'Other'),
]

NO_SCHOOL_SOURCE_TYPES = {'social_media', 'google_ads', 'existing_student'}
ALWAYS_SCHOOL_SOURCE_TYPES = {'seminar_workshop'}

INCENTIVE_STATUS_CHOICES = [
    ('pending_approval', 'Pending Approval'),
    ('approved', 'Approved (Scheduled for Annual Release)'),
    ('payable', 'Payable (Claimable in Payslip)'),
    ('paid', 'Paid / Disbursed'),
    ('rejected', 'Rejected'),
]

NON_STAFF_ROLES = {'student', 'parents'}

PAYOUT_TO_CHOICES = [
    ('school', 'School'),
    ('agent', 'Agent'),
]

EXTERNAL_PAYOUT_ROLES = ('school', 'agent')
SEMINAR_ATTRIBUTION_ROLES = ('seminar_taken_by', 'seminar_reference_by')


def get_role_display_name(role_code):
    """Resolve human-readable display label for 'school', 'agent', seminar roles, or any auth_user.User role."""
    if not role_code:
        return ''
    if role_code == 'school':
        return 'School'
    if role_code == 'agent':
        return 'Agent'
    if role_code == 'sales_person':
        return 'Sales Person'
    if role_code == 'seminar_taken_by':
        return 'Seminar Taken By'
    if role_code == 'seminar_reference_by':
        return 'Seminar Reference By'
    from auth_user.models import User
    role_map = dict(User.ROLE_CHOICES)
    if role_code in role_map:
        return role_map[role_code]
    return str(role_code).replace('_', ' ').title()


class School(models.Model):
    """
    Master directory of schools/colleges used for Seminar/Workshop and other
    school-linked incentive sources.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        'auth_user.Organization',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='incentive_schools',
    )
    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_schools',
    )
    name = models.CharField(max_length=255)
    city = models.CharField(max_length=100, blank=True, default='')
    address = models.TextField(blank=True, default='')
    google_map_link = models.URLField(
        max_length=500,
        blank=True,
        default='',
        help_text="Google Maps location link for this school.",
    )
    contact_person = models.CharField(max_length=150, blank=True, default='')
    contact_phone = models.CharField(max_length=20, blank=True, default='')
    contact_email = models.EmailField(blank=True, default='')

    # ── Agent & Commission Payout Routing ─────────────────────────────────────
    agent_name = models.CharField(
        max_length=150, blank=True, default='',
        help_text="Name of the referring/coordinating agent for this school.",
    )
    agent_contact = models.CharField(
        max_length=20, blank=True, default='',
        help_text="Contact number of the agent.",
    )
    payout_to = models.CharField(
        max_length=20,
        choices=PAYOUT_TO_CHOICES,
        default='school',
        help_text="Where commission payout should go: 'school' or 'agent'.",
    )

    # ── Seminar Attribution (Internal ERP Users) ──────────────────────────────
    seminar_taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='schools_seminar_taken',
        help_text="Internal ERP user who conducted/took the seminar at this school.",
    )
    seminar_reference_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='schools_seminar_referred',
        help_text="Internal ERP user who referred/arranged the seminar at this school.",
    )

    # ── Tiered Base Commission Slabs (by enrolled student count in the year) ──
    commission_slab_1_to_5 = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text="Base commission amount when enrolled student count is 1 to 5.",
    )
    commission_slab_6_to_10 = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text="Base commission amount when enrolled student count is 6 to 10.",
    )
    commission_slab_above_10 = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text="Base commission amount when enrolled student count is more than 10.",
    )

    # ── Priority Bonus % Increases on Base Commission (Priority 1 -> 2 -> 3 -> 4) ──
    bonus_pct_twelfth_90_plus = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
        help_text="Priority 1: % increase in commission if student has >= 90% in 12th.",
    )
    bonus_pct_twelfth_80_to_90 = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
        help_text="Priority 2: % increase in commission if student has 80% to <90% in 12th (if Priority 1 not met).",
    )
    bonus_pct_cbse = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
        help_text="Priority 3: % increase in commission if student is from CBSE board (if Priority 1 & 2 not met).",
    )
    bonus_pct_english_medium = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
        help_text="Priority 4: % increase in commission if student is English medium (if Priority 1, 2 & 3 not met).",
    )

    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_schools',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_schools'
        ordering = ['name']
        indexes = [
            models.Index(fields=['name']),
            models.Index(fields=['is_active']),
        ]

    def has_tiered_commission(self):
        return any(
            (getattr(self, f, None) or Decimal('0.00')) > Decimal('0.00')
            for f in ('commission_slab_1_to_5', 'commission_slab_6_to_10', 'commission_slab_above_10')
        )

    def __str__(self):
        return self.name


class SchoolContactPerson(models.Model):
    """
    Contact person entry for a School (supports multiple contact persons per school).
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    school = models.ForeignKey(
        School,
        on_delete=models.CASCADE,
        related_name='contact_persons',
    )
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=20, blank=True, default='')
    email = models.EmailField(blank=True, default='')
    order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_school_contact_persons'
        ordering = ['order', 'created_at', 'name']

    def __str__(self):
        return f"{self.school.name} — {self.name}"


class IncentiveBreakdown(models.Model):
    """
    Global yearly incentive breakdown configured by Super Admin.
    Applies across ALL IncentiveSources for the specified year.
    - Sets yearly total_incentive_amount and dynamic staff role percentages
      via IncentiveBreakdownRoleRule.
    - Each IncentiveSource retains its own commission_amount (if any), which is
      deducted from total_incentive_amount before role-wise distribution.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        'auth_user.Organization',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='incentive_breakdowns',
    )
    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_breakdowns',
        help_text="Optional branch scope. Leave null to apply across all branches in the organization.",
    )
    year = models.PositiveIntegerField(
        db_index=True,
        help_text="Calendar/academic year this breakdown applies to (e.g. 2026).",
    )
    total_incentive_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text="Total incentive amount per enrolled student.",
    )
    description = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_incentive_breakdowns',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_breakdowns'
        ordering = ['-year', '-created_at']
        indexes = [
            models.Index(fields=['year', 'is_active']),
        ]

    @property
    def total_percentage(self):
        return sum(
            (r.percentage or Decimal('0.00') for r in self.role_rules.all()),
            Decimal('0.00'),
        ) if self.pk else Decimal('0.00')

    def get_role_percentages(self):
        result = {}
        if self.pk:
            for rule in self.role_rules.all():
                result[rule.role] = rule.percentage or Decimal('0.00')
        return result

    def clean(self):
        super().clean()
        if self.pk and self.total_percentage > Decimal('100.00'):
            raise ValidationError(
                f"Total percentage distribution cannot exceed 100% (currently {self.total_percentage}%)."
            )

    def __str__(self):
        return f"Incentive Breakdown {self.year} — ₹{self.total_incentive_amount}"


class IncentiveBreakdownRoleRule(models.Model):
    """
    Dynamic staff role percentage rule on a yearly IncentiveBreakdown.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    breakdown = models.ForeignKey(
        IncentiveBreakdown,
        on_delete=models.CASCADE,
        related_name='role_rules',
    )
    role = models.CharField(
        max_length=50,
        help_text="Staff role code from User.ROLE_CHOICES.",
    )
    role_label = models.CharField(
        max_length=100,
        blank=True,
        default='',
    )
    percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_breakdown_role_rules'
        unique_together = ('breakdown', 'role')
        ordering = ['created_at', 'role']

    def save(self, *args, **kwargs):
        if not self.role_label:
            self.role_label = get_role_display_name(self.role)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Breakdown {self.breakdown.year} — {self.role_label or self.role} ({self.percentage}%)"


class IncentiveSource(models.Model):
    """
    Configured lead source with total incentive amount and role-wise % split.
    Managed by Super Admin.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        'auth_user.Organization',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='incentive_sources',
    )
    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_sources',
    )
    name = models.CharField(max_length=200, help_text="Display name of the source (e.g. 'Instagram Ads', 'DPS Seminar')")
    source_type = models.CharField(max_length=30, choices=SOURCE_TYPE_CHOICES)
    requires_school = models.BooleanField(
        default=False,
        help_text="Auto-True for Seminar/Workshop, Auto-False for Social Media / Google Ads / Existing Student, configurable for Other.",
    )
    school = models.ForeignKey(
        School,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_sources',
        help_text="Optional primary/default school (e.g. for a specific school seminar).",
    )
    schools = models.ManyToManyField(
        School,
        blank=True,
        related_name='linked_sources',
        help_text="Schools linked to this Seminar / Workshop (or school-requiring) source; shown in the admission/lead form school dropdown.",
    )

    total_incentive_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text="Total incentive pool per enrolled student from this source.",
    )
    commission_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
        help_text="Fixed commission deducted from total_incentive_amount before distributing the remainder across roles.",
    )

    # Role-wise percentage distribution (legacy fixed staff fields; superseded by role_rules)
    tele_caller_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    counsellor_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    sales_person_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    front_desk_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )

    description = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_incentive_sources',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_sources'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['source_type']),
            models.Index(fields=['is_active']),
        ]

    @property
    def distributable_incentive_amount(self):
        """Net amount distributed across roles: max(0, total_incentive_amount - commission_amount)."""
        total = self.total_incentive_amount or Decimal('0.00')
        commission = self.commission_amount or Decimal('0.00')
        return max(Decimal('0.00'), (total - commission).quantize(Decimal('0.01')))

    @property
    def total_percentage(self):
        if self.pk and self.role_rules.exists():
            return sum(
                (r.percentage or Decimal('0.00') for r in self.role_rules.all()),
                Decimal('0.00'),
            )
        return (
            (self.tele_caller_percentage or Decimal('0.00'))
            + (self.counsellor_percentage or Decimal('0.00'))
            + (self.sales_person_percentage or Decimal('0.00'))
            + (self.front_desk_percentage or Decimal('0.00'))
        )

    def get_effective_schools(self):
        """
        Return the active School list available for this source:
        - If `requires_school` is False -> empty list.
        - If specific schools are explicitly linked (`self.schools` or `self.school`) -> those active schools.
        - Otherwise (default for Seminar / Workshop and other school-requiring sources) ->
          ALL active schools created via the School API (scoped to this source's organization and branch).
        """
        if not self.requires_school or not self.pk:
            return []
        linked = list(self.schools.filter(is_active=True))
        if self.school_id and self.school and self.school.is_active and all(s.id != self.school_id for s in linked):
            linked.insert(0, self.school)
        if linked:
            return linked

        qs = School.objects.filter(is_active=True)
        if self.organization_id:
            qs = qs.filter(models.Q(organization_id=self.organization_id) | models.Q(organization__isnull=True))
        if self.branch_id:
            qs = qs.filter(models.Q(branch_id=self.branch_id) | models.Q(branch__isnull=True))
        return list(qs)

    def get_role_percentages(self):
        """
        Return ordered mapping of {role_code: percentage} from dynamic staff role
        rules (`self.role_rules`), falling back to legacy fixed staff percentage
        fields if no dynamic rules exist yet.
        """
        result = {}
        if self.pk and self.role_rules.exists():
            for rule in self.role_rules.all():
                result[rule.role] = rule.percentage or Decimal('0.00')
        else:
            for code, field in (
                ('tele_caller', 'tele_caller_percentage'),
                ('counsellor', 'counsellor_percentage'),
                ('sales_person', 'sales_person_percentage'),
                ('front_desk', 'front_desk_percentage'),
            ):
                val = getattr(self, field, Decimal('0.00')) or Decimal('0.00')
                if val > Decimal('0.00'):
                    result[code] = val
        return result

    def clean(self):
        super().clean()
        if self.source_type in NO_SCHOOL_SOURCE_TYPES:
            self.requires_school = False
            self.school = None
        elif self.source_type in ALWAYS_SCHOOL_SOURCE_TYPES:
            self.requires_school = True

        if self.total_percentage > Decimal('100.00'):
            raise ValidationError(
                f"Total percentage distribution cannot exceed 100% (currently {self.total_percentage}%)."
            )

    def save(self, *args, **kwargs):
        if self.source_type in NO_SCHOOL_SOURCE_TYPES:
            self.requires_school = False
            self.school = None
        elif self.source_type in ALWAYS_SCHOOL_SOURCE_TYPES:
            self.requires_school = True
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.get_source_type_display()}) — ₹{self.total_incentive_amount}"


class IncentiveSourceRoleRule(models.Model):
    """
    Dynamic staff role percentage rule configured on an IncentiveSource.
    Super Admin picks any staff role from auth_user.User.ROLE_CHOICES (via the
    existing roles API) and assigns a percentage of distributable_incentive_amount.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(
        IncentiveSource,
        on_delete=models.CASCADE,
        related_name='role_rules',
    )
    role = models.CharField(
        max_length=50,
        help_text="Staff role code from User.ROLE_CHOICES (e.g. 'tele_caller', 'counsellor', 'sales_executive', 'branch_manager').",
    )
    role_label = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Human-readable label for the role.",
    )
    percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00')), MaxValueValidator(Decimal('100.00'))],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_source_role_rules'
        unique_together = ('source', 'role')
        ordering = ['created_at', 'role']

    def save(self, *args, **kwargs):
        if not self.role_label:
            self.role_label = get_role_display_name(self.role)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.source.name} — {self.role_label or self.role} ({self.percentage}%)"


class IncentiveEntry(models.Model):
    """
    Per-role incentive entry generated when a student is enrolled after payment.
    Lifecycle:
      pending_approval -> approved (scheduled for user's 13th-month annual payout)
                       -> payable  (annual cycle completed; claimable in payslip)
                       -> paid     (disbursed via payroll run or settled for school)
      pending_approval -> rejected (end - no incentive)
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        'auth_user.Organization',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='incentive_entries',
    )
    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
    )

    # Attribution
    breakdown = models.ForeignKey(
        IncentiveBreakdown,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='entries',
        help_text="Yearly incentive breakdown applied when calculating this entry.",
    )
    source = models.ForeignKey(
        IncentiveSource,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='entries',
    )
    lead = models.ForeignKey(
        'leads.Lead',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
    )
    admission = models.ForeignKey(
        'onboarding.Admission',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
    )
    student = models.ForeignKey(
        'students.Student',
        on_delete=models.CASCADE,
        related_name='incentive_entries',
    )

    # Recipient
    role_type = models.CharField(
        max_length=50,
        help_text="'school' (static) or any dynamic staff role code from User.ROLE_CHOICES.",
    )
    role_label = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Human-readable label snapshot for role_type.",
    )
    recipient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
        help_text="Staff user who receives this incentive (for tele_caller, counsellor, sales_person, front_desk).",
    )
    school = models.ForeignKey(
        School,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
        help_text="School that receives this incentive (when role_type='school').",
    )
    school_name_manual = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Manually entered school name if school was not in the master list.",
    )
    payout_to = models.CharField(
        max_length=20,
        choices=PAYOUT_TO_CHOICES,
        blank=True,
        default='',
        help_text="For school/agent commission entries: whether payout goes to 'school' or 'agent'.",
    )
    agent_name = models.CharField(max_length=150, blank=True, default='')
    agent_contact = models.CharField(max_length=20, blank=True, default='')

    # Tiered commission & bonus audit snapshot
    enrolled_student_count = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Enrolled student count for this school/source in the year used to determine the commission slab.",
    )
    commission_tier = models.CharField(
        max_length=30, blank=True, default='',
        help_text="Matched tier slab: '1_to_5', '6_to_10', 'above_10', or 'fixed'.",
    )
    commission_base_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        help_text="Base commission amount before priority bonus increase.",
    )
    commission_bonus_rule = models.CharField(
        max_length=30, blank=True, default='',
        help_text="Matched priority bonus condition: 'twelfth_90_plus', 'twelfth_80_to_90', 'cbse', 'english_medium', or 'none'.",
    )
    commission_bonus_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        help_text="Bonus % increase applied on top of base commission.",
    )

    # Monetary snapshot
    total_incentive_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        help_text="Snapshot of source total incentive amount at calculation time.",
    )
    commission_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        help_text="Snapshot of source commission deducted before role distribution.",
    )
    distributable_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        help_text="Net amount (total_incentive_amount - commission_amount) from which role percentages were calculated.",
    )
    percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('0.00'),
        help_text="Snapshot of role percentage applied.",
    )
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        help_text="Calculated incentive amount for this role (distributable_amount * percentage / 100).",
    )

    # Status & Review
    status = models.CharField(
        max_length=20,
        choices=INCENTIVE_STATUS_CHOICES,
        default='pending_approval',
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_incentives',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.TextField(blank=True, default='')
    rejection_reason = models.TextField(blank=True, default='')

    # Annual Payout Cycle (Joining Date -> 13th Month Salary)
    earned_date = models.DateField(
        default=timezone.localdate,
        help_text="Date the admission/student enrollment occurred.",
    )
    cycle_start_date = models.DateField(
        null=True,
        blank=True,
        help_text="Start of the employee's 12-month incentive year (aligned to joining month).",
    )
    cycle_end_date = models.DateField(
        null=True,
        blank=True,
        help_text="End of the employee's 12-month incentive year.",
    )
    payout_month = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="13th-month payroll month (1-12) when this incentive becomes payable (matches user's joining month).",
    )
    payout_year = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="13th-month payroll year when this incentive becomes payable.",
    )
    released_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when annual cycle completed and status became 'payable'.",
    )

    # Payroll Integration (staff roles) & Manual Settlement (school role)
    payroll_run = models.ForeignKey(
        'payroll.PayrollRun',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
        help_text="Payroll run in which this annual incentive was included.",
    )
    payslip = models.ForeignKey(
        'payroll.PaySlip',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incentive_entries',
        help_text="Payslip in which this annual incentive was credited.",
    )
    is_paid = models.BooleanField(
        default=False,
        help_text="True when disbursed via payroll or manually marked paid (for schools).",
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_reference = models.CharField(
        max_length=150,
        blank=True,
        default='',
        help_text="Optional payout reference (e.g. bank/UPI ref for school payouts).",
    )
    whatsapp_notified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when WhatsApp salary+incentive notification was dispatched.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'incentive_entries'
        ordering = ['-created_at']
        unique_together = ('student', 'role_type')
        indexes = [
            models.Index(fields=['status']),
            models.Index(fields=['role_type']),
            models.Index(fields=['payout_year', 'payout_month']),
            models.Index(fields=['recipient_user', 'status']),
        ]

    @property
    def role_display(self):
        return self.role_label or get_role_display_name(self.role_type)

    def save(self, *args, **kwargs):
        if not self.role_label and self.role_type:
            self.role_label = get_role_display_name(self.role_type)
        super().save(*args, **kwargs)

    @property
    def recipient_display_name(self):
        if self.role_type in EXTERNAL_PAYOUT_ROLES:
            school_label = self.school.name if self.school else (self.school_name_manual or '')
            if self.payout_to == 'agent' or self.role_type == 'agent':
                if self.agent_name:
                    return f"{self.agent_name} (Agent — {school_label})" if school_label else self.agent_name
                return f"Agent ({school_label})" if school_label else 'Unassigned Agent'
            return school_label or 'Unassigned School'
        if self.recipient_user:
            return self.recipient_user.name or self.recipient_user.email
        return 'Unassigned'

    def __str__(self):
        return (
            f"{self.student.admission_number} | {self.role_display} "
            f"({self.recipient_display_name}) — ₹{self.amount} [{self.status}]"
        )
