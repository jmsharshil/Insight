from django.urls import path
from .views import (
    StudentListView, TopperStudentListView, BatchWiseTopperStudentListView,
    StudentDetailView, StudentSelfProfileView,
    StudentQRIdentityView, StudentRegenerateIDCardView, StudentStatusUpdateView,
    StudentTopperUpdateView, StudentBatchAllocateView, StudentDocumentUploadView,
    StudentInventoryView, CourseUpgradeInitiateView, CourseUpgradeCompleteView,
    CourseUpgradeCancelView, CourseUpgradeHistoryView,
)

urlpatterns = [
    path('students/', StudentListView.as_view(), name='student-list'),
    path('students/toppers/', TopperStudentListView.as_view(), name='student-toppers'),
    path('students/toppers/batch-wise/', BatchWiseTopperStudentListView.as_view(), name='student-toppers-batch-wise'),
    path('students/<uuid:student_id>/', StudentDetailView.as_view(), name='student-detail'),
    path('students/<uuid:student_id>/profile/', StudentSelfProfileView.as_view(), name='student-profile'),
    path('students/<uuid:student_id>/qr-id/', StudentQRIdentityView.as_view(), name='student-qr-id'),
    path('students/<uuid:student_id>/regenerate-id-card/', StudentRegenerateIDCardView.as_view(), name='student-regenerate-id-card'),
    path('students/<uuid:student_id>/status/', StudentStatusUpdateView.as_view(), name='student-status'),
    path('students/<uuid:student_id>/topper/', StudentTopperUpdateView.as_view(), name='student-topper'),
    path('students/<uuid:student_id>/batch/', StudentBatchAllocateView.as_view(), name='student-batch'),
    path('students/<uuid:student_id>/documents/', StudentDocumentUploadView.as_view(), name='student-documents'),
    path('students/<uuid:student_id>/inventory/', StudentInventoryView.as_view(), name='student-inventory'),
    path('students/<uuid:student_id>/upgrade-course/', CourseUpgradeInitiateView.as_view(), name='student-upgrade-course'),
    path('students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/complete/', CourseUpgradeCompleteView.as_view(), name='student-upgrade-complete'),
    path('students/<uuid:student_id>/upgrade-course/<uuid:upgrade_id>/cancel/', CourseUpgradeCancelView.as_view(), name='student-upgrade-cancel'),
    path('students/<uuid:student_id>/upgrade-history/', CourseUpgradeHistoryView.as_view(), name='student-upgrade-history'),
]