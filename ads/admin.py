from django.contrib import admin

from .models import Ad


@admin.register(Ad)
class AdAdmin(admin.ModelAdmin):
    list_display = (
        "product_name", "seller", "volume", "unit", "price",
        "payment_method", "status", "created_at",
    )
    list_filter = ("status", "payment_method", "unit")
    search_fields = ("product_name", "seller__username", "contact")
    actions = ["make_published", "make_rejected", "make_archived"]

    @admin.action(description="Опубликовать выбранные объявления")
    def make_published(self, request, queryset):
        for ad in queryset:
            ad.publish()

    @admin.action(description="Отклонить выбранные объявления")
    def make_rejected(self, request, queryset):
        for ad in queryset:
            ad.reject()

    @admin.action(description="Перенести выбранные объявления в архив")
    def make_archived(self, request, queryset):
        for ad in queryset:
            ad.archive()
