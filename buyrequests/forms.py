"""
buyrequests/forms.py — форма добавления/редактирования запроса покупателя
и форма фильтрации списка запросов (по аналогии со Screen 2/3 для
объявлений, но с полями «Требуемый объём» и диапазоном приемлемой цены).

Запрос публикуется текстом: поле image остаётся в модели только для старых
записей и в форму больше не входит.
"""

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from core.choices import PAYMENT_FILTER_CHOICES
from core.forms import PaymentMethodField, RussianErrorMessagesMixin
from core.limits import (
    CONTACT_MAX,
    MAX_PRICE,
    MAX_VOLUME,
    NOTE_MAX,
    PRODUCT_NAME_MAX,
    PRODUCT_NAME_MIN,
    SEARCH_MAX_LENGTH,
    SEARCH_MIN_LENGTH,
    other_filters_filled,
    validate_search,
)
from core.validators import validate_not_digits_only

from .models import BuyRequest


class BuyRequestForm(RussianErrorMessagesMixin, forms.ModelForm):
    payment_method = PaymentMethodField(label="Желаемая форма оплаты")

    field_limits = {
        "product_name": {
            "label": "????????",
            "min_length": PRODUCT_NAME_MIN,
            "max_length": PRODUCT_NAME_MAX,
            "no_digits": True,
            "plain_text": True,
        },
        "volume": {
            "label": "????????? ?????",
            "number": True,
            "range": (Decimal("0.001"), Decimal(MAX_VOLUME)),
        },
        "price_min": {
            "label": "?????????? ???? ??",
            "number": True,
            "range": (Decimal("0"), Decimal(MAX_PRICE)),
        },
        "price_max": {
            "label": "?????????? ???? ??",
            "number": True,
            "range": (Decimal("0"), Decimal(MAX_PRICE)),
        },
        "contact": {"max_length": CONTACT_MAX, "plain_text": True},
        "note": {"max_length": NOTE_MAX, "plain_text": True, "multiline": True},
    }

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
        labels = {
            "product_name": "Наименование товара",
            "volume": "Требуемый объём",
            "unit": "Единица измерения",
            "price_min": "Приемлемая цена от",
            "price_max": "Приемлемая цена до",
            "payment_method": "Желаемая форма оплаты",
            "contact": "Контакт (адрес/телефон)",
            "note": "Примечание",
        }
        widgets = {
            "product_name": forms.TextInput(
                attrs={"class": "form-control", "data-no-digits": "true"}
            ),
            "volume": forms.NumberInput(attrs={"class": "form-control", "step": "0.001"}),
            "unit": forms.Select(attrs={"class": "form-select"}),
            "price_min": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "price_max": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }
        help_texts = {
            "note": ("Например: «Посредников прошу не беспокоить»; одни цифры нельзя"),
        }

    def clean_note(self):
        return validate_not_digits_only(self.cleaned_data.get("note"), "Примечание")

    def clean(self):
        """Показывать ошибку диапазона цен у поля «Приемлемая цена до»."""
        cleaned_data = super().clean()
        price_min = cleaned_data.get("price_min")
        price_max = cleaned_data.get("price_max")
        if price_min is not None and price_max is not None and price_max < price_min:
            self.add_error("price_max", "Значение «до» не может быть меньше «от»")
        return cleaned_data


class BuyRequestFilterForm(RussianErrorMessagesMixin, forms.Form):
    # Длина проверяется в clean_product(): только после реального поиска.
    field_limits = {
        "product": {"plain_text": True},
        "price_from": {
            "label": "Цена от",
            "range": (0, MAX_PRICE),
        },
        "price_to": {
            "label": "Цена до",
            "range": (0, MAX_PRICE),
        },
    }

    product = forms.CharField(
        label="Товар",
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Например, яблоки",
                "minlength": SEARCH_MIN_LENGTH,
                "maxlength": SEARCH_MAX_LENGTH,
            }
        ),
    )
    price_from = forms.DecimalField(
        label="Цена от",
        required=False,
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    price_to = forms.DecimalField(
        label="Цена до",
        required=False,
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    payment_method = forms.ChoiceField(
        label="Форма оплаты",
        required=False,
        choices=PAYMENT_FILTER_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def clean_product(self):
        if "product" not in self.data:
            return ""
        product = str(self.cleaned_data.get("product", "")).strip()
        if not product and other_filters_filled(self.data):
            return ""
        error = validate_search(product)
        if error:
            raise ValidationError(error)
        return product

    def clean(self):
        data = super().clean()
        price_from = data.get("price_from")
        price_to = data.get("price_to")
        if price_from is not None and price_to is not None and price_from > price_to:
            self.add_error(
                "price_to",
                ValidationError("Значение в поле «Цена до» должно быть не меньше цены «от»."),
            )
        return data
