"""
buyrequests/models.py

Соответствует классу «Запрос» из диаграммы классов (ЛР16) и полям
«База покупателей» из индивидуального задания / ТЗ (ЛР1, ЛР2-3):
наименование товара, объём покупки, приемлемая цена и форма оплаты,
контактный адрес/телефон, примечание.

Приемлемый ценовой диапазон хранится как два поля (от / до), как явно
указано в ТЗ («два числа: от и до, валюта») и показано на Экране 1
(быстрый поиск) и в контрольном примере ЛР1 (70–90 руб/кг).

Название приложения — «buyrequests», а не «requests», чтобы не
конфликтовать со стандартной библиотекой Python/пакетом requests.
"""

from django.conf import settings
from django.core.validators import MaxValueValidator, MinLengthValidator, MinValueValidator
from django.db import models, transaction

from core.choices import PaymentMethod, Unit
from core.models import StatusTransitionMixin

MAX_VOLUME = 100000
MAX_PRICE = 10000000


class RequestStatus(models.TextChoices):
    MODERATION = "moderation", "На модерации"
    REJECTED = "rejected", "Отклонено"
    ACTIVE = "active", "Активен"
    ARCHIVED = "archived", "В архиве"


class BuyRequest(StatusTransitionMixin, models.Model):
    """Запрос покупателя («Запрос» в ЛР16)."""

    Status = RequestStatus

    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="buy_requests",
        limit_choices_to={"buyer_profile__isnull": False},
        verbose_name="Покупатель",
    )

    product_name = models.CharField(
        "Наименование товара",
        max_length=255,
        validators=[MinLengthValidator(3)],
    )
    category = models.ForeignKey(
        "core.Category",
        verbose_name="Категория",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requests",
    )
    volume = models.DecimalField(
        "Требуемый объём",
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(0.001), MaxValueValidator(MAX_VOLUME)],
    )
    unit = models.CharField(
        "Единица измерения", max_length=8, choices=Unit.choices, default=Unit.KILOGRAM
    )

    # Приемлемый ценовой диапазон (от / до) — см. пример из ЛР1: 70–90 руб/кг
    price_min = models.DecimalField(
        "Цена от",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_PRICE)],
    )
    price_max = models.DecimalField(
        "Цена до",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_PRICE)],
    )

    payment_method = models.CharField(
        "Желаемая форма оплаты",
        max_length=16,
        choices=PaymentMethod.choices,
        default=PaymentMethod.CASH,
    )
    contact = models.CharField("Контактный адрес/телефон", max_length=255)
    note = models.CharField("Примечание", max_length=500, blank=True)

    status = models.CharField(
        "Статус",
        max_length=16,
        choices=RequestStatus.choices,
        default=RequestStatus.MODERATION,
        db_index=True,
    )
    has_pending_complaint = models.BooleanField("Есть жалоба", default=False)
    created_at = models.DateTimeField("Дата создания", auto_now_add=True)
    updated_at = models.DateTimeField("Дата обновления", auto_now=True)

    class Meta:
        verbose_name = "Запрос"
        verbose_name_plural = "Запросы"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                check=models.Q(price_max__gte=models.F("price_min")),
                name="buyrequest_price_max_gte_price_min",
                violation_error_message="Поле «Приемлемая цена до» не может быть меньше «от».",
            )
        ]

    def __str__(self):
        return f"{self.product_name} — {self.price_min}–{self.price_max} руб."

    def activate(self):
        with transaction.atomic():
            self.status = RequestStatus.ACTIVE
            self.save(update_fields=["status", "updated_at"])
            from matching.services import find_matches_for_request

            find_matches_for_request(self)


class FavoriteRequest(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="favorite_requests"
    )
    request = models.ForeignKey(BuyRequest, on_delete=models.CASCADE, related_name="favorited_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "request")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username} → {self.request}"
