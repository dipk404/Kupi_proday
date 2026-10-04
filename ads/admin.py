from django.contrib import admin
from django.db import transaction

from notifications.models import Notification, NotificationType

from .models import Ad, AdStatus


@admin.register(Ad)
class AdAdmin(admin.ModelAdmin):
    list_display = (
        "product_name",
        "category",
        "seller",
        "volume",
        "unit",
        "price",
        "payment_method",
        "status",
        "created_at",
    )
    list_filter = ("status", "category", "payment_method", "unit")
    search_fields = ("product_name", "seller__username", "contact")
    actions = ["make_published", "make_rejected", "make_archived"]

    @admin.action(description="Опубликовать выбранные объявления")
    def make_published(self, request, queryset):
        """Публикация — те же переход и уведомление, что и на странице модерации."""
        ads = list(queryset.filter(status__in=[AdStatus.MODERATION, AdStatus.REJECTED]))
        published = 0
        for ad in ads:
            was_complaint = ad.has_pending_complaint
            with transaction.atomic():
                ad.publish()
                if was_complaint:
                    ad.has_pending_complaint = False
                    ad.save(update_fields=["has_pending_complaint"])
            if not was_complaint:
                Notification.objects.create(
                    user=ad.seller,
                    notif_type=NotificationType.AD_APPROVED,
                    ad=ad,
                    text=f"Ваше объявление «{ad.product_name}» опубликовано модератором.",
                )
            published += 1
        self.message_user(request, f"Опубликовано {published} объявлений.")

    @admin.action(description="Отклонить выбранные объявления")
    def make_rejected(self, request, queryset):
        for ad in queryset:
            ad.reject()

    @admin.action(description="Перенести выбранные объявления в архив")
    def make_archived(self, request, queryset):
        for ad in queryset:
            ad.archive()
