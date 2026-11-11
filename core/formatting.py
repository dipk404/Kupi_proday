"""
core/formatting.py

Единый формат чисел и дат интерфейса.

Одно и то же число раньше писалось в двух местах и выглядело по-разному:
список показывал «500 kg» и «80.00 руб.», а архив, избранное и карточка —
«500,000 кг» и «80,00 руб.». Формат жил в core/views.py и был недоступен
шаблонам, поэтому таблицы списков собирали строку сами.

Теперь формат описан здесь один раз, а шаблонные теги money/price_range/
volume из core.templatetags.ui_tags и код сопоставления дёргают именно
эти функции. Суммы всегда с двумя знаками после запятой — иначе
«50 руб.» из расчёта соседствовало бы с «80,00 руб.» из базы.
"""

from django.utils.formats import date_format, number_format

MONEY_DECIMALS = 2


def money(value):
    """«80,00 руб.» — локализованная сумма."""
    try:
        return f"{number_format(value, decimal_pos=MONEY_DECIMALS)} руб."
    except (TypeError, ValueError):
        return ""


def price_range(minimum, maximum):
    """«70,00–90,00 руб.» — приемлемый диапазон цены запроса."""
    try:
        low = number_format(minimum, decimal_pos=MONEY_DECIMALS)
        high = number_format(maximum, decimal_pos=MONEY_DECIMALS)
    except (TypeError, ValueError):
        return ""
    return f"{low}–{high} руб."


def volume(value, unit_label):
    """«500,000 кг» — локализованное число с единицей измерения."""
    try:
        return f"{number_format(value)} {unit_label or ''}".strip()
    except (TypeError, ValueError):
        return ""


def day(value):
    """«07.03.2026» — дата без времени."""
    return date_format(value, "d.m.Y")
