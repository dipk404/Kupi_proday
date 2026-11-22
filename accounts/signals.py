"""
При создании пользователя автоматически создаются профили
участника торговли:
- Все пользователи (включая администратора) получают SellerProfile И BuyerProfile,
  чтобы иметь возможность полноценно пользоваться платформой.
"""

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.safety import MY_LIST_SESSION_KEYS

from .models import BuyerProfile, SellerProfile, User, UserSession
from .sessions import current_session_key


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_role_profile(sender, instance: User, created, **kwargs):
    if not created:
        return

    with transaction.atomic():
        SellerProfile.objects.get_or_create(user=instance)
        BuyerProfile.objects.get_or_create(user=instance)


def _client_ip(request):
    """IP клиента: сначала X-Forwarded-For (за nginx), затем REMOTE_ADDR."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


@receiver(user_logged_in)
def track_user_login(sender, request, user, **kwargs):
    """Каждый вход создаёт запись «активная сессия»: ключ, IP и User-Agent.
    Именно этот список показывает страница сессий."""
    key = current_session_key(request)
    if not key:
        return
    UserSession.objects.update_or_create(
        session_key=key,
        defaults={
            "user": user,
            "ip_address": _client_ip(request),
            "user_agent": request.META.get("HTTP_USER_AGENT", "")[:512],
        },
    )


@receiver(user_logged_out)
def track_user_logout(sender, request, user, **kwargs):
    """Выход убирает из учёта свою сессию.

    Сигнал отправляется до request.session.flush(), поэтому в момент
    обработки в request.session.session_key ещё ключ завершаемой сессии.
    """
    if request is not None and hasattr(request, "session"):
        for session_key in MY_LIST_SESSION_KEYS:
            request.session.pop(session_key, None)
    if user is None:
        return
    key = current_session_key(request)
    if not key:
        return
    UserSession.objects.filter(user=user, session_key=key).delete()
