from django.contrib import admin
from django.db import transaction

from notifications.models import Notification, NotificationType

from .models import BuyRequest, RequestStatus


@admin.register(BuyRequest)
class BuyRequestAdmin(admin.ModelAdmin):
    list_display = (
        "product_name",
        "category",
        "buyer",
        "volume",
        "unit",
        "price_min",
        "price_max",
        "payment_method",
        "status",
        "created_at",
    )
    list_filter = ("status", "category", "payment_method", "unit")
    search_fields = ("product_name", "buyer__username", "contact")
    actions = ["make_active", "make_rejected", "make_archived"]

    @admin.action(description="Активировать выбранные запросы")
    def make_active(self, request, queryset):
        """Активация — те же переход и уведомление, что и на странице модерации."""
        objs = list(queryset.filter(status__in=[RequestStatus.MODERATION, RequestStatus.REJECTED]))
        activated = 0
        for obj in objs:
            was_complaint = obj.has_pending_complaint
            with transaction.atomic():
                obj.activate()
                if was_complaint:
                    obj.has_pending_complaint = False
                    obj.save(update_fields=["has_pending_complaint"])
            if not was_complaint:
                Notification.objects.create(
                    user=obj.buyer,
                    notif_type=NotificationType.REQUEST_APPROVED,
                    buy_request=obj,
                    text=f"Ваш запрос «{obj.product_name}» активирован модератором.",
                )
            activated += 1
        self.message_user(request, f"Активировано {activated} запросов.")

    @admin.action(description="Отклонить выбранные запросы")
    def make_rejected(self, request, queryset):
        for obj in queryset:
            obj.reject()

    @admin.action(description="Перенести выбранные запросы в архив")
    def make_archived(self, request, queryset):
        for obj in queryset:
            obj.archive()
