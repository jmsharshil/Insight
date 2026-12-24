from django.contrib import admin
from .models import (
    School,
    SchoolContactPerson,
    IncentiveBreakdown,
    IncentiveBreakdownRoleRule,
    IncentiveSource,
    IncentiveSourceRoleRule,
    IncentiveEntry,
)


class IncentiveBreakdownRoleRuleInline(admin.TabularInline):
    model = IncentiveBreakdownRoleRule
    extra = 1


@admin.register(IncentiveBreakdown)
class IncentiveBreakdownAdmin(admin.ModelAdmin):
    list_display = (
        'year', 'organization', 'branch',
        'total_incentive_amount',
        'total_percentage', 'is_active',
    )
    list_filter = ('year', 'is_active', 'branch', 'organization')
    inlines = [IncentiveBreakdownRoleRuleInline]


class SchoolContactPersonInline(admin.TabularInline):
    model = SchoolContactPerson
    extra = 1


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = (
        'name', 'city', 'payout_to', 'agent_name', 'agent_contact',
        'commission_slab_1_to_5', 'commission_slab_6_to_10', 'commission_slab_above_10',
        'is_active', 'created_at',
    )
    list_filter = ('payout_to', 'is_active', 'branch', 'organization')
    search_fields = ('name', 'city', 'contact_person', 'contact_persons__name', 'agent_name', 'agent_contact')
    inlines = [SchoolContactPersonInline]


class IncentiveSourceRoleRuleInline(admin.TabularInline):
    model = IncentiveSourceRoleRule
    extra = 1


@admin.register(IncentiveSource)
class IncentiveSourceAdmin(admin.ModelAdmin):
    list_display = (
        'name', 'source_type', 'requires_school', 'school',
        'total_incentive_amount', 'commission_amount', 'distributable_incentive_amount',
        'total_percentage',
        'is_active',
    )
    list_filter = ('source_type', 'requires_school', 'is_active', 'branch')
    search_fields = ('name',)
    inlines = [IncentiveSourceRoleRuleInline]


@admin.register(IncentiveSourceRoleRule)
class IncentiveSourceRoleRuleAdmin(admin.ModelAdmin):
    list_display = ('source', 'role', 'role_label', 'percentage', 'created_at')
    list_filter = ('role',)
    search_fields = ('source__name', 'role', 'role_label')


@admin.register(IncentiveEntry)
class IncentiveEntryAdmin(admin.ModelAdmin):
    list_display = (
        'student', 'source', 'role_type', 'recipient_user', 'school',
        'percentage', 'amount', 'status', 'payout_month', 'payout_year', 'is_paid',
    )
    list_filter = ('status', 'role_type', 'is_paid', 'payout_year', 'payout_month', 'branch')
    search_fields = (
        'student__admission_number', 'student__first_name', 'student__surname',
        'recipient_user__name', 'school__name', 'school_name_manual',
    )
