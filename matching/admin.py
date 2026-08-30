from django.contrib import admin

from .models import Match


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    list_display = ("ad", "request", "status", "match_percentage", "matched_at")
    list_filter = ("status",)
    readonly_fields = ("matched_at",)
