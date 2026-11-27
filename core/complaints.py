"""
core/complaints.py — общие ограничения на повторные жалобы.

Лимиты живут в core/limits.py, а проверка вынесена сюда, чтобы объявления,
запросы и отзывы пользовались одинаковыми правилами: не больше трёх жалоб
от одного пользователя на одну запись и не чаще раза в 3 минуты.
"""

from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from core.limits import (
    COMPLAINT_COOLDOWN_SECONDS,
    COMPLAINT_MAX_PER_OBJECT,
    format_wait,
)

from .models import Complaint


def complaint_limit_error(user, obj):
    """Сообщение об отказе в жалобе или пустая строка, если её можно отправить."""
    content_type = ContentType.objects.get_for_model(obj)
    complaints = Complaint.objects.filter(
        user=user,
        content_type=content_type,
        object_id=obj.pk,
    )
    if complaints.count() >= COMPLAINT_MAX_PER_OBJECT:
        return (
            f"Вы уже отправили {COMPLAINT_MAX_PER_OBJECT} жалобы на эту запись: "
            "больше отправлять нельзя"
        )
    last = complaints.order_by("-created_at").first()
    if last is not None:
        available_at = last.created_at + timedelta(seconds=COMPLAINT_COOLDOWN_SECONDS)
        remaining = (available_at - timezone.now()).total_seconds()
        if remaining > 0:
            return f"Следующую жалобу на эту запись можно отправить через {format_wait(remaining)}"
    return ""
