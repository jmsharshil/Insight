from django.urls import path
from .views import (
    LeadStatusUpdateView, LeadListView, LeadDetailView, LeadReassignView, LeadAssignView,
    LeadTransferRequestListCreateView, LeadTransferRequestReviewView, LeadFeedbackListView,
    ScholarshipCriteriaListView, LeadScholarshipListView, LeadScholarshipDetailView,
    LeadScholarshipApproveView, LeadScholarshipRejectView,
    SalesDailyPlanView, SalesDailyPlanDetailView, TriggerSalesRemindersView,
    SalesDailyActivityView, SalesDailyActivityCompleteView, SalesActivityPhotoView,
    OdometerReadingListView, OdometerReadingDetailView,
    OdometerReadingApproveView, OdometerReadingRejectView,
    MonthlyOdometerApproveView, MonthlyOdometerRejectView,
    SalesUserActivityStatsView,
    SalesAttendanceApprovalListView,
    SalesAttendanceApprovalApproveView,
    SalesAttendanceApprovalRejectView,
    SalesEventsCalendarView,
    SalesEventsByDateView,
    SalesPlanInventoryStatusView,
)

urlpatterns = [
    path("leads/", LeadListView.as_view(), name="lead-list"),
    path("leads/feedbacks/", LeadFeedbackListView.as_view(), name="lead-feedback-list"),
    path("leads/scholarships/criteria/", ScholarshipCriteriaListView.as_view(), name="lead-scholarship-criteria"),
    path("leads/scholarships/", LeadScholarshipListView.as_view(), name="lead-scholarship-list"),
    path("leads/scholarships/<int:pk>/", LeadScholarshipDetailView.as_view(), name="lead-scholarship-detail"),
    path("leads/scholarships/<int:pk>/approve/", LeadScholarshipApproveView.as_view(), name="lead-scholarship-approve"),
    path("leads/scholarships/<int:pk>/reject/", LeadScholarshipRejectView.as_view(), name="lead-scholarship-reject"),
    path("leads/<int:lead_id>/", LeadDetailView.as_view(), name="lead-detail"),
    path("leads/<int:lead_id>/status/", LeadStatusUpdateView.as_view(), name="lead-status-update"),
    path("leads/<int:lead_id>/assign/", LeadAssignView.as_view(), name="lead-assign"),
    path("leads/<int:lead_id>/reassign/", LeadReassignView.as_view(), name="lead-reassign"),
    path("leads/transfer-requests/", LeadTransferRequestListCreateView.as_view(), name="lead-transfer-requests"),
    path("leads/transfer-requests/<int:pk>/review/", LeadTransferRequestReviewView.as_view(), name="lead-transfer-request-review"),
    path("sales/plans/", SalesDailyPlanView.as_view(), name="sales-daily-plans"),
    path("sales/plans/send-reminders/", TriggerSalesRemindersView.as_view(), name="sales-plans-send-reminders"),
    path("sales/plans/<uuid:pk>/", SalesDailyPlanDetailView.as_view(), name="sales-daily-plans-detail"),
    path("sales/plans/<uuid:pk>/inventory-status/", SalesPlanInventoryStatusView.as_view(), name="sales-plan-inventory-status"),
    path("sales/activities/", SalesDailyActivityView.as_view(), name="sales-daily-activities"),
    path("sales/activities/<uuid:activity_id>/complete/", SalesDailyActivityCompleteView.as_view(), name="sales-activity-complete"),
    path("sales/photos/", SalesActivityPhotoView.as_view(), name="sales-general-photos"),
    path("sales/activities/<uuid:activity_id>/photos/", SalesActivityPhotoView.as_view(), name="sales-activity-photos"),
    path("sales/odometer-readings/", OdometerReadingListView.as_view(), name="sales-odometer-readings-list"),
    path("sales/odometer-readings/<uuid:pk>/", OdometerReadingDetailView.as_view(), name="sales-odometer-readings-detail"),
    path("sales/odometer-readings/<uuid:pk>/approve/", OdometerReadingApproveView.as_view(), name="sales-odometer-readings-approve"),
    path("sales/odometer-readings/<uuid:pk>/reject/", OdometerReadingRejectView.as_view(), name="sales-odometer-readings-reject"),
    # Monthly approval endpoints (new - aggregates daily readings per user/month)
    path("sales/odometer/monthly/approve/", MonthlyOdometerApproveView.as_view(), name="sales-odometer-monthly-approve"),
    path("sales/odometer/monthly/reject/", MonthlyOdometerRejectView.as_view(), name="sales-odometer-monthly-reject"),
    
    # Sales attendance approval endpoints (check-in / check-out with selfies)
    path("sales/attendance-approvals/", SalesAttendanceApprovalListView.as_view(), name="sales-attendance-approvals-list"),
    path("sales/attendance-approvals/<uuid:pk>/approve/", SalesAttendanceApprovalApproveView.as_view(), name="sales-attendance-approvals-approve"),
    path("sales/attendance-approvals/<uuid:pk>/reject/", SalesAttendanceApprovalRejectView.as_view(), name="sales-attendance-approvals-reject"),

    # Sales events calendar (monthly view & per-date full details)
    path("sales/calendar/", SalesEventsCalendarView.as_view(), name="sales-events-calendar"),
    path("sales/calendar/day/", SalesEventsByDateView.as_view(), name="sales-events-calendar-day"),
    path("sales/calendar/<str:date_str>/", SalesEventsByDateView.as_view(), name="sales-events-calendar-date"),

    # User seminar & fair statistics
    path("sales/users/<uuid:user_id>/stats/", SalesUserActivityStatsView.as_view(), name="sales-user-activity-stats"),
]
