"""
matching/services.py

Реализация класса «СистемаСопоставления» из диаграммы классов (ЛР16)
и сценария «автоматическое сопоставление (наименование товара, цена,
объём)» из ТЗ (ЛР2-3): при публикации объявления или активации запроса
система автоматически ищет подходящие пары среди активных объявлений/
запросов, сохраняет результат (Match) и явно фиксирует как совпадения,
так и расхождения по каждому параметру — это то, что показывается на
Экране 4 (LABA_21.html) со значками [✓] / [!].

Правила отбора кандидатов:
    1. предварительное сужение выборки средствами БД (категория либо
       значимые токены названия) — полный перебор всех активных записей
       не делается;
    2. нечёткое сравнение названий через rapidfuzz (token_set_ratio) с
       учётом нормализации (регистр, «ё», знаки препинания);
    3. категории, если они заданы у обеих сторон, должны совпадать;
       если категория не задана хотя бы у одной стороны, проверка
       категории пропускается;
    4. объём и цена сравниваются после перевода в сопоставимые единицы
       (см. core/units.py): кг и т взаимно конвертируемы, л и шт — нет.
"""

import logging
import re
from decimal import ROUND_HALF_UP, Decimal
from functools import reduce
from operator import or_

from django.db.models import Q
from rapidfuzz import fuzz

from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.units import are_compatible, convert_price, convert_volume

from .models import Match, MatchStatus

logger = logging.getLogger("matching")

# Минимальный процент совпадения, при котором пара считается найденной
# и показывается пользователю (совпадение по товару обязательно + хотя
# бы ещё один критерий из трёх: цена, объём, форма оплаты).
MATCH_THRESHOLD = 50

# Порог нечёткого совпадения названий (rapidfuzz token_set_ratio, 0–100).
FUZZY_THRESHOLD = 80

# Минимальная длина названия товара, при котором оно вообще участвует
# в сопоставлении.
MIN_NAME_LENGTH = 3

# Длина префикса для предварительного сужения выборки в БД.
PREFIX_LENGTH = 4

# Максимум кандидатов, обрабатываемых за один проход.
CANDIDATE_LIMIT = 500

_OYO_TRANSLATION = str.maketrans({"ё": "е", "Ё": "Е"})
_NON_WORD = re.compile(r"[^\w\s]", flags=re.UNICODE)
_SPACES = re.compile(r"\s+", flags=re.UNICODE)


def _normalize_product(name: str) -> str:
    """Регистр, «ё» -> «е», знаки препинания заменяются пробелами."""
    lowered = name.lower().strip().translate(_OYO_TRANSLATION)
    return _SPACES.sub(" ", _NON_WORD.sub(" ", lowered)).strip()


def _product_tokens(name: str) -> set:
    """Токены названия товара длиной >= MIN_NAME_LENGTH символов."""
    return {token for token in _normalize_product(name).split() if len(token) >= MIN_NAME_LENGTH}


def _product_names_match(name_a: str, name_b: str, category_a=None, category_b=None) -> bool:
    """
    Нечёткое сравнение названий товара.

    Категории учитываются, только если заданы у обеих сторон и различаются;
    иерархия категорий (родитель/потомок) не учитывается.
    """
    if category_a is not None and category_b is not None:
        if category_a.pk != category_b.pk:
            return False
    a, b = _normalize_product(name_a), _normalize_product(name_b)
    if len(a) < MIN_NAME_LENGTH or len(b) < MIN_NAME_LENGTH:
        return False
    return fuzz.token_set_ratio(a, b) >= FUZZY_THRESHOLD


def _prefilter_queryset(qs, product_name: str, category):
    """
    Сужает выборку кандидатов средствами БД.

    Категория — точное равенство. Без категории берём все значимые токены
    названия и объединяем их через OR: длинный токен (>= 5 символов)
    сравнивается по первым PREFIX_LENGTH символам, короткий — целиком.
    Префильтр ничего не решает — окончательное решение принимает rapidfuzz.
    """
    if category is not None:
        return qs.filter(category=category)
    tokens = _product_tokens(product_name)
    if not tokens:
        return qs.none()
    parts = [
        Q(
            product_name__icontains=token[:PREFIX_LENGTH]
            if len(token) >= PREFIX_LENGTH + 1
            else token
        )
        for token in tokens
    ]
    return qs.filter(reduce(or_, parts))


def _volume_text(value, unit_label: str) -> str:
    return f"{value} {unit_label}"


def compare(ad: Ad, buy_request: BuyRequest):
    """
    Сравнивает объявление и запрос по критериям (товар, цена, объём,
    форма оплаты). Возвращает (процент_совпадения, mismatches).

    Цена и объём сравниваются в единицах покупателя: если единицы
    сопоставимы (кг/т либо одинаковые), выполняется перевод, иначе оба
    критерия считаются расхождением с пометкой «разные единицы измерения».
    """
    matched = 0
    mismatches = {}
    criteria_count = 4

    if _product_names_match(
        ad.product_name,
        buy_request.product_name,
        category_a=ad.category,
        category_b=buy_request.category,
    ):
        matched += 1
    else:
        mismatches["product_name"] = {
            "buyer": buy_request.product_name,
            "seller": ad.product_name,
        }

    if are_compatible(ad.unit, buy_request.unit):
        # Объём запроса переводим в единицы объявления, иначе «0.4 т» и
        # «500 кг» сравнивались бы как 0.4 >= 500.
        request_volume_in_ad_units = convert_volume(buy_request.volume, buy_request.unit, ad.unit)
        if ad.volume >= request_volume_in_ad_units:
            matched += 1
        else:
            mismatches["volume"] = {
                "buyer": _volume_text(buy_request.volume, buy_request.get_unit_display()),
                "seller": _volume_text(ad.volume, ad.get_unit_display()),
            }

        # Цена объявления переводится в единицу запроса (цена обратно
        # пропорциональна объёму: за 1 т = за 1 кг × 1000).
        ad_price = convert_price(ad.price, ad.unit, buy_request.unit)
        if buy_request.price_min <= ad_price <= buy_request.price_max:
            matched += 1
        else:
            mismatches["price"] = {
                "buyer": f"{buy_request.price_min}–{buy_request.price_max} руб.",
                "seller": f"{ad.price} руб.",
                "converted_seller": f"{ad_price} руб.",
            }
    else:
        mismatches["volume"] = {
            "buyer": _volume_text(buy_request.volume, buy_request.get_unit_display()),
            "seller": _volume_text(ad.volume, ad.get_unit_display()),
            "note": "разные единицы измерения",
        }
        mismatches["price"] = {
            "buyer": f"{buy_request.price_min}–{buy_request.price_max} руб.",
            "seller": f"{ad.price} руб.",
            "note": "разные единицы измерения",
        }

    if ad.payment_method == buy_request.payment_method:
        matched += 1
    else:
        mismatches["payment_method"] = {
            "buyer": buy_request.get_payment_method_display(),
            "seller": ad.get_payment_method_display(),
        }

    percentage = int(
        (Decimal(matched) * 100 / Decimal(criteria_count)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
    return percentage, mismatches


def _notify_match(match: Match):
    from notifications.models import Notification, NotificationType

    Notification.objects.bulk_create(
        [
            Notification(
                user=match.ad.seller,
                match=match,
                notif_type=NotificationType.MATCH_FOUND,
                text=(
                    f"Найдено совпадение: ваше объявление «{match.ad.product_name}» "
                    f"подходит под запрос покупателя ({match.match_percentage:.0f}%)."
                ),
            ),
            Notification(
                user=match.request.buyer,
                match=match,
                notif_type=NotificationType.MATCH_FOUND,
                text=(
                    f"Найдено совпадение: объявление «{match.ad.product_name}» "
                    f"подходит под ваш запрос ({match.match_percentage:.0f}%)."
                ),
            ),
        ]
    )
    match.status = MatchStatus.NOTIFIED
    match.save(update_fields=["status"])


def _save_match(ad: Ad, buy_request: BuyRequest):
    # Не создаём пару «сам с собой» (свой же запрос/объявление).
    if ad.seller_id == buy_request.buyer_id:
        return None
    if ad.volume <= 0 or buy_request.volume <= 0:
        return None
    if not _product_names_match(
        ad.product_name,
        buy_request.product_name,
        category_a=ad.category,
        category_b=buy_request.category,
    ):
        return None
    percentage, mismatches = compare(ad, buy_request)
    if percentage < MATCH_THRESHOLD:
        return None

    match, created = Match.objects.get_or_create(
        ad=ad,
        request=buy_request,
        defaults={"match_percentage": percentage, "mismatches": mismatches},
    )
    if not created:
        match.match_percentage = percentage
        match.mismatches = mismatches
        match.save(update_fields=["match_percentage", "mismatches"])
    else:
        _notify_match(match)
    return match


def _candidates(qs, product_name, category, label):
    """Ограничивает выборку CANDIDATE_LIMIT и сообщает в лог, если он взят."""
    qs = qs.order_by("-created_at")[:CANDIDATE_LIMIT]
    items = list(qs)
    if len(items) >= CANDIDATE_LIMIT:
        logger.warning(
            "Достигнут лимит кандидатов (%s) при подборе пары к «%s» "
            "(%s); часть активных записей не рассмотрена.",
            CANDIDATE_LIMIT,
            product_name,
            label,
        )
    return items


def find_matches_for_ad(ad: Ad):
    """Найти совпадения для только что опубликованного объявления."""
    ad = Ad.objects.select_related("seller", "category").get(pk=ad.pk)
    candidates = _candidates(
        _prefilter_queryset(
            BuyRequest.objects.filter(status=RequestStatus.ACTIVE),
            ad.product_name,
            ad.category,
        ).select_related("buyer"),
        ad.product_name,
        ad.category,
        f"объявление #{ad.pk}",
    )
    results = []
    for req in candidates:
        match = _save_match(ad, req)
        if match:
            results.append(match)
    return results


def find_matches_for_request(buy_request: BuyRequest):
    """Найти совпадения для только что активированного запроса."""
    buy_request = BuyRequest.objects.select_related("buyer", "category").get(pk=buy_request.pk)
    candidates = _candidates(
        _prefilter_queryset(
            Ad.objects.filter(status=AdStatus.PUBLISHED),
            buy_request.product_name,
            buy_request.category,
        ).select_related("seller"),
        buy_request.product_name,
        buy_request.category,
        f"запрос #{buy_request.pk}",
    )
    results = []
    for ad in candidates:
        match = _save_match(ad, buy_request)
        if match:
            results.append(match)
    return results


def close_open_matches(*, ad=None, request=None):
    """
    Закрывает открытые пары (FOUND/NOTIFIED) по объявлению или запросу.

    Используется после частичной сделки: закрываются пары, у которых объём
    стал нулевым, а также пары, у которых объявление или запрос больше не
    активны (исчерпаны и перенесены в архив). Подтверждённые (CONFIRMED)
    и отклонённые пары не трогаются.
    """
    qs = Match.objects.filter(status__in=[MatchStatus.FOUND, MatchStatus.NOTIFIED])
    scope = Q()
    if ad is not None:
        scope |= Q(ad=ad)
    if request is not None:
        scope |= Q(request=request)
    if not scope:
        return 0
    closed = 0
    for match in qs.filter(scope).select_related("ad", "request"):
        exhausted = (
            match.ad.volume <= 0
            or match.request.volume <= 0
            or match.ad.status != AdStatus.PUBLISHED
            or match.request.status != RequestStatus.ACTIVE
        )
        if exhausted:
            match.decline()
            closed += 1
    if closed:
        logger.info("Закрыто неактуальных пар после сделки: %s", closed)
    return closed
