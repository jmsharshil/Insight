from rest_framework import serializers
from decimal import Decimal
from .models import User, Organization
from branch.models import Branch
from django.conf import settings


EMPLOYEE_FIELDS = [
    'employee_id', 'qualification', 'specialization', 'subject_expertise', 'level', 'levels',
    'employment_type', 'joining_date', 'hourly_rate', 'session_hours', 'salary', 
    'bank_account', 'ifsc_code', 'pan_number', 'aadhar_number', 'work_start_time', 'work_end_time', 
    'working_hours', 'weekly_schedule', 'salary_retention_percentage', 'per_paper_rate',
    'exam_pay_1_5_hours', 'exam_pay_2_hours', 'exam_pay_2_5_hours', 'exam_pay_3_hours'
]


class EmployeeFieldsMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request') if hasattr(self, 'context') and self.context else None
        user = getattr(request, 'user', None) if request else None
        if user and hasattr(user, 'organization') and user.organization and not getattr(user, 'is_superuser', False):
            org = user.organization
            qs = Branch.objects.filter(organization=org, is_deleted=False)
        else:
            qs = Branch.objects.filter(is_deleted=False)
        for field_name in ('branch', 'branches'):
            if field_name in self.fields:
                self.fields[field_name].queryset = qs

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        role = getattr(instance, 'role', None)
        emp_type = getattr(instance, 'employment_type', None)
        
        # Inject RBAC fields
        from auth_user.permissions import get_role_config
        role_config = get_role_config(role or '')
        
        accessible_modules = getattr(instance, 'accessible_modules', None)
        if accessible_modules is not None:
            ret['accessible_modules'] = accessible_modules
        else:
            ret['accessible_modules'] = role_config.get('default_modules', [])
            
        # Also ensure additional_roles is deduplicated if present
        if 'additional_roles' in ret and ret.get('additional_roles'):
            seen = set()
            ret['additional_roles'] = [r for r in ret['additional_roles'] if not (r in seen or seen.add(r))]
            
        ret['canDelete'] = role_config.get('canDelete', False)
        ret['canExport'] = role_config.get('canExport', False)

        try:
            from payroll.utils import EMPLOYEE_ROLES
            all_employee_roles = EMPLOYEE_ROLES + ['faculty']
        except ImportError:
            all_employee_roles = [
                'branch_manager', 'admin_senior_executive', 'admin_executive',
                'front_desk', 'counsellor', 'sales_senior_executive', 'sales_executive',
                'tele_caller', 'head_coordinator', 'senior_tele_caller', 'cmo',
                'associate_bdm', 'exam_supervisor', 'paper_checker',
                'accountant', 'house_keeping', 'security', 'faculty'
            ]
        
        additional_roles = getattr(instance, 'additional_roles', []) or []
        is_employee = (role in all_employee_roles) or any(r in all_employee_roles for r in additional_roles)
        is_faculty = (role == 'faculty') or ('faculty' in additional_roles)
        is_paper_checker = (role == 'paper_checker') or ('paper_checker' in additional_roles)
        is_exam_supervisor = (role == 'exam_supervisor') or ('exam_supervisor' in additional_roles)
        is_examiner = (role == 'examiner') or ('examiner' in additional_roles)

        if not is_employee:
            for f in EMPLOYEE_FIELDS:
                ret.pop(f, None)
            if role == 'student':
                ret['student_id'] = getattr(instance, 'username', None)
            elif role in ['parent', 'parents']:
                ret['parent_id'] = getattr(instance, 'username', None)
            return ret

        if not is_faculty:
            for f in ['specialization', 'subject_expertise', 'employment_type', 'session_hours', 'levels']:
                ret.pop(f, None)
        else:
            if hasattr(instance, 'levels'):
                ret['levels'] = [
                    {'id': str(lvl.id), 'name': lvl.name}
                    for lvl in instance.levels.all()
                ]
                ret['levels_details'] = [
                    {
                        'id': str(lvl.id),
                        'name': lvl.name,
                        'course_id': str(lvl.course_id) if lvl.course_id else None,
                        'course_name': lvl.course.name if getattr(lvl, 'course', None) else '',
                        'course_type': lvl.course_type,
                    }
                    for lvl in instance.levels.select_related('course').all()
                ]
            # chapters: direct from User (Chapter.faculties M2M → User, related_name='faculty_chapters')
            ret['chapters'] = [
                {
                    'id': str(ch.id),
                    'name': ch.name,
                    'order': ch.order,
                    'subject_id': str(ch.subject_id),
                    'subject_name': ch.subject.name if ch.subject else '',
                }
                for ch in instance.faculty_chapters.select_related('subject').all()
            ] if hasattr(instance, 'faculty_chapters') else []
                
        if not ((is_faculty and emp_type in ['part_time', 'visiting']) or is_exam_supervisor):
            ret.pop('hourly_rate', None)
            
        exclude_salary = (is_faculty and emp_type in ['part_time', 'visiting']) or is_paper_checker or is_examiner
        if exclude_salary:
            ret.pop('salary', None)
            
        if not is_paper_checker:
            ret.pop('per_paper_rate', None)

        if not is_exam_supervisor:
            ret.pop('exam_pay_1_5_hours', None)
            ret.pop('exam_pay_2_hours', None)
            ret.pop('exam_pay_2_5_hours', None)
            ret.pop('exam_pay_3_hours', None)
        else:
            ret['exam_supervisor_pay'] = {
                '1.5': str(getattr(instance, 'exam_pay_1_5_hours', 0) or '0.00'),
                '2.0': str(getattr(instance, 'exam_pay_2_hours', 0) or '0.00'),
                '2.5': str(getattr(instance, 'exam_pay_2_5_hours', 0) or '0.00'),
                '3.0': str(getattr(instance, 'exam_pay_3_hours', 0) or '0.00'),
            }
            
        return ret


    def to_internal_value(self, data):
        # Safely convert data to a mutable dictionary, avoiding deepcopy on file objects
        if hasattr(data, 'getlist'):
            mutable_data = {}
            for k in data.keys():
                lst = data.getlist(k)
                mutable_data[k] = lst if len(lst) > 1 else lst[0]
        else:
            mutable_data = dict(data)

        if 'levels' in mutable_data:
            levels_val = mutable_data.get('levels')
            if isinstance(levels_val, str):
                import json
                try:
                    levels_val = json.loads(levels_val)
                except Exception:
                    levels_val = [s.strip() for s in levels_val.split(',') if s.strip()]
            if not isinstance(levels_val, list):
                levels_val = [levels_val] if levels_val else []
            # Extract id if items are dicts: {'id': '...'}
            normalized_levels = []
            for item in levels_val:
                if isinstance(item, dict):
                    lvl_id = item.get('id') or item.get('name')
                    if lvl_id:
                        normalized_levels.append(str(lvl_id))
                elif item:
                    normalized_levels.append(str(item))
            mutable_data['levels'] = normalized_levels

        # Normalize 'branches' to list (user wants explicit list ['id1', 'id2'])
        # Single string is wrapped; comma-separated strings will fail validation (enforces proper array from frontend)
        if 'branches' in mutable_data:
            branches_val = mutable_data.get('branches')
            if isinstance(branches_val, (str, bytes)) and branches_val.strip():
                mutable_data['branches'] = [branches_val.strip()]
            elif isinstance(branches_val, (list, tuple)):
                mutable_data['branches'] = [b.strip() if isinstance(b, (str, bytes)) else b for b in branches_val if b]
            elif branches_val not in (None, '', [], ['']):
                mutable_data['branches'] = [branches_val]

        # Normalize 'additional_roles' (critical for FormParser/MultiPartParser + ListField)
        # Handles: single str, list, empty str/list (for clearing via form data), None
        if 'additional_roles' in mutable_data:
            roles_val = mutable_data.get('additional_roles')
            if isinstance(roles_val, (str, bytes)):
                stripped = roles_val.strip()
                mutable_data['additional_roles'] = [stripped] if stripped else []
            elif isinstance(roles_val, (list, tuple)):
                cleaned = []
                for r in roles_val:
                    if isinstance(r, (str, bytes)):
                        stripped = r.strip()
                        if stripped:
                            cleaned.append(stripped)
                    elif r:  # non-string truthy values
                        cleaned.append(r)
                mutable_data['additional_roles'] = cleaned or []
            elif roles_val in (None, '', [], ['']):
                mutable_data['additional_roles'] = []

        # Convert flat day fields (e.g. monday_start_time, monday_end_time) into weekly_schedule
        flat_schedule = {}
        for day in ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday']:
            st_key = f"{day}_start_time"
            et_key = f"{day}_end_time"
            wh_key = f"{day}_working_hours"
            off_key = f"{day}_is_off"
            if st_key in mutable_data or et_key in mutable_data or wh_key in mutable_data or off_key in mutable_data:
                raw_off = mutable_data.pop(off_key, False)
                if isinstance(raw_off, str):
                    is_off_val = raw_off.strip().lower() in ('true', '1', 'yes', 't')
                else:
                    is_off_val = bool(raw_off)
                flat_schedule[day] = {
                    'start_time': mutable_data.pop(st_key, None),
                    'end_time': mutable_data.pop(et_key, None),
                    'working_hours': mutable_data.pop(wh_key, None),
                    'is_off': is_off_val,
                }

        # Check for saturday_rule in flat fields (e.g. saturday_rule='odd')
        sat_rule_val = mutable_data.pop('saturday_rule', None) or mutable_data.pop('sat_rule', None)
        if sat_rule_val:
            if 'saturday' not in flat_schedule:
                flat_schedule['saturday'] = {'saturday_rule': str(sat_rule_val).strip().lower()}
            else:
                flat_schedule['saturday']['saturday_rule'] = str(sat_rule_val).strip().lower()

        if flat_schedule:
            existing_sched = mutable_data.get('weekly_schedule') or (
                getattr(self.instance, 'weekly_schedule', None) if self.instance else None
            )
            if isinstance(existing_sched, dict):
                merged = dict(existing_sched)
                for d_k, d_v in flat_schedule.items():
                    if d_k in merged and isinstance(merged[d_k], dict):
                        merged_day = dict(merged[d_k])
                        for prop, val in d_v.items():
                            if val is not None:
                                merged_day[prop] = val
                        merged[d_k] = merged_day
                    else:
                        merged[d_k] = d_v
                mutable_data['weekly_schedule'] = merged
            elif isinstance(existing_sched, str):
                import json
                try:
                    parsed = json.loads(existing_sched)
                    if isinstance(parsed, dict):
                        parsed.update(flat_schedule)
                        mutable_data['weekly_schedule'] = parsed
                    else:
                        mutable_data['weekly_schedule'] = flat_schedule
                except Exception:
                    mutable_data['weekly_schedule'] = flat_schedule
            else:
                mutable_data['weekly_schedule'] = flat_schedule
        elif isinstance(mutable_data.get('weekly_schedule'), str):
            import json
            try:
                mutable_data['weekly_schedule'] = json.loads(mutable_data['weekly_schedule'])
            except Exception:
                pass

        choice_fields_defaults = {
            'level': 'executive',
            'employment_type': 'full_time'
        }
        for f, default_val in choice_fields_defaults.items():
            if f in mutable_data and mutable_data[f] in ['', 'null', 'undefined', None]:
                # If they send empty string for a choice field, either remove it or set default.
                # Removing it is safer for PATCH, it just keeps the existing value.
                mutable_data.pop(f)

        nullable_fields = ['joining_date', 'work_start_time', 'work_end_time', 'employee_id']
        for f in nullable_fields:
            if f in mutable_data and mutable_data[f] in ['', 'null', 'undefined', None]:
                mutable_data[f] = None
                
        # Support dict or aliases for exam_supervisor_pay
        esp = mutable_data.get('exam_supervisor_pay') or mutable_data.get('supervisor_pay')
        if isinstance(esp, str):
            import json
            try:
                esp = json.loads(esp)
            except Exception:
                esp = None
        if isinstance(esp, dict):
            if '1.5' in esp:
                mutable_data['exam_pay_1_5_hours'] = esp['1.5']
            if '2' in esp or '2.0' in esp:
                mutable_data['exam_pay_2_hours'] = esp.get('2', esp.get('2.0'))
            if '2.5' in esp:
                mutable_data['exam_pay_2_5_hours'] = esp['2.5']
            if '3' in esp or '3.0' in esp:
                mutable_data['exam_pay_3_hours'] = esp.get('3', esp.get('3.0'))

        if 'exam_pay_2_0_hours' in mutable_data and 'exam_pay_2_hours' not in mutable_data:
            mutable_data['exam_pay_2_hours'] = mutable_data.pop('exam_pay_2_0_hours')
        if 'exam_pay_3_0_hours' in mutable_data and 'exam_pay_3_hours' not in mutable_data:
            mutable_data['exam_pay_3_hours'] = mutable_data.pop('exam_pay_3_0_hours')

        numeric_fields = [
            'hourly_rate', 'session_hours', 'salary', 'working_hours', 'salary_retention_percentage', 'per_paper_rate',
            'exam_pay_1_5_hours', 'exam_pay_2_hours', 'exam_pay_2_5_hours', 'exam_pay_3_hours'
        ]
        for f in numeric_fields:
            if f in mutable_data and mutable_data[f] in ['', 'null', 'undefined', None]:
                mutable_data[f] = 0
                
        return super().to_internal_value(mutable_data)

    def validate(self, attrs):

        # We need to call super().validate(attrs) first, but some ModelSerializers
        # might not have a custom validate method, so we handle it safely.
        if hasattr(super(), 'validate'):
            try:
                attrs = super().validate(attrs)
            except TypeError:
                pass
            
        role = attrs.get('role', getattr(self.instance, 'role', None))
        emp_type = attrs.get('employment_type', getattr(self.instance, 'employment_type', None))
        additional_roles = attrs.get('additional_roles', getattr(self.instance, 'additional_roles', []) or [])
        is_faculty = (role == 'faculty') or ('faculty' in additional_roles)
        
        try:
            from payroll.utils import EMPLOYEE_ROLES
            all_employee_roles = EMPLOYEE_ROLES + ['faculty']
        except ImportError:
            all_employee_roles = [
                'branch_manager', 'admin_senior_executive', 'admin_executive',
                'front_desk', 'counsellor', 'sales_senior_executive', 'sales_executive',
                'tele_caller', 'head_coordinator', 'senior_tele_caller', 'cmo',
                'associate_bdm', 'exam_supervisor', 'paper_checker',
                'accountant', 'house_keeping', 'security', 'faculty'
            ]

        additional_roles = attrs.get('additional_roles', getattr(self.instance, 'additional_roles', []) or [])
        is_employee = (role in all_employee_roles) or any(r in all_employee_roles for r in additional_roles)
        is_faculty = (role == 'faculty') or ('faculty' in additional_roles)
        is_paper_checker = (role == 'paper_checker') or ('paper_checker' in additional_roles)
        is_exam_supervisor = (role == 'exam_supervisor') or ('exam_supervisor' in additional_roles)
        is_examiner = (role == 'examiner') or ('examiner' in additional_roles)

        if not is_employee:
            for f in EMPLOYEE_FIELDS:
                attrs.pop(f, None)
        else:
            if not is_faculty:
                for f in ['specialization', 'subject_expertise', 'employment_type', 'session_hours']:
                    attrs.pop(f, None)
                        
            if not ((is_faculty and emp_type in ['part_time', 'visiting']) or is_exam_supervisor):
                attrs.pop('hourly_rate', None)
                    
            exclude_salary = (is_faculty and emp_type in ['part_time', 'visiting']) or is_paper_checker or is_examiner
            if exclude_salary:
                attrs.pop('salary', None)
                    
            if not is_paper_checker:
                attrs.pop('per_paper_rate', None)

            if not is_exam_supervisor:
                attrs.pop('exam_pay_1_5_hours', None)
                attrs.pop('exam_pay_2_hours', None)
                attrs.pop('exam_pay_2_5_hours', None)
                attrs.pop('exam_pay_3_hours', None)

            # Auto-calculate and process weekly_schedule if present
            weekly_sched = attrs.get('weekly_schedule')
            if weekly_sched is None and hasattr(self, 'initial_data') and hasattr(self.initial_data, 'get'):
                weekly_sched = self.initial_data.get('weekly_schedule')

            working_hours_val = attrs.get('working_hours')
            initial_wh = None
            if hasattr(self, 'initial_data') and hasattr(self.initial_data, 'get'):
                initial_wh = self.initial_data.get('working_hours')

            wh_not_added = (
                working_hours_val is None 
                or (isinstance(working_hours_val, (int, float, Decimal)) and Decimal(str(working_hours_val)) == 0)
                or initial_wh in ['', 'null', 'undefined', None, 0, '0', '0.0', '0.00']
            )

            if weekly_sched:
                from auth_user.utils import process_weekly_schedule
                processed_sched, avg_hours = process_weekly_schedule(weekly_sched)
                attrs['weekly_schedule'] = processed_sched
                if wh_not_added and avg_hours > 0:
                    attrs['working_hours'] = avg_hours
                    wh_not_added = False

            # Auto-calculate working_hours if not provided and work start/end times are present
            start_time = attrs.get('work_start_time') or getattr(self.instance, 'work_start_time', None)
            end_time = attrs.get('work_end_time') or getattr(self.instance, 'work_end_time', None)

            is_new = self.instance is None
            time_changed = ('work_start_time' in attrs or 'work_end_time' in attrs)
            instance_has_no_wh = bool(self.instance and (not getattr(self.instance, 'working_hours', None) or Decimal(str(self.instance.working_hours)) == 0))

            if wh_not_added and start_time and end_time and (is_new or time_changed or instance_has_no_wh):
                from auth_user.utils import calculate_working_hours
                calc_wh = calculate_working_hours(start_time, end_time)
                if calc_wh > 0:
                    attrs['working_hours'] = calc_wh
                
        return attrs


class UserSerializer(EmployeeFieldsMixin, serializers.ModelSerializer):
    role_display = serializers.CharField(source='get_role_display', read_only=True)
    organization_name = serializers.CharField(source='organization.name', read_only=True)
    profile_pic = serializers.SerializerMethodField()
    branches = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'phone', 'name', 'role', 'role_display', 'is_active', 'branch', 'branches', 'organization', 'organization_name', 'profile_pic', 'accessible_modules', 'additional_roles'] + EMPLOYEE_FIELDS

    def get_branches(self, obj):
        b_ids = [str(b.id) for b in obj.branches.all()]
        if obj.branch_id and str(obj.branch_id) not in b_ids:
            b_ids.append(str(obj.branch_id))
        return b_ids

    def get_profile_pic(self, obj):
        if obj.profile_pic:
            file_url = obj.profile_pic.url
            # If Azure storage is enabled and URL is relative, build absolute URL
            if settings.USE_AZURE_MEDIA:
                if not file_url.startswith(('http://', 'https://')):
                    # Relative URL with Azure - shouldn't happen but handle it
                    return f"{settings.MEDIA_URL.rstrip('/')}/{file_url.lstrip('/')}"
                return file_url
            else:
                # Local storage - build absolute URI if relative
                if file_url.startswith(('http://', 'https://')):
                    return file_url
                request = self.context.get('request')
                if request is not None:
                    return request.build_absolute_uri(file_url)
                return file_url
        return None

class UserListSerializer(EmployeeFieldsMixin, serializers.ModelSerializer):
    role_display = serializers.CharField(source='get_role_display', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    profile_pic = serializers.SerializerMethodField()
    branches = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'phone', 'name', 'role', 'role_display', 'is_active', 'created_at', 'branch', 'branch_name', 'branches', 'profile_pic', 'accessible_modules', 'additional_roles'] + EMPLOYEE_FIELDS

    def get_branches(self, obj):
        b_ids = [str(b.id) for b in obj.branches.all()]
        if obj.branch_id and str(obj.branch_id) not in b_ids:
            b_ids.append(str(obj.branch_id))
        return b_ids

    def get_profile_pic(self, obj):
        if obj.profile_pic:
            file_url = obj.profile_pic.url
            # If Azure storage is enabled and URL is relative, build absolute URL
            if settings.USE_AZURE_MEDIA:
                if not file_url.startswith(('http://', 'https://')):
                    # Relative URL with Azure - shouldn't happen but handle it
                    return f"{settings.MEDIA_URL.rstrip('/')}/{file_url.lstrip('/')}"
                return file_url
            else:
                # Local storage - build absolute URI if relative
                if file_url.startswith(('http://', 'https://')):
                    return file_url
                request = self.context.get('request')
                if request is not None:
                    return request.build_absolute_uri(file_url)
                return file_url
        return None

class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ['id', 'name', 'logo_url', 'footer_text', 'primary_color', 'website_url', 'created_at']
        read_only_fields = ['id', 'created_at']


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)
    organization = serializers.PrimaryKeyRelatedField(
        queryset=Organization.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = User
        fields = ['username', 'email', 'phone', 'name', 'role', 'password', 'organization']
        extra_kwargs = {
            'phone': {'required': True, 'allow_blank': False}
        }

    def validate_phone(self, value):
        if not value or not str(value).strip():
            raise serializers.ValidationError("Phone number is required.")
        phone = str(value).strip()
        # Uniqueness check disabled (existing data has duplicate phones)
        # if User.objects.filter(phone=phone).exists():
        #     raise serializers.ValidationError("User with this phone number already exists.")
        return phone

    def create(self, validated_data):
        password = validated_data.pop('password')
        request = self.context.get('request')
        if ('organization' not in validated_data or validated_data['organization'] is None) and request is not None:
            request_org = getattr(request.user, 'organization', None)
            if getattr(request.user, 'is_authenticated', False) and request_org:
                validated_data['organization'] = request_org
        
        # Auto-generate username for self-registered users (usually students/parents from portal)
        role = validated_data.get('role', 'student')
        if 'username' not in validated_data or not validated_data['username']:
            from auth_user.utils import generate_username
            username, _ = generate_username(role=role, branch=None)
            validated_data['username'] = username
            
        user = User.objects.create_user(password=password, is_active=False, **validated_data)
        return user


class AddUserSerializer(EmployeeFieldsMixin, serializers.ModelSerializer):
    organization = serializers.PrimaryKeyRelatedField(
        queryset=Organization.objects.all(), required=False, allow_null=True
    )
    branch = serializers.PrimaryKeyRelatedField(
        queryset=Branch.objects.filter(is_deleted=False),
        required=False,
        allow_null=True
    )
    branches = serializers.PrimaryKeyRelatedField(
        queryset=Branch.objects.filter(is_deleted=False),
        many=True,
        required=False,
        allow_null=True
    )
    work_start_time = serializers.TimeField(required=False, allow_null=True)
    work_end_time = serializers.TimeField(required=False, allow_null=True)
    weekly_schedule = serializers.JSONField(required=False, allow_null=True)
    levels = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True, write_only=True)
    additional_roles = serializers.ListField(
        child=serializers.CharField(max_length=50),
        required=False,
        allow_empty=True,
        help_text="List of additional roles for this user. Modules from these roles will be merged into accessible_modules."
    )

    class Meta:
        model = User
        fields = ['username','email','phone','name','role','branch','branches','linked_students','organization', 'accessible_modules', 'additional_roles'] + EMPLOYEE_FIELDS
        extra_kwargs = {
            'username': {'required': False, 'allow_null': True, 'allow_blank': True},
            'phone': {'required': True, 'allow_blank': False}
        }

    def to_internal_value(self, data):
        # Delegate to EmployeeFieldsMixin.to_internal_value (normalizes branches to list)
        return super().to_internal_value(data)

    def validate_role(self, value):
        if value in ['student', 'parents', 'super_admin']:
            raise serializers.ValidationError(f"Users with role '{value}' cannot be created directly from the Add User interface. This role is managed automatically.")
        return value

    def validate_additional_roles(self, value):
        """Validate that additional roles are valid role choices and remove duplicates."""
        if not value:
            return []
        
        from auth_user.permissions import ROLE_PERMISSIONS
        valid_roles = set(ROLE_PERMISSIONS.keys())
        
        # Make distinct - remove duplicates while preserving order
        seen = set()
        distinct_roles = []
        for role in value:
            if role not in seen:
                distinct_roles.append(role)
                seen.add(role)
        
        invalid_roles = [role for role in distinct_roles if role not in valid_roles]
        if invalid_roles:
            raise serializers.ValidationError(f"Invalid roles: {', '.join(invalid_roles)}")
        
        return distinct_roles

    def validate_phone(self, value):
        if not value or not str(value).strip():
            raise serializers.ValidationError("Phone number is required.")
        phone = str(value).strip()
        # Uniqueness check disabled (existing data has duplicate phones)
        # if User.objects.filter(phone=phone).exists():
        #     raise serializers.ValidationError("User with this phone number already exists.")
        return phone

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("User with this email already exists")
        return value

    def create(self, validated_data):
        linked_students = validated_data.pop('linked_students', None)
        extra_branches = validated_data.pop('branches', None)
        additional_roles = validated_data.pop('additional_roles', None) or []
        levels_data = validated_data.pop('levels', None)
        
        request = self.context.get('request')
        if ('organization' not in validated_data or validated_data['organization'] is None) and request is not None:
            request_org = getattr(request.user, 'organization', None)
            if request_org:
                validated_data['organization'] = request_org

        role = validated_data.get('role')
        branch = validated_data.get('branch')
        
        # ── Merge modules from additional roles ─────────────────────────────
        # If additional_roles are provided, merge their default modules into accessible_modules
        if additional_roles:
            from auth_user.permissions import merge_modules_from_roles
            merged_modules = merge_modules_from_roles(role, additional_roles)
            validated_data['additional_roles'] = additional_roles
            # If accessible_modules is not already set, use the merged modules
            if validated_data.get('accessible_modules') is None:
                validated_data['accessible_modules'] = merged_modules
            else:
                # If accessible_modules is already set, merge with additional role modules
                existing_modules = set(validated_data['accessible_modules'])
                existing_modules.update(merged_modules)
                validated_data['accessible_modules'] = sorted(list(existing_modules))
        
        # ── Sync branch ↔ branches ────────────────────────────────────────
        # Build the final set of branches from both sources
        if extra_branches is None:
            branch_set = []
        else:
            branch_set = list(extra_branches) if isinstance(extra_branches, (list, tuple, set)) else [extra_branches]

        if branch and branch not in branch_set:
            branch_set.insert(0, branch)   # primary branch first

        # Auto-generate username for employees
        from auth_user.utils import generate_username
        username, _ = generate_username(role=role, branches=branch_set)
        validated_data['username'] = username

        user = User.objects.create_user(password=None, is_active=False, **validated_data)

        if levels_data:
            from faculty.serializers import resolve_course_levels
            resolved = resolve_course_levels(levels_data)
            user.levels.set(resolved)
            first_lvl = resolved.first()
            if first_lvl:
                name_lower = first_lvl.name.lower()
                lvl_str = 'professional' if 'professional' in name_lower else 'executive'
                user.level = lvl_str
                user.save(update_fields=['level'])

        if branch_set:
            user.branches.set(branch_set)
            # If no primary branch was given, promote first of branches
            if not user.branch:
                user.branch = branch_set[0]
                user.save(update_fields=['branch'])
        # ─────────────────────────────────────────────────────────────────

        if linked_students:
            user.linked_students.set(linked_students)
            # Also create ParentLink records so dashboard and other parent features work
            from students.models import ParentLink, Student
            for student_user in linked_students:
                try:
                    student = Student.objects.get(user=student_user)
                    ParentLink.objects.get_or_create(
                        student=student,
                        parent=user,
                        defaults={
                            'relationship': 'father',
                            'is_primary': True,
                        }
                    )
                except Student.DoesNotExist:
                    # Student profile may not exist yet
                    pass
        return user

class OrganizationCreateSerializer(serializers.Serializer):
    organization_name = serializers.CharField(max_length=255)
    username = serializers.CharField(max_length=100, required=False, allow_blank=True)
    email = serializers.EmailField()
    phone = serializers.CharField(max_length=15)
    name = serializers.CharField(max_length=255)

    def validate_phone(self, value):
        if not value or not str(value).strip():
            raise serializers.ValidationError("Phone number is required.")
        phone = str(value).strip()
        # Uniqueness check disabled (existing data has duplicate phones)
        # if User.objects.filter(phone=phone).exists():
        #     raise serializers.ValidationError("A user with this phone number already exists.")
        return phone

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate_username(self, value):
        if value and User.objects.filter(username=value).exists():
            raise serializers.ValidationError("This username is already taken.")
        return value

    def create(self, validated_data):
        organization = Organization.objects.create(name=validated_data['organization_name'])
        
        from auth_user.utils import generate_username
        username, _ = generate_username(role='super_admin')
        
        user = User.objects.create_user(
            username=username,
            email=validated_data['email'],
            password=None,
            role='super_admin',
            organization=organization,
            phone=validated_data['phone'],
            name=validated_data['name'],
            is_active=False,
        )
        return {
            'organization': organization,
            'user': user,
        }

class PasswordSetSerializer(serializers.Serializer):
    token = serializers.CharField()
    password = serializers.CharField(write_only=True, min_length=6)
    confirm_password = serializers.CharField(write_only=True, min_length=6)

    def validate(self, attrs):
        if attrs['password'] != attrs['confirm_password']:
            raise serializers.ValidationError("Passwords do not match")
        return attrs


class VerifyOTPSerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(max_length=6)
    
class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField()
    organization = serializers.UUIDField(required=False, allow_null=True)


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()

class ResetPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(max_length=6)
    password = serializers.CharField(min_length=6,write_only=True)
    confirm_password = serializers.CharField(min_length=6,write_only=True)

    def validate(self, attrs):
        if attrs['password'] != attrs['confirm_password']:
            raise serializers.ValidationError("Passwords do not match")
        return attrs


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(min_length=6, write_only=True)
    confirm_new_password = serializers.CharField(min_length=6, write_only=True)

    def validate(self, attrs):
        if attrs['new_password'] != attrs['confirm_new_password']:
            raise serializers.ValidationError({"confirm_new_password": "Passwords do not match"})

        # Removed as per request
        # if attrs['current_password'] == attrs['new_password']:
        #     raise serializers.ValidationError({"new_password": "New password must be different from current password"})

        return attrs


class UpdateUserSerializer(EmployeeFieldsMixin, serializers.ModelSerializer):
    organization = serializers.PrimaryKeyRelatedField(
        queryset=Organization.objects.all(), required=False, allow_null=True
    )
    branch = serializers.PrimaryKeyRelatedField(
        queryset=Branch.objects.filter(is_deleted=False),
        required=False,
        allow_null=True
    )
    branches = serializers.PrimaryKeyRelatedField(
        queryset=Branch.objects.filter(is_deleted=False),
        many=True,
        required=False,
        allow_null=True
    )
    profile_pic = serializers.ImageField(required=False, allow_null=True)
    work_start_time = serializers.TimeField(required=False, allow_null=True)
    work_end_time = serializers.TimeField(required=False, allow_null=True)
    weekly_schedule = serializers.JSONField(required=False, allow_null=True)
    levels = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True, write_only=True)
    additional_roles = serializers.ListField(
        child=serializers.CharField(max_length=50),
        required=False,
        allow_empty=True,
        help_text="List of additional roles for this user. Modules from these roles will be merged into accessible_modules."
    )

    class Meta:
        model = User
        fields = ['username','email','phone','name','role','branch','branches','linked_students','is_active','organization','profile_pic', 'accessible_modules', 'additional_roles'] + EMPLOYEE_FIELDS

    def validate_additional_roles(self, value):
        """Validate that additional roles are valid role choices and remove duplicates.
        Explicitly supports empty list (or None) so that sending [] clears all additional_roles
        (which resets accessible_modules to primary role modules in UpdateUserSerializer.update).
        """
        if value is None or (isinstance(value, (list, tuple)) and not any(str(r).strip() for r in value if r is not None)):
            return []
        
        from auth_user.permissions import ROLE_PERMISSIONS
        valid_roles = set(ROLE_PERMISSIONS.keys())
        
        # Make distinct - remove duplicates while preserving order
        seen = set()
        distinct_roles = []
        for role in (value if isinstance(value, (list, tuple)) else [value]):
            if isinstance(role, (str, bytes)):
                role = role.strip()
            if role and role not in seen:
                distinct_roles.append(role)
                seen.add(role)
        
        invalid_roles = [role for role in distinct_roles if role not in valid_roles]
        if invalid_roles:
            raise serializers.ValidationError(f"Invalid roles: {', '.join(invalid_roles)}")
        
        return distinct_roles

    def validate_phone(self, value):
        if value:
            phone = str(value).strip()
            # Uniqueness check disabled (existing data has duplicate phones)
            # qs = User.objects.filter(phone=phone)
            # if self.instance:
            #     qs = qs.exclude(id=self.instance.id)
            # if qs.exists():
            #     raise serializers.ValidationError("Phone number already exists.")
            return phone
        return value

    def validate_email(self, value):
        if User.objects.exclude(id=self.instance.id).filter(email=value).exists():
            raise serializers.ValidationError("Email already exists")
        return value

    def validate_username(self, value):
        if User.objects.exclude(id=self.instance.id).filter(username=value).exists():
            raise serializers.ValidationError("Username already exists")
        return value

    def update(self, instance, validated_data):
        extra_branches = validated_data.pop('branches', None)
        linked_students = validated_data.pop('linked_students', None)
        levels_data = validated_data.pop('levels', None)

        # Check whether additional_roles was explicitly sent in request
        additional_roles_sent = 'additional_roles' in self.initial_data
        additional_roles = validated_data.pop('additional_roles', None)
        # ── Handle additional_roles ──────────────────────────────────────────
        if additional_roles_sent:
            from auth_user.permissions import merge_modules_from_roles, get_role_config
            role = validated_data.get('role', instance.role)
            
            # Use validated distinct list (preserves order, fixes duplicates)
            additional_roles = additional_roles or []
            validated_data['additional_roles'] = additional_roles
            
            # If additional_roles is empty, reset accessible_modules to just primary role modules
            if not additional_roles:
                # Explicitly cleared -> make DB field empty
                validated_data['additional_roles'] = []
                if 'accessible_modules' not in validated_data:
                    role_config = get_role_config(role)
                    validated_data['accessible_modules'] = role_config.get('default_modules', [])
                else:
                    primary_modules = get_role_config(role).get(
                        'default_modules', []
                    )
                    validated_data['accessible_modules'] = [
                        module
                        for module in validated_data['accessible_modules']
                        if module in primary_modules
                    ]
            else:
                # Merge modules from additional roles (merge_modules_from_roles already dedups)
                merged_modules = merge_modules_from_roles(role, additional_roles)
                
                if 'accessible_modules' not in validated_data:
                    existing_modules = set(instance.accessible_modules or [])
                    existing_modules.update(merged_modules)
                    validated_data['accessible_modules'] = sorted(list(existing_modules))
                else:
                    existing_accessible = set(validated_data.get('accessible_modules') or [])
                    existing_accessible.update(merged_modules)
                    validated_data['accessible_modules'] = sorted(list(existing_accessible))
        
        instance = super().update(instance, validated_data)

        # ── Sync branch ↔ branches ────────────────────────────────────────
        # Respect exact list sent in PATCH/PUT (fixes bug where sending 1 branch
        # when user had 2 did not remove the extra branch from M2M)
        if extra_branches is not None:
            branch_set = list(extra_branches) if extra_branches else []
            instance.branches.set(branch_set)

            # If primary branch FK is no longer in the new branches list,
            # promote the first one from the list (or clear it)
            if branch_set:
                if not instance.branch or instance.branch not in branch_set:
                    instance.branch = branch_set[0]
                    instance.save(update_fields=['branch'])
            elif instance.branch:
                # No branches left — clear primary FK too
                instance.branch = None
                instance.save(update_fields=['branch'])
        elif 'branch' in validated_data and validated_data.get('branch'):
            # Only primary branch was updated — ensure it's in the M2M relation
            if not instance.branches.filter(id=validated_data['branch'].id).exists():
                instance.branches.add(validated_data['branch'])
        # ─────────────────────────────────────────────────────────────────
        if linked_students is not None:
            # linked_students may be list of User instances or pks (UUIDs)
            instance.linked_students.set(linked_students)
            # Sync ParentLink records for consistency with new source-of-truth model
            from students.models import ParentLink, Student
            # Clear links not in the new set
            if linked_students:
                # Convert to list of pks for safe lookup
                student_pks = [ls.pk if hasattr(ls, 'pk') else ls for ls in linked_students]
                ParentLink.objects.filter(parent=instance).exclude(
                    student__user__in=student_pks
                ).delete()
                for student_pk in student_pks:
                    try:
                        student = Student.objects.get(user_id=student_pk)
                        ParentLink.objects.get_or_create(
                            student=student,
                            parent=instance,
                            defaults={
                                'relationship': 'father',
                                'is_primary': len(student_pks) == 1,
                            }
                        )
                    except Student.DoesNotExist:
                        pass
            else:
                ParentLink.objects.filter(parent=instance).delete()

        if levels_data is not None:
            from faculty.serializers import resolve_course_levels
            resolved_levels = resolve_course_levels(levels_data)
            instance.levels.set(resolved_levels)
            first_lvl = resolved_levels.first()
            if first_lvl:
                name_lower = first_lvl.name.lower()
                lvl_str = 'professional' if 'professional' in name_lower else 'executive'
                instance.level = lvl_str
                instance.save(update_fields=['level'])

        # Sync all employee fields to FacultyProfile if it exists
        if instance.role == 'faculty':
            try:
                from faculty.models import FacultyProfile
                from faculty.utils import generate_employee_id
                from django.utils import timezone
                fp = FacultyProfile.objects.filter(user=instance).first()
                if not fp:
                    emp_id = generate_employee_id(instance.branch)
                    fp = FacultyProfile.objects.create(
                        user=instance,
                        branch=instance.branch,
                        employee_id=emp_id,
                        qualification=instance.qualification or 'N/A',
                        specialization=instance.specialization or 'N/A',
                        subject_expertise=instance.subject_expertise or '',
                        level=instance.level or 'cseet',
                        joining_date=instance.joining_date or timezone.now().date(),
                        employment_type=instance.employment_type or 'full_time',
                        hourly_rate=instance.hourly_rate,
                        session_hours=instance.session_hours,
                        salary=instance.salary,
                        salary_retention_percentage=instance.salary_retention_percentage,
                        bank_account=instance.bank_account or '',
                        ifsc_code=instance.ifsc_code or '',
                        pan_number=instance.pan_number or '',
                        work_start_time=instance.work_start_time,
                        work_end_time=instance.work_end_time,
                    )
                fp.qualification = instance.qualification
                fp.specialization = instance.specialization
                fp.subject_expertise = instance.subject_expertise
                fp.level = instance.level
                fp.employment_type = instance.employment_type
                fp.joining_date = instance.joining_date
                fp.hourly_rate = instance.hourly_rate
                fp.session_hours = instance.session_hours
                fp.salary = instance.salary
                fp.salary_retention_percentage = instance.salary_retention_percentage
                fp.bank_account = instance.bank_account
                fp.ifsc_code = instance.ifsc_code
                fp.pan_number = instance.pan_number
                fp.work_start_time = instance.work_start_time
                fp.work_end_time = instance.work_end_time
                fp.save(update_fields=[
                    'qualification', 'specialization', 'subject_expertise', 'level',
                    'employment_type', 'joining_date', 'hourly_rate', 'session_hours',
                    'salary', 'salary_retention_percentage', 'bank_account',
                    'ifsc_code', 'pan_number', 'work_start_time', 'work_end_time',
                ])
                if levels_data is not None:
                    fp.levels.set(instance.levels.all())
            except Exception as e:
                pass
                
        return instance

class UserProfileSerializer(EmployeeFieldsMixin, serializers.ModelSerializer):
    organization_name = serializers.CharField(source='organization.name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    branch_details = serializers.SerializerMethodField()
    branches_details = serializers.SerializerMethodField()
    profile_pic = serializers.ImageField(required=False, allow_null=True)
    role_display = serializers.CharField(source="get_role_display", read_only=True)
    linked_student_names = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'phone', 'name', 'role', 'branch', 'branch_name', 'branch_details', 'branches', 'branches_details', 'linked_students', 'organization', 'organization_name', 'profile_pic', 'role_display', 'linked_student_names', 'accessible_modules', 'additional_roles'] + EMPLOYEE_FIELDS
        read_only_fields = ['id', 'username', 'role', 'branch', 'branch_name', 'branch_details', 'branches', 'branches_details', 'linked_students', 'organization', 'organization_name', 'linked_student_names']

    def get_branch_details(self, obj):
        if obj.branch:
            return {'id': str(obj.branch.id), 'name': obj.branch.name}
        return None

    def get_branches_details(self, obj):
        return [{'id': str(branch.id), 'name': branch.name} for branch in obj.branches.all()]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        
        if instance.role in ['parent', 'parents']:
            from students.models import Student, ParentLink
            student_profiles = set()
            student_names = set()
            
            if instance.linked_students.exists():
                for sp in Student.objects.filter(user__in=instance.linked_students.all()):
                    student_profiles.add(str(sp.id))
                    student_names.add(sp.full_name)
                    
            for sp in Student.objects.filter(parent_links__parent=instance):
                student_profiles.add(str(sp.id))
                student_names.add(sp.full_name)
                
            data['linked_students'] = list(student_profiles)
            data['linked_student_names'] = list(student_names)
        else:
            data['linked_student_names'] = list(instance.linked_students.values_list("name", flat=True))

        if instance.profile_pic:
            file_url = instance.profile_pic.url
            # If Azure storage is enabled and URL is relative, build absolute URL
            if settings.USE_AZURE_MEDIA:
                if not file_url.startswith(('http://', 'https://')):
                    data['profile_pic'] = f"{settings.MEDIA_URL.rstrip('/')}/{file_url.lstrip('/')}"
                else:
                    data['profile_pic'] = file_url
            else:
                # Local storage - build absolute URI if relative
                if file_url.startswith(('http://', 'https://')):
                    data['profile_pic'] = file_url
                else:
                    request = self.context.get('request')
                    if request is not None:
                        data['profile_pic'] = request.build_absolute_uri(file_url)
                    else:
                        data['profile_pic'] = file_url
        else:
            data['profile_pic'] = None
        return data

    def validate_phone(self, value):
        if value:
            phone = str(value).strip()
            # Uniqueness check disabled (existing data has duplicate phones)
            # qs = User.objects.filter(phone=phone)
            # if self.instance:
            #     qs = qs.exclude(id=self.instance.id)
            # if qs.exists():
            #     raise serializers.ValidationError("This phone number is already in use.")
            return phone
        return value

    def validate_email(self, value):
        if User.objects.exclude(id=self.instance.id).filter(email=value).exists():
            raise serializers.ValidationError("This email is already in use.")
        return value

    def get_linked_student_names(self, obj):
        # The actual data is populated in to_representation to avoid duplicate queries
        return []

from .models import NotificationHistory

class NotificationHistorySerializer(serializers.ModelSerializer):
    route = serializers.SerializerMethodField()

    class Meta:
        model = NotificationHistory
        fields = [
            'id', 'title', 'body', 'data', 'notification_type', 'route',
            'is_read', 'action_required', 'action_status', 'action_taken_at',
            'created_at',
        ]

    def get_route(self, obj):
        from chat.notifications import resolve_notification_route
        return resolve_notification_route(
            notification_type=getattr(obj, 'notification_type', None),
            data=obj.data if isinstance(obj.data, dict) else {},
        )