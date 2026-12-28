from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView
from .views import (RegisterAPIView,VerifyOTPAPIView,LoginAPIView,LogoutAPIView,ForgotPasswordAPIView,ResetPasswordAPIView,ParentStudentProfileAPIView,UpdateUserAPIView,DeleteUserAPIView,UserListAPIView,UserProfileAPIView,PasswordSetAPIView,AddUserAPIView,OrganizationCreateAPIView,OrganizationDetailAPIView,ChangePasswordAPIView,RegisterFCMTokenView,RegisterWebFCMTokenView,UnregisterWebFCMTokenView,ToggleUserStatusAPIView,TestNotificationAPIView,NotificationHistoryAPIView,LoginVerifyOTPAPIView,ResendLoginOTPAPIView,PopupNotificationAPIView
)

urlpatterns = [
    path('register/',RegisterAPIView.as_view(),name='register'),
    path('verify-otp/',VerifyOTPAPIView.as_view(),name='verify-otp'),
    path('login/',LoginAPIView.as_view(),name='login'),
    path('logout/',LogoutAPIView.as_view(),name='logout'),
    path('login/verify-otp/', LoginVerifyOTPAPIView.as_view(), name='login-verify-otp'),
    path('login/resend-otp/', ResendLoginOTPAPIView.as_view(), name='login-resend-otp'),
    path('token/refresh/',TokenRefreshView.as_view(),name='refresh-token'),
    path('forgot-password/',ForgotPasswordAPIView.as_view(),name='forgot-password'),
    path('reset-password/',ResetPasswordAPIView.as_view(),name='reset-password'),
    path('change-password/',ChangePasswordAPIView.as_view(),name='change-password'),
    path('parent/student-profile/', ParentStudentProfileAPIView.as_view(), name='parent-student-profile'),
    path('users/<uuid:user_id>/',UpdateUserAPIView.as_view(),name='update-user'),
    path('users/<uuid:user_id>/delete/',DeleteUserAPIView.as_view(),name='delete-user'),
    path('users/<uuid:user_id>/toggle-status/', ToggleUserStatusAPIView.as_view(), name='toggle-user-status'),
    path('users/', UserListAPIView.as_view(), name='users-list'),
    path('me/', UserProfileAPIView.as_view(), name='user-profile'),
    path('set-password/', PasswordSetAPIView.as_view(), name='set-password'),
    path('users/add/', AddUserAPIView.as_view(), name='add-user'),
    path('organizations/create/', OrganizationCreateAPIView.as_view(), name='create-organization'),
    path('organization/', OrganizationDetailAPIView.as_view(), name='organization-detail'),
    path('fcm-token/', RegisterFCMTokenView.as_view(), name='fcm-token'),
    path('fcm-token/web/', RegisterWebFCMTokenView.as_view(), name='fcm-token-web'),
    path('fcm-token/web/unregister/', UnregisterWebFCMTokenView.as_view(), name='fcm-token-web-unregister'),
    path('test-notification/', TestNotificationAPIView.as_view(), name='test-notification'),
    path('notifications/', NotificationHistoryAPIView.as_view(), name='notification-history'),
    path('notifications/popup/', PopupNotificationAPIView.as_view(), name='notifications-popup'),
]

