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

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import ListView

from deals.models import Deal
from notifications.models import Notification, NotificationType

from .models import Match, MatchStatus


class MatchListView(LoginRequiredMixin, ListView):
    model = Match
    template_name = "matching/match_list.html"
    context_object_name = "matches"
    paginate_by = 10

    def get_queryset(self):
        user = self.request.user
        return Match.objects.filter(
            Q(ad__seller=user) | Q(request__buyer=user)
        ).select_related("ad", "request")


class MatchAccessMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        match = self.get_object()
        user = self.request.user
        return user.is_superuser or match.ad.seller_id == user.id or match.request.buyer_id == user.id


def _get_match_or_403(request, pk):
    match = get_object_or_404(Match, pk=pk)
    user = request.user
    if not (user.is_superuser or match.ad.seller_id == user.id or match.request.buyer_id == user.id):
        return None
    return match


@login_required
def match_detail_view(request, pk):
    match = _get_match_or_403(request, pk)
    if match is None:
        messages.error(request, "У вас нет доступа к этому сопоставлению.")
        return redirect("matching:list")

    show_contact = request.GET.get("show_contact") == "1"
    return render(
        request,
        "matching/match_detail.html",
        {"match": match, "show_contact": show_contact},
    )


@login_required
def confirm_match_view(request, pk):
    match = _get_match_or_403(request, pk)
    if match is None:
        messages.error(request, "У вас нет доступа к этому сопоставлению.")
        return redirect("matching:list")

    if request.method == "POST":
        deal, created = Deal.objects.get_or_create(
            match=match,
            defaults={"amount": match.ad.price * match.ad.volume},
        )
        deal.archive()  # переводит match.ad и match.request в статус "В архиве"
        match.confirm()

        for user, text in (
            (match.ad.seller, "Сделка подтверждена, объявление перенесено в архив."),
            (match.request.buyer, "Сделка подтверждена, запрос перенесён в архив."),
        ):
            Notification.objects.create(
                user=user, match=match, notif_type=NotificationType.DEAL_CONFIRMED, text=text,
            )
        messages.success(request, "Сделка завершена, объявление и запрос перенесены в архив.")
    return redirect("matching:detail", pk=match.pk)


@login_required
def decline_match_view(request, pk):
    match = _get_match_or_403(request, pk)
    if match is None:
        messages.error(request, "У вас нет доступа к этому сопоставлению.")
        return redirect("matching:list")

    if request.method == "POST":
        match.decline()
        messages.info(request, "Сделка отклонена.")
    return redirect("matching:list")
