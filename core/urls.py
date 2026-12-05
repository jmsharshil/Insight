from django.urls import path
from .views import (
    PublicDropdownsView,
    AuthenticatedDropdownsView,
    FormQRCodeListView,
    FormQRCodeDetailView,
)

urlpatterns = [
    path('dropdowns/public/', PublicDropdownsView.as_view(), name='public-dropdowns'),
    path('dropdowns/auth/', AuthenticatedDropdownsView.as_view(), name='auth-dropdowns'),
    path('qr-codes/forms/', FormQRCodeListView.as_view(), name='form-qr-list'),
    path('qr-codes/forms/<str:form_type>/', FormQRCodeDetailView.as_view(), name='form-qr-detail'),
]
