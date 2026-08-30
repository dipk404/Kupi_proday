from django.contrib import admin

from .models import BuyRequest


@admin.register(BuyRequest)
class BuyRequestAdmin(admin.ModelAdmin):
    list_display = (
        "product_name", "buyer", "volume", "unit",
        "price_min", "price_max", "payment_method", "status", "created_at",
    )
    list_filter = ("status", "payment_method", "unit")
    search_fields = ("product_name", "buyer__username", "contact")
    actions = ["make_active", "make_rejected", "make_archived"]

    @admin.action(description="Активировать выбранные запросы")
    def make_active(self, request, queryset):
        for obj in queryset:
            obj.activate()

    @admin.action(description="Отклонить выбранные запросы")
    def make_rejected(self, request, queryset):
        for obj in queryset:
            obj.reject()

    @admin.action(description="Перенести выбранные запросы в архив")
    def make_archived(self, request, queryset):
        for obj in queryset:
            obj.archive()
