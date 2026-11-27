"""
core/formatting.py

Единый формат чисел и дат интерфейса.

Одно и то же число раньше писалось в двух местах и выглядело по-разному:
список показывал «500 kg» и «80.00 руб.», а архив, избранное и карточка —
«500 кг» и «80,00 руб.». Формат жил в core/views.py и был недоступен
шаблонам, поэтому таблицы списков собирали строку сами.

Теперь формат описан здесь один раз, а шаблонные теги money/price_range/
volume из core.templatetags.ui_tags и код сопоставления дёргают именно
эти функции. Как и для объёма, незначащие нули отбрасываются: «80 руб.»
вместо «80,00 руб.», но дробная часть всегда содержит два знака
(«80,50 руб.»), чтобы деньги выглядели одинаково во всех разделах.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.utils.formats import date_format, number_format

MONEY_DECIMALS = 2
_CENTS = Decimal("0.01")


def _money_number(value):
    """Число для money()/price_range(): «80», «80,50», пустая строка при ошибке."""
    try:
        amount = Decimal(str(value)).quantize(_CENTS, rounding=ROUND_HALF_UP)
    except (TypeError, ValueError, InvalidOperation):
        return ""
    if not amount.is_finite():
        return ""
    # У целых убираем дробную часть, у дробных сохраняем ровно два знака:
    # normalize() здесь не подходит — он превратил бы «80,50» в «80,5».
    if amount == amount.to_integral_value():
        plain = format(amount.to_integral_value(), "f")
    else:
        plain = format(amount, "f")
    return plain.replace(".", ",")


def money(value):
    """«80 руб.» или «80,50 руб.» — сумма без разделителя тысяч."""
    number = _money_number(value)
    return f"{number} руб." if number else ""


def price_range(minimum, maximum):
    """«70–90 руб.» — диапазон приемлемой цены запроса."""
    low = _money_number(minimum)
    high = _money_number(maximum)
    if not low or not high:
        return ""
    return f"{low}–{high} руб."


def volume(value, unit_label):
    """«500 кг» — локализованное число без незначащих нулей."""
    try:
        normalized = Decimal(value).normalize()
        exponent = normalized.as_tuple().exponent
        if not isinstance(exponent, int):
            return ""
        decimal_positions = max(0, -exponent)
        # normalize() для целых даёт экспоненциальную запись (5E+1):
        # format(..., "f") возвращает привычный вид без потери точности.
        plain = Decimal(format(normalized, "f"))
        return f"{number_format(plain, decimal_pos=decimal_positions)} {unit_label or ''}".strip()
    except (TypeError, ValueError, InvalidOperation):
        return ""


def day(value):
    """«07.03.2026» — дата без времени."""
    return date_format(value, "d.m.Y")
