"""
core/ratelimits.py — ограничение частоты POST с понятной страницей 403.

django-ratelimit бросает Ratelimited (наследник PermissionDenied), поэтому
Django сама рендерит templates/403.html. Декоратор запоминает на request текст
причины только для этого исключения: обычные 403 от прав доступа остаются
с исходным сообщением.
"""

from functools import wraps

from django.utils.decorators import method_decorator
from django_ratelimit.decorators import ratelimit
from django_ratelimit.exceptions import Ratelimited


def post_limit(group, rate, key, message, *, skip_superuser=False, skip_anonymous=False):
    """Ограничить POST-запросы; суперпользователь при желании не ограничивается."""

    def decorator(view_func):
        checked_view = ratelimit(group=group, key=key, rate=rate, method="POST", block=True)(
            view_func
        )

        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            user = getattr(request, "user", None)
            if skip_superuser and getattr(user, "is_superuser", False):
                return view_func(request, *args, **kwargs)
            if skip_anonymous and user is not None and not user.is_authenticated:
                return view_func(request, *args, **kwargs)
            try:
                return checked_view(request, *args, **kwargs)
            except Ratelimited:
                request.rate_limit_message = message
                raise

        return wrapper

    return decorator


def method_post_limit(group, rate, key, message, *, skip_superuser=False, skip_anonymous=False):
    """Тот же декоратор для dispatch классового представления."""
    return method_decorator(
        post_limit(
            group,
            rate,
            key,
            message,
            skip_superuser=skip_superuser,
            skip_anonymous=skip_anonymous,
        ),
        name="dispatch",
    )
