"""
buyrequests/forms.py — форма добавления/редактирования запроса покупателя
и форма фильтрации списка запросов (по аналогии со Screen 2/3 для
объявлений, но с полями «Требуемый объём» и диапазоном приемлемой цены).
"""

from django import forms

from core.choices import PaymentMethod

from .models import BuyRequest


class BuyRequestForm(forms.ModelForm):
    class Meta:
        model = BuyRequest
        fields = (
            "product_name", "volume", "unit", "price_min", "price_max",
            "payment_method", "contact", "note",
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
            "product_name": forms.TextInput(attrs={"class": "form-control"}),
            "volume": forms.NumberInput(attrs={"class": "form-control", "step": "0.001"}),
            "unit": forms.Select(attrs={"class": "form-select"}),
            "price_min": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "price_max": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "payment_method": forms.Select(attrs={"class": "form-select"}),
            "contact": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }

    def clean(self):
        cleaned = super().clean()
        price_min, price_max = cleaned.get("price_min"), cleaned.get("price_max")
        if price_min is not None and price_max is not None and price_max < price_min:
            raise forms.ValidationError('Поле «Приемлемая цена до» не может быть меньше «от».')
        return cleaned


class BuyRequestFilterForm(forms.Form):
    product = forms.CharField(
        label="Товар", required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Например, яблоки"}),
    )
    price_from = forms.DecimalField(
        label="Цена от", required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    price_to = forms.DecimalField(
        label="Цена до", required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    payment_method = forms.ChoiceField(
        label="Форма оплаты", required=False,
        choices=[("", "Все")] + list(PaymentMethod.choices),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
