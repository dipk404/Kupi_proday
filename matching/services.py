"""
matching/services.py

Реализация класса «СистемаСопоставления» из диаграммы классов (ЛР16)
и сценария «автоматическое сопоставление (наименование товара, цена,
объём)» из ТЗ (ЛР2-3): при публикации объявления или активации запроса
система автоматически ищет подходящие пары среди активных объявлений/
запросов, сохраняет результат (Match) и явно фиксирует как совпадения,
так и расхождения по каждому параметру — это то, что показывается на
Экране 4 (LABA_21.html) со значками [✓] / [!].

Правило отбора кандидатов: сначала — совпадение по названию товара
(без этого пара вообще не рассматривается, иначе система предлагала бы
случайные несвязанные товары), затем проверяются цена, объём и форма
оплаты — по каждому из них фиксируется явный результат.
"""

from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus

from .models import Match, MatchStatus

# Минимальный процент совпадения, при котором пара считается найденной
# и показывается пользователю (совпадение по товару обязательно + хотя
# бы ещё один критерий из трёх: цена, объём, форма оплаты).
MATCH_THRESHOLD = 50

_OYO_TRANSLATION = str.maketrans({"ё": "е", "Ё": "Е"})


def _normalize_product(name: str) -> str:
    return name.lower().strip().translate(_OYO_TRANSLATION)


def _product_tokens(name: str) -> set:
    """Токены названия товара длиной >= 3 символа."""
    return {
        token for token in _normalize_product(name).split() if len(token) >= 3
    }


def _product_names_match(name_a: str, name_b: str) -> bool:
    a, b = _normalize_product(name_a), _normalize_product(name_b)
    if not a or not b:
        return False
    # Точное совпадение или вхождение подстроки.
    if a in b or b in a:
        return True
    # Иначе — совпадение по общим токенам (хотя бы один со значимой длиной).
    tokens_a, tokens_b = _product_tokens(name_a), _product_tokens(name_b)
    return bool(tokens_a) and bool(tokens_b) and bool(tokens_a & tokens_b)


def compare(ad: Ad, buy_request: BuyRequest):
    """
    Сравнивает объявление и запрос по критериям (товар, цена, объём,
    форма оплаты). Возвращает (процент_совпадения, mismatches).
    """
    matched = 0
    mismatches = {}
    criteria_count = 0

    criteria_count += 1
    if _product_names_match(ad.product_name, buy_request.product_name):
        matched += 1
    else:
        mismatches["product_name"] = {
            "buyer": buy_request.product_name, "seller": ad.product_name,
        }

    criteria_count += 1
    if buy_request.price_min <= ad.price <= buy_request.price_max:
        matched += 1
    else:
        mismatches["price"] = {
            "buyer": f"{buy_request.price_min}–{buy_request.price_max} руб.",
            "seller": f"{ad.price} руб.",
        }

    criteria_count += 1
    if ad.unit == buy_request.unit and ad.volume >= buy_request.volume:
        matched += 1
    else:
        mismatches["volume"] = {
            "buyer": f"{buy_request.volume} {buy_request.get_unit_display()}",
            "seller": f"{ad.volume} {ad.get_unit_display()}",
        }

    criteria_count += 1
    if ad.payment_method == buy_request.payment_method:
        matched += 1
    else:
        mismatches["payment_method"] = {
            "buyer": buy_request.get_payment_method_display(),
            "seller": ad.get_payment_method_display(),
        }

    return round(matched / criteria_count * 100), mismatches


def _notify_match(match: Match):
    from notifications.models import Notification, NotificationType
    Notification.objects.bulk_create([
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
    ])
    match.status = MatchStatus.NOTIFIED
    match.save(update_fields=["status"])


def _save_match(ad: Ad, buy_request: BuyRequest):
    # Не создаём пару «сам с собой» (свой же запрос/объявление).
    if ad.seller_id == buy_request.buyer_id:
        return None
    if not _product_names_match(ad.product_name, buy_request.product_name):
        return None
    percentage, mismatches = compare(ad, buy_request)
    if percentage < MATCH_THRESHOLD:
        return None

    match, created = Match.objects.get_or_create(
        ad=ad, request=buy_request,
        defaults={"match_percentage": percentage, "mismatches": mismatches},
    )
    if not created:
        match.match_percentage = percentage
        match.mismatches = mismatches
        match.save(update_fields=["match_percentage", "mismatches"])
    else:
        _notify_match(match)
    return match


def find_matches_for_ad(ad: Ad):
    """Найти совпадения для только что опубликованного объявления."""
    ad = Ad.objects.select_related("seller").get(pk=ad.pk)
    results = []
    for req in BuyRequest.objects.filter(
        status=RequestStatus.ACTIVE
    ).select_related("buyer"):
        match = _save_match(ad, req)
        if match:
            results.append(match)
    return results


def find_matches_for_request(buy_request: BuyRequest):
    """Найти совпадения для только что активированного запроса."""
    buy_request = BuyRequest.objects.select_related("buyer").get(pk=buy_request.pk)
    results = []
    for ad in Ad.objects.filter(
        status=AdStatus.PUBLISHED
    ).select_related("seller"):
        match = _save_match(ad, buy_request)
        if match:
            results.append(match)
    return results
