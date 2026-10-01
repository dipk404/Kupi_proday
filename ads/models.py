"""
ads/models.py

Соответствует классу «Объявление» из диаграммы классов (ЛР16) и полям
«База продавцов» из индивидуального задания / ТЗ (ЛР1, ЛР2-3):
наименование товара, объём партии, цена, условия отгрузки, форма оплаты,
контактный адрес/телефон, примечание.

Статусы (status) соответствуют диаграмме состояний (ЛР15):
    На модерации -> Отклонено
    На модерации -> Опубликовано -> В архиве / Удалено
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models, transaction

from core.choices import PaymentMethod, Unit
from core.models import StatusTransitionMixin


class AdStatus(models.TextChoices):
    MODERATION = "moderation", "На модерации"
    REJECTED = "rejected", "Отклонено"
    PUBLISHED = "published", "Опубликовано"
    ARCHIVED = "archived", "В архиве"
    DELETED = "deleted", "Удалено"


def validate_image_size(file):
    max_size_mb = 5
    if file.size > max_size_mb * 1024 * 1024:
        raise ValidationError(f"Максимальный размер файла — {max_size_mb} МБ.")


class Ad(StatusTransitionMixin, models.Model):
    """Предложение продавца («Объявление» в ЛР16)."""

    Status = AdStatus

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ads",
        limit_choices_to={"seller_profile__isnull": False},
        verbose_name="Продавец",
    )

    # --- Данные о товаре (Экран 2, раздел «Данные о товаре») ------------------
    product_name = models.CharField("Наименование товара", max_length=255)
    volume = models.DecimalField(
        "Объём партии", max_digits=12, decimal_places=3,
        validators=[MinValueValidator(0.001)],
    )
    unit = models.CharField(
        "Единица измерения", max_length=8, choices=Unit.choices, default=Unit.KILOGRAM
    )
    price = models.DecimalField(
        "Цена за единицу", max_digits=12, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    shipping_conditions = models.CharField(
        "Условия продажи-отгрузки", max_length=500, blank=True
    )

    # --- Коммерческие условия и контакт (Экран 2, второй раздел) --------------
    payment_method = models.CharField(
        "Форма оплаты", max_length=16, choices=PaymentMethod.choices,
        default=PaymentMethod.CASH,
    )
    contact = models.CharField("Контактный адрес/телефон", max_length=255)
    note = models.CharField(
        "Примечание", max_length=500, blank=True,
        help_text='Например: «Посредников прошу не беспокоить»',
    )

    # --- Необязательное фото (уточнение пользователя: не обязательно) ---------
    image = models.ImageField(
        "Фотография товара", upload_to="ads/%Y/%m/", blank=True, null=True,
        validators=[
            FileExtensionValidator(allowed_extensions=["jpg", "jpeg", "png", "webp"]),
            validate_image_size,
        ],
    )

    # --- Служебные поля ---------------------------------------------------------
    status = models.CharField(
        "Статус", max_length=16, choices=AdStatus.choices,
        default=AdStatus.MODERATION, db_index=True,
    )
    has_pending_complaint = models.BooleanField("Есть жалоба", default=False)
    created_at = models.DateTimeField("Дата создания", auto_now_add=True)
    updated_at = models.DateTimeField("Дата обновления", auto_now=True)

    class Meta:
        verbose_name = "Объявление"
        verbose_name_plural = "Объявления"
        ordering = ["-created_at"]

    def __str__(self):
        unit = self.get_unit_display()
        return f"{self.product_name} — {self.price} руб./{unit}"

    # --- Переходы состояний (диаграмма состояний ЛР15) --------------------------
    def publish(self):
        with transaction.atomic():
            self.status = AdStatus.PUBLISHED
            self.save(update_fields=["status", "updated_at"])
            from matching.services import find_matches_for_ad
            find_matches_for_ad(self)


class FavoriteAd(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="favorite_ads")
    ad = models.ForeignKey(Ad, on_delete=models.CASCADE, related_name="favorited_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "ad")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username} → {self.ad}"
