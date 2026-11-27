"""
buyrequests/forms.py — форма добавления/редактирования запроса покупателя
и форма фильтрации списка запросов (по аналогии со Screen 2/3 для
объявлений, но с полями «Требуемый объём» и диапазоном приемлемой цены).

Запрос публикуется текстом: поле image остаётся в модели только для старых
записей и в форму больше не входит.
"""

from django import forms
from django.core.exceptions import ValidationError

from core.choices import PaymentMethod
from core.forms import RussianErrorMessagesMixin
from core.limits import (
    CONTACT_MAX,
    NOTE_MAX,
    PRODUCT_NAME_MAX,
    PRODUCT_NAME_MIN,
    SEARCH_MAX_LENGTH,
    SEARCH_MIN_LENGTH,
    validate_search,
)

from .models import BuyRequest


class BuyRequestForm(RussianErrorMessagesMixin, forms.ModelForm):
    field_limits = {
        "product_name": {
            "label": "Название",
            "min_length": PRODUCT_NAME_MIN,
            "max_length": PRODUCT_NAME_MAX,
            "no_digits": True,
        },
        "contact": {"max_length": CONTACT_MAX},
        "note": {"max_length": NOTE_MAX},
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
            "payment_method": forms.Select(attrs={"class": "form-select"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }

    def clean(self):
        """Показывать ошибку диапазона цен у поля «Приемлемая цена до»."""
        cleaned_data = super().clean()
        price_min = cleaned_data.get("price_min")
        price_max = cleaned_data.get("price_max")
        if price_min is not None and price_max is not None and price_max < price_min:
            self.add_error("price_max", "Значение «до» не может быть меньше «от»")
        return cleaned_data


class BuyRequestFilterForm(RussianErrorMessagesMixin, forms.Form):
    field_limits = {"product": {"min_length": SEARCH_MIN_LENGTH, "max_length": SEARCH_MAX_LENGTH}}

    product = forms.CharField(
        label="Товар",
        required=False,
        min_length=SEARCH_MIN_LENGTH,
        max_length=SEARCH_MAX_LENGTH,
        error_messages={
            "min_length": "Введите минимум 2 символа для поиска",
            "max_length": (
                "Слишком длинный запрос: максимум %(limit_value)s символов "
                "(введено %(show_value)s). Поиск не выполнялся"
            ),
        },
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
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    price_to = forms.DecimalField(
        label="Цена до",
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    payment_method = forms.ChoiceField(
        label="Форма оплаты",
        required=False,
        choices=[("", "Все")] + list(PaymentMethod.choices),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def clean_product(self):
        product = self.cleaned_data.get("product", "").strip()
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
