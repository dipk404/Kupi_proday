"""
accounts/permissions.py

Декоратор и миксины проверки доступа:
    - admin_required          — декоратор для FBV (только администраторы)
    - object_owner_required   — декоратор для FBV (владелец объекта)
    - TraderRequiredMixin     — миксин для CBV (участники торговли)
    - AdminRequiredMixin      — миксин для CBV (администраторы)
    - ObjectOwnerRequiredMixin— миксин для CBV (владелец объекта)
    - OwnerOrAdminRequiredMixin — миксин для CBV (владелец объекта или администратор)
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import get_object_or_404, redirect

from .models import User


def can_manage_user(actor, target) -> bool:
    """Иерархия управления учётными записями.

    1) анонимный пользователь не управляет никем;
    2) собой управлять нельзя;
    3) владельцем сервиса не управляет никто;
    4) владелец управляет всеми (обычными пользователями, администраторами
       и другими суперпользователями);
    5) остальные суперпользователи защищены от всех, кроме владельца;
    6) администратором управляет только суперпользователь;
    7) обычным пользователем — суперпользователь или администратор.
    """
    if not getattr(actor, "is_authenticated", False):
        return False
    if actor.pk == target.pk:
        return False
    if target.is_owner:
        return False
    if actor.is_owner:
        return True
    if target.is_superuser:
        return False
    if target.role == User.Role.ADMIN:
        return bool(actor.is_superuser)
    return bool(actor.is_superuser or actor.is_admin_role)


def admin_required(view_func):
    """Декоратор для FBV: пускает только суперпользователей и администраторов."""

    @wraps(view_func)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.is_admin_role):
            messages.error(request, "У вас нет доступа к этому разделу.")
            return redirect("core:home")
        return view_func(request, *args, **kwargs)

    return wrapper


def object_owner_required(model, owner_field, redirect_url, select_related=()):
    """Декоратор для FBV: пускает владельца объекта (или суперпользователя).

    model          — модель объекта
    owner_field    — имя FK-поля ('seller', 'buyer')
    redirect_url   —куда редиректить при отказе
    select_related — кортеж связанных полей для select_related
    """

    def decorator(view_func):
        @wraps(view_func)
        @login_required
        def wrapper(request, pk, *args, **kwargs):
            qs = model.objects.all()
            if select_related:
                qs = qs.select_related(*select_related)
            obj = get_object_or_404(qs, pk=pk)
            owner_id = getattr(obj, f"{owner_field}_id", None)
            if not (request.user.is_superuser or owner_id == request.user.id):
                messages.error(request, "У вас нет прав на это действие.")
                return redirect(redirect_url)
            return view_func(request, pk, *args, obj=obj, **kwargs)

        return wrapper

    return decorator


class TraderRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Миксин для CBV: доступ участнику торговли (роль USER) или суперпользователю."""

    raise_exception = True

    def test_func(self):
        user = self.request.user
        return user.is_superuser or user.can_trade


class AdminRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        user = self.request.user
        return user.is_superuser or user.is_admin_role


class ObjectOwnerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Миксин: пускает только владельца объекта (или суперпользователя).

    owner_field — имя ForeignKey-поля на модели, например 'seller' или 'buyer'.
    """

    raise_exception = True
    owner_field: str = ""

    def test_func(self):
        obj = self.get_object()
        user = self.request.user
        owner_id = getattr(obj, f"{self.owner_field}_id", None)
        return user.is_superuser or owner_id == user.id


class OwnerOrAdminRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Миксин: владелец объекта, администратор или суперпользователь.

    owner_field — имя ForeignKey-поля на модели ('seller', 'buyer').
    """

    raise_exception = True
    owner_field: str = ""

    def test_func(self):
        obj = self.get_object()
        user = self.request.user
        owner_id = getattr(obj, f"{self.owner_field}_id", None)
        return user.is_superuser or user.is_admin_role or owner_id == user.id


class NotBannedMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and request.user.is_currently_banned:
            messages.error(
                request,
                f"Вы временно заблокированы до "
                f"{request.user.banned_until:%d.%m.%Y %H:%M} и не можете "
                f"размещать новые объявления или запросы.",
            )
            return redirect("core:home")
        return super().dispatch(request, *args, **kwargs)
