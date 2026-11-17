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

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from ads.models import MAX_PRICE, MAX_VOLUME, Ad, AdStatus, process_image, validate_image_size
from buyrequests.models import BuyRequest, RequestStatus

User = get_user_model()

# Границы объявляем явно через Decimal: в моделях валидаторы заданы числами
# (MinValueValidator(0.001)), и DRF на этом ругается на float в min_value.
VOLUME_MIN = Decimal("0.001")
PRICE_MIN = Decimal("0")


def clean_uploaded_image(value):
    """Проверяет фото и пересохраняет его без метаданных, как формы сайта."""
    try:
        validate_image_size(value)
        return process_image(value)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.messages) from exc


def volume_field(**kwargs):
    return serializers.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=VOLUME_MIN,
        max_value=Decimal(MAX_VOLUME),
        **kwargs,
    )


def price_field(**kwargs):
    return serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=PRICE_MIN,
        max_value=Decimal(MAX_PRICE),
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

    volume = volume_field()
    price = price_field()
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
    """Запрос покупателя."""

    buyer = UserBriefSerializer(read_only=True)
    image = serializers.ImageField(read_only=True, allow_null=True)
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
            "image",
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
    """Создание и изменение запроса покупателя."""

    volume = volume_field()
    price_min = price_field()
    price_max = price_field()
    image = serializers.ImageField(required=False)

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
            "image",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Фото обязательно только при создании; при правке его можно не менять.
        self.fields["image"].required = self.instance is None

    def validate_image(self, value):
        return clean_uploaded_image(value)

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
