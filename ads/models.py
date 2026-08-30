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
from django.db import models

from core.choices import PaymentMethod, Unit


class AdStatus(models.TextChoices):
    MODERATION = "moderation", "На модерации"
    REJECTED = "rejected", "Отклонено"
    PUBLISHED = "published", "Опубликовано"
    ARCHIVED = "archived", "В архиве"
    DELETED = "deleted", "Удалено"


class Ad(models.Model):
    """Предложение продавца («Объявление» в ЛР16)."""

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ads",
        limit_choices_to={"seller_profile__isnull": False},
        verbose_name="Продавец",
    )

    # --- Данные о товаре (Экран 2, раздел «Данные о товаре») ------------------
    product_name = models.CharField("Наименование товара", max_length=255)
    volume = models.DecimalField("Объём партии", max_digits=12, decimal_places=3)
    unit = models.CharField(
        "Единица измерения", max_length=8, choices=Unit.choices, default=Unit.KILOGRAM
    )
    price = models.DecimalField(
        "Цена за единицу", max_digits=12, decimal_places=2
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
        "Фотография товара", upload_to="ads/%Y/%m/", blank=True, null=True
    )

    # --- Служебные поля ---------------------------------------------------------
    status = models.CharField(
        "Статус", max_length=16, choices=AdStatus.choices, default=AdStatus.MODERATION
    )
    created_at = models.DateTimeField("Дата создания", auto_now_add=True)
    updated_at = models.DateTimeField("Дата обновления", auto_now=True)

    class Meta:
        verbose_name = "Объявление"
        verbose_name_plural = "Объявления"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.product_name} — {self.price} руб./{self.get_unit_display()} ({self.seller.username})"

    # --- Переходы состояний (диаграмма состояний ЛР15) --------------------------
    def publish(self):
        self.status = AdStatus.PUBLISHED
        self.save(update_fields=["status", "updated_at"])
        # Автоматическое сопоставление (ТЗ ЛР2-3, класс СистемаСопоставления ЛР16).
        # Локальный импорт — чтобы избежать циклической зависимости
        # ads <-> matching (matching.models уже импортирует ads.models).
        from matching.services import find_matches_for_ad
        find_matches_for_ad(self)

    def reject(self):
        self.status = AdStatus.REJECTED
        self.save(update_fields=["status", "updated_at"])

    def archive(self):
        self.status = AdStatus.ARCHIVED
        self.save(update_fields=["status", "updated_at"])

    def soft_delete(self):
        self.status = AdStatus.DELETED
        self.save(update_fields=["status", "updated_at"])
