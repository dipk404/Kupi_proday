"""
core/middleware.py

BannedUserRestrictionMiddleware — при действующем бане (is_currently_banned)
пользователю доступны только главная страница, уведомления и собственный
профиль; на любой другой маршрут выполняется редирект на главную с
понятным сообщением. Покрывает всю площадку разом, а не точечными
миксинами на каждом представлении.
"""

import logging
import os
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import DisallowedHost
from django.shortcuts import redirect
from django.urls import resolve
from django.utils import timezone

from accounts.models import BannedContact
from core.normalize import normalize_phone

ALLOWED_VIEW_NAMES_WHILE_BANNED = {
    "core:home",
    "notifications:list",
    "notifications:read",
    "notifications:read_all",
    "notifications:bulk_delete",
    "accounts:profile",
    "accounts:logout",
}

PENDING_CONTACT_APPLY_DELAY = timedelta(days=3)

LOCAL_HOSTS = ("127.0.0.1", "localhost")

UserModel = get_user_model()


class LocalNullOriginMiddleware:
    """Локальная разработка: не блокировать POST с Origin: null.

    Браузер шлёт `Origin: null`, когда страница открыта из file://, data:-
    документа или песочницы. У доверенных локальных хостов в DEBUG этот
    заголовок убирается: проверка CSRF-токена при этом остаётся включённой,
    а в проде поведение Django не меняется.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.DEBUG and request.META.get("HTTP_ORIGIN") == "null":
            try:
                host = request.get_host().split(":")[0]
            except DisallowedHost:
                host = ""
            if host in LOCAL_HOSTS:
                request.META.pop("HTTP_ORIGIN", None)
        return self.get_response(request)


class ApplyPendingContactChangesMiddleware:
    """Применяет только отложенную смену телефона (pending_phone) через
    PENDING_CONTACT_APPLY_DELAY. Email меняется исключительно по ссылке
    подтверждения (confirm_contact_change_view) и здесь не трогается."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            if user.pending_phone and user.pending_change_requested_at:
                if timezone.now() >= user.pending_change_requested_at + PENDING_CONTACT_APPLY_DELAY:
                    try:
                        pending_phone = normalize_phone(user.pending_phone)
                    except ValueError:
                        pending_phone = ""
                    can_apply = (
                        not BannedContact.objects.filter(phone_normalized=pending_phone).exists()
                        and not UserModel.objects.filter(phone=pending_phone)
                        .exclude(pk=user.pk)
                        .exists()
                    )
                    if can_apply:
                        user.phone = user.pending_phone
                    user.pending_phone = ""
                    if not user.pending_email:
                        user.pending_change_requested_at = None
                    user.save(
                        update_fields=[
                            "phone",
                            "pending_phone",
                            "pending_change_requested_at",
                        ]
                    )
        return self.get_response(request)


class HealthCheckLogMiddleware:
    """???????? ???????? health-check ???????? ??? LOG_HEALTH_CLIENT=1."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if os.getenv("LOG_HEALTH_CLIENT") == "1":
            path = request.path
            if path in {"/health", "/health/", "/healthz", "/healthz/"}:
                remote = request.META.get("REMOTE_ADDR", "")
                user_agent = request.META.get("HTTP_USER_AGENT", "")
                logging.getLogger("healthcheck").info("health: client=%s ua=%s", remote, user_agent)
        return self.get_response(request)


class BannedUserRestrictionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user
            and user.is_authenticated
            and (getattr(user, "is_currently_banned", False) or getattr(user, "is_blocked", False))
            and request.path not in {"/health", "/health/", "/healthz", "/healthz/"}
        ):
            try:
                view_name = resolve(request.path_info).view_name
            except Exception:
                view_name = None
            if (
                view_name not in ALLOWED_VIEW_NAMES_WHILE_BANNED
                # /api/ пропускаем: там ответ должен быть JSON (403), а не
                # редирект на главную. Право проверяет api.permissions.NotBanned.
                and not request.path_info.startswith(("/static/", "/media/", "/api/"))
            ):
                if user.is_blocked:
                    message = "Ваш аккаунт заблокирован администрацией."
                else:
                    message = f"Вы временно заблокированы до {user.banned_until:%d.%m.%Y %H:%M}."
                messages.warning(
                    request,
                    f"{message} Доступны только главная страница, уведомления и профиль.",
                )
                return redirect("core:home")
        return self.get_response(request)
