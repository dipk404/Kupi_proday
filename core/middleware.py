"""
core/middleware.py

BannedUserRestrictionMiddleware — при действующем бане (is_currently_banned)
пользователю доступны только главная страница, уведомления и собственный
профиль; на любой другой маршрут выполняется редирект на главную с
понятным сообщением. Покрывает всю площадку разом, а не точечными
миксинами на каждом представлении.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import resolve

ALLOWED_VIEW_NAMES_WHILE_BANNED = {
    "core:home",
    "notifications:list",
    "notifications:read",
    "notifications:read_all",
    "notifications:bulk_delete",
    "accounts:profile",
    "accounts:logout",
}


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