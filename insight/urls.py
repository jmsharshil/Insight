"""
URL configuration for insight project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path,include
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/auth/',include('auth_user.urls')),
    path('api/audit-logs/', include('auditlog.urls')),
    path('api/v1/',include('leads.urls')),
    path('api/v1/',include('onboarding.urls')),
    path('api/v1/',include('batches.urls')),
    path('api/v1/',include('fees.urls')),
    path('api/v1/', include('attendance.urls')),
    path('api/v1/', include('exams.urls')),
    path('api/v1/', include('results.urls')),
    path('api/v1/', include('faculty.urls')),
    path('api/v1/', include('payroll.urls')),
    path('api/v1/', include('leave.urls')),
    path("api/v1/",include("branch.urls")),
    path("api/v1/",include("students.urls")),
    path('api/v1/', include('reports.urls')),
    path('api/v1/', include('core.urls')),
    path('api/v1/', include('scheduler.urls')),
    path('api/v1/', include('chat.urls')),
    path('api/v1/inventory/', include('inventory.urls')),
    path('api/v1/dashboard/', include('dashboard.urls')),
    path('api/v1/support/', include('support.urls')),
    path('api/v1/reimbursements/', include('reimbursements.urls')),
    path('api/v1/incentives/', include('incentives.urls')),
    path('api/v1/finance/', include('schofee_finance.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
