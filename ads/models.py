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

import io
import uuid
import warnings

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.validators import (
    FileExtensionValidator,
    MaxValueValidator,
    MinLengthValidator,
    MinValueValidator,
)
from django.db import models, transaction
from django.utils import timezone
from PIL import Image

from core.choices import PaymentMethod, Unit
from core.formatting import money
from core.models import StatusTransitionMixin

MAX_IMAGE_SIDE = 4000
MAX_PRODUCT_NAME_LENGTH = 255
MAX_VOLUME = 100000
MAX_PRICE = 10000000

IMAGE_TOO_LARGE_MESSAGE = "Размер изображения не больше 4000×4000 пикселей"
INVALID_IMAGE_MESSAGE = "Файл не является корректным изображением."


class AdStatus(models.TextChoices):
    MODERATION = "moderation", "На модерации"
    REJECTED = "rejected", "Отклонено"
    PUBLISHED = "published", "Опубликовано"
    ARCHIVED = "archived", "В архиве"


def validate_image_size(file):
    max_size_mb = 5
    if file.size > max_size_mb * 1024 * 1024:
        raise ValidationError(f"Максимальный размер файла — {max_size_mb} МБ.")


def ad_image_upload_path(instance, filename):
    """Случайное имя файла (UUID), исключающее подбор имён в загрузках."""
    ext = f".{filename.split('.')[-1].lower()}" if "." in filename else ""
    return f"ads/{timezone.now():%Y/%m}/{uuid.uuid4().hex}{ext}"


def process_image(uploaded):
    """
    Проверка формата и размеров через Pillow, пересохранение без
    метаданных (в т.ч. EXIF). Возвращает новый файл на загрузку.

    Размер проверяется до image.load(): иначе «бомба» сжатия сначала
    разворачивается в память и только потом отклоняется.
    """
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_SIDE * MAX_IMAGE_SIDE
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            try:
                image = Image.open(uploaded)
                if image.width > MAX_IMAGE_SIDE or image.height > MAX_IMAGE_SIDE:
                    raise ValidationError(IMAGE_TOO_LARGE_MESSAGE)
                image.load()
            except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
                raise ValidationError(IMAGE_TOO_LARGE_MESSAGE) from exc
            except ValidationError:
                raise
            except Exception as exc:
                raise ValidationError(INVALID_IMAGE_MESSAGE) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit

    img_format = (image.format or "").upper()
    if img_format not in ("JPEG", "PNG", "WEBP"):
        raise ValidationError("Поддерживаются только форматы JPEG, PNG и WEBP.")
    buffer = io.BytesIO()
    image.save(buffer, format=img_format)
    buffer.seek(0)
    return SimpleUploadedFile(uploaded.name, buffer.getvalue(), content_type=uploaded.content_type)


class Ad(StatusTransitionMixin, models.Model):
    """Предложение продавца («Объявление» в ЛР16)."""

    Status = AdStatus

    restore_status = AdStatus.PUBLISHED
    restore_method_name = "publish"
    approved_notification_type = "ad_approved"
    pending_notification_type = "new_ad_pending"
    audit_approve_action = "ad.publish"
    audit_target_type = "ads.ad"
    match_target_field = "ad"
    notification_target_field = "ad"

    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ads",
        limit_choices_to={"seller_profile__isnull": False},
        verbose_name="Продавец",
    )

    # --- Данные о товаре (Экран 2, раздел «Данные о товаре») ------------------
    product_name = models.CharField(
        "Наименование товара",
        max_length=MAX_PRODUCT_NAME_LENGTH,
        validators=[MinLengthValidator(3)],
    )
    volume = models.DecimalField(
        "Объём партии",
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(0.001), MaxValueValidator(MAX_VOLUME)],
    )
    unit = models.CharField(
        "Единица измерения", max_length=8, choices=Unit.choices, default=Unit.KILOGRAM
    )
    price = models.DecimalField(
        "Цена за единицу",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(MAX_PRICE)],
    )
    shipping_conditions = models.CharField("Условия продажи-отгрузки", max_length=500, blank=True)

    # --- Коммерческие условия и контакт (Экран 2, второй раздел) --------------
    payment_method = models.CharField(
        "Форма оплаты",
        max_length=16,
        choices=PaymentMethod.choices,
        default=PaymentMethod.CASH,
    )
    contact = models.CharField("Контактный адрес/телефон", max_length=255)
    note = models.CharField(
        "Примечание",
        max_length=500,
        blank=True,
        help_text="Например: «Посредников прошу не беспокоить»",
    )

    # --- Необязательное фото (уточнение пользователя: не обязательно) ---------
    image = models.ImageField(
        "Фотография товара",
        upload_to=ad_image_upload_path,
        blank=True,
        null=True,
        validators=[
            FileExtensionValidator(allowed_extensions=["jpg", "jpeg", "png", "webp"]),
            validate_image_size,
        ],
    )

    # --- Служебные поля ---------------------------------------------------------
    status = models.CharField(
        "Статус",
        max_length=16,
        choices=AdStatus.choices,
        default=AdStatus.MODERATION,
        db_index=True,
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
        return f"{self.product_name} — {money(self.price)}/{unit}"

    # --- Переходы состояний (диаграмма состояний ЛР15) --------------------------
    def publish(self):
        with transaction.atomic():
            self.status = AdStatus.PUBLISHED
            self.save(update_fields=["status", "updated_at"])
            from matching.services import find_matches_for_ad

            find_matches_for_ad(self)


class FavoriteAd(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="favorite_ads"
    )
    ad = models.ForeignKey(Ad, on_delete=models.CASCADE, related_name="favorited_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "ad")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username} → {self.ad}"
