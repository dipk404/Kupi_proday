"""
matching/views.py

MatchListView    — «Мои совпадения»: список пар, где текущий пользователь
                     является продавцом объявления или покупателем запроса.
                     Кнопка «Совпадений: N» добавляет ?ad=<id> или
                     ?request=<id> и сужает список до одной записи.
MatchDetailView   — Экран 4 (LABA_21.html): «Результаты сопоставления»
                     с таблицей параметров и явными [✓]/[!] по каждому
                     и кнопкой «Показать контакт».

Сервис только находит совпадения и показывает контакты. Подтверждение
сделок, изменение остатков и архивация после сделки убраны; старые строки
Deal и статусы confirmed/declined остаются в базе для совместимости.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import ListView

from core.choices import Unit
from core.formatting import money, price_range, volume
from core.units import (
    BASE_UNIT,
    are_compatible,
    convert_price,
    to_base,
)
from core.views import PageSizeMixin

from .models import Match


class MatchListView(LoginRequiredMixin, PageSizeMixin, ListView):
    model = Match
    template_name = "matching/match_list.html"
    context_object_name = "matches"

    @staticmethod
    def _positive_id(value):
        """Целый положительный id из GET или None для мусора/отсутствия."""
        try:
            value = int(value)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def get_queryset(self):
        user = self.request.user
        qs = Match.objects.filter(Q(ad__seller=user) | Q(request__buyer=user)).select_related(
            "ad__seller", "request__buyer"
        )
        self.filter_object = None
        ad_id = self._positive_id(self.request.GET.get("ad"))
        if ad_id is not None:
            # Чужой id не даёт даже пустого списка: фильтр просто игнорируется,
            # поэтому старые ссылки остаются безопасными.
            ad = user.ads.filter(pk=ad_id).first()
            if ad is not None:
                self.filter_object = ad
                return qs.filter(ad=ad)
        request_id = self._positive_id(self.request.GET.get("request"))
        if request_id is not None:
            buy_request = user.buy_requests.filter(pk=request_id).first()
            if buy_request is not None:
                self.filter_object = buy_request
                return qs.filter(request=buy_request)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        filter_object = getattr(self, "filter_object", None)
        if filter_object is not None:
            ctx["heading_text"] = f"Совпадения: {filter_object.product_name}"
        return ctx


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
        "ad_volume_base": volume(to_base(ad.volume, ad.unit), ""),
        "base_unit": Unit(BASE_UNIT).label,
        "ad_price_in_request_unit": money(convert_price(ad.price, ad.unit, buy_request.unit)),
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
        volume(request_.volume, request_.get_unit_display()),
        volume(ad.volume, ad.get_unit_display()),
    )
    if converted:
        volume_row["note"] = (
            f"пересчитано: {volume(ad.volume, ad.get_unit_display())} = "
            f"{converted['ad_volume_base']} {converted['base_unit']}"
        )

    price_row = row(
        "price",
        "Цена",
        price_range(request_.price_min, request_.price_max),
        f"{money(ad.price)} за {ad.get_unit_display()}",
    )
    price_mismatch = mismatches.get("price") or {}
    if price_mismatch.get("converted_seller"):
        price_row["note"] = f"в единицах покупателя: {price_mismatch['converted_seller']}"
    elif converted:
        price_row["note"] = (
            f"в единицах покупателя: {converted['ad_price_in_request_unit']}"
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
    converted = _conversion_context(match.ad, match.request)
    rows = _comparison_rows(match, converted)
    return render(
        request,
        "matching/match_detail.html",
        {
            "match": match,
            "show_contact": show_contact,
            "converted": converted,
            "rows": rows,
            "matched_count": sum(1 for row in rows if row["matched"]),
        },
    )
