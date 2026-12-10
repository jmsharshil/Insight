from django.contrib import admin
from django.contrib.auth import get_user_model
from attendance.models import *
from students.models import Student

User = get_user_model()


class StudentNameFilter(admin.SimpleListFilter):
    title = 'student name'
    parameter_name = 'student'

    def lookups(self, request, model_admin):
        students = (
            Student.objects
            .filter(attendance_records__isnull=False)
            .distinct()
            .order_by('first_name', 'surname')
            .values_list('id', 'first_name', 'surname', 'admission_number')
        )
        choices = []
        for student_id, first_name, surname, admission_number in students:
            full_name = f"{first_name} {surname}".strip()
            label = f"{full_name} ({admission_number})" if full_name else admission_number
            choices.append((str(student_id), label))
        return choices

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(student_id=self.value())
        return queryset


class EmployeeNameFilter(admin.SimpleListFilter):
    title = 'employee name'
    parameter_name = 'user'

    def lookups(self, request, model_admin):
        users = (
            User.objects
            .filter(employee_attendance_records__isnull=False)
            .distinct()
            .order_by('name', 'email')
            .values_list('id', 'name', 'email')
        )
        return [
            (str(user_id), f"{name} ({email})" if name else email)
            for user_id, name, email in users
        ]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(user_id=self.value())
        return queryset


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(admin.ModelAdmin):
    list_display = ('id', 'student_name', 'student', 'batch', 'branch', 'date', 'status', 'checked_in_at', 'checked_out_at', 'marked_by')
    list_filter = ('date', StudentNameFilter, 'status', 'branch', 'batch', 'is_corrected', 'marked_at', 'checked_in_at', 'checked_out_at', 'marked_by')
    search_fields = ('student__first_name', 'student__surname', 'student__user__name', 'student__admission_number', 'student__roll_number', 'student__email')
    date_hierarchy = 'date'
    list_select_related = ('student', 'batch', 'branch', 'marked_by')

    @admin.display(description='Student Name', ordering='student__first_name')
    def student_name(self, obj):
        return obj.student.full_name or obj.student.admission_number

@admin.register(QRScanLog)
class QRScanLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'branch', 'scanned_at', 'scan_type', 'device_id', 'scanned_by', 'is_valid', 'invalid_reason', 'latitude',)
    list_filter = ('scan_type', 'is_valid', 'scanned_by', 'scanned_at', 'branch', 'time_verified', 'location_verified', 'timetable_slot',)

@admin.register(AlertLog)
class AlertLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'alert_type', 'message', 'threshold', 'current_pct', 'sent_at', 'notified_parent', 'notified_admin',)
    list_filter = ('notified_admin', 'notified_parent', 'alert_type', 'sent_at', 'student',)
    search_fields = ('student__user__name', 'student__roll_number', 'message','notified_admin','notified_parent')
    list_display_links = ('id', 'student', 'message')
    readonly_fields = ('id', 'sent_at')

@admin.register(ViolationRecord)
class ViolationRecordAdmin(admin.ModelAdmin):
    list_display = ('id', 'student', 'violation_type', 'date', 'description', 'logged_by_admin', 'is_resolved', 'resolved_by', 'resolved_at', 'created_by')
    list_filter = ('resolved_by', 'resolved_at', 'logged_by_admin', 'violation_type', 'created_by', 'date', 'created_at', 'is_resolved')
    search_fields = ('student__user__name', 'student__roll_number')
    readonly_fields = ('id', 'created_at')


@admin.register(EmployeeAttendanceRecord)
class EmployeeAttendanceRecordAdmin(admin.ModelAdmin):
    list_display = ('id', 'employee_name', 'user', 'branch', 'date', 'status', 'checked_in_at', 'checked_out_at', 'check_in_method', 'check_out_method', 'marked_by')
    list_filter = ('date', EmployeeNameFilter, 'status', 'branch', 'check_in_method', 'check_out_method', 'is_corrected', 'marked_at', 'checked_in_at', 'checked_out_at', 'marked_by')
    search_fields = ('user__name', 'user__email', 'user__username', 'user__employee_id')
    date_hierarchy = 'date'
    list_select_related = ('user', 'branch', 'marked_by')

    @admin.display(description='Employee Name', ordering='user__name')
    def employee_name(self, obj):
        return obj.user.name or obj.user.email
