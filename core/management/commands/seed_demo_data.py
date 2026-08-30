"""
core/management/commands/seed_demo_data.py

Наполняет базу демонстрационными данными на основе контрольного
примера из ЛР1 (раздел 11 «Разработка контрольного примера»):

    Предложение продавца: «Яблоки сорт Фуджи», 500 кг, 80 руб/кг,
        «Самовывоз», «Наличные», seller@example.com.
    Запрос покупателя: «Яблоки», 300 кг, 70–90 руб/кг, «Безнал»,
        buyer@example.com.
    Ожидаемый результат: система находит предложение как потенциально
        подходящее для запроса, с указанием расхождения по форме оплаты.

Использование:
    python manage.py seed_demo_data
Команда идемпотентна: повторный запуск не создаёт дублей
(использует get_or_create по логину/названию).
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
            username="admin_demo", email="admin@kupi-prodai.local",
            role=User.Role.ADMIN, phone="+375290000000", password="AdminDemo123!",
            is_staff=True, is_superuser=True,
        )
        seller = self._get_or_create_user(
            username="seller_demo", email="seller@example.com",
            role=User.Role.SELLER, phone="+375291234567", password="SellerDemo123!",
        )
        buyer = self._get_or_create_user(
            username="buyer_demo", email="buyer@example.com",
            role=User.Role.BUYER, phone="+375297654321", password="BuyerDemo123!",
        )

        ad, ad_created = Ad.objects.get_or_create(
            seller=seller,
            product_name="Яблоки сорт Фуджи",
            defaults=dict(
                volume=500, unit="kg", price=80,
                shipping_conditions="Самовывоз", payment_method="cash",
                contact="seller@example.com",
                note="Посредников прошу не беспокоить",
            ),
        )
        if ad_created:
            ad.publish()  # запускает автосопоставление (matching/services.py)
            self.stdout.write(self.style.SUCCESS(f"Создано и опубликовано объявление: {ad}"))
        else:
            self.stdout.write("Объявление уже существует — пропуск.")

        req, req_created = BuyRequest.objects.get_or_create(
            buyer=buyer,
            product_name="Яблоки",
            defaults=dict(
                volume=300, unit="kg", price_min=70, price_max=90,
                payment_method="cashless", contact="buyer@example.com",
            ),
        )
        if req_created:
            req.activate()  # запускает автосопоставление
            self.stdout.write(self.style.SUCCESS(f"Создан и активирован запрос: {req}"))
        else:
            self.stdout.write("Запрос уже существует — пропуск.")

        self.stdout.write(self.style.SUCCESS(
            "\nГотово. Учётные записи для входа:\n"
            f"  Администратор: {admin_user.username} / AdminDemo123!\n"
            f"  Продавец:      {seller.username} / SellerDemo123!\n"
            f"  Покупатель:    {buyer.username} / BuyerDemo123!\n"
            "\nОткройте /matches/ под продавцом или покупателем, чтобы увидеть "
            "найденное автоматическое сопоставление (Экран 4)."
        ))

    @staticmethod
    def _get_or_create_user(username, email, role, phone, password, **extra):
        user, created = User.objects.get_or_create(
            username=username,
            defaults=dict(email=email, role=role, phone=phone, **extra),
        )
        if created:
            user.set_password(password)
            user.save()
        return user
