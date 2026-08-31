"""
accounts/permissions.py

Декоратор и миксины проверки доступа:
    - admin_required          — декоратор для FBV (только администраторы)
    - SellerRequiredMixin     — миксин для CBV (продавцы)
    - BuyerRequiredMixin      — миксин для CBV (покупатели)
    - AdminRequiredMixin      — миксин для CBV (администраторы)
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import redirect

from .models import User


def admin_required(view_func):
    """Декоратор для FBV: пускает только суперпользователей и администраторов."""
    @login_required
    def wrapper(request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.is_admin_role):
            messages.error(request, "У вас нет доступа к этому разделу.")
            return redirect("core:home")
        return view_func(request, *args, **kwargs)
    return wrapper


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
