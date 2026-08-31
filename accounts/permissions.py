"""
accounts/permissions.py

Готовые миксины для class-based views:
    - SellerRequiredMixin — пускает продавцов (has seller_profile)
    - BuyerRequiredMixin  — пускает покупателей (has buyer_profile)
    - AdminRequiredMixin  — пускает администраторов (role=ADMIN)
"""

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin

from .models import User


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
