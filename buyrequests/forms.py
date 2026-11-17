"""
buyrequests/forms.py — форма добавления/редактирования запроса покупателя
и форма фильтрации списка запросов (по аналогии со Screen 2/3 для
объявлений, но с полями «Требуемый объём» и диапазоном приемлемой цены).
"""

from django import forms
from django.db.models.fields.files import FieldFile

from ads.models import process_image
from core.choices import PaymentMethod

from .models import BuyRequest


class BuyRequestForm(forms.ModelForm):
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
        labels = {
            "product_name": "Наименование товара",
            "volume": "Требуемый объём",
            "unit": "Единица измерения",
            "price_min": "Приемлемая цена от",
            "price_max": "Приемлемая цена до",
            "payment_method": "Желаемая форма оплаты",
            "contact": "Контакт (адрес/телефон)",
            "note": "Примечание",
            "image": "Фотография запроса (обязательно)",
        }
        widgets = {
            "product_name": forms.TextInput(attrs={"class": "form-control"}),
            "volume": forms.NumberInput(attrs={"class": "form-control", "step": "0.001"}),
            "unit": forms.Select(attrs={"class": "form-select"}),
            "price_min": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "price_max": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "payment_method": forms.Select(attrs={"class": "form-select"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "image": forms.ClearableFileInput(attrs={"class": "form-control"}),
        }
        help_texts = {
            "image": "JPEG, PNG или WEBP, до 5 МБ, не более 4000×4000 пикселей",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Фото обязательно при создании и при правке записи без фото. При уже
        # загруженном фото Django подставит исходный файл, поэтому повторная
        # загрузка не нужна; ClearableFileInput в этом случае скрывает «Очистить».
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


class BuyRequestFilterForm(forms.Form):
    product = forms.CharField(
        label="Товар",
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Например, яблоки"}),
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
