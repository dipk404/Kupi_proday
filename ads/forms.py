"""
ads/forms.py

AdForm реализует форму добавления/редактирования предложения продавца —
Экран 2 из вайрфреймов (ЛР21 / LABA_21.html): «Данные о товаре» +
«Коммерческие условия и контакт».

AdFilterForm реализует блок «Быстрый поиск» / «Фильтры» — Экраны 1 и 3.
Это НЕ ModelForm: все поля необязательны, значения читаются из GET-параметров.
"""

from django import forms
from django.core.exceptions import ValidationError
from django.db.models.fields.files import FieldFile

from core.choices import PaymentMethod
from core.forms import RussianErrorMessagesMixin, TempImageFormMixin
from core.limits import (
    CONTACT_MAX,
    NOTE_MAX,
    PRODUCT_NAME_MAX,
    PRODUCT_NAME_MIN,
    SEARCH_MAX_LENGTH,
    SEARCH_MIN_LENGTH,
    SHIPPING_MAX,
    validate_search,
)

from .models import Ad, process_image


class AdForm(TempImageFormMixin, RussianErrorMessagesMixin, forms.ModelForm):
    field_limits = {
        "product_name": {
            "label": "Название",
            "min_length": PRODUCT_NAME_MIN,
            "max_length": PRODUCT_NAME_MAX,
            "no_digits": True,
        },
        "shipping_conditions": {"max_length": SHIPPING_MAX},
        "contact": {"max_length": CONTACT_MAX},
        "note": {"max_length": NOTE_MAX},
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
            "payment_method": forms.Select(attrs={"class": "form-select"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "image": forms.ClearableFileInput(attrs={"class": "form-control"}),
        }
        help_texts = {
            "note": "Например: «Посредников прошу не беспокоить»",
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


class AdFilterForm(RussianErrorMessagesMixin, forms.Form):
    """Фильтры списка объявлений (Экран 3) и быстрый поиск (Экран 1)."""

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
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    price_to = forms.DecimalField(
        label="Цена до",
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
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
