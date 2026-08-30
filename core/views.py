"""
core/views.py

home_view      — Экран 1 из вайрфреймов (ЛР21 / LABA_21.html): «Главная
                 страница (поиск)». Форма быстрого поиска перенаправляет
                 на список предложений или запросов с применёнными
                 GET-параметрами фильтра.
archive_view   — «Архив» (пункт навигации Экрана 1): архивные объявления,
                 запросы и сделки текущего пользователя (диаграмма
                 состояний ЛР15: Опубликовано -> Сделка -> В архиве).
admin_dashboard_view — единая панель администратора: модерация
                 объявлений/запросов и управление учётными записями
                 (ТЗ ЛР2-3, п.1.1.1 «для администратора»).
"""

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from deals.models import Deal


def home_view(request):
    if request.GET.get("q_submit"):
        search_type = request.GET.get("search_type", "ads")
        target = "ads:list" if search_type == "ads" else "buyrequests:list"
        params = []
        if request.GET.get("product"):
            params.append(f"product={request.GET['product']}")
        if request.GET.get("price_from"):
            params.append(f"price_from={request.GET['price_from']}")
        if request.GET.get("price_to"):
            params.append(f"price_to={request.GET['price_to']}")
        if request.GET.get("payment_method"):
            params.append(f"payment_method={request.GET['payment_method']}")
        url = reverse(target)
        if params:
            url += "?" + "&".join(params)
        return redirect(url)

    context = {
        "active_ads_count": Ad.objects.filter(status=AdStatus.PUBLISHED).count(),
        "active_requests_count": BuyRequest.objects.filter(status=RequestStatus.ACTIVE).count(),
    }
    return render(request, "core/home.html", context)


@login_required
def archive_view(request):
    user = request.user
    archived_ads = Ad.objects.filter(seller=user, status=AdStatus.ARCHIVED) if user.is_seller else Ad.objects.none()
    archived_requests = (
        BuyRequest.objects.filter(buyer=user, status=RequestStatus.ARCHIVED)
        if user.is_buyer else BuyRequest.objects.none()
    )
    deals = Deal.objects.filter(
        match__ad__seller=user
    ) | Deal.objects.filter(match__request__buyer=user)
    deals = deals.distinct().select_related("match__ad", "match__request")

    return render(request, "core/archive.html", {
        "archived_ads": archived_ads,
        "archived_requests": archived_requests,
        "deals": deals,
    })


@login_required
def admin_dashboard_view(request):
    if not (request.user.is_superuser or request.user.is_admin_role):
        return redirect("core:home")
    context = {
        "pending_ads_count": Ad.objects.filter(status=AdStatus.MODERATION).count(),
        "pending_requests_count": BuyRequest.objects.filter(status=RequestStatus.MODERATION).count(),
        "users_count": User.objects.count(),
    }
    return render(request, "core/admin_dashboard.html", context)
