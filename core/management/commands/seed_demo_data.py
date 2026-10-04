"""
core/management/commands/seed_demo_data.py

Наполняет базу демонстрационными данными на основе контрольного
примера из ЛР1 (раздел 11 «Разработка контрольного примера»):

    Предложение продавца: «Яблоки сорт Фуджи», 500 кг, 80 руб/кг,
        «Самовывоз», «Наличные», user_demo.
    Запрос покупателя: «Яблоки», 300 кг, 70–90 руб/кг, «Безнал»,
        user_demo.

Использование:
    python manage.py seed_demo_data
Команда идемпотентна: повторный запуск не создаёт дублей
(использует get_or_create по логину/названию). Учётные записи создаются
с уже подтверждённым email, чтобы вход работал сразу после запуска.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import User
from ads.models import Ad
from buyrequests.models import BuyRequest


class Command(BaseCommand):
    help = "Наполняет базу демонстрационными данными (контрольный пример из ЛР1)."

    @transaction.atomic
    def handle(self, *args, **options):
        admin_user = self._get_or_create_user(
            username="admin_demo",
            email="admin@kupi-prodai.local",
            role=User.Role.ADMIN,
            phone="+375290000000",
            password="AdminDemo123!",
            is_staff=True,
            is_superuser=True,
        )
        user_demo = self._get_or_create_user(
            username="user_demo",
            email="user@kupi-prodai.local",
            role=User.Role.USER,
            phone="+375291234567",
            password="UserDemo123!",
        )

        ad, ad_created = Ad.objects.get_or_create(
            seller=user_demo,
            product_name="Яблоки сорт Фуджи",
            defaults={
                "volume": 500,
                "unit": "kg",
                "price": 80,
                "shipping_conditions": "Самовывоз",
                "payment_method": "cash",
                "contact": "user@kupi-prodai.local",
                "note": "Посредников прошу не беспокоить",
            },
        )
        if ad_created:
            ad.publish()
            self.stdout.write(self.style.SUCCESS(f"Создано и опубликовано объявление: {ad}"))
        else:
            self.stdout.write("Объявление уже существует — пропуск.")

        req, req_created = BuyRequest.objects.get_or_create(
            buyer=user_demo,
            product_name="Яблоки",
            defaults={
                "volume": 300,
                "unit": "kg",
                "price_min": 70,
                "price_max": 90,
                "payment_method": "card",
                "contact": "user@kupi-prodai.local",
            },
        )
        if req_created:
            req.activate()
            self.stdout.write(self.style.SUCCESS(f"Создан и активирован запрос: {req}"))
        else:
            self.stdout.write("Запрос уже существует — пропуск.")

        self.stdout.write(
            self.style.SUCCESS(
                "\nГотово. Учётные записи для входа:\n"
                f"  Администратор: {admin_user.email} / AdminDemo123!\n"
                f"  Пользователь:  {user_demo.email} / UserDemo123!\n"
                "\nПользователь (user_demo) одновременно является продавцом и "
                "покупателем — у него есть и объявление, и запрос."
            )
        )

    @staticmethod
    def _get_or_create_user(username, email, role, phone, password, **extra):
        user, created = User.objects.get_or_create(
            username=username,
            defaults=dict(email=email, role=role, phone=phone, email_confirmed=True, **extra),
        )
        if created:
            user.set_password(password)
            user.save(update_fields=["password"])
        elif not user.email_confirmed:
            user.email_confirmed = True
            user.save(update_fields=["email_confirmed"])
        return user
