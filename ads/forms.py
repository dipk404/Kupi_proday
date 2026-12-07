"""
ads/forms.py

AdForm реализует форму добавления/редактирования предложения продавца —
Экран 2 из вайрфреймов (ЛР21 / LABA_21.html): «Данные о товаре» +
«Коммерческие условия и контакт».

AdFilterForm реализует блок «Быстрый поиск» / «Фильтры» — Экраны 1 и 3.
Это НЕ ModelForm: все поля необязательны, значения читаются из GET-параметров.
"""

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db.models.fields.files import FieldFile

from core.choices import PAYMENT_FILTER_CHOICES
from core.forms import PaymentMethodField, RussianErrorMessagesMixin, TempImageFormMixin
from core.limits import (
    CONTACT_MAX,
    MAX_PRICE,
    MAX_VOLUME,
    NOTE_MAX,
    PRODUCT_NAME_MAX,
    PRODUCT_NAME_MIN,
    SEARCH_MAX_LENGTH,
    SEARCH_MIN_LENGTH,
    SHIPPING_MAX,
    other_filters_filled,
    validate_search,
)
from core.validators import validate_not_digits_only

from .models import Ad, process_image


class AdForm(TempImageFormMixin, RussianErrorMessagesMixin, forms.ModelForm):
    payment_method = PaymentMethodField(label="Форма оплаты")

    field_limits = {
        "product_name": {
            "label": "????????",
            "min_length": PRODUCT_NAME_MIN,
            "max_length": PRODUCT_NAME_MAX,
            "no_digits": True,
            "plain_text": True,
        },
        "volume": {
            "label": "????? ??????",
            "number": True,
            "range": (Decimal("0.001"), Decimal(MAX_VOLUME)),
        },
        "price": {
            "label": "????",
            "number": True,
            "range": (Decimal("0"), Decimal(MAX_PRICE)),
        },
        "shipping_conditions": {"max_length": SHIPPING_MAX, "plain_text": True},
        "contact": {"max_length": CONTACT_MAX, "plain_text": True},
        "note": {"max_length": NOTE_MAX, "plain_text": True, "multiline": True},
    }
    fieldsets = {
        "product": (
            "Данные о товаре",
            [
                "product_name",
                "volume",
                "unit",
                "price",
                "shipping_conditions",
            ],
        ),
        "commercial": (
            "Коммерческие условия и контакт",
            [
                "payment_method",
                "contact",
                "note",
                "image",
            ],
        ),
    }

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
        labels = {
            "product_name": "Наименование товара",
            "volume": "Объём партии",
            "unit": "Единица измерения",
            "price": "Цена за единицу (руб.)",
            "shipping_conditions": "Условия продажи-отгрузки",
            "payment_method": "Форма оплаты",
            "contact": "Контакт (адрес/телефон)",
            "note": "Примечание",
            "image": "Фотография товара (обязательно)",
        }
        widgets = {
            "product_name": forms.TextInput(
                attrs={"class": "form-control", "data-no-digits": "true"}
            ),
            "volume": forms.NumberInput(attrs={"class": "form-control", "step": "0.001"}),
            "unit": forms.Select(attrs={"class": "form-select"}),
            "price": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "shipping_conditions": forms.TextInput(attrs={"class": "form-control"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "image": forms.ClearableFileInput(attrs={"class": "form-control"}),
        }
        help_texts = {
            "note": ("Например: «Посредников прошу не беспокоить»; одни цифры нельзя"),
            "image": "JPEG, PNG или WEBP, до 5 МБ, не более 4000×4000 пикселей",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Фото обязательно при создании и при правке записи без фото. При уже
        # загруженном фото Django подставит исходный файл, поэтому повторная
        # загрузка не нужна. required и is_required выставляем вместе: первый
        # проверяет поле, второй скрывает чекбокс «Очистить» у виджета.
        field = self.fields["image"]
        field.required = True
        field.widget.is_required = True

    def clean_image(self):
        image = self.cleaned_data.get("image")
        if not image:
            return image
        # Существующий файл (форма отредактирована без новой загрузки) не трогаем.
        if isinstance(image, FieldFile):
            return image
        return process_image(image)

    def clean_note(self):
        return validate_not_digits_only(self.cleaned_data.get("note"), "Примечание")


class AdFilterForm(RussianErrorMessagesMixin, forms.Form):
    """Фильтры списка объявлений (Экран 3) и быстрый поиск (Экран 1)."""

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
