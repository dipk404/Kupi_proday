"""
Общие перечисления, используемые в нескольких приложениях (ads, buyrequests),
чтобы избежать дублирования и рассогласования списков значений.

Значения взяты из ТЗ (ЛР2-3) и вайрфреймов (ЛР21 / LABA_21.html).
"""

from django.db import models


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Наличные"
    CARD = "card", "Карта"
    CASH_CARD = "cash,card", "Наличные и карта"


PAYMENT_ORDER = (PaymentMethod.CASH.value, PaymentMethod.CARD.value)
PAYMENT_CHECKBOX_CHOICES = tuple((method, PaymentMethod(method).label) for method in PAYMENT_ORDER)
PAYMENT_FILTER_CHOICES = (("", "Все"),) + PAYMENT_CHECKBOX_CHOICES

# Значение "combined" осталось только в старых записях: миграции переводят
# его в "cash,card", но helper понимает его на случай не обновлённой БД.
LEGACY_PAYMENT_VALUES = {
    "combined": PAYMENT_ORDER,
    "cashless": (PaymentMethod.CARD.value,),
}


def split_payment(value):
    """Разобрать строку оплаты в каноническом порядке: cash, затем card."""
    raw = str(value or "").strip()
    if raw in LEGACY_PAYMENT_VALUES:
        return list(LEGACY_PAYMENT_VALUES[raw])
    values = {part.strip() for part in raw.split(",") if part.strip()}
    return [method for method in PAYMENT_ORDER if method in values]


def join_payment(values):
    """Собрать список способов оплаты в каноническую строку."""
    canonical = [method for method in PAYMENT_ORDER if method in set(values or [])]
    if not canonical:
        raise ValueError("Нужно выбрать хотя бы один способ оплаты")
    return ",".join(canonical)


def payment_labels(value):
    """Человекочитаемая подпись для одного или нескольких способов оплаты."""
    return PaymentMethod(join_payment(split_payment(value))).label


def payments_intersect(first, second):
    """Есть ли у двух записей хотя бы один общий способ оплаты."""
    return bool(set(split_payment(first)) & set(split_payment(second)))


class Unit(models.TextChoices):
    PIECE = "pcs", "шт"
    KILOGRAM = "kg", "кг"
    LITER = "l", "л"
    TON = "t", "т"
