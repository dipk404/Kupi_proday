"""
matching/views.py

MatchListView    — «Мои совпадения»: список пар, где текущий пользователь
                    является продавцом объявления или покупателем запроса.
MatchDetailView   — Экран 4 (LABA_21.html): «Результаты сопоставления»
                    с таблицей параметров и явными [✓]/[!] по каждому.
confirm_match_view / decline_match_view
                  — кнопка «Завершить сделку → Архив» / отказ от сделки
                    (диаграмма состояний ЛР15: Пара -> Сделка -> Архив).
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

from ads.models import AdStatus
from buyrequests.models import RequestStatus

from core.views import PageSizeMixin

from deals.models import Deal
from notifications.models import Notification, NotificationType

from .models import Match, MatchStatus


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
        return Match.objects.filter(
            Q(ad__seller=user) | Q(request__buyer=user)
        ).select_related("ad__seller", "request__buyer")


def _user_has_match_access(user, match):
    return user.is_superuser or match.ad.seller_id == user.id or match.request.buyer_id == user.id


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
        return view_func(request, pk=pk, match=match, *args, **kwargs)
    return wrapper


@match_owner_required
def match_detail_view(request, pk, match):
    show_contact = request.GET.get("show_contact") == "1"
    actor_side = "seller" if request.user.id == match.ad.seller_id else "buyer"
    other_side = "buyer" if actor_side == "seller" else "seller"
    return render(
        request,
        "matching/match_detail.html",
        {
            "match": match,
            "show_contact": show_contact,
            "actor_side_confirmed": getattr(match, f"{actor_side}_confirmed"),
            "other_side_confirmed": getattr(match, f"{other_side}_confirmed"),
        },
    )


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
        # Блокируем пару, чтобы оба участника не подтвердили «параллельно».
        locked = Match.objects.select_for_update().get(pk=match.pk)
        if locked.status not in (MatchStatus.FOUND, MatchStatus.NOTIFIED):
            messages.info(request, "Сделка уже обработана.")
            return redirect("matching:detail", pk=match.pk)
        already_confirmed = (
            (acting_user.id == locked.ad.seller_id and locked.seller_confirmed)
            or (acting_user.id == locked.request.buyer_id and locked.buyer_confirmed)
        )
        if already_confirmed:
            messages.info(request, "Ваше согласие уже зафиксировано.")
            return redirect("matching:detail", pk=match.pk)
        locked.confirm(actor_id=acting_user.id)

        if locked.status == MatchStatus.CONFIRMED:
            # Согласие обеих сторон — создаём сделку и уводим в архив.
            used_volume = min(locked.ad.volume, locked.request.volume)
            deal, created = Deal.objects.get_or_create(
                match=locked,
                defaults={"amount": locked.ad.price * used_volume},
            )
            deal.archive()

            from accounts.models import SellerProfile, BuyerProfile
            SellerProfile.objects.filter(user=locked.ad.seller).update(
                deals_count=F("deals_count") + 1
            )
            BuyerProfile.objects.filter(user=locked.request.buyer).update(
                requests_count=F("requests_count") + 1
            )

            Notification.objects.create(
                user=other_user, match=locked,
                notif_type=NotificationType.DEAL_CONFIRMED,
                text="Сделка подтверждена, объявление и запрос перенесены в архив.",
            )
            messages.success(
                request, "Сделка завершена, объявление и запрос перенесены в архив."
            )
        else:
            Notification.objects.create(
                user=other_user, match=locked,
                notif_type=NotificationType.DEAL_CONFIRMED,
                text=(
                    "Рада сделки подтверждена второй стороной. "
                    "Завершите сделку, чтобы перенести её в архив."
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
