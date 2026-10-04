"""
buyrequests/forms.py — форма добавления/редактирования запроса покупателя
и форма фильтрации списка запросов (по аналогии со Screen 2/3 для
объявлений, но с полями «Требуемый объём» и диапазоном приемлемой цены).
"""

from django import forms

from core.choices import PaymentMethod
from core.forms import CategoryLeafChoiceField

from .models import BuyRequest


class BuyRequestForm(forms.ModelForm):
    category = CategoryLeafChoiceField()

    class Meta:
        model = BuyRequest
        fields = (
            "category",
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
            "category": "Категория товара",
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
            "category": forms.Select(attrs={"class": "form-select"}),
            "product_name": forms.TextInput(attrs={"class": "form-control"}),
            "volume": forms.NumberInput(attrs={"class": "form-control", "step": "0.001"}),
            "unit": forms.Select(attrs={"class": "form-select"}),
            "price_min": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "price_max": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "payment_method": forms.Select(attrs={"class": "form-select"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }


class BuyRequestFilterForm(forms.Form):
    category = CategoryLeafChoiceField()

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
