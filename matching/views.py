"""
matching/views.py

MatchListView    — «Мои совпадения»: список пар, где текущий пользователь
                    является продавцом объявления или покупателем запроса.
MatchDetailView   — Экран 4 (LABA_21.html): «Результаты сопоставления»
                    с таблицей параметров и явными [✓]/[!] по каждому.
confirm_match_view / decline_match_view
                  — кнопка «Подтвердить сделку» / отказ от сделки
                    (диаграмма состояний ЛР15: Пара -> Сделка -> В архиве).
                    Сделка может быть частичной: объём рассчитывается как
                    минимум из остатков, остатки объявления и запроса
                    уменьшаются, объявление/запрос архивируются только когда
                    они исчерпаны (см. _settle_volumes).
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.views.generic import ListView

from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.choices import Unit
from core.units import (
    BASE_UNIT,
    are_compatible,
    convert_price,
    convert_volume,
    format_price,
    format_volume,
    to_base,
)
from core.views import PageSizeMixin
from deals.models import Deal
from notifications.models import Notification, NotificationType

from .models import Match, MatchStatus
from .services import (
    close_open_matches,
    find_matches_for_ad,
    find_matches_for_request,
)


class MatchListView(LoginRequiredMixin, PageSizeMixin, ListView):
    model = Match
    template_name = "matching/match_list.html"
    context_object_name = "matches"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["page_size"] = self.get_page_size()
        return ctx

    def get_queryset(self):
        user = self.request.user
        return Match.objects.filter(Q(ad__seller=user) | Q(request__buyer=user)).select_related(
            "ad__seller", "request__buyer"
        )


def _user_has_match_access(user, match):
    return user.is_superuser or match.ad.seller_id == user.id or match.request.buyer_id == user.id


def _conversion_context(ad, buy_request):
    """
    Приведённые значения для Экрана 4, когда единицы объявления и запроса
    различаются (например, кг против т). Для несопоставимых единиц перевода
    нет — тогда числовые значения не сравниваются вовсе.
    """
    if ad.unit == buy_request.unit or not are_compatible(ad.unit, buy_request.unit):
        return {}
    return {
        "ad_volume_base": format_volume(to_base(ad.volume, ad.unit)),
        "base_unit": Unit(BASE_UNIT).label,
        "ad_price_in_request_unit": format_price(
            convert_price(ad.price, ad.unit, buy_request.unit)
        ),
    }


def match_owner_required(view_func):
    """Декоратор: пускает только автора совпадения (продавца или покупателя)."""

    @wraps(view_func)
    @login_required
    def wrapper(request, pk, *args, **kwargs):
        match = get_object_or_404(
            Match.objects.select_related("ad__seller", "request__buyer"),
            pk=pk,
        )
        if not _user_has_match_access(request.user, match):
            messages.error(request, "У вас нет доступа к этому сопоставлению.")
            return redirect("matching:list")
        return view_func(request, pk, *args, match=match, **kwargs)

    return wrapper


def _comparison_rows(match, converted):
    """
    Строки сравнения «параметр ↔ покупатель ↔ продавец» для Экрана 4.

    Раньше эта таблица была собрана в шаблоне четырьмя почти одинаковыми
    блоками {% if %}/{% else %} (около 65 строк разметки), где логика
    показа и тексты живут вперемешку. Здесь каждая строка получает
    одинаковый вид, а шаблон только рисует список.

    Поля строки:
        name        — ключ критерия в Match.mismatches;
        label       — название параметра для левой колонки;
        buyer       — значение покупателя (запрос);
        seller      — значение продавца (объявление);
        note        — пояснение: пересчёт единиц или причина расхождения;
        matched     — совпадают ли значения по этому критерию.
    """
    ad, request_ = match.ad, match.request
    mismatches = match.mismatches or {}

    def row(name, label, buyer, seller, note=""):
        mismatch = mismatches.get(name) or {}
        return {
            "name": name,
            "label": label,
            "buyer": buyer,
            "seller": seller,
            "note": note or mismatch.get("note", ""),
            "matched": name not in mismatches,
        }

    volume_row = row(
        "volume",
        "Объём",
        f"{request_.volume} {request_.get_unit_display()}",
        f"{ad.volume} {ad.get_unit_display()}",
    )
    if converted:
        volume_row["note"] = (
            f"пересчитано: {ad.volume} {ad.get_unit_display()} = "
            f"{converted['ad_volume_base']} {converted['base_unit']}"
        )

    price_row = row(
        "price",
        "Цена, руб.",
        f"{request_.price_min}–{request_.price_max}",
        f"{ad.price} за {ad.get_unit_display()}",
    )
    price_mismatch = mismatches.get("price") or {}
    if price_mismatch.get("converted_seller"):
        price_row["note"] = f"в единицах покупателя: {price_mismatch['converted_seller']}"
    elif converted:
        price_row["note"] = (
            f"в единицах покупателя: {converted['ad_price_in_request_unit']} руб."
            f"/{request_.get_unit_display()}"
        )

    return [
        row(
            "product_name",
            "Наименование товара",
            request_.product_name,
            ad.product_name,
        ),
        volume_row,
        price_row,
        row(
            "payment_method",
            "Форма оплаты",
            request_.get_payment_method_display(),
            ad.get_payment_method_display(),
        ),
    ]


@match_owner_required
def match_detail_view(request, pk, match):
    show_contact = request.GET.get("show_contact") == "1"
    actor_side = "seller" if request.user.id == match.ad.seller_id else "buyer"
    other_side = "buyer" if actor_side == "seller" else "seller"
    converted = _conversion_context(match.ad, match.request)
    rows = _comparison_rows(match, converted)
    return render(
        request,
        "matching/match_detail.html",
        {
            "match": match,
            "show_contact": show_contact,
            "actor_side_confirmed": getattr(match, f"{actor_side}_confirmed"),
            "other_side_confirmed": getattr(match, f"{other_side}_confirmed"),
            "converted": converted,
            "rows": rows,
            "matched_count": sum(1 for row in rows if row["matched"]),
        },
    )


def _settle_volumes(ad, buy_request):
    """
    Частичная сделка: объём сделки считается в единицах объявления, остатки
    уменьшаются по правилам ТЗ.

    Возвращает (объём сделки, остаток объявления, остаток запроса) — все
    в единицах объявления. Остаток запроса дополнительно переводится обратно
    в его собственные единицы.
    """
    request_volume_in_ad_units = convert_volume(buy_request.volume, buy_request.unit, ad.unit)
    deal_volume = min(ad.volume, request_volume_in_ad_units)
    return deal_volume, ad.volume - deal_volume, request_volume_in_ad_units - deal_volume


@match_owner_required
@require_POST
def confirm_match_view(request, pk, match):
    if match.status not in (MatchStatus.FOUND, MatchStatus.NOTIFIED):
        messages.info(request, "Сделка уже обработана.")
        return redirect("matching:detail", pk=match.pk)
    if match.ad.status != AdStatus.PUBLISHED or match.request.status != RequestStatus.ACTIVE:
        messages.warning(request, "Объявление или запрос уже не в активном статусе.")
        return redirect("matching:detail", pk=match.pk)

    acting_user = request.user
    other_user = match.request.buyer if acting_user.id == match.ad.seller_id else match.ad.seller

    with transaction.atomic():
        # Блокируем пару, объявление и запрос, чтобы две стороны не подтвердили
        # «параллельно» и чтобы остатки volumes считались по актуальным данным.
        locked = Match.objects.select_for_update().get(pk=match.pk)
        if locked.status not in (MatchStatus.FOUND, MatchStatus.NOTIFIED):
            messages.info(request, "Сделка уже обработана.")
            return redirect("matching:detail", pk=match.pk)
        ad = Ad.objects.select_for_update().get(pk=locked.ad_id)
        buy_request = BuyRequest.objects.select_for_update().get(pk=locked.request_id)
        locked.ad, locked.request = ad, buy_request

        if (acting_user.id == ad.seller_id and locked.seller_confirmed) or (
            acting_user.id == buy_request.buyer_id and locked.buyer_confirmed
        ):
            messages.info(request, "Ваше согласие уже зафиксировано.")
            return redirect("matching:detail", pk=match.pk)
        if ad.volume <= 0 or buy_request.volume <= 0:
            messages.warning(request, "Объём объявления или запроса исчерпан.")
            return redirect("matching:detail", pk=match.pk)
        locked.confirm(actor_id=acting_user.id)

        if locked.status == MatchStatus.CONFIRMED:
            deal_volume, ad_left, request_left = _settle_volumes(ad, buy_request)
            deal, _created = Deal.objects.get_or_create(
                match=locked,
                defaults={
                    "amount": ad.price * deal_volume,
                    "volume": deal_volume,
                    "unit": ad.unit,
                },
            )

            if ad_left > 0:
                ad.volume = ad_left
                ad.save(update_fields=["volume", "updated_at"])
                ad_left_text = f"в объявлении осталось {ad_left} {ad.get_unit_display()}"
            else:
                ad.archive()
                ad_left_text = "объявление исчерпано и перенесено в архив"

            if request_left > 0:
                # Запрос не покрыт целиком: уменьшаем требуемый объём в его
                # собственных единицах и оставляем активным.
                buy_request.volume = convert_volume(request_left, ad.unit, buy_request.unit)
                buy_request.save(update_fields=["volume", "updated_at"])
                request_left_text = (
                    f"по запросу осталось требовать "
                    f"{buy_request.volume} {buy_request.get_unit_display()}"
                )
            else:
                buy_request.archive()
                request_left_text = "запрос закрыт полностью"

            from accounts.models import BuyerProfile, SellerProfile

            SellerProfile.objects.filter(user=ad.seller).update(deals_count=F("deals_count") + 1)
            BuyerProfile.objects.filter(user=buy_request.buyer).update(
                requests_count=F("requests_count") + 1
            )

            Notification.objects.create(
                user=other_user,
                match=locked,
                notif_type=NotificationType.DEAL_CONFIRMED,
                text=(
                    f"Сделка подтверждена: {deal.volume} {deal.get_unit_display()} "
                    f"на {deal.amount} руб. {ad_left_text}, {request_left_text}."
                ),
            )
            messages.success(
                request,
                f"Сделка подтверждена: {deal.volume} {deal.get_unit_display()} "
                f"на {deal.amount} руб. {ad_left_text}, {request_left_text}.",
            )

            # Остатки изменились — пересчитываем проценты в остальных открытых
            # парах этих объектов и закрываем пары с нулевым объёмом.
            if ad.status == AdStatus.PUBLISHED:
                find_matches_for_ad(ad)
            if buy_request.status == RequestStatus.ACTIVE:
                find_matches_for_request(buy_request)
            close_open_matches(ad=ad, request=buy_request)
        else:
            Notification.objects.create(
                user=other_user,
                match=locked,
                notif_type=NotificationType.DEAL_CONFIRMED,
                text=(
                    "Рада сделки подтверждена второй стороной. "
                    "Подтвердите сделку, чтобы зафиксировать объём."
                ),
            )
            messages.info(
                request,
                "Ваше согласие зафиксировано. "
                "Сделка завершится после подтверждения второй стороны.",
            )
    return redirect("matching:detail", pk=match.pk)


@match_owner_required
@require_POST
def decline_match_view(request, pk, match):
    if match.status == MatchStatus.CONFIRMED:
        messages.warning(request, "Отменить уже подтверждённую сделку нельзя.")
    else:
        match.decline()
        messages.info(request, "Сделка отклонена.")
    return redirect("matching:list")
