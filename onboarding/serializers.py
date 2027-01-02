from rest_framework import serializers
from .models import (
    Admission,
    ADMISSION_STATUS_CHOICES,
    PAYMENT_TYPE_CHOICES,
    PAYMENT_CHOICE_CHOICES,
    ICSI_FEES_PAYMENT_CHOICES,
    GENDER_CHOICES,
)
from fees.models import FeeStructure

from leads.models import (COURSE_TYPE_CHOICES,GROUP_MODULE_CHOICES,ATTEMPT_TYPE_CHOICES,QUALIFICATION_TYPE_CHOICES,BOARD_TYPE_CHOICES,MEDIUM_TYPE_CHOICES,CATEGORY_TYPE_CHOICES,REFERENCE_TYPE_CHOICES,)
from leads.serializers import VALID_COMBINATIONS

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

def normalize_phone_for_comparison(val):
    if not val:
        return ''
    digits = ''.join(c for c in str(val) if c.isdigit())
    if len(digits) == 12 and digits.startswith('91'):
        return digits[2:]
    if len(digits) == 11 and digits.startswith('0'):
        return digits[1:]
    return digits


def validate_admission_phone_uniqueness(phone_student, phone_father, phone_mother):
    """
    Validates that student phone no., father's phone no., and mother's phone no.
    are all distinct from each other for admissions.
    """
    norm_student = normalize_phone_for_comparison(phone_student)
    norm_father = normalize_phone_for_comparison(phone_father)
    norm_mother = normalize_phone_for_comparison(phone_mother)

    errors = {}
    if norm_student and norm_father and norm_student == norm_father:
        errors['phone_father'] = "Father's phone number cannot be the same as the student's phone number."
    if norm_student and norm_mother and norm_student == norm_mother:
        errors['phone_mother'] = "Mother's phone number cannot be the same as the student's phone number."
        errors['phone_father_2'] = errors['phone_mother']
    if norm_father and norm_mother and norm_father == norm_mother:
        errors['phone_mother'] = "Mother's phone number cannot be the same as father's phone number."
        errors['phone_father_2'] = errors['phone_mother']

    if errors:
        errors['non_field_errors'] = [
            "Student phone number, father's phone number, and mother's phone number must all be different."
        ]
        raise serializers.ValidationError(errors)



def _validate_file(file, allowed_types, max_size_mb=5):
    if file.content_type not in allowed_types:
        raise serializers.ValidationError(
            f"Unsupported file type '{file.content_type}'. "
            f"Allowed: {', '.join(allowed_types)}"
        )
    if file.size > max_size_mb * 1024 * 1024:
        raise serializers.ValidationError(
            f"File size must be under {max_size_mb}MB. "
            f"Uploaded: {file.size / (1024 * 1024):.1f}MB."
        )
    return file


# ── Admission Create Serializer ───────────────────────────────────────────────

class AdmissionSerializer(serializers.Serializer):

    # ── Optional lead link ────────────────────────────────────────────────────
    lead_id = serializers.IntegerField(required=False, allow_null=True)

    branch = serializers.UUIDField(required=False, allow_null=True)

    assigned_counsellor = serializers.UUIDField(required=False, allow_null=True)

    # ── Personal Info ─────────────────────────────────────────────────────────
    first_name   = serializers.CharField(max_length=100)
    surname      = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    father_name  = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    mother_name  = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    dob          = serializers.DateField(required=False, allow_null=True)
    gender       = serializers.ChoiceField(choices=GENDER_CHOICES, required=False, allow_blank=True, allow_null=True)
    category     = serializers.ChoiceField(choices=CATEGORY_TYPE_CHOICES, required=False, allow_null=True)

    # ── Contact ───────────────────────────────────────────────────────────────
    email           = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    email_parent    = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    phone_student   = serializers.CharField(max_length=15)
    phone_student_2 = serializers.CharField(max_length=15, required=False, allow_blank=True)
    phone_father    = serializers.CharField(max_length=15, required=False, allow_blank=True, allow_null=True)
    phone_father_2  = serializers.CharField(max_length=15, required=False, allow_blank=True)
    phone_mother    = serializers.CharField(max_length=15, required=False, allow_blank=True, allow_null=True)

    # ── Address ───────────────────────────────────────────────────────────────
    street    = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    apartment = serializers.CharField(max_length=100, required=False, allow_blank=True)
    city      = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    state     = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    pincode   = serializers.CharField(max_length=10, required=False, allow_blank=True, allow_null=True)
    country   = serializers.CharField(max_length=100, default='India', required=False, allow_blank=True, allow_null=True)

    # ── Course Details ────────────────────────────────────────────────────────
    course        = serializers.ChoiceField(choices=COURSE_TYPE_CHOICES, required=False, allow_null=True)
    group_module  = serializers.ChoiceField(choices=GROUP_MODULE_CHOICES, required=False, allow_null=True)
    batch_attempt = serializers.ChoiceField(choices=ATTEMPT_TYPE_CHOICES, required=False, allow_null=True)
    attempt_year  = serializers.IntegerField(min_value=2000, max_value=2100, required=False, allow_null=True)
    location      = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    fee_structure = serializers.PrimaryKeyRelatedField(
        queryset=FeeStructure.objects.all(),
        required=False,
        allow_null=True,
    )
    combo_offer = serializers.BooleanField(required=False, default=False)
    payment_type  = serializers.ChoiceField(choices=PAYMENT_TYPE_CHOICES, required=False, allow_null=True)
    payment_choice = serializers.ChoiceField(choices=PAYMENT_CHOICE_CHOICES + [('check', 'Cheque')], required=False, allow_null=True, allow_blank=True)
    icsi_fees_payment = serializers.ChoiceField(choices=ICSI_FEES_PAYMENT_CHOICES, required=False, allow_null=True)

    # ── Qualification & Reference ─────────────────────────────────────────────
    qualification = serializers.ChoiceField(choices=QUALIFICATION_TYPE_CHOICES, required=False, allow_null=True)
    reference     = serializers.ChoiceField(choices=REFERENCE_TYPE_CHOICES, required=False, allow_null=True)
    consent       = serializers.BooleanField(required=False, default=False)
    reference_name = serializers.CharField(max_length=100, required=False, allow_blank=True)

    # ── Incentive Source, School & Staff Attribution ──────────────────────────
    incentive_source   = serializers.UUIDField(required=False, allow_null=True)
    school             = serializers.UUIDField(required=False, allow_null=True)
    school_name_manual = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    tele_caller        = serializers.UUIDField(required=False, allow_null=True)
    counsellor         = serializers.UUIDField(required=False, allow_null=True)
    sales_person       = serializers.UUIDField(required=False, allow_null=True)
    front_desk         = serializers.UUIDField(required=False, allow_null=True)
    role_attributions  = serializers.DictField(
        child=serializers.UUIDField(),
        required=False,
        default=dict,
        help_text="Optional dynamic mapping of {role_code: user_uuid} for any staff role.",
    )

    # ── 10th Education ────────────────────────────────────────────────────────
    tenth_medium     = serializers.ChoiceField(choices=MEDIUM_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    tenth_board      = serializers.ChoiceField(choices=BOARD_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    tenth_school     = serializers.CharField(max_length=200, required=False, allow_blank=True, allow_null=True)
    tenth_coaching   = serializers.CharField(max_length=200, required=False, allow_blank=True)
    tenth_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True)
    tenth_percentile = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True)

    # ── 12th Education (always required for admission) ────────────────────────
    twelfth_medium     = serializers.ChoiceField(choices=MEDIUM_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    twelfth_board      = serializers.ChoiceField(choices=BOARD_TYPE_CHOICES, required=False, allow_blank=True, allow_null=True)
    twelfth_school     = serializers.CharField(max_length=200, required=False, allow_blank=True, allow_null=True)
    twelfth_coaching   = serializers.CharField(max_length=200, required=False, allow_blank=True)
    twelfth_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True)
    twelfth_percentile = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, allow_null=True)

    # ── Graduation ────────────────────────────────────────────────────────────
    grad_university = serializers.CharField(max_length=200, required=False, allow_blank=True)
    grad_college    = serializers.CharField(max_length=200, required=False, allow_blank=True)
    grad_last_sem   = serializers.CharField(max_length=200, required=False, allow_blank=True)

    # ── Documents (Required) ──────────────────────────────────────────────────
    doc_signature       = serializers.FileField(required=False, allow_null=True)
    doc_photo           = serializers.FileField(required=False, allow_null=True)
    doc_dob_certificate = serializers.FileField(required=False, allow_null=True)
    doc_id_card         = serializers.FileField(required=False, allow_null=True)

    # ── Documents (Optional) ──────────────────────────────────────────────────
    doc_tenth_marksheet   = serializers.FileField(required=False, allow_null=True)
    doc_twelfth_receipt   = serializers.FileField(required=False, allow_null=True)
    doc_twelfth_marksheet = serializers.FileField(required=False, allow_null=True)
    doc_category_cert     = serializers.FileField(required=False, allow_null=True)
    doc_pan_card          = serializers.FileField(required=False, allow_null=True)

    # ── Field-level validators ────────────────────────────────────────────────

    def validate_consent(self, value):
        if not value:
            raise serializers.ValidationError("You must agree to the consent to proceed.")
        return value

    def validate_payment_choice(self, value):
        if not value:
            return value
        val = str(value).strip().lower()
        if val in ('cheque', 'check'):
            return 'cheque'
        return val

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
        if not value:
            return value

        from branch.models import Branch

        try:
            return Branch.objects.get(id=value, is_deleted=False)
        except Branch.DoesNotExist:
            raise serializers.ValidationError("Branch not found.")

    def validate_phone_student(self, value):
        return validate_phone(value)

    def validate_phone_student_2(self, value):
        return validate_phone(value) if value else value

    def validate_phone_father(self, value):
        return validate_phone(value)

    def validate_phone_father_2(self, value):
        return validate_phone(value) if value else value

    def validate_phone_mother(self, value):
        return validate_phone(value) if value else value

    def validate_tenth_percentage(self, value):
        return validate_percentage(value)

    def validate_twelfth_percentage(self, value):
        return validate_percentage(value)

    def validate_doc_signature(self, value):
        return _validate_file(value, allowed_types=['image/jpeg', 'image/png', 'application/pdf'])

    def validate_doc_photo(self, value):
        return _validate_file(value, allowed_types=['image/jpeg', 'image/png'])

    def validate_doc_dob_certificate(self, value):
        return _validate_file(value, allowed_types=['image/jpeg', 'image/png', 'application/pdf'])

    def validate_doc_id_card(self, value):
        return _validate_file(value, allowed_types=['image/jpeg', 'image/png', 'application/pdf'])

    # ── Cross-field validation ────────────────────────────────────────────────

    def validate(self, data):
        # Cross-validate student, father, and mother phone uniqueness
        phone_student = data.get('phone_student')
        phone_father = data.get('phone_father')
        phone_mother = data.get('mother_phone') or data.get('phone_mother') or data.get('phone_father_2')
        validate_admission_phone_uniqueness(phone_student, phone_father, phone_mother)

        if 'mother_phone' in data and not data.get('phone_father_2'):
            data['phone_father_2'] = data['mother_phone']
        if 'phone_mother' in data and not data.get('phone_father_2'):
            data['phone_father_2'] = data['phone_mother']

        course        = data.get('course')
        group_module  = data.get('group_module')
        batch_attempt = data.get('batch_attempt')
        qualification = data.get('qualification')

        # Course + group_module + batch_attempt combination check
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

        # Graduation required for these qualifications
        GRADUATION_REQUIRED = ['graduate', 'post_graduate', 'cseet_pass']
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

        # Validate lead_id exists if provided
        lead_id = data.get('lead_id')
        if lead_id:
            from leads.models import Lead
            if not Lead.objects.filter(id=lead_id).exists():
                raise serializers.ValidationError({'lead_id': 'No lead found with this ID.'})

        # Validate and resolve assigned_counsellor UUID
        counsellor_id = data.get('assigned_counsellor')
        if counsellor_id:
            from auth_user.models import User
            from core.utils import get_role_filter_q
            try:
                counsellor = User.objects.filter(get_role_filter_q('counsellor')).get(id=counsellor_id)
                data['assigned_counsellor'] = counsellor
            except User.DoesNotExist:
                raise serializers.ValidationError({
                    'assigned_counsellor': 'No counsellor found with this ID.'
                })

        # Resolve incentive source, school & optional staff role UUIDs
        if data.get('incentive_source'):
            from incentives.models import IncentiveSource
            try:
                data['incentive_source'] = IncentiveSource.objects.get(id=data['incentive_source'], is_active=True)
            except IncentiveSource.DoesNotExist:
                raise serializers.ValidationError({'incentive_source': 'Active incentive source not found.'})

        if data.get('school'):
            from incentives.models import School
            try:
                data['school'] = School.objects.get(id=data['school'], is_active=True)
            except School.DoesNotExist:
                raise serializers.ValidationError({'school': 'Active school not found.'})

        source = data.get('incentive_source')
        school_name_manual = (data.get('school_name_manual') or '').strip()
        if source and source.requires_school and not data.get('school') and not school_name_manual:
            if source.school:
                data['school'] = source.school
            else:
                raise serializers.ValidationError({
                    'school': 'This source requires a school. Select a school or enter school_name_manual.'
                })
        data['school_name_manual'] = school_name_manual

        from auth_user.models import User as AuthUserModel
        for role_field in ('tele_caller', 'counsellor', 'sales_person', 'front_desk'):
            uid = data.get(role_field)
            if uid and not isinstance(uid, AuthUserModel):
                try:
                    data[role_field] = AuthUserModel.objects.get(id=uid)
                except AuthUserModel.DoesNotExist:
                    raise serializers.ValidationError({role_field: f'User not found for {role_field}.'})

        if data.get('role_attributions'):
            data['role_attributions'] = {
                str(k).strip().lower(): str(v)
                for k, v in data['role_attributions'].items() if v
            }

        return data


# ── Admission Status Update Serializer ───────────────────────────────────────

class AdmissionStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=ADMISSION_STATUS_CHOICES)
    note   = serializers.CharField(required=False, allow_blank=True)


# ── Admission Read Serializers ────────────────────────────────────────────────

class CounsellorInfoSerializer(serializers.Serializer):
    """Nested read-only serializer to display assigned counsellor details."""
    id    = serializers.UUIDField()
    name  = serializers.CharField()
    email = serializers.EmailField()
    phone = serializers.CharField()


class BranchInfoSerializer(serializers.Serializer):
    """Nested read-only serializer to display branch details."""
    id   = serializers.UUIDField()
    name = serializers.CharField()
    city = serializers.CharField()


class AdmissionListSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source='admission_code', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    phone_mother = serializers.CharField(source='phone_father_2', read_only=True)
    mother_phone = serializers.CharField(source='phone_father_2', read_only=True)
    branch = BranchInfoSerializer(read_only=True)
    assigned_counsellor = CounsellorInfoSerializer(read_only=True)

    category_display = serializers.CharField(source="get_category_display", read_only=True)
    gender_display = serializers.CharField(source="get_gender_display", read_only=True)
    course_display = serializers.CharField(source="get_course_display", read_only=True)
    group_module_display = serializers.CharField(source="get_group_module_display", read_only=True)
    batch_attempt_display = serializers.CharField(source="get_batch_attempt_display", read_only=True)
    qualification_display = serializers.CharField(source="get_qualification_display", read_only=True)
    reference_display = serializers.CharField(source="get_reference_display", read_only=True)
    tenth_medium_display = serializers.CharField(source="get_tenth_medium_display", read_only=True)
    tenth_board_display = serializers.CharField(source="get_tenth_board_display", read_only=True)
    twelfth_medium_display = serializers.CharField(source="get_twelfth_medium_display", read_only=True)
    twelfth_board_display = serializers.CharField(source="get_twelfth_board_display", read_only=True)
    fee_structure_display = serializers.CharField(source="get_fee_structure_display", read_only=True)
    fee_structure_name = serializers.CharField(source="fee_structure.name", read_only=True, allow_null=True)
    payment_type_display = serializers.CharField(source="get_payment_type_display", read_only=True)
    payment_choice_display = serializers.CharField(source="get_payment_choice_display", read_only=True)
    icsi_fees_payment_display = serializers.CharField(source="get_icsi_fees_payment_display", read_only=True)
    original_total_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    scholarship_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    scholarship = serializers.SerializerMethodField()
    fee_breakdown = serializers.SerializerMethodField()
    total_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    paid_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    remaining_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_registration_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_exam_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_discount_percent = serializers.IntegerField(read_only=True)
    icsi_fees_total = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_paid = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_remaining = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_status = serializers.CharField(read_only=True)
    is_paid = serializers.BooleanField(read_only=True)
    is_razorpay_paid = serializers.BooleanField(read_only=True)
    razorpay_payment_status = serializers.CharField(read_only=True)
    payment_history = serializers.SerializerMethodField()
    token_payment_terms_note = serializers.CharField(read_only=True)
    incentive_source_name = serializers.CharField(source='incentive_source.name', read_only=True, allow_null=True)
    school_name = serializers.SerializerMethodField()

    def get_school_name(self, obj):
        if obj.school_id and obj.school:
            return obj.school.name
        return obj.school_name_manual or None

    def get_scholarship(self, obj):
        sch = obj.scholarship
        if sch is None:
            return None
        from leads.serializers import LeadScholarshipSerializer
        return LeadScholarshipSerializer(sch).data

    def get_fee_breakdown(self, obj):
        return obj.fee_breakdown

    def get_payment_history(self, obj):
        request = self.context.get('request')
        return obj.get_payment_history_list(request=request)

    class Meta:
        model = Admission
        fields = [
            'id', 'admission_code', 'branch', 'first_name', 'surname', 'email', 'phone_student', 'phone_father', 'phone_father_2', 'phone_mother', 'mother_phone',
            'gender', 'gender_display',
            'course', 'batch_attempt', 'attempt_year', 'fee_structure', 'fee_structure_name', 'payment_type', 'payment_choice', 'payment_choice_display', 'icsi_fees_payment', 'status', 'status_display', 'location',
            'assigned_counsellor', 'note', 'submitted_at',
            'original_total_fees', 'scholarship_amount', 'scholarship', 'fee_breakdown',
            'total_fees', 'paid_amount', 'remaining_fees',
            'icsi_registration_fees', 'icsi_exam_fees', 'icsi_discount_percent',
            'icsi_fees_total', 'icsi_fees_paid', 'icsi_fees_remaining', 'icsi_fees_status',
            'is_paid', 'is_razorpay_paid', 'razorpay_payment_status', 'payment_history', 'token_payment_terms_note',
            'category', 'category_display', 'course_display', 'group_module_display', 'batch_attempt_display', 'qualification_display', 'reference_display', 'tenth_medium_display', 'tenth_board_display', 'twelfth_medium_display', 'twelfth_board_display', 'fee_structure_display', 'payment_type_display', 'icsi_fees_payment_display',
            'incentive_source', 'incentive_source_name', 'school', 'school_name', 'school_name_manual',
        ]


class AdmissionDetailSerializer(serializers.ModelSerializer):
    branch = BranchInfoSerializer(read_only=True)
    phone_mother = serializers.CharField(source='phone_father_2', read_only=True)
    mother_phone = serializers.CharField(source='phone_father_2', read_only=True)
    assigned_counsellor = CounsellorInfoSerializer(read_only=True)

    category_display = serializers.CharField(source="get_category_display", read_only=True)
    gender_display = serializers.CharField(source="get_gender_display", read_only=True)
    course_display = serializers.CharField(source="get_course_display", read_only=True)
    group_module_display = serializers.CharField(source="get_group_module_display", read_only=True)
    batch_attempt_display = serializers.CharField(source="get_batch_attempt_display", read_only=True)
    qualification_display = serializers.CharField(source="get_qualification_display", read_only=True)
    reference_display = serializers.CharField(source="get_reference_display", read_only=True)
    tenth_medium_display = serializers.CharField(source="get_tenth_medium_display", read_only=True)
    tenth_board_display = serializers.CharField(source="get_tenth_board_display", read_only=True)
    twelfth_medium_display = serializers.CharField(source="get_twelfth_medium_display", read_only=True)
    twelfth_board_display = serializers.CharField(source="get_twelfth_board_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    fee_structure_display = serializers.CharField(source="get_fee_structure_display", read_only=True)
    fee_structure_name = serializers.CharField(source="fee_structure.name", read_only=True, allow_null=True)
    payment_type_display = serializers.CharField(source="get_payment_type_display", read_only=True)
    payment_choice_display = serializers.CharField(source="get_payment_choice_display", read_only=True)
    icsi_fees_payment_display = serializers.CharField(source="get_icsi_fees_payment_display", read_only=True)
    original_total_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    scholarship_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    scholarship = serializers.SerializerMethodField()
    fee_breakdown = serializers.SerializerMethodField()
    total_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    paid_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    remaining_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_registration_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_exam_fees = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_discount_percent = serializers.IntegerField(read_only=True)
    icsi_fees_total = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_paid = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_remaining = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    icsi_fees_status = serializers.CharField(read_only=True)
    is_paid = serializers.BooleanField(read_only=True)
    is_razorpay_paid = serializers.BooleanField(read_only=True)
    razorpay_payment_status = serializers.CharField(read_only=True)
    payment_history = serializers.SerializerMethodField()
    token_payment_terms_note = serializers.CharField(read_only=True)
    incentive_source_name = serializers.CharField(source='incentive_source.name', read_only=True, allow_null=True)
    school_name = serializers.SerializerMethodField()

    def get_school_name(self, obj):
        if obj.school_id and obj.school:
            return obj.school.name
        return obj.school_name_manual or None

    def get_scholarship(self, obj):
        sch = obj.scholarship
        if sch is None:
            return None
        from leads.serializers import LeadScholarshipSerializer
        return LeadScholarshipSerializer(sch).data

    def get_fee_breakdown(self, obj):
        return obj.fee_breakdown
    combo_future_batch_attempt = serializers.SerializerMethodField()
    combo_future_attempt_year = serializers.SerializerMethodField()
    schofee_month_plans = serializers.SerializerMethodField()
    finance_application = serializers.SerializerMethodField()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['id'] = instance.admission_code or str(instance.pk)
        return data

    def get_payment_history(self, obj):
        request = self.context.get('request')
        return obj.get_payment_history_list(request=request)

    def get_combo_future_batch_attempt(self, obj):
        return obj.combo_future_batch.batch_attempt if obj.combo_future_batch_id else None

    def get_combo_future_attempt_year(self, obj):
        return obj.combo_future_batch.attempt_year if obj.combo_future_batch_id else None

    def get_schofee_month_plans(self, obj):
        if not obj.fee_structure_id or not obj.fee_structure:
            return []
        from fees.serializers import FeeStructureMonthPlanSerializer
        qs = obj.fee_structure.month_plans.filter(is_active=True).order_by('months')
        return FeeStructureMonthPlanSerializer(qs, many=True).data

    def get_finance_application(self, obj):
        try:
            from schofee_finance.models import FinanceApplication
            from schofee_finance.serializers import FinanceApplicationDetailSerializer
            app = (
                FinanceApplication.objects.filter(admission=obj)
                .prefetch_related('participants', 'bank_statements')
                .order_by('-id')
                .first()
            )
            if not app:
                return None
            return FinanceApplicationDetailSerializer(app).data
        except Exception:
            return None

    class Meta:
        model = Admission
        fields = '__all__'


class AdmissionUpdateSerializer(serializers.ModelSerializer):
    """Partial-update serializer for PUT / PATCH."""
    phone_mother = serializers.CharField(max_length=15, required=False, allow_blank=True, allow_null=True)
    mother_phone = serializers.CharField(max_length=15, required=False, allow_blank=True, allow_null=True)

    class Meta:
        model = Admission
        exclude = ['submitted_at', 'updated_at']
        read_only_fields = ['id', 'admission_code', 'lead', 'status']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    def to_internal_value(self, data):
        mutable = data.dict() if hasattr(data, 'dict') else dict(data)
        has_branch = 'branch' in mutable
        has_branch_id = 'branch_id' in mutable
        if has_branch or has_branch_id:
            raw_branch = mutable.get('branch')
            if raw_branch in (None, '', 'null', 'undefined') and has_branch_id:
                raw_branch = mutable.get('branch_id')
            if isinstance(raw_branch, dict):
                raw_branch = raw_branch.get('id')
            if raw_branch in (None, '', 'null', 'undefined'):
                mutable.pop('branch', None)
            else:
                mutable['branch'] = raw_branch
            mutable.pop('branch_id', None)

        has_fs = 'fee_structure' in mutable
        has_fs_id = 'fee_structure_id' in mutable
        if has_fs or has_fs_id:
            raw_fs = mutable.get('fee_structure')
            if raw_fs in (None, '', 'null', 'undefined') and has_fs_id:
                raw_fs = mutable.get('fee_structure_id')
            if isinstance(raw_fs, dict):
                raw_fs = raw_fs.get('id') or raw_fs.get('pk') or raw_fs.get('name')
            if raw_fs in (None, '', 'null', 'undefined'):
                mutable.pop('fee_structure', None)
            else:
                raw_fs_str = str(raw_fs).strip()
                resolved_fs_id = raw_fs_str
                import uuid as _uuid
                try:
                    _uuid.UUID(raw_fs_str)
                except (ValueError, TypeError, AttributeError):
                    from fees.models import FeeStructure
                    matched_fs = (
                        FeeStructure.objects.filter(name__iexact=raw_fs_str, is_active=True)
                        .order_by('-created_at')
                        .first()
                    )
                    if matched_fs is not None:
                        resolved_fs_id = str(matched_fs.id)
                mutable['fee_structure'] = resolved_fs_id
            mutable.pop('fee_structure_id', None)
        return super().to_internal_value(mutable)

    def validate_branch(self, value):
        if value is not None and getattr(value, 'is_deleted', False):
            raise serializers.ValidationError("Branch not found.")
        return value

    def validate_phone_student(self, value):
        return validate_phone(value) if value else value

    def validate_phone_student_2(self, value):
        return validate_phone(value) if value else value

    def validate_phone_father(self, value):
        return validate_phone(value) if value else value

    def validate_phone_father_2(self, value):
        return validate_phone(value) if value else value

    def validate_phone_mother(self, value):
        return validate_phone(value) if value else value

    def validate_payment_choice(self, value):
        if not value:
            return value
        val = str(value).strip().lower()
        if val in ('cheque', 'check'):
            return 'cheque'
        return val

    def validate(self, data):
        data = super().validate(data)
        phone_student = data.get('phone_student') or getattr(self.instance, 'phone_student', None)
        phone_father = data.get('phone_father') or getattr(self.instance, 'phone_father', None)
        phone_mother = (
            data.get('mother_phone')
            or data.get('phone_mother')
            or data.get('phone_father_2')
            or getattr(self.instance, 'phone_father_2', None)
        )
        validate_admission_phone_uniqueness(phone_student, phone_father, phone_mother)

        if 'mother_phone' in data:
            if not data.get('phone_father_2'):
                data['phone_father_2'] = data['mother_phone']
            data.pop('mother_phone', None)

        if 'phone_mother' in data:
            if not data.get('phone_father_2'):
                data['phone_father_2'] = data['phone_mother']
            data.pop('phone_mother', None)

        if data.get('role_attributions'):
            data['role_attributions'] = {
                str(k).strip().lower(): str(v)
                for k, v in data['role_attributions'].items() if v
            }

        return data

# ── Admission Document Upload Serializer ──────────────────────────────────────

ADMISSION_DOCUMENT_FIELDS = ['doc_signature','doc_photo','doc_dob_certificate','doc_id_card','doc_tenth_marksheet','doc_twelfth_receipt','doc_twelfth_marksheet','doc_category_cert','doc_pan_card','payment_screenshot',]

class AdmissionDocumentUploadSerializer(serializers.Serializer):
    field_name = serializers.ChoiceField(
        choices=[(f, f) for f in ADMISSION_DOCUMENT_FIELDS],
        error_messages={
            'invalid_choice': (
                "'{input}' is not a valid document field. "
                f"Allowed: {ADMISSION_DOCUMENT_FIELDS}"
            )
        },
    )
    file = serializers.FileField()

    def validate_file(self, value):
        # doc_photo only allows images; all other fields also allow PDF
        if self.initial_data.get('field_name') == 'doc_photo':
            return _validate_file(value, allowed_types=['image/jpeg', 'image/png'])
        return _validate_file(value, allowed_types=['image/jpeg', 'image/png', 'application/pdf', 'image/webp'])


# ── Payment Submit Serializer (student uploads payment proof) ─────────────────

class PaymentSubmitSerializer(serializers.Serializer):
    payment_screenshot = serializers.FileField(
        required=True,
        help_text="Upload a screenshot or PDF receipt of the payment transaction.",
    )
    transaction_id = serializers.CharField(
        max_length=100,
        required=True,
        help_text="UPI / Bank transaction reference number.",
    )
    payment_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2,
        required=False,
        allow_null=True,
        default=None,
        help_text="Amount paid by the student.",
    )
    payment_note = serializers.CharField(
        required=False,
        allow_blank=True,
        default='',
        help_text="Optional note regarding payment.",
    )

    def validate_payment_screenshot(self, value):
        allowed_types = ['image/jpeg', 'image/png', 'image/webp', 'application/pdf']
        if value.content_type not in allowed_types:
            raise serializers.ValidationError(
                f"Unsupported file type '{value.content_type}'. "
                f"Allowed: {', '.join(allowed_types)}"
            )
        max_size_mb = 5
        if value.size > max_size_mb * 1024 * 1024:
            raise serializers.ValidationError(
                f"File size must be under {max_size_mb}MB. "
                f"Uploaded: {value.size / (1024 * 1024):.1f}MB."
            )
        return value