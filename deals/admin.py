from django.contrib import admin

from .models import Deal, Review


@admin.register(Deal)
class DealAdmin(admin.ModelAdmin):
    list_display = ("id", "match", "volume", "unit", "amount", "status", "created_at")
    list_filter = ("status", "unit")


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("id", "author", "target", "deal", "rating", "created_at")
    list_filter = ("rating",)
    search_fields = ("author__username", "target__username", "comment")
