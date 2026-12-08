from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home_view, name="home"),
    path("health", views.healthz_view, name="health_alias"),
    path("health/", views.healthz_view, name="health"),
    path("healthz/", views.healthz_view, name="healthz"),
    path("archive/", views.archive_view, name="archive"),
    path("favorites/", views.FavoritesView.as_view(), name="favorites"),
    path("admin-dashboard/", views.admin_dashboard_view, name="admin_dashboard"),
    path("audit-log/", views.AuditLogListView.as_view(), name="audit_log"),
]
