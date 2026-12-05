from django.contrib import admin
from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = [
        "timestamp", "user", "organization", "action", "event", "method",
        "path", "status_code", "flushed_to_blob",
    ]
    list_filter = ["action", "method", "flushed_to_blob", "timestamp"]
    search_fields = ["path", "event", "user__email", "user__name", "ip_address"]
    readonly_fields = ["id"]
    date_hierarchy = "timestamp"
    list_per_page = 50
    fieldsets = (
        (
            "Actor",
            {
                "fields": ("id", "user", "organization"),
            },
        ),
        (
            "Action Details",
            {
                "fields": ("action", "event", "method", "path", "endpoint_name", "status_code"),
            },
        ),
        (
            "Request / Response Metadata",
            {
                "fields": ("query_params", "request_body", "response_summary", "ip_address", "user_agent"),
                "classes": ("collapse",),
            },
        ),
        (
            "Target Object",
            {
                "fields": ("target_model", "target_id"),
                "classes": ("collapse",),
            },
        ),
        (
            "Timestamps & Sync",
            {
                "fields": ("timestamp", "flushed_to_blob"),
            },
        ),
    )

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        return ("id",)

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if obj is None:
            # Exclude auto-generated non-editable UUID `id` on the Add form
            return (
                ("Actor", {"fields": ("user", "organization")}),
                *fieldsets[1:],
            )
        return fieldsets
