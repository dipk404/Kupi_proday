"""
core/admin.py

Админ-панель Django для общих сущностей приложения core. Регистрация
приложений ads/buyrequests/accounts/deals/matching/notifications находится
в их собственных admin.py.
"""

from django.contrib import admin

from .models import AuditLog, Category


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "parent")
    list_filter = ("parent",)
    search_fields = ("name",)
    ordering = ("name",)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """Журнал действий доступен только для чтения."""

    list_display = ("created_at", "actor", "action", "target_type", "target_id", "ip")
    list_filter = ("action", "target_type")
    search_fields = ("actor__username", "actor__email", "action", "target_type")
    readonly_fields = (
        "created_at",
        "actor",
        "action",
        "target_type",
        "target_id",
        "details",
        "ip",
    )
    ordering = ("-created_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
