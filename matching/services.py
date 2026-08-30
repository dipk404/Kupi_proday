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

from .models import Match

# Минимальный процент совпадения, при котором пара считается найденной
# и показывается пользователю (совпадение по товару обязательно + хотя
# бы ещё один критерий из трёх: цена, объём, форма оплаты).
MATCH_THRESHOLD = 50


def _product_names_match(name_a: str, name_b: str) -> bool:
    a, b = name_a.strip().lower(), name_b.strip().lower()
    return bool(a) and bool(b) and (a in b or b in a)


def compare(ad: Ad, request: BuyRequest):
    """
    Сравнивает объявление и запрос по 4 критериям (товар, цена, объём,
    форма оплаты). Возвращает (процент_совпадения, mismatches).
    """
    criteria_total = 4
    matched = 0
    mismatches = {}

    if _product_names_match(ad.product_name, request.product_name):
        matched += 1
    else:
        mismatches["product_name"] = {
            "buyer": request.product_name, "seller": ad.product_name,
        }

    if request.price_min <= ad.price <= request.price_max:
        matched += 1
    else:
        mismatches["price"] = {
            "buyer": f"{request.price_min}–{request.price_max} руб.",
            "seller": f"{ad.price} руб.",
        }

    if ad.unit == request.unit and ad.volume >= request.volume:
        matched += 1
    else:
        mismatches["volume"] = {
            "buyer": f"{request.volume} {request.get_unit_display()}",
            "seller": f"{ad.volume} {ad.get_unit_display()}",
        }

    if ad.payment_method == request.payment_method:
        matched += 1
    else:
        mismatches["payment_method"] = {
            "buyer": request.get_payment_method_display(),
            "seller": ad.get_payment_method_display(),
        }

    percentage = round(matched / criteria_total * 100)
    return percentage, mismatches


def _notify_match(match: Match):
    from notifications.models import Notification, NotificationType

    Notification.objects.create(
        user=match.ad.seller,
        match=match,
        notif_type=NotificationType.MATCH_FOUND,
        text=(
            f"Найдено совпадение: ваше объявление «{match.ad.product_name}» "
            f"подходит под запрос покупателя ({match.match_percentage:.0f}%)."
        ),
    )
    Notification.objects.create(
        user=match.request.buyer,
        match=match,
        notif_type=NotificationType.MATCH_FOUND,
        text=(
            f"Найдено совпадение: объявление «{match.ad.product_name}» "
            f"подходит под ваш запрос ({match.match_percentage:.0f}%)."
        ),
    )


def _save_match(ad: Ad, request: BuyRequest):
    percentage, mismatches = compare(ad, request)
    if percentage < MATCH_THRESHOLD:
        return None

    match, created = Match.objects.get_or_create(
        ad=ad, request=request,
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
    candidates = BuyRequest.objects.filter(status=RequestStatus.ACTIVE)
    results = []
    for request in candidates:
        if not _product_names_match(ad.product_name, request.product_name):
            continue
        match = _save_match(ad, request)
        if match:
            results.append(match)
    return results


def find_matches_for_request(request: BuyRequest):
    """Найти совпадения для только что активированного запроса."""
    candidates = Ad.objects.filter(status=AdStatus.PUBLISHED)
    results = []
    for ad in candidates:
        if not _product_names_match(ad.product_name, request.product_name):
            continue
        match = _save_match(ad, request)
        if match:
            results.append(match)
    return results
