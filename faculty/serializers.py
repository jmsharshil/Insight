from rest_framework import serializers
from .models import FacultyProfile, FacultyQRScanLog, SessionReport, SubjectHourlyRate


def resolve_course_levels(levels_input, organization=None):
    """
    Resolves a list of CourseLevel UUIDs, names, or slugs ('executive', 'professional', 'cseet')
    to a queryset of CourseLevel instances. Strictly filters by organization (if provided)
    to enforce RBAC scoping and prevent cross-org leaks (per summary).
    """
    import uuid
    from django.db.models import Q
    from batches.models import CourseLevel

    if not levels_input:
        qs = CourseLevel.objects.none()
        if organization:
            qs = qs.filter(organization=organization)
        return qs

    if isinstance(levels_input, (str, bytes)):
        import json
        stripped = levels_input.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            try:
                levels_input = json.loads(stripped)
            except Exception:
                levels_input = [s.strip() for s in stripped[1:-1].split(',') if s.strip()]
        else:
            levels_input = [s.strip() for s in stripped.split(',') if s.strip()]

    if not isinstance(levels_input, (list, tuple, set)):
        levels_input = [levels_input]

    resolved_ids = []
    org_filter = Q(organization=organization) if organization else Q()
    for item in levels_input:
        if not item:
            continue
        if hasattr(item, 'id'):
            resolved_ids.append(item.id)
            continue
        if isinstance(item, dict):
            lvl_id = item.get('id')
            if lvl_id:
                try:
                    val_uuid = uuid.UUID(str(lvl_id))
                    if CourseLevel.objects.filter(id=val_uuid, **({'organization': organization} if organization else {})).exists():
                        resolved_ids.append(val_uuid)
                        continue
                except (ValueError, TypeError):
                    pass
            item = item.get('name') or str(lvl_id or '')
        item_str = str(item).strip()
        try:
            val_uuid = uuid.UUID(item_str)
            if CourseLevel.objects.filter(id=val_uuid, **({'organization': organization} if organization else {})).exists():
                resolved_ids.append(val_uuid)
                continue
        except (ValueError, TypeError):
            pass

        alias_map = {
            'executive': 'Executive',
            'cs_executive': 'Executive',
            'cs executive': 'Executive',
            'professional': 'Professional',
            'cs_professional': 'Professional',
            'cs professional': 'Professional',
            'cseet': 'CSEET',
        }
        search_term = alias_map.get(item_str.lower(), item_str)
        matched = list(CourseLevel.objects.filter(
            org_filter &
            (Q(name__iexact=search_term) |
             Q(name__icontains=search_term) |
             Q(course_type__iexact=item_str))
        ).values_list('id', flat=True))
        resolved_ids.extend(matched)

    qs = CourseLevel.objects.filter(id__in=set(resolved_ids))
    if organization:
        qs = qs.filter(organization=organization)
    return qs


# ═══ Faculty Profile ══════════════════════════════════════════════════════════

class FacultyListSerializer(serializers.ModelSerializer):

    level = serializers.CharField(source='user.level', read_only=True)
    levels = serializers.SerializerMethodField()
    levels_details = serializers.SerializerMethodField()
    employment_type = serializers.CharField(source='user.employment_type', read_only=True)
    specialization = serializers.CharField(source='user.specialization', read_only=True)
    subject_expertise = serializers.CharField(source='user.subject_expertise', read_only=True)
    joining_date = serializers.DateField(source='user.joining_date', read_only=True)
    work_start_time = serializers.TimeField(source='user.work_start_time', read_only=True)
    work_end_time = serializers.TimeField(source='user.work_end_time', read_only=True)
    salary_retention_percentage = serializers.DecimalField(source='user.salary_retention_percentage', max_digits=5, decimal_places=2, read_only=True)

    full_name = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    phone = serializers.SerializerMethodField()
    branch_name = serializers.SerializerMethodField()
    photo_url = serializers.SerializerMethodField()
    is_active = serializers.SerializerMethodField()
    batch_count = serializers.IntegerField(read_only=True, default=0)
    level_display = serializers.SerializerMethodField()
    employment_type_display = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()

    class Meta:
        model = FacultyProfile
        fields = [
            'id', 'employee_id', 'full_name', 'email', 'phone', 'photo_url', 'branch', 'branch_name',
            'level', 'levels', 'levels_details', 'employment_type', 'specialization', 'subject_expertise',
            'joining_date', 'is_active', 'batch_count', 'created_at',
            'work_start_time', 'work_end_time', 'salary_retention_percentage',
            'level_display', 'employment_type_display', 'batch_name',
            'subjects', 'subject_name']

    def get_full_name(self, obj):
        return obj.user.name if obj.user else ''

    def get_email(self, obj):
        return obj.user.email if obj.user else ''

    def get_phone(self, obj):
        return getattr(obj.user, 'phone', '') if obj.user else ''

    def get_is_active(self, obj):
        return obj.is_active and obj.user.is_active

    def get_branch_name(self, obj):
        return obj.branch.name if obj.branch else ''

    def get_levels(self, obj):
        return [{'id': str(lvl.id), 'name': lvl.name} for lvl in obj.levels.all()]

    def get_levels_details(self, obj):
        return [
            {
                'id': str(lvl.id),
                'name': lvl.name,
                'course_id': str(lvl.course_id) if lvl.course_id else None,
                'course_name': lvl.course.name if getattr(lvl, 'course', None) else '',
                'course_type': lvl.course_type,
            }
            for lvl in obj.levels.select_related('course').all()
        ]

    def get_level_display(self, obj):
        names = [lvl.name for lvl in obj.levels.all()]
        if names:
            return ", ".join(names)
        return obj.user.get_level_display() if obj.user else obj.get_level_display()
        
    def get_employment_type_display(self, obj):
        return obj.user.get_employment_type_display() if obj.user else obj.get_employment_type_display()

    def get_photo_url(self, obj):
        photo = obj.photo if obj.photo else (obj.user.profile_pic if obj.user and hasattr(obj.user, 'profile_pic') else None)
        if photo and hasattr(photo, 'url'):
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(photo.url)
            return photo.url
        return None

    def get_batch_name(self, obj):
        assignments = obj.batch_assignments.all()
        names = [a.batch.name for a in assignments if a.batch]
        unique_names = []
        for name in names:
            if name not in unique_names:
                unique_names.append(name)
        return ", ".join(unique_names)

    def get_subjects(self, obj):
        subjects = [a.subject for a in obj.batch_assignments.select_related('subject').all() if a.subject]
        return [{'id': s.id, 'name': s.name, 'code': s.code} for s in subjects]

    def get_subject_name(self, obj):
        names = [a.subject.name for a in obj.batch_assignments.all() if a.subject]
        unique_names = []
        for name in names:
            if name not in unique_names:
                unique_names.append(name)
        return ", ".join(unique_names)


class FacultyDetailSerializer(serializers.ModelSerializer):

    qualification = serializers.CharField(source='user.qualification', read_only=True)
    specialization = serializers.CharField(source='user.specialization', read_only=True)
    subject_expertise = serializers.CharField(source='user.subject_expertise', read_only=True)
    level = serializers.CharField(source='user.level', read_only=True)
    levels = serializers.SerializerMethodField()
    levels_details = serializers.SerializerMethodField()
    chapters = serializers.SerializerMethodField()
    employment_type = serializers.CharField(source='user.employment_type', read_only=True)
    joining_date = serializers.DateField(source='user.joining_date', read_only=True)
    salary = serializers.DecimalField(source='user.salary', max_digits=10, decimal_places=2, read_only=True)
    hourly_rate = serializers.DecimalField(source='user.hourly_rate', max_digits=8, decimal_places=2, read_only=True)
    salary_retention_percentage = serializers.DecimalField(source='user.salary_retention_percentage', max_digits=5, decimal_places=2, read_only=True)
    work_start_time = serializers.TimeField(source='user.work_start_time', read_only=True)
    work_end_time = serializers.TimeField(source='user.work_end_time', read_only=True)
    session_hours = serializers.DecimalField(source='user.session_hours', max_digits=5, decimal_places=2, read_only=True)

    full_name = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    phone = serializers.SerializerMethodField()
    photo_url = serializers.SerializerMethodField()
    qr_code_url = serializers.SerializerMethodField()
    level_display = serializers.SerializerMethodField()
    employment_type_display = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()
    bank_account = serializers.SerializerMethodField()
    ifsc_code = serializers.SerializerMethodField()
    pan_number = serializers.SerializerMethodField()

    hour_based_amount = serializers.SerializerMethodField()
    
    class Meta:
        model = FacultyProfile
        fields = [
            'id', 'employee_id', 'full_name', 'email', 'phone', 'photo_url',
            'branch', 'qualification', 'specialization', 'subject_expertise',
            'level', 'levels', 'levels_details', 'chapters', 'employment_type', 'joining_date',
            'salary', 'hourly_rate', 'salary_retention_percentage', 'bank_account', 'ifsc_code', 'pan_number',
            'qr_code', 'qr_code_url', 'is_active', 'created_at',
            'work_start_time', 'work_end_time',
            'level_display', 'employment_type_display', 'batch_name',
            'subjects', 'subject_name', 'session_hours', 'hour_based_amount']

    subjects = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()

    def get_full_name(self, obj):
        return obj.user.name if obj.user else ''

    def get_email(self, obj):
        return obj.user.email if obj.user else ''

    def get_phone(self, obj):
        return getattr(obj.user, 'phone', '') if obj.user else ''

    def get_levels(self, obj):
        return [{'id': str(lvl.id), 'name': lvl.name} for lvl in obj.levels.all()]

    def get_levels_details(self, obj):
        return [
            {
                'id': str(lvl.id),
                'name': lvl.name,
                'course_id': str(lvl.course_id) if lvl.course_id else None,
                'course_name': lvl.course.name if getattr(lvl, 'course', None) else '',
                'course_type': lvl.course_type,
            }
            for lvl in obj.levels.select_related('course').all()
        ]

    def get_chapters(self, obj):
        if obj.user and hasattr(obj.user, 'faculty_chapters'):
            chapters_qs = obj.user.faculty_chapters.select_related('subject').all()
        elif hasattr(obj, 'chapters'):
            chapters_qs = obj.chapters.select_related('subject').all()
        else:
            return []
        return [
            {
                'id': str(c.id),
                'name': c.name,
                'order': c.order,
                'subject_id': str(c.subject_id),
                'subject_name': c.subject.name if c.subject else '',
            }
            for c in chapters_qs
        ]

    def get_level_display(self, obj):
        names = [lvl.name for lvl in obj.levels.all()]
        if names:
            return ", ".join(names)
        return obj.user.get_level_display() if obj.user else obj.get_level_display()
        
    def get_employment_type_display(self, obj):
        return obj.user.get_employment_type_display() if obj.user else obj.get_employment_type_display()

    def get_photo_url(self, obj):
        photo = obj.photo if obj.photo else (obj.user.profile_pic if obj.user and hasattr(obj.user, 'profile_pic') else None)
        if photo and hasattr(photo, 'url'):
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(photo.url)
            return photo.url
        return None

    def get_qr_code_url(self, obj):
        if obj.qr_code and hasattr(obj.qr_code, 'url'):
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.qr_code.url)
            return obj.qr_code.url
        return None

    def get_batch_name(self, obj):
        assignments = obj.batch_assignments.all()
        names = [a.batch.name for a in assignments if a.batch]
        unique_names = []
        for name in names:
            if name not in unique_names:
                unique_names.append(name)
        return ", ".join(unique_names)

    def get_subjects(self, obj):
        return list(set(str(a.subject.id) for a in obj.batch_assignments.all() if a.subject))

    def get_subject_name(self, obj):
        names = [a.subject.name for a in obj.batch_assignments.all() if a.subject]
        unique_names = []
        for name in names:
            if name not in unique_names:
                unique_names.append(name)
        return ", ".join(unique_names)

    def get_bank_account(self, obj):
        return obj.bank_account or (obj.user.bank_account if obj.user and hasattr(obj.user, 'bank_account') else '')

    def get_ifsc_code(self, obj):
        return obj.ifsc_code or (obj.user.ifsc_code if obj.user and hasattr(obj.user, 'ifsc_code') else '')

    def get_pan_number(self, obj):
        return obj.pan_number or (obj.user.pan_number if obj.user and hasattr(obj.user, 'pan_number') else '')

    def get_hour_based_amount(self, obj):
        from django.utils import timezone
        from payroll.utils import preview_payslip_for_faculty
        today = timezone.now().date()
        preview = preview_payslip_for_faculty(obj, today.month, today.year)
        return preview.get('hour_based_amount', "0.00")


class FacultyCreateSerializer(serializers.Serializer):
    email = serializers.EmailField()
    full_name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=20, required=False, default='')
    photo = serializers.ImageField(required=False, allow_null=True)
    # NEW (FRD §4.8.1): photo upload on creation
    qualification = serializers.CharField(max_length=200)
    specialization = serializers.CharField(max_length=200)
    subject_expertise = serializers.CharField(max_length=300, required=False, default='')
    level = serializers.CharField(max_length=50, required=False, default='executive')
    levels = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True, default=list)
    employment_type = serializers.ChoiceField(choices=['full_time', 'part_time', 'visiting'], default='full_time')
    joining_date = serializers.DateField()
    salary = serializers.DecimalField(max_digits=10, decimal_places=2, default=0)
    hourly_rate = serializers.DecimalField(max_digits=8, decimal_places=2, default=0)
    bank_account = serializers.CharField(max_length=30, required=False, default='')
    ifsc_code = serializers.CharField(max_length=15, required=False, default='')
    pan_number = serializers.CharField(max_length=15, required=False, default='')
    branch = serializers.UUIDField(required=False, allow_null=True)

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        if 'levels' in data:
            val = data['levels']
            if isinstance(val, str):
                import json
                try:
                    val = json.loads(val)
                except Exception:
                    val = [s.strip() for s in val.split(',') if s.strip()]
            if not isinstance(val, list):
                val = [val] if val else []
            val = [
                str(item.get('id') or item.get('name')) if isinstance(item, dict) else str(item)
                for item in val if item
            ]
            data['levels'] = val
        elif 'level' in data and data['level']:
            data['levels'] = [data['level']]

        return super().to_internal_value(data)


class FacultyUpdateSerializer(serializers.ModelSerializer):
    photo = serializers.ImageField(required=False, allow_null=True)
    full_name = serializers.CharField(max_length=150, required=False)
    name = serializers.CharField(max_length=150, required=False, write_only=True)
    email = serializers.EmailField(required=False)
    phone = serializers.CharField(max_length=20, required=False)
    branch_id = serializers.UUIDField(required=False, write_only=True)
    branch = serializers.UUIDField(required=False, write_only=True)
    work_start_time = serializers.TimeField(required=False, allow_null=True)
    work_end_time = serializers.TimeField(required=False, allow_null=True)
    levels = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True)

    class Meta:
        model = FacultyProfile
        fields = [
            'qualification', 'specialization', 'subject_expertise',
            'level', 'levels', 'employment_type', 'salary', 'hourly_rate', 'session_hours',
            'bank_account', 'ifsc_code', 'pan_number', 'is_active', 'photo',
            'full_name', 'name', 'email', 'phone', 'branch_id', 'branch',
            'work_start_time', 'work_end_time', 'salary_retention_percentage',
        ]

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        for f in ['work_start_time', 'work_end_time']:
            if f in data and data[f] in ['', 'null', 'undefined', None]:
                data[f] = None
        if 'levels' in data:
            val = data['levels']
            if isinstance(val, str):
                import json
                try:
                    val = json.loads(val)
                except Exception:
                    val = [s.strip() for s in val.split(',') if s.strip()]
            if not isinstance(val, list):
                val = [val] if val else []
            val = [
                str(item.get('id') or item.get('name')) if isinstance(item, dict) else str(item)
                for item in val if item
            ]
            data['levels'] = val
        return super().to_internal_value(data)

    def update(self, instance, validated_data):
        user_data_keys = ['full_name', 'name', 'email', 'phone']
        user_updates = {}
        for key in user_data_keys:
            if key in validated_data:
                user_updates[key] = validated_data.pop(key)

        branch_val = validated_data.pop('branch_id', None) or validated_data.pop('branch', None)
        if branch_val:
            from branch.models import Branch
            try:
                branch_obj = Branch.objects.get(id=branch_val)
                instance.branch = branch_obj
            except Branch.DoesNotExist:
                pass

        if user_updates and instance.user:
            user = instance.user
            full_name_val = user_updates.get('full_name') or user_updates.get('name')
            if full_name_val:
                user.name = full_name_val
            if 'email' in user_updates:
                user.email = user_updates['email']
            if 'phone' in user_updates:
                user.phone = user_updates['phone']
            user.save()

        levels_data = validated_data.pop('levels', None)

        instance = super().update(instance, validated_data)

        if levels_data is not None:
            org = getattr(getattr(instance, 'branch', None), 'organization', None)
            resolved_levels = resolve_course_levels(levels_data, organization=org)
            instance.levels.set(resolved_levels)
            if instance.user:
                instance.user.levels.set(resolved_levels)
            first_lvl = resolved_levels.first()
            if first_lvl:
                first_name_lower = first_lvl.name.lower()
                lvl_str = 'professional' if 'professional' in first_name_lower else 'executive'
                instance.level = lvl_str
                instance.save(update_fields=['level'])
                if instance.user:
                    instance.user.level = lvl_str
                    instance.user.save(update_fields=['level'])

        # Update ALL payslips (including disbursed ones per user's requirement) to reflect the new salary/hourly rate
        from payroll.models import PayrollRun, PaySlip
        from payroll.utils import compute_payslip_for_faculty

        all_payrolls = PayrollRun.objects.filter(
            payslips__faculty=instance
        ).distinct()

        for pr in all_payrolls:
            old_ps = pr.payslips.filter(faculty=instance).first()
            if old_ps:
                was_disbursed = old_ps.is_disbursed
                old_ps.delete()
                
                # Generate new payslip with updated salary info
                new_ps = compute_payslip_for_faculty(instance, pr.month, pr.year, pr)
                
                # Restore disbursed status if needed
                if was_disbursed:
                    new_ps.is_disbursed = True
                    new_ps.save(update_fields=['is_disbursed'])
            
            # Recalculate payroll run total amount
            total = sum(ps.net_salary for ps in pr.payslips.all())
            pr.total_amount = total
            pr.save(update_fields=['total_amount'])

        return instance


# ═══ Subject Hourly Rate ═════════════════════════════════════════════════════

class SubjectHourlyRateSerializer(serializers.ModelSerializer):
    subject_name = serializers.SerializerMethodField()

    class Meta:
        model = SubjectHourlyRate
        fields = ['id', 'subject', 'subject_name', 'hourly_rate', 'effective_from', 'created_at']
        read_only_fields = ['id', 'created_at']

    def get_subject_name(self, obj):
        return obj.subject.name if obj.subject else ''


class SubjectHourlyRateCreateSerializer(serializers.Serializer):
    subject_id = serializers.UUIDField()
    hourly_rate = serializers.DecimalField(max_digits=8, decimal_places=2)
    effective_from = serializers.DateField()


# ═══ QR Check-in ══════════════════════════════════════════════════════════════

class FacultyQRCheckinSerializer(serializers.Serializer):
    qr_data = serializers.CharField()
    latitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, allow_null=True)
    longitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, allow_null=True)
    scan_type = serializers.ChoiceField(choices=['check_in', 'check_out'], default='check_in')
    session_reports = serializers.ListField(
        child=serializers.DictField(), required=False, allow_null=True
    )


class FacultyQRScanLogSerializer(serializers.ModelSerializer):
    faculty_name = serializers.SerializerMethodField()
    scan_type_display = serializers.CharField(source="get_scan_type_display", read_only=True)

    class Meta:
        model = FacultyQRScanLog
        fields = ['id', 'faculty', 'faculty_name', 'scanned_at', 'scan_type', 'is_late', 'late_minutes', 'scan_type_display']

    def get_faculty_name(self, obj):
        return obj.faculty.user.name if obj.faculty and obj.faculty.user else ''


# ═══ Session Report ═══════════════════════════════════════════════════════════

class SessionReportSerializer(serializers.ModelSerializer):
    faculty_name = serializers.SerializerMethodField()
    batch_name = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    pyq_discussed_display = serializers.SerializerMethodField()
    duration_hours = serializers.SerializerMethodField()
    chapter_ids = serializers.SerializerMethodField()
    chapter_planned_duration_hours = serializers.SerializerMethodField()
    chapter_completion_duration_hours = serializers.SerializerMethodField()
    chapter_completion_delay_hours = serializers.SerializerMethodField()
    is_delayed = serializers.SerializerMethodField()
    chapter_progress = serializers.SerializerMethodField()

    class Meta:
        model = SessionReport
        fields = [
            'id', 'faculty', 'faculty_name', 'batch', 'batch_name',
            'subject', 'subject_name', 'session_date',
            'chapter_covered', 'chapter_ids',
            'status', 'status_display',
            'pyq_discussed', 'pyq_discussed_display',
            'start_time', 'end_time',
            'duration_minutes', 'duration_hours',
            'chapter_planned_duration_hours',
            'chapter_completion_duration_hours',
            'chapter_completion_delay_hours',
            'is_delayed',
            'chapter_progress',
            'notes',
            'created_at', 'updated_at',
        ]

    def get_pyq_discussed_display(self, obj):
        if obj.pyq_discussed is True:
            return 'Yes'
        if obj.pyq_discussed is False:
            return 'No'
        return None

    def _get_chapter_metrics(self, obj):
        from .utils import get_session_report_chapter_metrics
        return get_session_report_chapter_metrics(obj)

    def get_faculty_name(self, obj):
        return obj.faculty.user.name if obj.faculty and obj.faculty.user else ''

    def get_batch_name(self, obj):
        return obj.batch.name if obj.batch else ''

    def get_subject_name(self, obj):
        return obj.subject.name if obj.subject else ''

    def get_duration_hours(self, obj):
        return round((obj.duration_minutes or 0) / 60.0, 2)

    def get_chapter_ids(self, obj):
        return self._get_chapter_metrics(obj)['chapter_ids']

    def get_chapter_planned_duration_hours(self, obj):
        return self._get_chapter_metrics(obj)['chapter_planned_duration_hours']

    def get_chapter_completion_duration_hours(self, obj):
        return self._get_chapter_metrics(obj)['chapter_completion_duration_hours']

    def get_chapter_completion_delay_hours(self, obj):
        return self._get_chapter_metrics(obj)['chapter_completion_delay_hours']

    def get_is_delayed(self, obj):
        return self._get_chapter_metrics(obj)['is_delayed']

    def get_chapter_progress(self, obj):
        return self._get_chapter_metrics(obj)['chapter_progress']


class SessionReportCreateSerializer(serializers.Serializer):
    faculty_id = serializers.UUIDField(required=False, allow_null=True)
    batch_id = serializers.UUIDField()
    subject_id = serializers.UUIDField()
    timetable_slot_id = serializers.UUIDField(required=False, allow_null=True)
    session_date = serializers.DateField(input_formats=['iso-8601', '%Y-%m-%d', '%d-%m-%Y'], required=False, allow_null=True)
    chapter_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, allow_empty=True, default=list
    )
    chapter_covered = serializers.JSONField(required=False, allow_null=True)
    status = serializers.ChoiceField(choices=['in_progress', 'completed'], default='completed', required=False)
    pyq_discussed = serializers.BooleanField(required=False, allow_null=True, default=None)
    start_time = serializers.TimeField(input_formats=['iso-8601', '%H:%M:%S', '%H:%M'], required=False, allow_null=True)
    end_time = serializers.TimeField(input_formats=['iso-8601', '%H:%M:%S', '%H:%M'], required=False, allow_null=True)
    notes = serializers.CharField(required=False, default='', allow_blank=True)

    def to_internal_value(self, data):
        from .utils import parse_nullable_bool
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        
        # Ensure chapter_covered is string
        cc = data.get('chapter_covered')
        if isinstance(cc, list):
            data['chapter_covered'] = ", ".join(str(x) for x in cc)
        elif isinstance(cc, dict):
            data['chapter_covered'] = str(cc.get('id', cc.get('name', '')))

        if 'pyq_discussed' in data:
            try:
                data['pyq_discussed'] = parse_nullable_bool(data.get('pyq_discussed'))
            except ValueError:
                raise serializers.ValidationError({'pyq_discussed': ['Must be yes/no or true/false.']})

        return super().to_internal_value(data)

    def validate(self, data):
        from django.utils import timezone
        from .utils import resolve_chapters_for_subject
        
        if not data.get('session_date'):
            data['session_date'] = timezone.now().date()
            
        if data['session_date'] > timezone.now().date():
            data['session_date'] = timezone.now().date()

        # Look up timetable slot for start/end time if not explicitly provided
        if not data.get('start_time') or not data.get('end_time'):
            from batches.models import TimetableSlot
            from django.db.models import Q
            session_date = data['session_date']
            dow = session_date.weekday()
            slot = TimetableSlot.objects.filter(
                Q(day_of_week=dow) | Q(session_date=session_date),
                batch_id=data.get('batch_id'),
                subject_id=data.get('subject_id'),
            ).first()
            
            if slot:
                if not data.get('start_time') and slot.start_time:
                    data['start_time'] = slot.start_time
                if not data.get('end_time') and slot.end_time:
                    data['end_time'] = slot.end_time
        
        # Final fallback to current time if still not set
        if not data.get('start_time'):
            data['start_time'] = timezone.now().time()
            
        if not data.get('end_time'):
            data['end_time'] = timezone.now().time()
            
        if data['end_time'] <= data['start_time']:
            data['end_time'] = (timezone.now() + timezone.timedelta(hours=1)).time()

        resolved_chapters = resolve_chapters_for_subject(
            subject_id=data.get('subject_id'),
            chapter_ids=data.get('chapter_ids'),
            chapter_covered=data.get('chapter_covered'),
        )
        data['_resolved_chapters'] = resolved_chapters
        if not data.get('chapter_covered'):
            if resolved_chapters:
                data['chapter_covered'] = ", ".join(ch.name for ch in resolved_chapters)
            else:
                data['chapter_covered'] = "General"
            
        return data


class SessionReportUpdateSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    pyq_discussed = serializers.BooleanField(required=False, allow_null=True)
    pyq_discussed_display = serializers.SerializerMethodField()
    chapter_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, write_only=True
    )

    class Meta:
        model = SessionReport
        fields = [
            'chapter_covered', 'chapter_ids',
            'status', 'status_display',
            'pyq_discussed', 'pyq_discussed_display',
            'start_time', 'end_time', 'notes',
        ]

    def get_pyq_discussed_display(self, obj):
        if obj.pyq_discussed is True:
            return 'Yes'
        if obj.pyq_discussed is False:
            return 'No'
        return None

    def to_internal_value(self, data):
        from .utils import parse_nullable_bool
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        if 'pyq_discussed' in data:
            try:
                data['pyq_discussed'] = parse_nullable_bool(data.get('pyq_discussed'))
            except ValueError:
                raise serializers.ValidationError({'pyq_discussed': ['Must be yes/no or true/false.']})
        return super().to_internal_value(data)

    def update(self, instance, validated_data):
        from .utils import resolve_chapters_for_subject

        chapter_ids = validated_data.pop('chapter_ids', None)
        chapter_covered_provided = 'chapter_covered' in validated_data
        instance = super().update(instance, validated_data)

        if chapter_ids is not None:
            resolved = resolve_chapters_for_subject(
                subject_id=instance.subject_id,
                chapter_ids=chapter_ids,
            )
            instance.chapters.set(resolved)
            if not chapter_covered_provided and resolved:
                instance.chapter_covered = ", ".join(ch.name for ch in resolved)
                instance.save(update_fields=['chapter_covered'])
        elif chapter_covered_provided:
            resolved = resolve_chapters_for_subject(
                subject_id=instance.subject_id,
                chapter_covered=instance.chapter_covered,
            )
            if resolved:
                instance.chapters.set(resolved)

        if hasattr(instance, '_cached_chapter_metrics'):
            delattr(instance, '_cached_chapter_metrics')
        return instance
