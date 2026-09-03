"""
При создании пользователя автоматически создаётся профиль,
соответствующий его роли:
- Администратор (role=ADMIN) получает AdminProfile.
- Все пользователи (включая администратора) получают SellerProfile И BuyerProfile,
  чтобы иметь возможность полноценно пользоваться платформой.
"""

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AdminProfile, BuyerProfile, SellerProfile, User


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_role_profile(sender, instance: "User", created, **kwargs):
    if not created:
        return

    with transaction.atomic():
        if instance.role == User.Role.ADMIN:
            AdminProfile.objects.get_or_create(user=instance)
        SellerProfile.objects.get_or_create(user=instance)
        BuyerProfile.objects.get_or_create(user=instance)
