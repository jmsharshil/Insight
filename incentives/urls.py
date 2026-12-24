from django.urls import path
from .views import (
    PublicIncentiveSourceListView,
    PublicSchoolListView,
    SchoolListCreateView,
    SchoolDetailView,
    SchoolExcelTemplateView,
    SchoolExcelUploadView,
    IncentiveBreakdownListCreateView,
    IncentiveBreakdownDetailView,
    IncentiveBreakdownApplyView,
    IncentiveSourceListCreateView,
    IncentiveSourceDetailView,
    SalesLeadExcelTemplateView,
    SalesLeadExcelUploadView,
    IncentiveEntryListView,
    IncentiveEntryDetailView,
    IncentiveEntryApproveView,
    IncentiveEntryRejectView,
    IncentiveBulkReviewView,
    CalculateStudentIncentivesView,
    ReleaseDueIncentivesView,
    SchoolPayoutLedgerView,
    SchoolPayoutMarkPaidView,
    IncentiveWhatsAppNotifyView,
    IncentiveDashboardView,
    MyIncentivesView,
    UserRetentionIncentiveSummaryView,
    UserRetentionIncentiveDetailView,
)

urlpatterns = [
    # Public dropdowns for Contact / Inquiry / Admission forms
    path('public/sources/', PublicIncentiveSourceListView.as_view(), name='incentive-public-sources'),
    path('public/schools/', PublicSchoolListView.as_view(), name='incentive-public-schools'),

    # Schools master & bulk Excel upload
    path('schools/', SchoolListCreateView.as_view(), name='incentive-school-list-create'),
    path('schools/excel-template/', SchoolExcelTemplateView.as_view(), name='incentive-school-excel-template'),
    path('schools/excel-upload/', SchoolExcelUploadView.as_view(), name='incentive-school-excel-upload'),
    path('schools/<uuid:pk>/', SchoolDetailView.as_view(), name='incentive-school-detail'),

    # Yearly Incentive Breakdown (applies across ALL sources)
    path('breakdowns/', IncentiveBreakdownListCreateView.as_view(), name='incentive-breakdown-list-create'),
    path('breakdowns/<uuid:pk>/', IncentiveBreakdownDetailView.as_view(), name='incentive-breakdown-detail'),
    path('breakdowns/<uuid:pk>/apply/', IncentiveBreakdownApplyView.as_view(), name='incentive-breakdown-apply'),

    # Source & incentive rules configuration (Super Admin)
    path('sources/', IncentiveSourceListCreateView.as_view(), name='incentive-source-list-create'),
    path('sources/<uuid:pk>/', IncentiveSourceDetailView.as_view(), name='incentive-source-detail'),

    # Sales Excel Lead Upload (Stage 2)
    path('leads/excel-template/', SalesLeadExcelTemplateView.as_view(), name='incentive-lead-excel-template'),
    path('leads/excel-upload/', SalesLeadExcelUploadView.as_view(), name='incentive-lead-excel-upload'),

    # Incentive Entries & Approval Workflow (Stages 4 & 5)
    path('entries/', IncentiveEntryListView.as_view(), name='incentive-entry-list'),
    path('entries/bulk-review/', IncentiveBulkReviewView.as_view(), name='incentive-entry-bulk-review'),
    path('entries/<uuid:pk>/', IncentiveEntryDetailView.as_view(), name='incentive-entry-detail'),
    path('entries/<uuid:pk>/approve/', IncentiveEntryApproveView.as_view(), name='incentive-entry-approve'),
    path('entries/<uuid:pk>/reject/', IncentiveEntryRejectView.as_view(), name='incentive-entry-reject'),
    path('calculate/<uuid:student_id>/', CalculateStudentIncentivesView.as_view(), name='incentive-calculate-student'),

    # Annual Payout Release, School Ledger, WhatsApp & Dashboards (Stage 6)
    path('release-due/', ReleaseDueIncentivesView.as_view(), name='incentive-release-due'),
    path('school-payouts/', SchoolPayoutLedgerView.as_view(), name='incentive-school-payouts'),
    path('school-payouts/<uuid:pk>/mark-paid/', SchoolPayoutMarkPaidView.as_view(), name='incentive-school-payout-mark-paid'),
    path('notify-whatsapp/', IncentiveWhatsAppNotifyView.as_view(), name='incentive-notify-whatsapp'),
    path('dashboard/', IncentiveDashboardView.as_view(), name='incentive-dashboard'),
    path('my-incentives/', MyIncentivesView.as_view(), name='incentive-my-incentives'),
    path('user-retention-incentives/', UserRetentionIncentiveSummaryView.as_view(), name='incentive-user-retention-incentives'),
    path('user-retention-incentives/<uuid:user_id>/', UserRetentionIncentiveDetailView.as_view(), name='incentive-user-retention-incentives-detail'),
]
