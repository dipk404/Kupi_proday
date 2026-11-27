"""
core/templatetags/ui_tags.py

Единый словарь «состояние → цвет Bootstrap» для всего проекта.

Раньше цвета статусов были размазаны по шаблонам: словарь жил в
partials/status_badge.html, а ещё в шести местах те же статусы были
написаны руками. Из-за этого один и тот же статус выглядел по-разному,
а два статуса вообще не имели цвета и молча уезжали в чёрный.

Теперь цвет — это функция от значения состояния, а не от места в разметке.
Новое состояние добавляется одной строкой здесь.

Теги money/price_range/volume берут формат чисел из core.formatting:
таблица в шаблоне не должна собирать «80 руб.» сама, иначе список
расходится с архивом и карточкой.
"""

from django import template

from core import formatting

register = template.Library()

# Bootstrap 5.3: text-bg-* сами задают и цвет фона, и контрастный текст,
# поэтому отдельный text-dark больше не нужен.
STATUS_BADGE_CLASSES = {
    # объявления и запросы
    "moderation": "text-bg-warning",
    "published": "text-bg-success",
    "active": "text-bg-success",
    "rejected": "text-bg-danger",
    "archived": "text-bg-secondary",
    # сопоставления; confirmed/declined остаются только в старых данных
    "found": "text-bg-primary",
    "notified": "text-bg-info",
    "confirmed": "text-bg-secondary",
    "declined": "text-bg-secondary",
    # аккаунты
    "blocked": "text-bg-danger",
    "banned": "text-bg-warning",
    "inactive": "text-bg-secondary",
    # служебные пометки интерфейса
    "complaint": "text-bg-warning",
    "new": "text-bg-secondary",
    "current": "text-bg-success",
    "superuser": "text-bg-dark",
    # уведомления
    "unread": "text-bg-primary",
}

FALLBACK_BADGE_CLASS = "text-bg-secondary"

# Процент совпадения пары: из четырёх критериев (товар, объём, цена, оплата)
# шаг равен 25, поэтому границы берём с запасом: 75+ — уверенное совпадение,
# 50–74 — частичное (видно, что обсуждать), ниже 50 — почти несовпадение.
# Раньше было всего два состояния: 100% — зелёный, всё остальное — жёлтый.
# Для каждой границы два класса: для бейджа (text-bg-*) и для полосы (bg-*).
PERCENTAGE_CLASSES = (
    (75, "success"),
    (50, "warning"),
)
FALLBACK_PERCENTAGE_TONE = "danger"


@register.filter
def status_class(status):
    """Класс Bootstrap-бейджа для состояния."""
    if status is None:
        return FALLBACK_BADGE_CLASS
    return STATUS_BADGE_CLASSES.get(str(status), FALLBACK_BADGE_CLASS)


@register.filter
def match_status_display(match):
    """Старые статусы сделки показываются нейтрально, без действий."""
    status = getattr(match, "status", match)
    if status in {"confirmed", "declined"}:
        return "Архивная пара"
    display = getattr(match, "get_status_display", None)
    if display is not None:
        return display()
    return str(status or "")


@register.filter
def percentage_tone(value):
    """Цвет Bootstrap (success/warning/danger) для процента совпадения."""
    try:
        percent = float(value)
    except (TypeError, ValueError):
        return FALLBACK_PERCENTAGE_TONE
    for threshold, tone in PERCENTAGE_CLASSES:
        if percent >= threshold:
            return tone
    return FALLBACK_PERCENTAGE_TONE


@register.filter
def percentage_class(value):
    """Класс Bootstrap-бейджа для процента совпадения."""
    return f"text-bg-{percentage_tone(value)}"


@register.simple_tag
def money(value):
    """«80 руб.» — та же сумма, что в архиве, избранном и на карточке."""
    return formatting.money(value)


@register.simple_tag
def price_range(minimum, maximum):
    """«70–90 руб.» — диапазон приемлемой цены запроса."""
    return formatting.price_range(minimum, maximum)


@register.simple_tag
def volume(value, unit_label=None):
    """«500 кг» — локализованный объём без незначащих нулей."""
    return formatting.volume(value, unit_label)


@register.simple_tag
def day(value):
    """«07.03.2026» — дата размещения в карточке объекта."""
    return formatting.day(value)
