"""
core/units.py

Перевод объёмов и цен между единицами измерения (см. ТЗ ЛР2-3 и модуль
`core/choices.py`, где определён перечень Unit).

Правила:
    - базовая (расчётная) единица для массы — кг;
    - конвертируются только кг и т (1 т = 1000 кг);
    - л и шт сопоставимы только с самими собой: любая другая пара
      (кг↔л, шт↔кг, л↔шт и т.д.) считается несопоставимой;
    - все вычисления — только в Decimal, без float;
    - округление выполняется только при выводе, сравнения не округляются.
"""

from decimal import Decimal

from .choices import Unit

BASE_UNIT = Unit.KILOGRAM

# Во сколько раз единица больше базовой (кг). Единицы, которых здесь нет,
# конвертировать нельзя.
_FACTORS_TO_BASE = {
    Unit.KILOGRAM: Decimal(1),
    Unit.TON: Decimal(1000),
}


def are_compatible(unit_a, unit_b) -> bool:
    """Сопоставимы ли единицы: одинаковые — да; кг и т — да; иначе нет."""
    if unit_a == unit_b:
        return True
    return unit_a in _FACTORS_TO_BASE and unit_b in _FACTORS_TO_BASE


def convert_volume(value, from_unit, to_unit) -> Decimal:
    """Перевести объём между единицами массы; бросает ValueError иначе."""
    if not are_compatible(from_unit, to_unit):
        raise ValueError(
            f"Невозможно перевести объём из «{from_unit}» в «{to_unit}»: "
            "единицы не сопоставимы."
        )
    value = Decimal(value)
    if from_unit == to_unit:
        return value
    return value * _FACTORS_TO_BASE[from_unit] / _FACTORS_TO_BASE[to_unit]


def convert_price(price, from_unit, to_unit) -> Decimal:
    """
    Перевести цену за единицу между единицами массы.

    Цена обратно пропорциональна объёму: цена за 1 т = цена за 1 кг × 1000.
    Бросает ValueError для несопоставимых единиц.
    """
    if not are_compatible(from_unit, to_unit):
        raise ValueError(
            f"Невозможно перевести цену из «{from_unit}» в «{to_unit}»: "
            "единицы не сопоставимы."
        )
    price = Decimal(price)
    if from_unit == to_unit:
        return price
    return price * _FACTORS_TO_BASE[to_unit] / _FACTORS_TO_BASE[from_unit]


def to_base(volume, unit) -> Decimal | None:
    """Объём в базовой единице (кг) либо None для несопоставимых единиц."""
    if unit not in _FACTORS_TO_BASE:
        return None
    return convert_volume(volume, unit, BASE_UNIT)


def format_volume(value, digits=3) -> str:
    """Человекочитаемый объём: округление только здесь, для вывода."""
    text = f"{Decimal(value):.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def format_price(value, digits=2) -> str:
    """Человекочитаемая цена: округление только здесь, для вывода."""
    return f"{Decimal(value):.{digits}f}"