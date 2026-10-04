"""
core/admin.py

Админ-панель Django для общих сущностей приложения core. Регистрация
приложений ads/buyrequests/accounts/deals/matching/notifications находится
в их собственных admin.py.
"""

from django.contrib import admin

from .models import Category


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "parent")
    list_filter = ("parent",)
    search_fields = ("name",)
    ordering = ("name",)