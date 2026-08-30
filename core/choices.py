"""
Общие перечисления, используемые в нескольких приложениях (ads, buyrequests),
чтобы избежать дублирования и рассогласования списков значений.

Значения взяты из ТЗ (ЛР2-3) и вайрфреймов (ЛР21 / LABA_21.html).
"""

from django.db import models


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Наличные"
    CASHLESS = "cashless", "Безнал"
    CARD = "card", "Карта"
    COMBINED = "combined", "Комбинированная"


class Unit(models.TextChoices):
    PIECE = "pcs", "шт"
    KILOGRAM = "kg", "кг"
    LITER = "l", "л"
    TON = "t", "т"
