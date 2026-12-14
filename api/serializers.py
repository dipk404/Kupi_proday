"""
api/serializers.py

Сериализаторы API. Важные правила, заданные требованиями:

- поле `contact` объявления/запроса — это персональные данные, поэтому оно
  есть только у владельца и у администратора; анонимному и чужому
  пользователю в ответе его нет;
- `email` пользователя наружу не отдаётся никогда, только `username`;
- статус объекта в ответе на запись всегда `moderation`: мимо модерации
  объявление или запрос попасть не может, даже если клиент прислал
  `status=published`.
"""

import math
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from ads.models import MAX_PRICE, MAX_VOLUME, Ad, AdStatus, process_image, validate_image_size
from buyrequests.models import BuyRequest, RequestStatus
from core.choices import PaymentMethod, join_payment, split_payment
from core.forms import validate_name_symbols
from core.limits import (
    CONTACT_MAX,
    NOTE_MAX,
    PRODUCT_NAME_MAX,
    PRODUCT_NAME_MIN,
    SHIPPING_MAX,
    too_long_message,
    too_short_message,
)
from core.normalize import normalize_decimal_text
from core.validators import validate_not_digits_only, validate_plain_text

User = get_user_model()

# Границы объявляем явно через Decimal: в моделях валидаторы заданы числами
# (MinValueValidator(0.001)), и DRF на этом ругается на float в min_value.
VOLUME_MIN = Decimal("0.001")
PRICE_MIN = Decimal("0")


class RussianTextLengthValidator:
    """DRF-валидатор длины с уже подставленными числами в сообщении."""

    def __init__(self, label, *, min_length=None, max_length=None):
        self.label = label
        self.min_length = min_length
        self.max_length = max_length

    def __call__(self, value):
        text = str(value or "").strip()
        if self.max_length is not None and len(text) > self.max_length:
            raise serializers.ValidationError(
                too_long_message(self.label, self.max_length, len(text))
            )
        if self.min_length is not None and len(text) < self.min_length:
            raise serializers.ValidationError(too_short_message(self.label, self.min_length))


class PlainTextCharField(serializers.CharField):
    """Текст API: NFC, без HTML-тегов и скрытых символов."""

    def __init__(self, *args, multiline=False, **kwargs):
        self.multiline = multiline
        super().__init__(*args, **kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            return validate_plain_text(value, self.label, multiline=self.multiline)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc


class SafeDecimalField(serializers.DecimalField):
    """Десятичное поле API: пробелы, NaN, Infinity и 1e999999 — ошибка.

    Строки нормализуются тем же правилом, что и поля форм: «100 », «12 500»,
    «100,5» и «.5» принимаются, а «1e5», «NaN», «100 руб» отклоняются.
    JSON-число передаётся в DRF как есть.
    """

    def to_internal_value(self, data):
        if isinstance(data, str):
            normalized = normalize_decimal_text(data)
            if normalized is None:
                self.fail("invalid")
            data = normalized
        if isinstance(data, float) and not math.isfinite(data):
            self.fail("invalid")
        try:
            value = super().to_internal_value(data)
        except serializers.ValidationError:
            raise
        except (InvalidOperation, ValueError, TypeError, OverflowError) as exc:
            raise serializers.ValidationError(
                self.error_messages["invalid"], code="invalid"
            ) from exc
        if isinstance(value, Decimal) and not value.is_finite():
            self.fail("invalid")
        return value


def text_field(
    label,
    *,
    min_length=None,
    max_length=None,
    required=True,
    no_digits=False,
    multiline=False,
    not_digits_only=False,
):
    """Текстовое поле API с теми же лимитами и сообщениями, что и форма."""
    error_messages = {
        "required": f"Заполните поле «{label}»",
        "blank": f"Заполните поле «{label}»",
        "invalid": f"Проверьте значение поля «{label}»",
    }
    validators = [RussianTextLengthValidator(label, min_length=min_length, max_length=max_length)]
    if no_digits:
        validators.append(lambda value, label=label: validate_name_symbols(value, label))
    if not_digits_only:
        validators.append(lambda value, label=label: validate_not_digits_only(value, label))
    field = PlainTextCharField(
        label=label,
        required=required,
        allow_blank=not required,
        multiline=multiline,
        error_messages=error_messages,
        validators=validators,
    )
    # Атрибуты остаются видимыми в OpenAPI, но встроенные валидаторы DRF с
    # английскими сообщениями не добавляются.
    field.min_length = min_length
    field.max_length = max_length
    return field


def choice_messages(label):
    return {
        "required": f"Заполните поле «{label}»",
        "invalid_choice": f"Выберите в поле «{label}» значение из списка",
    }


class PaymentMethodSerializerField(serializers.ChoiceField):
    """Принимает строку или список способов оплаты, отдаёт каноническую строку."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("choices", PaymentMethod.choices)
        # В модели есть default="cash": старые клиенты могут не присылать поле.
        kwargs.setdefault("required", False)
        kwargs.setdefault(
            "error_messages",
            {
                "required": "Заполните поле «Форма оплаты»",
                "invalid_choice": (
                    "Выберите в поле «Форма оплаты» значение из списка: "
                    '"cash", "card" или "cash,card"'
                ),
            },
        )
        super().__init__(*args, **kwargs)

    def to_internal_value(self, data):
        if isinstance(data, (list, tuple)):
            values = [str(item) for item in data]
        elif isinstance(data, str):
            if data.strip() == "combined":
                raise serializers.ValidationError(
                    'Значение "combined" больше не поддерживается: укажите "cash,card"'
                )
            values = split_payment(data)
        else:
            self.fail("invalid_choice", input=data)
        try:
            return join_payment(values)
        except ValueError:
            self.fail("invalid_choice", input=data)


def decimal_messages(label):
    return {
        "required": f"Заполните поле «{label}»",
        "invalid": f"В поле «{label}» введите число, например 12,5",
        "min_value": f"Значение в поле «{label}» должно быть не меньше {{min_value}}",
        "max_value": f"Значение в поле «{label}» должно быть не больше {{max_value}}",
        "max_digits": f"Слишком большое число в поле «{label}»",
        "max_decimal_places": f"В поле «{label}» не более {{max_decimal_places}} знаков после запятой",
        "max_whole_digits": f"Слишком большое число в поле «{label}»",
    }


def clean_uploaded_image(value):
    """Проверяет фото и пересохраняет его без метаданных, как формы сайта."""
    try:
        validate_image_size(value)
        return process_image(value)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.messages) from exc


def volume_field(**kwargs):
    label = kwargs.pop("label", "Объём партии")
    return SafeDecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=VOLUME_MIN,
        max_value=Decimal(MAX_VOLUME),
        error_messages=decimal_messages(label),
        **kwargs,
    )


def price_field(**kwargs):
    label = kwargs.pop("label", "Цена")
    return SafeDecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=PRICE_MIN,
        max_value=Decimal(MAX_PRICE),
        error_messages=decimal_messages(label),
        **kwargs,
    )


class UserBriefSerializer(serializers.ModelSerializer):
    """Публичные сведения об авторе: без email, телефона и прочих контактов."""

    class Meta:
        model = User
        fields = ("id", "username")


class UserDetailSerializer(serializers.ModelSerializer):
    """Автор для аутентифицированного пользователя.

    `phone` и `email` показываются только владельцу профиля и
    администратору — это те же правила, что и на веб-странице профиля.
    """

    class Meta:
        model = User
        fields = ("id", "username", "role")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        viewer = self.context.get("request").user if self.context.get("request") else None
        is_owner_or_admin = bool(
            viewer
            and viewer.is_authenticated
            and (viewer.is_superuser or viewer.id == instance.id or viewer.is_admin_role)
        )
        if is_owner_or_admin:
            data["email"] = instance.email
            data["phone"] = instance.phone
            data["email_confirmed"] = instance.email_confirmed
        return data


class AdSerializer(serializers.ModelSerializer):
    """Объявление продавца."""

    seller = UserBriefSerializer(read_only=True)
    image = serializers.ImageField(read_only=True, allow_null=True)
    volume = volume_field(required=False)
    price = price_field(required=False)

    class Meta:
        model = Ad
        fields = (
            "id",
            "seller",
            "product_name",
            "volume",
            "unit",
            "price",
            "shipping_conditions",
            "payment_method",
            "contact",
            "note",
            "image",
            "status",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "status", "created_at", "updated_at")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        viewer = self.context.get("request").user if self.context.get("request") else None
        may_see_contact = bool(
            viewer
            and viewer.is_authenticated
            and (viewer.is_superuser or viewer.id == instance.seller_id or viewer.is_admin_role)
        )
        if not may_see_contact:
            data.pop("contact", None)
        return data


class AdWriteSerializer(serializers.ModelSerializer):
    """Создание и изменение объявления.

    Поля, которые выбирает сервер (статус, продавец), в запросе игнорируются.
    """

    product_name = text_field(
        "Название", min_length=PRODUCT_NAME_MIN, max_length=PRODUCT_NAME_MAX, no_digits=True
    )
    volume = volume_field()
    price = price_field()
    shipping_conditions = text_field(
        "Условия продажи-отгрузки", max_length=SHIPPING_MAX, required=False
    )
    payment_method = PaymentMethodSerializerField()
    contact = text_field("Контакт", max_length=CONTACT_MAX)
    note = text_field(
        "Примечание",
        max_length=NOTE_MAX,
        required=False,
        multiline=True,
        not_digits_only=True,
    )
    image = serializers.ImageField(required=False)

    class Meta:
        model = Ad
        fields = (
            "product_name",
            "volume",
            "unit",
            "price",
            "shipping_conditions",
            "payment_method",
            "contact",
            "note",
            "image",
        )
        extra_kwargs = {
            "unit": {"error_messages": choice_messages("Единица измерения")},
            "image": {
                "error_messages": {
                    "required": "Выберите файл в поле «Фотография товара»",
                    "invalid": "Выберите файл в поле «Фотография товара»",
                    "empty": "Выберите файл в поле «Фотография товара»",
                }
            },
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Фото обязательно только при создании; при правке его можно не менять.
        self.fields["image"].required = self.instance is None

    def validate_image(self, value):
        return clean_uploaded_image(value)

    def validate(self, attrs):
        # Статус выставляется только модерацией; значение из тела запроса
        # игнорируется, но проверяем его явно, чтобы клиент понимал правило.
        if "status" in self.initial_data and self.initial_data.get("status") != AdStatus.MODERATION:
            raise serializers.ValidationError(
                {"status": "Объявление публикуется только после модерации."}
            )
        return attrs


class BuyRequestSerializer(serializers.ModelSerializer):
    """Запрос покупателя (без фотографии)."""

    buyer = UserBriefSerializer(read_only=True)
    volume = volume_field(required=False)
    price_min = price_field(required=False)
    price_max = price_field(required=False)

    class Meta:
        model = BuyRequest
        fields = (
            "id",
            "buyer",
            "product_name",
            "volume",
            "unit",
            "price_min",
            "price_max",
            "payment_method",
            "contact",
            "note",
            "status",
            "created_at",
        )
        read_only_fields = ("id", "status", "created_at")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        viewer = self.context.get("request").user if self.context.get("request") else None
        may_see_contact = bool(
            viewer
            and viewer.is_authenticated
            and (viewer.is_superuser or viewer.id == instance.buyer_id or viewer.is_admin_role)
        )
        if not may_see_contact:
            data.pop("contact", None)
        return data


class BuyRequestWriteSerializer(serializers.ModelSerializer):
    """Создание и изменение запроса покупателя (без фотографии)."""

    product_name = text_field(
        "Название", min_length=PRODUCT_NAME_MIN, max_length=PRODUCT_NAME_MAX, no_digits=True
    )
    volume = volume_field(label="Требуемый объём")
    price_min = price_field(label="Приемлемая цена от")
    price_max = price_field(label="Приемлемая цена до")
    payment_method = PaymentMethodSerializerField()
    contact = text_field("Контакт", max_length=CONTACT_MAX)
    note = text_field(
        "Примечание",
        max_length=NOTE_MAX,
        required=False,
        multiline=True,
        not_digits_only=True,
    )

    class Meta:
        model = BuyRequest
        fields = (
            "product_name",
            "volume",
            "unit",
            "price_min",
            "price_max",
            "payment_method",
            "contact",
            "note",
        )
        extra_kwargs = {
            "unit": {"error_messages": choice_messages("Единица измерения")},
        }

    def validate(self, attrs):
        if (
            "status" in self.initial_data
            and self.initial_data.get("status") != RequestStatus.MODERATION
        ):
            raise serializers.ValidationError(
                {"status": "Запрос публикуется только после модерации."}
            )
        price_min = attrs.get("price_min", getattr(self.instance, "price_min", None))
        price_max = attrs.get("price_max", getattr(self.instance, "price_max", None))
        if price_min is not None and price_max is not None and price_max < price_min:
            raise serializers.ValidationError(
                {"price_max": "Поле «Приемлемая цена до» не может быть меньше «от»."}
            )
        return attrs
