from django import forms
from django.contrib import admin
from django.contrib import messages
from django.db import models as db_models, transaction
from django.db.models import ProtectedError
from batches.models import *

@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'name', 'code', 'description', 'is_active', 'created_at',)
    search_fields = ('name', 'code', 'description')
    list_filter = ('organization', 'updated_at', 'created_at', 'is_active',)
    ordering = ['name']
    list_editable = ['is_active']

@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'level', 'syllabus', 'name', 'code', 'total_hours', 'is_active', 'created_at',)
    list_filter = ('created_at', 'organization', 'level', 'syllabus', 'is_active',)
    list_editable = ['is_active']
    readonly_fields = ('total_hours', 'code', 'created_at')
    ordering = ['name']
    search_fields = ('name', 'description', 'code',)

@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'branch', 'course', 'syllabus', 'name', 'batch_code', 'group_module', 'batch_attempt', 'start_date', 'is_active',)
    list_filter = ('organization', 'branch', 'syllabus', 'group_module', 'updated_at', 'start_date', 'end_date', 'created_at', 'course',)
    list_editable = ['is_active']
    date_hierarchy = 'start_date'
    ordering = ['name', '-created_at']
    search_fields = ('name', 'description', 'code', 'batch_code',)
    autocomplete_fields = ['course', 'branch']

@admin.register(BatchStudent)
class BatchStudentAdmin(admin.ModelAdmin):
    list_display = ('id', 'batch', 'student', 'enrolled_at',)
    list_filter = ('enrolled_at', 'batch', 'student',)
    search_fields = ('batch__batch_code', 'student__name', 'student__mobile_number', 'student__email',)
    ordering = ['-enrolled_at']
    date_hierarchy = 'enrolled_at'
    autocomplete_fields = ['batch', 'student']

@admin.register(BatchSequenceCounter)
class BatchSequenceCounterAdmin(admin.ModelAdmin):
    list_display = ('id', 'course_type', 'batch_attempt', 'attempt_year', 'last_sequence',)

@admin.register(BatchFaculty)
class BatchFacultyAdmin(admin.ModelAdmin):
    list_display = ('id', 'batch', 'faculty', 'subject', 'assigned_at',)
    list_filter = ('batch', 'assigned_at', 'subject', 'faculty',)
    search_fields = ('batch__batch_code', 'subject__name',)
    ordering = ['-assigned_at']
    date_hierarchy = 'assigned_at'
    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "subject":
            # Filter subjects to only those belonging to the same organization as the selected faculty's branch
            if "faculty" in request.GET:
                faculty_id = request.GET.get("faculty")
                try:
                    from faculty.models import FacultyProfile
                    faculty = FacultyProfile.objects.select_related("branch__organization").get(id=faculty_id)
                    if faculty.branch and faculty.branch.organization:
                        kwargs["queryset"] = Subject.objects.filter(
                            organization=faculty.branch.organization
                        )
                    else:
                        kwargs["queryset"] = Subject.objects.none()
                except (FacultyProfile.DoesNotExist, Exception):
                    kwargs["queryset"] = Subject.objects.all()
            else:
                kwargs["queryset"] = Subject.objects.all()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'name', 'capacity', 'is_active', 'created_at',)
    list_filter = ('created_at', 'organization', 'is_active',)
    search_fields = ('name',)
    ordering = ['name']
    list_editable = ['is_active']

@admin.register(CourseLevel)
class CourseLevelAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'course', 'name', 'course_type', 'duration_months', 'fee_amount', 'order', 'description', 'is_active',)
    search_fields = ('name',)
    list_filter = ('course', 'course_type', 'organization', 'is_active',)

class SyllabusAdminForm(forms.ModelForm):
    existing_syllabus = forms.ModelChoiceField(
        queryset=Syllabus.objects.select_related('level', 'level__course').order_by(
            'level__course__name', 'level__name', 'name'
        ),
        required=False,
        label='Existing syllabus',
        help_text=(
            'Optional: select an existing syllabus to copy its active modules, '
            'subjects, and chapters into this new syllabus.'
        ),
    )

    class Meta:
        model = Syllabus
        fields = '__all__'


@admin.register(Syllabus)
class SyllabusAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'level', 'name', 'year', 'is_active', 'created_at', 'subject_count', 'batch_count',)
    search_fields = ('name',)
    list_filter = ('level', 'year', 'organization', 'is_active',)
    list_editable = ['is_active', 'year']

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs['form'] = SyllabusAdminForm
        form = super().get_form(request, obj, **kwargs)
        if obj is None and 'existing_syllabus' in form.base_fields:
            qs = Syllabus.objects.select_related('level', 'level__course').order_by(
                'level__course__name', 'level__name', 'name'
            )
            if getattr(request.user, 'organization', None) and not request.user.is_superuser:
                qs = qs.filter(
                    db_models.Q(organization=request.user.organization)
                    | db_models.Q(
                        organization__isnull=True,
                        level__course__organization=request.user.organization,
                    )
                    | db_models.Q(
                        organization__isnull=True,
                        level__course__organization__isnull=True,
                    )
                )
            form.base_fields['existing_syllabus'].queryset = qs
        return form

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if obj is None and 'existing_syllabus' in fields:
            # Place 'existing_syllabus' prominently right after 'level'
            fields.remove('existing_syllabus')
            insert_idx = fields.index('level') + 1 if 'level' in fields else len(fields)
            fields.insert(insert_idx, 'existing_syllabus')
        return fields

    def save_model(self, request, obj, form, change):
        existing_syllabus = form.cleaned_data.get('existing_syllabus') if not change else None
        with transaction.atomic():
            super().save_model(request, obj, form, change)
            if existing_syllabus:
                from batches.services import copy_syllabus_data
                summary = copy_syllabus_data(existing_syllabus, obj)
                self.message_user(
                    request,
                    f"Copied data from '{existing_syllabus.name}': "
                    f"{summary['modules_copied']} module(s), "
                    f"{summary['subjects_copied']} subject(s), and "
                    f"{summary['chapters_copied']} chapter(s).",
                    messages.INFO,
                )

    def subject_count(self, obj):
        return obj.subjects.count()
    subject_count.short_description = '# Subjects'

    def batch_count(self, obj):
        return obj.batches.count()
    batch_count.short_description = '# Batches'

    def delete_model(self, request, obj):
        """Safe delete: cascade-deletes subjects, chapters, modules.
        Warns admin if the syllabus has linked subjects/batches before deleting."""
        try:
            subject_count = obj.subjects.count()
            batch_count = obj.batches.count()
            obj.delete()
            if subject_count or batch_count:
                self.message_user(
                    request,
                    f"Syllabus '{obj.name}' deleted along with {subject_count} subject(s) "
                    f"and {batch_count} batch reference(s) were cleared.",
                    messages.WARNING,
                )
        except ProtectedError as e:
            protected = ', '.join(str(o) for o in list(e.protected_objects)[:5])
            self.message_user(
                request,
                f"Cannot delete Syllabus '{obj.name}': it is referenced by protected records — {protected}. "
                f"Please remove those records first.",
                messages.ERROR,
            )
        except Exception as e:
            self.message_user(
                request,
                f"Error deleting Syllabus '{obj.name}': {e}",
                messages.ERROR,
            )

    def delete_queryset(self, request, queryset):
        """Safe bulk delete from the changelist action."""
        deleted = 0
        failed = []
        for obj in queryset:
            try:
                obj.delete()
                deleted += 1
            except ProtectedError as e:
                failed.append(f"'{obj.name}' (protected by {len(e.protected_objects)} record(s))")
            except Exception as e:
                failed.append(f"'{obj.name}' ({e})")
        if deleted:
            self.message_user(request, f"Successfully deleted {deleted} syllabus(es).", messages.SUCCESS)
        if failed:
            self.message_user(
                request,
                f"Could not delete: {', '.join(failed)}. Remove linked records first.",
                messages.ERROR,
            )

@admin.register(Chapter)
class ChapterAdmin(admin.ModelAdmin):
    list_display = ('id', 'subject', 'name', 'order', 'duration_hours', 'description', 'is_active',)
    search_fields = ('name', 'description')
    list_filter = ('subject', 'is_active',)
    list_editable = ('duration_hours', 'is_active', 'order')
    filter_horizontal = ('faculties',)


@admin.register(TimetableSlot)
class TimetableSlotAdmin(admin.ModelAdmin):
    list_display = ('id', 'organization', 'batch', 'subject', 'faculty', 'classroom', 'day_of_week', 'start_time', 'end_time',)
    list_filter = ('organization', 'subject', 'session_type', 'is_recurring', 'classroom', 'chapters', 'faculty',)
    search_fields = ('batch__batch_code', 'subject__name',)
    ordering = ['day_of_week', 'start_time']
