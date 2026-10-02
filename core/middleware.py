"""
core/middleware.py

BannedUserRestrictionMiddleware — при действующем бане (is_currently_banned)
пользователю доступны только главная страница, уведомления и собственный
профиль; на любой другой маршрут выполняется редирект на главную с
понятным сообщением. Покрывает всю площадку разом, а не точечными
миксинами на каждом представлении.
"""

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from django.urls import resolve
from django.utils import timezone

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

UserModel = get_user_model()


class ApplyPendingContactChangesMiddleware:
    """Через PENDING_CONTACT_APPLY_DELAY применяет отложенные изменения
    email/телефона (pending_email/pending_phone) из профиля."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            if user.pending_change_requested_at and (
                user.pending_email or user.pending_phone
            ):
                if (
                    timezone.now()
                    >= user.pending_change_requested_at + PENDING_CONTACT_APPLY_DELAY
                ):
                    changed = False
                    if user.pending_email:
                        if not UserModel.objects.filter(
                            email__iexact=user.pending_email
                        ).exclude(pk=user.pk).exists():
                            user.email = user.pending_email
                        user.pending_email = None
                        changed = True
                    if user.pending_phone:
                        user.phone = user.pending_phone
                        user.pending_phone = None
                        changed = True
                    if changed:
                        user.pending_change_requested_at = None
                        user.save(
                            update_fields=[
                                "email",
                                "phone",
                                "pending_email",
                                "pending_phone",
                                "pending_change_requested_at",
                            ]
                        )
        return self.get_response(request)


class BannedUserRestrictionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user
            and user.is_authenticated
            and getattr(user, "is_currently_banned", False)
        ):
            try:
                view_name = resolve(request.path_info).view_name
            except Exception:
                view_name = None
            if view_name not in ALLOWED_VIEW_NAMES_WHILE_BANNED and not request.path_info.startswith(
                ("/static/", "/media/")
            ):
                messages.warning(
                    request,
                    f"Вы временно заблокированы до "
                    f"{user.banned_until:%d.%m.%Y %H:%M}. Доступны только "
                    f"главная страница, уведомления и профиль.",
                )
                return redirect("core:home")
        return self.get_response(request)