"""
schofee_finance/urls.py
───────────────────────
URL routing for SchoFee B2B Education Loan endpoints.
"""

"""
schofee_finance/urls.py
───────────────────────
URL routing for SchoFee B2B Education Loan endpoints (Specification v4.0).
Provides modular endpoints for:
1. Student creation with KYC & Co-applicant
2. Loan application creation
3. Participant OTP requests & verification
4. Course & Bank catalogs
5. Credit report requests & Bureau OTP
6. Bank statement upload, validation & report requests
7. Student reports, Loan 360 overview & CAM readiness
8. Offer evaluation & reading offers
9. Processing fee payment links
10. Final lender submission & auto-enrollment
11. Webhook callbacks
"""

from django.urls import path
from .views import (
    FinanceApplicationCreateView,
    FinanceApplicationDetailView,
    FinanceBanksListView,
    FinanceBankStatementDeleteView,
    FinanceBankStatementReuploadView,
    FinanceBankStatementUploadView,
    FinanceBankStatementValidateView,
    FinanceBankingReportRequestView,
    FinanceCAMReadyCheckView,
    FinanceCoursesListView,
    FinanceCreditOTPResendView,
    FinanceCreditOTPVerifyView,
    FinanceCreditReportRequestView,
    FinanceLoan360DetailView,
    FinanceLoanConsentsView,
    FinanceLoanCreateView,
    FinanceLoanRequiredActionsView,
    FinanceLoanSubmissionStatusView,
    FinanceLoanSubmissionView,
    FinanceOfferEvaluationView,
    FinanceOffersListView,
    FinanceParticipantOTPSendView,
    FinanceParticipantOTPVerifyView,
    FinanceProcessingFeeView,
    FinanceStudentCreateView,
    FinanceStudentReportsView,
    FinanceWebhookReceiverView,
)

app_name = "schofee_finance"

urlpatterns = [
    # ── 1. Onboarding & Catalogs ─────────────────────────────────────────────
    path("courses/", FinanceCoursesListView.as_view(), name="courses-list"),
    path("banks/", FinanceBanksListView.as_view(), name="banks-list"),
    path("students/", FinanceStudentCreateView.as_view(), name="student-create"),
    path("loans/", FinanceLoanCreateView.as_view(), name="loan-create"),
    path("applications/", FinanceApplicationCreateView.as_view(), name="application-create"),
    path("applications/<str:pk>/", FinanceApplicationDetailView.as_view(), name="application-detail"),
    path("applications/<str:pk>/consents/", FinanceLoanConsentsView.as_view(), name="application-consents"),
    path("applications/<str:pk>/required-actions/", FinanceLoanRequiredActionsView.as_view(), name="application-required-actions"),

    # ── 2. Participant Verification OTP ──────────────────────────────────────
    path(
        "applications/<str:pk>/participants/<str:participant_id>/otp/send/",
        FinanceParticipantOTPSendView.as_view(),
        name="participant-otp-send",
    ),
    path(
        "applications/<str:pk>/participants/<str:participant_id>/otp/verify/",
        FinanceParticipantOTPVerifyView.as_view(),
        name="participant-otp-verify",
    ),

    # ── 3. Credit Reports & Bureau OTP ───────────────────────────────────────
    path(
        "applications/<str:pk>/credit-report/",
        FinanceCreditReportRequestView.as_view(),
        name="credit-report-request",
    ),
    path(
        "applications/<str:pk>/credit-report/otp/resend/",
        FinanceCreditOTPResendView.as_view(),
        name="credit-otp-resend",
    ),
    path(
        "applications/<str:pk>/credit-report/otp/verify/",
        FinanceCreditOTPVerifyView.as_view(),
        name="credit-otp-verify",
    ),

    # ── 4. Bank Statements & Banking Reports ─────────────────────────────────
    path(
        "applications/<str:pk>/bank-statements/",
        FinanceBankStatementUploadView.as_view(),
        name="bank-statement-upload",
    ),
    path(
        "applications/<str:pk>/bank-statements/validate/",
        FinanceBankStatementValidateView.as_view(),
        name="bank-statement-validate",
    ),
    path(
        "applications/<str:pk>/banking-report/",
        FinanceBankingReportRequestView.as_view(),
        name="banking-report-request",
    ),
    path(
        "applications/<str:pk>/bank-statements/<str:document_id>/delete/",
        FinanceBankStatementDeleteView.as_view(),
        name="bank-statement-delete",
    ),
    path(
        "applications/<str:pk>/bank-statements/<str:document_id>/reupload/",
        FinanceBankStatementReuploadView.as_view(),
        name="bank-statement-reupload",
    ),

    # ── 5. Reports, Loan 360 & CAM Readiness ─────────────────────────────────
    path(
        "applications/<str:pk>/reports/",
        FinanceStudentReportsView.as_view(),
        name="student-reports",
    ),
    path(
        "applications/<str:pk>/loan360/",
        FinanceLoan360DetailView.as_view(),
        name="loan-360-detail",
    ),
    path(
        "applications/<str:pk>/camready/",
        FinanceCAMReadyCheckView.as_view(),
        name="cam-ready-check",
    ),

    # ── 6. Offer Evaluation & Offers ─────────────────────────────────────────
    path(
        "applications/<str:pk>/offer-evaluations/",
        FinanceOfferEvaluationView.as_view(),
        name="offer-evaluation",
    ),
    path(
        "applications/<str:pk>/offers/",
        FinanceOffersListView.as_view(),
        name="offers-list",
    ),

    # ── 7. Processing Fee Payment ────────────────────────────────────────────
    path(
        "applications/<str:pk>/nbfc/<str:nbfc_id>/payprocessingfee/",
        FinanceProcessingFeeView.as_view(),
        name="pay-processing-fee",
    ),

    # ── 8. Final Submission & Auto-Enrollment ────────────────────────────────
    path(
        "applications/<str:pk>/submit/",
        FinanceLoanSubmissionView.as_view(),
        name="loan-submit",
    ),
    path(
        "applications/<str:pk>/submissions/<str:submission_id>/",
        FinanceLoanSubmissionStatusView.as_view(),
        name="submission-status",
    ),

    # ── 9. Webhook Receiver ──────────────────────────────────────────────────
    path(
        "webhooks/schofee/",
        FinanceWebhookReceiverView.as_view(),
        name="webhook-receiver",
    ),
]
