"""
core/forms.py

Общие поля форм, используемые несколькими приложениями.
"""

from django import forms

from .models import Category


class CategoryLeafChoiceField(forms.ModelChoiceField):
    """
    Выбор товарной категории.

    В списках показываются только листья (категории без потомков), поэтому
    нельзя выбрать «Фрукты», если у него есть «Яблоки» и «Груши». Родительские
    категории остаются группировкой в админке.
    """

    def __init__(self, *args, required=False, empty_label="— не выбрана —", **kwargs):
        kwargs.setdefault("queryset", Category.objects.leaves())
        kwargs.setdefault("label", "Категория")
        super().__init__(*args, required=required, empty_label=empty_label, **kwargs)
        widget = kwargs.get("widget") or forms.Select()
        if "class" not in widget.attrs:
            widget.attrs["class"] = "form-select"
        self.widget = widget

    def label_from_instance(self, obj):
        return obj.label()
