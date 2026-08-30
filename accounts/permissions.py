"""
accounts/permissions.py

Общие средства проверки ролей, используемые во всех приложениях проекта:
    - role_required(*roles)      — декоратор для function-based views
    - RoleRequiredMixin           — миксин для class-based views
    - SellerRequiredMixin / BuyerRequiredMixin / AdminRequiredMixin
        — готовые миксины под конкретные роли (используются на Этапе 3
          для CRUD объявлений/запросов и на Этапе 5 для админ-панели)

Роли соответствуют диаграмме классов (ЛР16): Продавец, Покупатель,
Администратор — наследники Пользователя.
"""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied

from .models import User


def role_required(*roles):
    """
    Декоратор для FBV: пускает только аутентифицированных пользователей
    с ролью из списка `roles`. Суперпользователи (is_superuser) проходят
    всегда — это отдельный служебный флаг Django, не путать с ролью
    «Администратор» бизнес-логики.

    Пример:
        @role_required(User.Role.SELLER)
        def my_ads(request): ...
    """

    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if request.user.is_superuser or request.user.role in roles:
                return view_func(request, *args, **kwargs)
            raise PermissionDenied(
                "У вас нет доступа к этому разделу системы «Купи-Продай»."
            )

        return _wrapped

    return decorator


class RoleRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Базовый миксин для CBV: allowed_roles задаётся в наследнике."""

    allowed_roles: tuple = ()
    raise_exception = True  # 403 вместо редиректа, если роль не подходит

    def test_func(self):
        user = self.request.user
        return user.is_superuser or user.role in self.allowed_roles


class SellerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        user = self.request.user
        return user.is_superuser or user.is_seller


class BuyerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        user = self.request.user
        return user.is_superuser or user.is_buyer


class AdminRequiredMixin(RoleRequiredMixin):
    allowed_roles = (User.Role.ADMIN,)
