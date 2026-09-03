from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import AdminProfile, BannedContact, BuyerProfile, SellerProfile, User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = ("username", "email", "role", "phone", "is_active", "date_joined")
    list_filter = ("role", "is_active", "is_staff")
    fieldsets = DjangoUserAdmin.fieldsets + (
        ("Роль в системе «Купи-Продай»", {"fields": ("role", "phone")}),
    )


@admin.register(SellerProfile)
class SellerProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "company", "rating", "deals_count")
    search_fields = ("user__username", "company")


@admin.register(BuyerProfile)
class BuyerProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "rating", "requests_count")
    search_fields = ("user__username",)


@admin.register(AdminProfile)
class AdminProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "access_level", "department")


@admin.register(BannedContact)
class BannedContactAdmin(admin.ModelAdmin):
    list_display = ("email", "phone", "reason", "banned_by", "created_at")
    search_fields = ("email", "phone")
