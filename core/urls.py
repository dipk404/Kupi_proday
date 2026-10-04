from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home_view, name="home"),
    path("archive/", views.archive_view, name="archive"),
    path("admin-dashboard/", views.admin_dashboard_view, name="admin_dashboard"),
    path("audit-log/", views.AuditLogListView.as_view(), name="audit_log"),
]
