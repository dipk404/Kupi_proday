from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import BannedContact, BuyerProfile, SellerProfile, User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = (
        "username",
        "email",
        "role",
        "phone",
        "is_active",
        "email_confirmed",
        "is_blocked",
        "banned_until",
        "date_joined",
    )
    list_filter = ("role", "is_active", "is_staff", "email_confirmed", "is_blocked")
    fieldsets = DjangoUserAdmin.fieldsets + (
        (
            "Роль в системе «Купи-Продай»",
            {"fields": ("role", "phone", "email_confirmed", "is_blocked", "banned_until")},
        ),
    )
    actions = ("confirm_email",)

    @admin.action(description="Подтвердить e-mail выбранных пользователей")
    def confirm_email(self, request, queryset):
        updated = queryset.update(email_confirmed=True, is_active=True)
        self.message_user(request, f"Подтверждён e-mail у пользователей: {updated}.")


@admin.register(SellerProfile)
class SellerProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "company", "rating")
    search_fields = ("user__username", "company")


@admin.register(BuyerProfile)
class BuyerProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "rating", "requests_count")
    search_fields = ("user__username",)


@admin.register(BannedContact)
class BannedContactAdmin(admin.ModelAdmin):
    list_display = ("email", "phone", "reason", "banned_by", "created_at")
    search_fields = ("email", "phone")
