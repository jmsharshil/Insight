from rest_framework import serializers

from .models import (Student,ParentLink,BatchHistory,InventoryIssue,DigitalIDCard,StudentStatusHistory,STUDENT_STATUS_CHOICES,CourseUpgrade,)
from fees.serializers import StudentFeeDetailSerializer
from onboarding.models import Admission
from onboarding.serializers import AdmissionDetailSerializer


class AdmissionAcademicUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Admission
        fields = [
            'twelfth_percentage',
            'twelfth_percentile',
            'cseet_percentage',
            'cs_executive_percentage',
            'cs_professional_percentage',
        ]


class IssuedInventoryItemSerializer(serializers.Serializer):
    """Nested read-only snapshot of an inventory allocation issued to this student."""
    allocation_id = serializers.UUIDField(source='id')
    item_id = serializers.UUIDField(source='item.id')
    item_name = serializers.CharField(source='item.name')
    item_description = serializers.CharField(source='item.description')
    item_size = serializers.CharField(source='item.size')
    quantity = serializers.IntegerField()
    status = serializers.CharField()
    status_display = serializers.CharField(source='get_status_display')
    issued_at = serializers.DateTimeField()
    returned_at = serializers.DateTimeField()
    notes = serializers.CharField()

# ── Nested Micro-Serializers (read-only) ──────────────────────────────────────

class BranchInfoSerializer(serializers.Serializer):
    id   = serializers.UUIDField()
    name = serializers.CharField()
    city = serializers.CharField()


class CounsellorInfoSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    email = serializers.EmailField()
    phone = serializers.CharField()


class ParentLinkReadSerializer(serializers.ModelSerializer):
    parent_id = serializers.UUIDField(source='parent.id')
    parent_name  = serializers.CharField(source='parent.name')
    parent_email = serializers.EmailField(source='parent.email')
    parent_phone = serializers.CharField(source='parent.phone')


    relationship_display = serializers.CharField(source="get_relationship_display", read_only=True)

    class Meta:
        model  = ParentLink
        fields = [
            'id', 'relationship', 'is_primary',
            'parent_id', 'parent_name', 'parent_email', 'parent_phone',
            'linked_at',
         'relationship_display']


class BatchHistoryReadSerializer(serializers.ModelSerializer):
    changed_by_name = serializers.CharField(source='changed_by.name', default=None)

    class Meta:
        model  = BatchHistory
        fields = ['id', 'batch_name', 'reason', 'changed_by_name', 'changed_at']


class InventoryIssueReadSerializer(serializers.ModelSerializer):
    issued_by_name = serializers.CharField(source='issued_by.name', default=None)


    item_type_display = serializers.CharField(source="get_item_type_display", read_only=True)

    class Meta:
        model  = InventoryIssue
        fields = [
            'id', 'item_type', 'item_name', 'quantity', 'size', 'isbn',
            'issued_by_name', 'issued_at', 'returned_at', 'notes',
         'item_type_display']


class DigitalIDCardReadSerializer(serializers.ModelSerializer):
    class Meta:
        model  = DigitalIDCard
        fields = ['id', 'qr_data', 'qr_image', 'card_image', 'is_active', 'generated_at', 'regenerated_at']


class StudentStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_name = serializers.CharField(source='changed_by.name', default=None)


    old_status_display = serializers.CharField(source="get_old_status_display", read_only=True)
    new_status_display = serializers.CharField(source="get_new_status_display", read_only=True)

    class Meta:
        model  = StudentStatusHistory
        fields = ['id', 'old_status', 'new_status', 'reason', 'changed_by_name', 'changed_at', 'old_status_display', 'new_status_display']


def _serialize_enrolled_batches(student):
    """Return all batches the student is enrolled in (primary + upgraded/combo batches)."""
    seen_ids = set()
    items = []
    primary_id = student.batch_id

    enrollments = student.batch_enrollments.select_related('batch', 'batch__course').order_by('enrolled_at')
    for enrollment in enrollments:
        b = enrollment.batch
        if not b or b.id in seen_ids:
            continue
        seen_ids.add(b.id)
        items.append({
            'id': str(b.id),
            'name': b.name,
            'batch_code': b.batch_code,
            'course_id': str(b.course_id) if b.course_id else None,
            'course_name': b.course.name if b.course_id else None,
            'group_module': b.group_module,
            'batch_attempt': b.batch_attempt,
            'attempt_year': b.attempt_year,
            'start_date': b.start_date.isoformat() if b.start_date else None,
            'end_date': b.end_date.isoformat() if b.end_date else None,
            'is_active': b.is_active,
            'is_auto_created': b.is_auto_created,
            'is_primary': b.id == primary_id,
            'enrolled_at': enrollment.enrolled_at.isoformat() if enrollment.enrolled_at else None,
        })

    if primary_id and primary_id not in seen_ids and student.batch:
        b = student.batch
        items.insert(0, {
            'id': str(b.id),
            'name': b.name,
            'batch_code': b.batch_code,
            'course_id': str(b.course_id) if b.course_id else None,
            'course_name': b.course.name if b.course_id else None,
            'group_module': b.group_module,
            'batch_attempt': b.batch_attempt,
            'attempt_year': b.attempt_year,
            'start_date': b.start_date.isoformat() if b.start_date else None,
            'end_date': b.end_date.isoformat() if b.end_date else None,
            'is_active': b.is_active,
            'is_auto_created': b.is_auto_created,
            'is_primary': True,
            'enrolled_at': None,
        })

    return items


# ── Student List Serializer ───────────────────────────────────────────────────

class StudentListSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    """Lightweight — used for paginated list views."""
    full_name = serializers.SerializerMethodField()
    branch_name = serializers.CharField(source='branch.name', default=None)
    batch_name = serializers.CharField(source='current_batch_name', default=None)
    enrolled_batches = serializers.SerializerMethodField()
    photo_url = serializers.SerializerMethodField()
    qr_image_url = serializers.SerializerMethodField()

    gender_display = serializers.CharField(source="get_gender_display", read_only=True)
    blood_group_display = serializers.CharField(source="get_blood_group_display", read_only=True)
    emergency_contact_relationship_display = serializers.CharField(source="get_emergency_contact_relationship_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model  = Student
        fields = [
            'id', 'admission_number', 'full_name', 'email', 'phone_student',
            'course', 'group_module', 'batch_attempt',
            'branch', 'branch_name', 'batch_name', 'enrolled_batches',
            'status', 'status_display', 'is_topper', 'enrolled_at', 'photo_url', 'qr_image_url',
            'gender_display', 'blood_group_display', 'emergency_contact_relationship_display']
        
         

    def get_full_name(self, obj):
        return obj.full_name

    def get_enrolled_batches(self, obj):
        return _serialize_enrolled_batches(obj)

    def get_photo_url(self, obj):
        request = self.context.get('request')
        if obj.photo and request:
            return request.build_absolute_uri(obj.photo.url)
        return None

    def get_qr_image_url(self, obj):
        request = self.context.get('request')
        try:
            if hasattr(obj, 'id_card') and obj.id_card and obj.id_card.qr_image:
                if request:
                    return request.build_absolute_uri(obj.id_card.qr_image.url)
                return obj.id_card.qr_image.url
        except Exception:
            pass
        return None


# ── Student Detail Serializer (admin / counsellor full view) ──────────────────

class StudentDetailSerializer(serializers.ModelSerializer):
    """Full profile — used by admin / counsellor detail endpoints."""
    full_name = serializers.SerializerMethodField()
    branch = BranchInfoSerializer(read_only=True)
    current_batch_name = serializers.CharField(read_only=True)
    enrolled_batches = serializers.SerializerMethodField()
    assigned_counsellor = CounsellorInfoSerializer(read_only=True)
    parent_links = ParentLinkReadSerializer(many=True, read_only=True)
    batch_history = BatchHistoryReadSerializer(many=True, read_only=True)
    inventory_issues = InventoryIssueReadSerializer(many=True, read_only=True)
    id_card = DigitalIDCardReadSerializer(read_only=True)
    status_history = StudentStatusHistorySerializer(many=True, read_only=True)
    photo_url = serializers.SerializerMethodField()
    id_card_ready = serializers.BooleanField(read_only=True)
    branch_name = serializers.CharField(source='branch.name', default=None)
    issued_items = serializers.SerializerMethodField()
    admission = AdmissionDetailSerializer(read_only=True)
    fees = StudentFeeDetailSerializer(source='student_fees', many=True, read_only=True)


    gender_display = serializers.CharField(source="get_gender_display", read_only=True)
    blood_group_display = serializers.CharField(source="get_blood_group_display", read_only=True)
    emergency_contact_relationship_display = serializers.CharField(source="get_emergency_contact_relationship_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model  = Student
        fields = '__all__'

    def get_full_name(self, obj):
        return obj.full_name

    def get_enrolled_batches(self, obj):
        return _serialize_enrolled_batches(obj)

    def get_issued_items(self, obj):
        try:
            from inventory.models import ItemAllocation
            allocations = ItemAllocation.objects.filter(
                student=obj
            ).select_related('item').order_by('-issued_at')
            return IssuedInventoryItemSerializer(allocations, many=True).data
        except Exception:
            return []

    def get_photo_url(self, obj):
        request = self.context.get('request')
        if obj.photo and request:
            return request.build_absolute_uri(obj.photo.url)
        return None


# ── Student Self-Profile Serializer (student mobile app view) ─────────────────

class StudentSelfProfileSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    """
    Read-only view for the student themselves.
    Excludes internal admin fields (notes, status_history, counsellor details).
    """
    full_name = serializers.SerializerMethodField()
    branch = BranchInfoSerializer(read_only=True)
    current_batch_name = serializers.CharField(read_only=True)
    enrolled_batches = serializers.SerializerMethodField()
    parent_links = ParentLinkReadSerializer(many=True, read_only=True)
    id_card = DigitalIDCardReadSerializer(read_only=True)
    photo_url = serializers.SerializerMethodField()
    id_card_ready = serializers.BooleanField(read_only=True)


    gender_display = serializers.CharField(source="get_gender_display", read_only=True)
    blood_group_display = serializers.CharField(source="get_blood_group_display", read_only=True)
    emergency_contact_relationship_display = serializers.CharField(source="get_emergency_contact_relationship_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = Student
        fields = [
            'id', 'admission_number', 'full_name',
            'first_name', 'surname', 'father_name', 'mother_name',
            'dob', 'gender', 'blood_group', 'category', 'nationality',
            'email', 'phone_student', 'phone_student_2',
            'street', 'apartment', 'city', 'state', 'pincode', 'country',
            'emergency_contact_name', 'emergency_contact_phone', 'emergency_contact_relationship',
            'course', 'group_module', 'batch_attempt', 'qualification', 'location',
            'branch', 'current_batch_name', 'enrolled_batches',
            'photo_url', 'status', 'status_display', 'is_topper', 'enrolled_at',
            'parent_links', 'id_card', 'id_card_ready',
         'gender_display', 'blood_group_display', 'emergency_contact_relationship_display', 'status_display']

    def get_full_name(self, obj):
        return obj.full_name

    def get_enrolled_batches(self, obj):
        return _serialize_enrolled_batches(obj)

    def get_photo_url(self, obj):
        request = self.context.get('request')
        if obj.photo and request:
            return request.build_absolute_uri(obj.photo.url)
        return None


# ── Student Update Serializer ─────────────────────────────────────────────────

class StudentUpdateSerializer(serializers.ModelSerializer):
    """
    PATCH /api/students/<id>/
    All fields optional; restricted set — core immutable fields excluded.
    """
    class Meta:
        model  = Student
        exclude = [
            'id', 'admission_number', 'admission', 'user',
            'created_at', 'enrolled_at',
        ]
        read_only_fields = ['id', 'admission_number', 'admission', 'user']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    def validate_status(self, value):
        # Status changes via dedicated endpoint only (StudentStatusUpdateSerializer)
        raise serializers.ValidationError(
            "Use the /status/ endpoint to change student status."
        )


# ── Student Status Update Serializer ─────────────────────────────────────────

class StudentStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=STUDENT_STATUS_CHOICES)
    reason = serializers.CharField(required=False, allow_blank=True)


# ── Student Topper Update Serializer ─────────────────────────────────────────

class StudentTopperUpdateSerializer(serializers.Serializer):
    is_topper = serializers.BooleanField(required=False)


# ── Inventory Issue Create Serializer ─────────────────────────────────────────

class InventoryIssueCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model  = InventoryIssue
        fields = ['item_type', 'item_name', 'quantity', 'size', 'isbn', 'notes']

    def validate_quantity(self, value):
        if value < 1:
            raise serializers.ValidationError("Quantity must be at least 1.")
        return value


# ── Batch Allocate Serializer ─────────────────────────────────────────────────

class BatchAllocateSerializer(serializers.Serializer):
    batch_name = serializers.CharField(max_length=200)
    reason = serializers.CharField(required=False, allow_blank=True)


# ── Document Upload Serializer ────────────────────────────────────────────────

ALLOWED_DOC_TYPES = ['image/jpeg', 'image/png', 'application/pdf']
MAX_DOC_SIZE_MB   = 5

DOCUMENT_FIELD_CHOICES = [
    'doc_signature', 'doc_dob_certificate', 'doc_id_proof',
    'doc_tenth_marksheet', 'doc_twelfth_marksheet',
    'doc_category_cert', 'doc_graduation_cert', 'doc_pan_card', 'photo',
]


class DocumentUploadSerializer(serializers.Serializer):
    """
    POST /api/admissions/<id>/documents/
    POST /api/students/<id>/documents/
    Upload or replace a single named document on the record.
    """
    field_name = serializers.ChoiceField(choices=[(f, f) for f in DOCUMENT_FIELD_CHOICES])
    file       = serializers.FileField()

    def validate_file(self, value):
        if value.content_type not in ALLOWED_DOC_TYPES:
            raise serializers.ValidationError(
                f"Unsupported file type '{value.content_type}'. "
                f"Allowed: {', '.join(ALLOWED_DOC_TYPES)}"
            )
        max_bytes = MAX_DOC_SIZE_MB * 1024 * 1024
        if value.size > max_bytes:
            raise serializers.ValidationError(
                f"File size must be under {MAX_DOC_SIZE_MB}MB. "
                f"Uploaded: {value.size / (1024 * 1024):.1f}MB."
            )
        return value


# ── QR / ID Card Serializer ───────────────────────────────────────────────────

class QRIdentitySerializer(serializers.Serializer):
    """
    Response payload for GET /api/students/<id>/qr-id/
    Returns all data needed to render the digital ID card client-side,
    plus the raw QR payload the mobile app encodes.
    """
    student_id = serializers.UUIDField()
    admission_number = serializers.CharField()
    full_name = serializers.CharField()
    course = serializers.CharField()
    batch_name = serializers.CharField(allow_null=True)
    branch_name = serializers.CharField(allow_null=True)
    photo_url = serializers.CharField(allow_null=True)
    qr_payload = serializers.CharField()   # UUID string — scanned at check-in
    qr_image_url = serializers.CharField(allow_null=True)
    card_image_url = serializers.CharField(allow_null=True)
    generated_at = serializers.DateTimeField(allow_null=True)
    is_active = serializers.BooleanField()



# ── Course Upgrade Serializers ────────────────────────────────────────────────

def _validate_upgrade_result_file(value):
    if value is None:
        return value
    content_type = getattr(value, 'content_type', None)
    if content_type and content_type not in ALLOWED_DOC_TYPES:
        raise serializers.ValidationError(
            f"Unsupported file type '{content_type}'. "
            f"Allowed: {', '.join(ALLOWED_DOC_TYPES)}"
        )
    max_bytes = MAX_DOC_SIZE_MB * 1024 * 1024
    if value.size > max_bytes:
        raise serializers.ValidationError(
            f"File size must be under {MAX_DOC_SIZE_MB}MB. "
            f"Uploaded: {value.size / (1024 * 1024):.1f}MB."
        )
    return value


class CourseUpgradeInitiateSerializer(serializers.Serializer):
    """Input for POST /students/{id}/upgrade-course/"""
    to_course        = serializers.ChoiceField(
        choices=[('cs_executive', 'CS Executive'), ('cs_professional', 'CS Professional')],
        required=False, allow_null=True,
        help_text='Optional target course (auto-inferred if omitted: cseet → cs_executive, cs_executive → cs_professional)',
    )
    group_module     = serializers.ChoiceField(choices=[
        ('both', 'Both Modules'), ('full', 'Full Syllabus'), ('all', 'All Modules'),
        ('module_1', 'Module 1'), ('module_2', 'Module 2'), ('module_3', 'Module 3'),
    ])
    batch_attempt    = serializers.ChoiceField(choices=[
        ('june', 'June'), ('dec', 'December'),
    ])
    attempt_year     = serializers.IntegerField(
        required=False, allow_null=True, min_value=2020, max_value=2100,
        help_text='Target exam attempt year (e.g. 2027). Auto-calculated from ICSI rules if omitted.',
    )
    year             = serializers.IntegerField(
        required=False, allow_null=True, min_value=2020, max_value=2100, write_only=True,
        help_text='Alias for attempt_year (e.g. 2027).',
    )
    fee_structure_id = serializers.UUIDField(
        required=False, allow_null=True,
        help_text='Override auto-detected target course fee structure',
    )
    batch_id         = serializers.UUIDField(
        required=False, allow_null=True,
        help_text='Optional preferred target course batch (auto-created on payment if omitted)',
    )
    result_document  = serializers.FileField(
        required=False, allow_null=True,
        help_text='Optional passing result/marksheet document (PDF, JPG, PNG; max 5MB)',
    )
    notes            = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_result_document(self, value):
        return _validate_upgrade_result_file(value)

    def validate(self, attrs):
        if attrs.get('attempt_year') is None and attrs.get('year') is not None:
            attrs['attempt_year'] = attrs['year']
        return attrs


class CourseUpgradeCompleteSerializer(serializers.Serializer):
    """
    Input for POST /students/{id}/upgrade-course/{upgrade_id}/complete/.
    If the upgrade fee payment is not yet verified, inline payment confirmation
    details (`payment_mode`) can be supplied to record & verify the payment atomically.
    """
    payment_mode    = serializers.ChoiceField(
        choices=[('cash', 'Cash'), ('online', 'Online Transfer'), ('cheque', 'Cheque'), ('dd', 'Demand Draft'), ('upi', 'UPI')],
        required=False,
    )
    amount          = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    transaction_ref = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    payment_date    = serializers.DateField(required=False)
    note            = serializers.CharField(required=False, allow_blank=True, default='')
    result_document = serializers.FileField(
        required=False, allow_null=True,
        help_text='Optional passing result/marksheet document (PDF, JPG, PNG; max 5MB)',
    )

    def validate_result_document(self, value):
        return _validate_upgrade_result_file(value)


class CourseUpgradeReadSerializer(serializers.ModelSerializer):
    student_id          = serializers.UUIDField(source='student.id', read_only=True)
    student_name        = serializers.CharField(source='student.full_name', read_only=True)
    student_adm_no      = serializers.CharField(source='student.admission_number', read_only=True)
    initiated_by_name   = serializers.CharField(source='initiated_by.name', default=None)
    completed_by_name   = serializers.CharField(source='completed_by.name', default=None)
    status_display      = serializers.CharField(source='get_status_display', read_only=True)
    new_batch_id         = serializers.UUIDField(source='new_batch.id', default=None)
    new_batch_name       = serializers.CharField(source='new_batch.name', default=None)
    new_batch_is_active  = serializers.BooleanField(source='new_batch.is_active', default=None, allow_null=True)
    new_batch_start_date = serializers.DateField(source='new_batch.start_date', default=None, allow_null=True)
    new_batch_end_date   = serializers.DateField(source='new_batch.end_date', default=None, allow_null=True)
    is_dual_batch        = serializers.SerializerMethodField()
    fee_total            = serializers.DecimalField(
        source='student_fee.total_amount', max_digits=10, decimal_places=2,
        default=None, allow_null=True,
    )
    fee_paid            = serializers.DecimalField(
        source='student_fee.amount_paid', max_digits=10, decimal_places=2,
        default=None, allow_null=True,
    )
    fee_status          = serializers.CharField(source='student_fee.status', default=None)
    fee_id              = serializers.UUIDField(source='student_fee.id', default=None)
    result_document_url = serializers.SerializerMethodField()

    class Meta:
        model  = CourseUpgrade
        fields = [
            'id', 'student_id', 'student_name', 'student_adm_no',
            'from_course', 'to_course', 'group_module', 'batch_attempt', 'attempt_year',
            'new_batch_id', 'new_batch_name', 'new_batch_is_active',
            'new_batch_start_date', 'new_batch_end_date', 'is_dual_batch',
            'status', 'status_display',
            'fee_id', 'fee_total', 'fee_paid', 'fee_status',
            'result_document', 'result_document_url',
            'initiated_by_name', 'completed_by_name',
            'initiated_at', 'completed_at', 'notes',
        ]

    def get_is_dual_batch(self, obj):
        if obj.status != 'completed' or not obj.new_batch_id:
            return False
        student = obj.student
        return bool(student.batch_id and student.batch_id != obj.new_batch_id)

    def get_result_document_url(self, obj):
        if not obj.result_document:
            return None
        request = self.context.get('request')
        if request:
            return request.build_absolute_uri(obj.result_document.url)
        return obj.result_document.url


class CourseUpgradeCancelSerializer(serializers.Serializer):
    """Input for POST /students/{id}/upgrade-course/{upgrade_id}/cancel/"""
    reason = serializers.CharField(required=False, allow_blank=True, default='')
