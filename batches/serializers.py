from datetime import datetime, timedelta

from django.db import transaction
from rest_framework import serializers
from .models import (
    Course, Subject, Batch, BatchStudent, BatchFaculty,
    Classroom, TimetableSlot, DAY_CHOICES, SESSION_CHOICES,
    CourseLevel, Chapter, Syllabus, SyllabusModule,
    SESSION_TYPE_CHOICES, SLOT_CODE_CHOICES,
)
from django.conf import settings
from django.contrib.auth import get_user_model
from faculty.models import FacultyProfile  # still needed by BatchFaculty serializers

User = get_user_model()


# ═══════════════════════════════════════════════════════════════════════════════
#  Course Serializers
# ═══════════════════════════════════════════════════════════════════════════════

# E2 — SyllabusModule serializer (forward-declared so SyllabusSerializer can use it)
class SyllabusModuleSerializer(serializers.ModelSerializer):
    """Read/write serializer for SyllabusModule."""
    subjects = serializers.SerializerMethodField(read_only=True)
    chapters = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = SyllabusModule
        fields = [
            'id', 'syllabus', 'name', 'order', 'description',
            'is_active', 'created_at', 'subjects', 'chapters', 'organization',
        ]
        read_only_fields = ['id', 'created_at']
        extra_kwargs = {'organization': {'required': False, 'allow_null': True}}

    def get_subjects(self, obj):
        qs = Subject.objects.filter(module=obj, is_active=True)
        return SubjectListSerializer(qs, many=True, context=self.context).data

    def get_chapters(self, obj):
        qs = obj.chapters.filter(is_active=True).order_by('order', 'name')
        return ChapterSerializer(qs, many=True, context=self.context).data

    def create(self, validated_data):
        if 'organization' not in validated_data or validated_data.get('organization') is None:
            request = self.context.get('request')
            if request and getattr(request.user, 'organization', None):
                validated_data['organization'] = request.user.organization
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data.pop('syllabus', None)  # don't allow moving module to another syllabus
        return super().update(instance, validated_data)


# E2 — forward declare so CourseDetailSerializer can reference it
class SyllabusSerializer(serializers.ModelSerializer):
    modules  = serializers.SerializerMethodField(read_only=True)
    modules_count = serializers.SerializerMethodField(read_only=True)
    level_name = serializers.CharField(source='level.name', read_only=True, default=None)
    course_id = serializers.UUIDField(source='level.course_id', read_only=True, default=None)
    course_name = serializers.CharField(source='level.course.name', read_only=True, default=None)
    subjects = serializers.SerializerMethodField(read_only=True)  # subjects not in any module
    chapters = serializers.SerializerMethodField(read_only=True)  # chapters not in any module
    existing_syllabus = serializers.PrimaryKeyRelatedField(
        queryset=Syllabus.objects.select_related('level', 'level__course').all(),
        required=False,
        allow_null=True,
        write_only=True,
    )

    class Meta:
        model = Syllabus
        fields = [
            'id', 'level', 'level_name', 'course_id', 'course_name', 'name', 'year', 'description',
            'start_date', 'end_date',
            'is_active', 'created_at',
            'modules_count', 'modules', 'subjects', 'chapters', 'organization',
            'existing_syllabus',
        ]
        read_only_fields = ['id', 'created_at']
        extra_kwargs = {'organization': {'required': False, 'allow_null': True}}

    def to_internal_value(self, data):
        if hasattr(data, 'copy'):
            data = data.copy()
        elif isinstance(data, dict):
            data = dict(data)
        if isinstance(data, dict) and data.get('existing_syllabus') in ('', 'null', 'None'):
            data['existing_syllabus'] = None
        return super().to_internal_value(data)

    def validate_existing_syllabus(self, value):
        if value is None:
            return None
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        if user and getattr(user, 'organization', None) and not getattr(user, 'is_superuser', False):
            user_org_id = user.organization_id
            if value.organization_id and value.organization_id != user_org_id:
                raise serializers.ValidationError('Selected existing syllabus does not belong to your organization.')
            if not value.organization_id:
                course_org_id = (
                    getattr(value.level.course, 'organization_id', None)
                    if (value.level and value.level.course)
                    else None
                )
                if course_org_id and course_org_id != user_org_id:
                    raise serializers.ValidationError('Selected existing syllabus does not belong to your organization.')
        return value

    def create(self, validated_data):
        existing_syllabus = validated_data.pop('existing_syllabus', None)
        if 'organization' not in validated_data or validated_data.get('organization') is None:
            request = self.context.get('request')
            if request and getattr(request.user, 'organization', None):
                validated_data['organization'] = request.user.organization
        with transaction.atomic():
            syllabus = super().create(validated_data)
            if existing_syllabus:
                from .services import copy_syllabus_data
                copy_syllabus_data(existing_syllabus, syllabus)
        return syllabus

    def update(self, instance, validated_data):
        validated_data.pop('existing_syllabus', None)
        return super().update(instance, validated_data)

    def get_modules_count(self, obj):
        return obj.modules.filter(is_active=True).count()

    def validate(self, data):
        start_date = data.get('start_date') or (self.instance.start_date if self.instance else None)
        end_date = data.get('end_date') or (self.instance.end_date if self.instance else None)
        if start_date and end_date and end_date < start_date:
            raise serializers.ValidationError({'end_date': 'End date cannot be earlier than start date.'})
        return data

    def get_modules(self, obj):
        qs = obj.modules.filter(is_active=True).order_by('order', 'name')
        return SyllabusModuleSerializer(qs, many=True, context=self.context).data

    def get_subjects(self, obj):
        # subjects that belong to this syllabus but NOT assigned to any module
        qs = Subject.objects.filter(syllabus=obj, module__isnull=True, is_active=True)
        return SubjectListSerializer(qs, many=True, context=self.context).data

    def get_chapters(self, obj):
        # Direct chapters under syllabus without a module (or chapters of subjects without module)
        direct_qs = obj.direct_chapters.filter(module__isnull=True, is_active=True)
        subj_chapters_qs = Chapter.objects.filter(subject__syllabus=obj, module__isnull=True, is_active=True)
        qs = (direct_qs | subj_chapters_qs).distinct().order_by('order', 'name')
        return ChapterSerializer(qs, many=True, context=self.context).data

class CourseLevelSerializer(serializers.ModelSerializer):
    """Read/write serializer for CourseLevel (E2)."""
    course_type_display = serializers.CharField(source="get_course_type_display", read_only=True)
    syllabuses = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()

    class Meta:
        model = CourseLevel
        fields = ['id', 'course', 'name', 'course_type', 'course_type_display', 'duration_months', 'fee_amount', 'description', 'is_active', 'syllabuses', 'subjects']
        read_only_fields = ['id', 'course']

    def get_syllabuses(self, obj):
        qs = obj.syllabuses.filter(is_active=True)
        return SyllabusSerializer(qs, many=True, context=self.context).data

    def get_subjects(self, obj):
        qs = Subject.objects.filter(level=obj, is_active=True)
        return SubjectListSerializer(qs, many=True, context=self.context).data


class CourseListSerializer(serializers.ModelSerializer):
    subject_count = serializers.IntegerField(read_only=True, default=0)
    levels = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = ['id', 'name', 'code', 'is_active', 'subject_count', 'created_at', 'levels']

    def get_levels(self, obj):
        qs = obj.levels.filter(is_active=True)
        return CourseLevelSerializer(qs, many=True).data


class CourseDetailSerializer(serializers.ModelSerializer):
    subjects = serializers.SerializerMethodField()
    levels   = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = '__all__'

    def get_subjects(self, obj):
        from batches.models import Subject
        qs = Subject.objects.filter(level__course=obj, is_active=True)
        return SubjectListSerializer(qs, many=True, context=self.context).data

    def get_levels(self, obj):
        qs = obj.levels.filter(is_active=True)
        return CourseLevelSerializer(qs, many=True, context=self.context).data


class CourseCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Course
        fields = ['name', 'description', 'is_active', 'organization']

    def validate_code(self, value):
        if not value:
            return ''
        return value.upper().strip()

    def create(self, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = self.context['request'].user.organization
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = instance.organization or self.context['request'].user.organization
        return super().update(instance, validated_data)


# ═══════════════════════════════════════════════════════════════════════════════
#  Subject Serializers
# ═══════════════════════════════════════════════════════════════════════════════

# E2 — forward declare so SubjectListSerializer can reference it
class ChapterSerializer(serializers.ModelSerializer):
    """Read/write serializer for Chapter (E2). faculties = User IDs (primary or additional role 'faculty')."""
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    syllabus_name = serializers.CharField(source='syllabus.name', read_only=True)
    module_name = serializers.CharField(source='module.name', read_only=True)
    faculties = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=User.objects.none(),
        required=False,
    )
    faculties_details = serializers.SerializerMethodField(read_only=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core.utils import get_role_filter_q
        faculty_qs = User.objects.filter(get_role_filter_q('faculty'))
        faculties_field = self.fields.get('faculties')
        if faculties_field is not None:
            if hasattr(faculties_field, 'child_relation'):
                faculties_field.child_relation.queryset = faculty_qs
            else:
                faculties_field.queryset = faculty_qs

    class Meta:
        model = Chapter
        fields = [
            'id', 'subject', 'subject_name',
            'syllabus', 'syllabus_name',
            'module', 'module_name',
            'name', 'order', 'description', 'is_active',
            'duration_hours', 'faculties', 'faculties_details'
        ]
        read_only_fields = ['id']

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        if 'faculties' in data:
            facs = data.get('faculties')
            if facs is None:
                facs = []
            elif isinstance(facs, str):
                import json
                try:
                    facs = json.loads(facs)
                except Exception:
                    facs = [f.strip() for f in facs.split(',') if f.strip()]
            if not isinstance(facs, list):
                facs = [facs] if facs else []
            # Ensure all items are strings (User UUIDs)
            data['faculties'] = [str(f).strip() for f in facs if f]
        return super().to_internal_value(data)

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # faculties are User IDs now — ensure they are string UUIDs
        if 'faculties' in ret and isinstance(ret['faculties'], list):
            ret['faculties'] = [str(f) for f in ret['faculties']]
        return ret

    def get_faculties_details(self, obj):
        return [
            {
                'id': str(user.id),
                'user_id': str(user.id),
                'name': user.name or '',
                'email': user.email or '',
                'phone': user.phone or '',
                'level': user.level or '',
                'levels': [{'id': str(lvl.id), 'name': lvl.name} for lvl in user.levels.all()] if hasattr(user, 'levels') else [],
            }
            for user in obj.faculties.all()
        ]

    def validate(self, data):
        # Infer parent relationships
        subject = data.get('subject') or (self.instance.subject if self.instance else None) or self.context.get('subject')
        module = data.get('module') or (self.instance.module if self.instance else None) or self.context.get('module')
        syllabus = data.get('syllabus') or (self.instance.syllabus if self.instance else None) or self.context.get('syllabus')

        if not subject and not module and not syllabus:
            raise serializers.ValidationError('Chapter must belong to a subject, module, or syllabus.')
        return data

    def create(self, validated_data):
        faculties = validated_data.pop('faculties', None)
        module = validated_data.get('module') or self.context.get('module')
        subject = validated_data.get('subject') or self.context.get('subject')
        syllabus = validated_data.get('syllabus') or self.context.get('syllabus')

        if module:
            validated_data['module'] = module
            if not syllabus and module.syllabus:
                validated_data['syllabus'] = module.syllabus
        if subject:
            validated_data['subject'] = subject
            if not syllabus and subject.syllabus:
                validated_data['syllabus'] = subject.syllabus
            if not validated_data.get('module') and subject.module:
                validated_data['module'] = subject.module
        if syllabus and 'syllabus' not in validated_data:
            validated_data['syllabus'] = syllabus

        chapter = super().create(validated_data)
        if faculties is not None:
            chapter.faculties.set(faculties)
        return chapter

    def update(self, instance, validated_data):
        faculties = validated_data.pop('faculties', None)
        chapter = super().update(instance, validated_data)
        if faculties is not None:
            chapter.faculties.set(faculties)
        return chapter


class SubjectListSerializer(serializers.ModelSerializer):
    level_name = serializers.CharField(source='level.name', read_only=True)
    syllabus_name = serializers.CharField(source='syllabus.name', read_only=True)
    module_name = serializers.CharField(source='module.name', read_only=True)
    course_name = serializers.CharField(source='level.course.name', read_only=True)
    chapters    = serializers.SerializerMethodField()
    papers = serializers.SerializerMethodField()
    exams = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = ['id', 'level', 'level_name', 'syllabus', 'syllabus_name',
                  'module', 'module_name',
                  'course_name', 'name', 'code',
                  'total_hours', 'is_active', 'chapters', 'papers', 'exams']

    def get_chapters(self, obj):
        qs = obj.chapters.filter(is_active=True)
        return ChapterSerializer(qs, many=True).data

    def get_papers(self, obj):
        from exams.serializers import SubjectPaperSerializer
        qs = obj.papers.all()
        return SubjectPaperSerializer(qs, many=True).data

    def get_exams(self, obj):
        from exams.serializers import ExamListSerializer
        qs = obj.exams.filter(is_deleted=False)
        return ExamListSerializer(qs, many=True, context=self.context).data


class SubjectCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subject
        fields = ['level', 'syllabus', 'module', 'name', 'is_active', 'organization']
        # total_hours is now auto-managed via Chapter.duration_hours signals

    # def validate_code(self, value):
    #     if not value:
    #         return ''
    #     return value.upper().strip()

    def create(self, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = self.context['request'].user.organization
        instance = super().create(validated_data)
        # Ensure total_hours is calculated after creation (in case chapters are added via nested later)
        instance.update_total_hours()
        return instance

    def update(self, instance, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = instance.organization or self.context['request'].user.organization
        instance = super().update(instance, validated_data)
        instance.update_total_hours()
        return instance


# ═══════════════════════════════════════════════════════════════════════════════
#  Batch Serializers
# ═══════════════════════════════════════════════════════════════════════════════

class BatchListSerializer(serializers.ModelSerializer):
    course_name = serializers.CharField(source='course.name', read_only=True)
    fee_structure_name = serializers.CharField(source='fee_structure.name', read_only=True)
    syllabus_name = serializers.CharField(source='syllabus.name', read_only=True)
    enrolled_count = serializers.IntegerField(read_only=True, default=0)
    group_module_display = serializers.CharField(source="get_group_module_display", read_only=True)
    batch_attempt_display = serializers.CharField(source="get_batch_attempt_display", read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True, default=None)
    qr_image_url = serializers.ImageField(source='qr_image', read_only=True)

    class Meta:
        model = Batch
        fields = ['id', 'fee_structure', 'fee_structure_name', 'course', 'course_name', 'branch', 'branch_name', 'syllabus', 'syllabus_name', 'name', 'batch_code',
                  'group_module', 'batch_attempt',
                  'start_date', 'end_date', 'max_students', 'enrolled_count',
                  'timing', 'is_active', 'created_at', 'group_module_display', 'batch_attempt_display', 'qr_image_url']


class BatchDetailSerializer(serializers.ModelSerializer):
    course_name = serializers.CharField(source='course.name', read_only=True)
    fee_structure_name = serializers.CharField(source='fee_structure.name', read_only=True)
    syllabus_name = serializers.CharField(source='syllabus.name', read_only=True)
    enrolled_students = serializers.SerializerMethodField()
    assigned_faculty = serializers.SerializerMethodField()
    group_module_display = serializers.CharField(source="get_group_module_display", read_only=True)
    batch_attempt_display = serializers.CharField(source="get_batch_attempt_display", read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True, default=None)
    qr_image_url = serializers.ImageField(source='qr_image', read_only=True)

    class Meta:
        model = Batch
        fields = '__all__'

    def get_enrolled_students(self, obj):
        qs = obj.batch_students.select_related('student').all()
        return BatchStudentReadSerializer(qs, many=True).data

    def get_assigned_faculty(self, obj):
        faculty_list = []
        if obj.syllabus:
            from django.contrib.auth import get_user_model
            User = get_user_model()
            faculties = User.objects.filter(
                faculty_chapters__subject__syllabus=obj.syllabus,
                is_active=True
            ).distinct()
            for faculty in faculties:
                faculty_list.append({
                    'id': str(faculty.id),
                    'name': faculty.name,
                })
        return faculty_list


class BatchCreateUpdateSerializer(serializers.ModelSerializer):
    name = serializers.CharField(max_length=200, required=False, allow_blank=True)
    batch_code = serializers.CharField(max_length=30, required=False, allow_blank=True)
    class Meta:
        model = Batch
        fields = ['fee_structure', 'course', 'syllabus', 'name', 'batch_code', 'group_module',
                  'batch_attempt', 'start_date', 'end_date',
                  'max_students', 'timing', 'is_active', 'organization', 'branch']
        extra_kwargs = {
            'course': {'required': False},
        }

    def validate(self, data):
        fs = data.get('fee_structure')
        if fs is not None:
            if not fs.course_id:
                raise serializers.ValidationError(
                    {'fee_structure': 'Selected fee structure has no course.'})
            # Course, attempt and year always come from the fee structure
            data['course'] = fs.course
            if fs.attempt:
                data['batch_attempt'] = fs.attempt
            if fs.group_module:
                data['group_module'] = fs.group_module
            if fs.year:
                data['attempt_year'] = fs.year
        elif self.instance is None:
            raise serializers.ValidationError({'fee_structure': 'This field is required.'})

        start = data.get('start_date')
        end = data.get('end_date')
        if start and end and start >= end:
            raise serializers.ValidationError(
                {'end_date': 'End date must be after start date.'}
            )
        return data

    def validate_batch_code(self, value):
        if not value:
            return ''
        return value.upper().strip()

    def create(self, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = self.context['request'].user.organization
        # Name is always auto-generated (see Batch.save)
        validated_data['name'] = ''
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = instance.organization or self.context['request'].user.organization
        return super().update(instance, validated_data)


# ── Batch-Student / Faculty link serializers ──────────────────────────────────

from students.models import Student


class BatchStudentReadSerializer(serializers.ModelSerializer):
    student_id = serializers.SerializerMethodField()
    admission_number = serializers.SerializerMethodField()
    student_name = serializers.SerializerMethodField()
    student_email = serializers.SerializerMethodField()

    class Meta:
        model = BatchStudent
        fields = ['id', 'student_id', 'admission_number', 'student_name', 'student_email', 'enrolled_at']

    def get_student_id(self, obj):
        return str(obj.student.id) if obj.student else None

    def get_admission_number(self, obj):
        return obj.student.admission_number if obj.student else None

    def get_student_name(self, obj):
        return obj.student.full_name if obj.student else None

    def get_student_email(self, obj):
        return obj.student.email if obj.student else None

class AssignStudentsSerializer(serializers.Serializer):
    student_ids = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False
    )


from faculty.models import FacultyProfile


class BatchFacultyReadSerializer(serializers.ModelSerializer):
    faculty_id = serializers.SerializerMethodField()
    employee_id = serializers.SerializerMethodField()
    faculty_name = serializers.SerializerMethodField()
    subject_name = serializers.CharField(
        source='subject.name',
        read_only=True,
        default=None
    )

    class Meta:
        model = BatchFaculty
        fields = [
            'id',
            'faculty_id',
            'employee_id',
            'faculty_name',
            'subject',
            'subject_name',
            'assigned_at',
        ]

    def get_faculty_id(self, obj):
        return str(obj.faculty.id) if obj.faculty else None

    def get_employee_id(self, obj):
        return obj.faculty.employee_id if obj.faculty else None

    def get_faculty_name(self, obj):
        return obj.faculty.user.name if obj.faculty and obj.faculty.user else ''

class AssignFacultySerializer(serializers.Serializer):
    faculty_id = serializers.UUIDField()
    subject_id = serializers.UUIDField(required=False, allow_null=True)


# ═══════════════════════════════════════════════════════════════════════════════
#  Classroom Serializers
# ═══════════════════════════════════════════════════════════════════════════════

class ClassroomListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Classroom
        fields = ['id', 'name', 'capacity', 'is_active']


class ClassroomCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Classroom
        fields = ['name', 'capacity', 'is_active', 'organization']

    def create(self, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = self.context['request'].user.organization
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = instance.organization or self.context['request'].user.organization
        return super().update(instance, validated_data)


# ═══════════════════════════════════════════════════════════════════════════════
#  Timetable Slot Serializers (updated for E4)
# ═══════════════════════════════════════════════════════════════════════════════

class TimetableSlotListSerializer(serializers.ModelSerializer):
    batch_name = serializers.CharField(source='batch.name', read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True, default=None)
    faculty_name = serializers.CharField(source='faculty.user.name', read_only=True, default=None)
    faculty_employee_id = serializers.CharField(source='faculty.employee_id',read_only=True,default=None)
    classroom_name = serializers.CharField(source='classroom.name', read_only=True, default=None)
    day_label = serializers.SerializerMethodField()
    day_of_week_display = serializers.SerializerMethodField()
    session_type_display = serializers.CharField(source="get_session_type_display", read_only=True)
    course = serializers.UUIDField(source='batch.course.id', read_only=True, default=None)
    course_name = serializers.CharField(source='batch.course.name', read_only=True, default=None)
    course_code = serializers.CharField(source='batch.course.code', read_only=True, default=None)
    examiners_names = serializers.SerializerMethodField()
    paper_checkers_names = serializers.SerializerMethodField()
    chapters_names = serializers.SerializerMethodField()

    class Meta:
        model = TimetableSlot
        fields = ['id', 'batch', 'batch_name',
                  'course', 'course_name', 'course_code',
                  'subject', 'subject_name', 'faculty_employee_id',
                  'faculty', 'faculty_name', 'classroom', 'classroom_name',
                  'day_of_week', 'day_label', 'start_time', 'end_time',
                  'is_recurring', 'effective_from', 'effective_to',
                  'day_of_week_display',
                  # E4 fields
                  'session_type', 'session_type_display', 'session_name', 'slot_code',
                  'session_date', 'chapters', 'chapters_names',
                  'examiners', 'examiners_names',
                  'paper_checkers', 'paper_checkers_names',
                  'exam',
                  ]

    exam = serializers.UUIDField(source='exam.id', read_only=True, default=None)

    def get_chapters_names(self, obj):
        return [c.name for c in obj.chapters.all()]

    def get_examiners_names(self, obj):
        return [e.name for e in obj.examiners.all()]

    def get_paper_checkers_names(self, obj):
        return [pc.name for pc in obj.paper_checkers.all()]

    def get_day_label(self, obj):
        if obj.day_of_week is None:
            return None
        return dict(DAY_CHOICES).get(obj.day_of_week, '')

    def get_day_of_week_display(self, obj):
        if obj.day_of_week is None:
            return None
        return dict(DAY_CHOICES).get(obj.day_of_week, '')



class ExamDataSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200, required=False)
    exam_type = serializers.CharField(max_length=20, default='subjective')
    exam_mode = serializers.CharField(max_length=20,default='offline')
    total_marks = serializers.IntegerField(required=False, default=0)
    pass_marks = serializers.IntegerField(required=True)
    duration_minutes = serializers.IntegerField(required=False)
    instructions = serializers.CharField(required=False, allow_blank=True)
    result_release_mode = serializers.CharField(max_length=20, default='instant')
    selected_papers = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_empty=True,
        help_text='List of SubjectPaper UUIDs to link to the exam.'
    )


class TimetableSlotCreateUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = TimetableSlot
        fields = [
            'batch', 'subject', 'faculty', 'classroom',
            'day_of_week', 'start_time', 'end_time',
            'is_recurring', 'effective_from', 'effective_to', 'organization',
            # E4 new fields
            'session_type', 'session_name', 'slot_code', 'session_date',
            'chapters', 'examiners', 'paper_checkers',
            'exam_data',
        ]

    exam_data = ExamDataSerializer(write_only=True, required=False, allow_null=True)

    def validate(self, data):  # noqa: C901  (long but intentionally complete)
        from batches.constants import FIXED_SLOTS, SESSION_DURATIONS
        from datetime import datetime, time as dt_time

        session_type = data.get('session_type', 'regular')

        if session_type in ['class_test', 'prelim']:
            if not data.get('exam_data'):
                raise serializers.ValidationError({'exam_data': f'exam_data is required for {session_type} session.'})
        elif session_type in ['regular', 'practice']:
            if data.get('exam_data'):
                raise serializers.ValidationError({'exam_data': f'exam_data must be blank for {session_type} session.'})

        def _require(field, label=None):
            label = label or field
            val = data.get(field)
            if val is None or val == '':
                raise serializers.ValidationError({field: f'{label} is required for {session_type} session.'})

        def _forbid(field, label=None):
            label = label or field
            val = data.get(field)
            if val is not None and val != '' and val != []:
                raise serializers.ValidationError({field: f'{label} must be blank for {session_type} session.'})

        def _add_minutes(t, minutes):
            dt = datetime.combine(datetime(2000, 1, 1), t) + timedelta(minutes=minutes)
            return dt.time()

        if session_type == 'regular':
            _require('slot_code')
            _require('faculty')
            _forbid('examiners')
            _forbid('paper_checkers')
            
            slot_code = data.get('slot_code')
            if slot_code in ['P5', 'P6']:
                _require('start_time')
                _require('end_time')
                if data.get('start_time') and data.get('end_time') and data['start_time'] >= data['end_time']:
                    raise serializers.ValidationError({'end_time': 'End time must be after start time.'})
                
                # They can provide either day_of_week or session_date.
                if data.get('session_date'):
                    data['day_of_week'] = data['session_date'].weekday()
                elif data.get('day_of_week') is None:
                    raise serializers.ValidationError({'day_of_week': 'day_of_week or session_date is required for P5/P6.'})
            else:
                _require('day_of_week')
                if slot_code and slot_code in FIXED_SLOTS:
                    data['start_time'], data['end_time'] = FIXED_SLOTS[slot_code]
                else:
                    raise serializers.ValidationError({'slot_code': f"Invalid slot_code '{slot_code}'. Choose P1–P6."})

        elif session_type == 'class_test':
            _forbid('slot_code')
            _require('session_date')
            _require('start_time')
            _require('chapters')
            _require('faculty')
            _require('examiners')
            _require('paper_checkers')
            # Auto-set end time
            start = data.get('start_time')
            if start:
                data['end_time'] = _add_minutes(start, SESSION_DURATIONS['class_test'])
            # Chapter cross-validation
            chapters = data.get('chapters', [])
            subject = data.get('subject')
            if chapters:
                for chapter in chapters:
                    if subject and chapter.subject_id != subject.pk:
                        raise serializers.ValidationError(
                            {'chapters': 'All chapters must belong to the selected subject.'}
                        )


        elif session_type == 'prelim':
            _forbid('slot_code')
            _require('session_date')
            _require('start_time')
            _require('end_time')
            _require('chapters')
            _require('faculty')
            _require('examiners')
            _require('paper_checkers')
            start = data.get('start_time')
            end = data.get('end_time')
            if start and end and start >= end:
                raise serializers.ValidationError({'end_time': 'End time must be after start time.'})

        elif session_type == 'practice':
            _forbid('slot_code')
            _require('session_date')
            _require('start_time')
            _require('faculty')
            _require('examiners')
            _forbid('paper_checkers')
            start = data.get('start_time')
            if start:
                data['end_time'] = _add_minutes(start, SESSION_DURATIONS['practice'])

        elif session_type == 'custom':
            _forbid('slot_code')
            _require('session_date')
            _require('start_time')
            _require('end_time')
            start = data.get('start_time')
            end = data.get('end_time')
            if start and end and start >= end:
                raise serializers.ValidationError({'end_time': 'End time must be after start time.'})

        return data

    def _handle_exam(self, slot, exam_data):
        if not exam_data:
            return
            
        from datetime import datetime, date, timedelta
        start = slot.start_time
        end = slot.end_time
        duration = exam_data.get('duration_minutes')
        if not duration and start and end:
            s = datetime.combine(date.today(), start)
            e = datetime.combine(date.today(), end)
            if e < s:
                e += timedelta(days=1)
            duration = int((e - s).total_seconds() / 60)
            
        title = exam_data.get('title')
        if not title:
            subject_name = slot.subject.name if slot.subject else 'Custom'
            title = f"{subject_name} - {slot.get_session_type_display()} ({slot.session_date})"
            
        if not slot.exam:
            from exams.models import Exam
            
            branch_id = slot.batch.branch_id if slot.batch and slot.batch.branch_id else None
            if not branch_id:
                request = self.context.get('request')
                if request and hasattr(request, 'user') and request.user:
                    branch_id = getattr(request.user, 'branch_id', None)
                    if not branch_id and hasattr(request.user, 'profile'):
                        branch_id = getattr(request.user.profile, 'branch_id', None)

            exam_type = exam_data.get('exam_type', 'offline')
            exam_mode = exam_data.get('exam_mode', 'offline' if exam_type == 'offline' else 'online')

            exam = Exam.objects.create(
                branch_id=branch_id,
                batch=slot.batch,
                subject=slot.subject,
                faculty=slot.faculty,
                title=title,
                exam_type=exam_type,
                exam_mode=exam_mode,
                total_marks=exam_data.get('total_marks', 100),
                pass_marks=exam_data.get('pass_marks', 35),
                duration_minutes=duration or 60,
                scheduled_date=slot.session_date,
                start_time=slot.start_time,
                end_time=slot.end_time,
                instructions=exam_data.get('instructions', ''),
                result_release_mode=exam_data.get('result_release_mode', 'instant'),
                created_by=slot.created_by,
            )
            slot.exam = exam
            slot.save(update_fields=['exam'])

            # Sync paper checkers from slot to exam
            if slot.paper_checkers.exists():
                exam.paper_checkers.set(slot.paper_checkers.all())
                
            # Sync examiners from slot to exam supervisors
            if slot.examiners.exists():
                exam.supervisors.set(slot.examiners.all())

            # Sync selected_papers from exam_data to exam
            selected_paper_ids = exam_data.get('selected_papers', [])
            if selected_paper_ids:
                from exams.models import SubjectPaper
                papers = SubjectPaper.objects.filter(id__in=selected_paper_ids)
                exam.selected_papers.set(papers)
        else:
            exam = slot.exam
            exam.title = title
            exam.faculty = slot.faculty
            exam.exam_type = exam_data.get('exam_type', exam.exam_type)
            exam.total_marks = exam_data.get('total_marks', exam.total_marks)
            exam.pass_marks = exam_data.get('pass_marks', exam.pass_marks)
            exam.duration_minutes = duration or exam.duration_minutes
            exam.instructions = exam_data.get('instructions', exam.instructions)
            exam.result_release_mode = exam_data.get('result_release_mode', exam.result_release_mode)
            exam.scheduled_date = slot.session_date
            exam.start_time = slot.start_time
            exam.end_time = slot.end_time
            exam.save()
            
            # Sync paper checkers from slot to exam
            exam.paper_checkers.set(slot.paper_checkers.all())
            
            # Sync examiners from slot to exam supervisors
            exam.supervisors.set(slot.examiners.all())

            # Sync selected_papers from exam_data to exam (only if provided)
            selected_paper_ids = exam_data.get('selected_papers')
            if selected_paper_ids is not None:
                from exams.models import SubjectPaper
                papers = SubjectPaper.objects.filter(id__in=selected_paper_ids)
                exam.selected_papers.set(papers)

    def create(self, validated_data):
        exam_data = validated_data.pop('exam_data', None)
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = self.context['request'].user.organization
        slot = super().create(validated_data)
        self._handle_exam(slot, exam_data)
        return slot

    def update(self, instance, validated_data):
        exam_data = validated_data.pop('exam_data', None)
        if 'organization' not in validated_data or validated_data['organization'] is None:
            validated_data['organization'] = instance.organization or self.context['request'].user.organization
        slot = super().update(instance, validated_data)
        self._handle_exam(slot, exam_data)
        return slot


# ── Faculty / Student personal timetable views ────────────────────────────────

class FacultyTimetableSerializer(serializers.ModelSerializer):
    batch_name = serializers.CharField(source='batch.name', read_only=True)
    batch_code = serializers.CharField(source='batch.batch_code', read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True, default=None)
    classroom_name = serializers.CharField(source='classroom.name', read_only=True, default=None)
    day_label = serializers.SerializerMethodField()
    day_of_week_display = serializers.SerializerMethodField()


    class Meta:
        model = TimetableSlot
        fields = ['id', 'batch', 'batch_name', 'batch_code',
                  'subject', 'subject_name', 'classroom', 'classroom_name',
                  'day_of_week', 'day_label', 'start_time', 'end_time',
                  'day_of_week_display',
                  'session_type', 'session_date', 'slot_code']

    def get_day_label(self, obj):
        if obj.day_of_week is None:
            return None
        return dict(DAY_CHOICES).get(obj.day_of_week, '')

    def get_day_of_week_display(self, obj):
        if obj.day_of_week is None:
            return None
        return dict(DAY_CHOICES).get(obj.day_of_week, '')



class StudentTimetableSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source='subject.name', read_only=True, default=None)
    faculty_name = serializers.CharField(source='faculty.user.name', read_only=True, default=None)
    faculty_employee_id = serializers.CharField(source='faculty.employee_id',read_only=True,default=None)
    classroom_name = serializers.CharField(source='classroom.name', read_only=True, default=None)
    day_label = serializers.SerializerMethodField()
    day_of_week_display = serializers.SerializerMethodField()


    class Meta:
        model = TimetableSlot
        fields = ['id', 'subject', 'subject_name', 'faculty', 'faculty_name',
                  'classroom', 'classroom_name', 'faculty_employee_id',
                  'day_of_week', 'day_label', 'start_time', 'end_time',
                  'day_of_week_display',
                  'session_type', 'session_date', 'slot_code']

    def get_day_label(self, obj):
        if obj.day_of_week is None:
            return None
        return dict(DAY_CHOICES).get(obj.day_of_week, '')

    def get_day_of_week_display(self, obj):
        if obj.day_of_week is None:
            return None
        return dict(DAY_CHOICES).get(obj.day_of_week, '')

