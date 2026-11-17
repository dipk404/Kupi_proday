"""
ads/forms.py

AdForm реализует форму добавления/редактирования предложения продавца —
Экран 2 из вайрфреймов (ЛР21 / LABA_21.html): «Данные о товаре» +
«Коммерческие условия и контакт».

AdFilterForm реализует блок «Быстрый поиск» / «Фильтры» — Экраны 1 и 3.
Это НЕ ModelForm: все поля необязательны, значения читаются из GET-параметров.
"""

from django import forms
from django.db.models.fields.files import FieldFile

from core.choices import PaymentMethod

from .models import Ad, process_image


class AdForm(forms.ModelForm):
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
            "product_name": forms.TextInput(attrs={"class": "form-control"}),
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


class AdFilterForm(forms.Form):
    """Фильтры списка объявлений (Экран 3) и быстрый поиск (Экран 1)."""

    product = forms.CharField(
        label="Товар",
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Например, яблоки"}),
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
