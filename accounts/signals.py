"""
При создании пользователя автоматически создаётся профиль,
соответствующий его роли (SellerProfile / BuyerProfile / AdminProfile).

Это гарантирует, что для любого User в базе всегда существует ровно
один профиль нужного типа — независимо от того, создан ли пользователь
через форму регистрации (Этап 2) или через админ-панель Django.
"""

from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AdminProfile, BuyerProfile, SellerProfile, User


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_role_profile(sender, instance: "User", created, **kwargs):
    if not created:
        return

    if instance.role == User.Role.SELLER:
        SellerProfile.objects.get_or_create(user=instance)
    elif instance.role == User.Role.BUYER:
        BuyerProfile.objects.get_or_create(user=instance)
    elif instance.role == User.Role.ADMIN:
        AdminProfile.objects.get_or_create(user=instance)
