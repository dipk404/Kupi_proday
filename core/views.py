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
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.generic import ListView

from accounts.permissions import admin_required
from accounts.models import BannedContact, User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.choices import PaymentMethod
from deals.models import Deal, Review


class PageSizeMixin:
    """Миксин: пагинация из GET-параметра page_size."""

    PAGE_SIZES = (10, 20, 50)

    def get_page_size(self):
        try:
            size = int(self.request.GET.get("page_size", 10))
        except (TypeError, ValueError):
            size = 10
        return size if size in self.PAGE_SIZES else 10

    def get_paginate_by(self, queryset):
        return self.get_page_size()


class FilterListView(LoginRequiredMixin, PageSizeMixin, ListView):
    """Базовый ListView с пагинацией из GET-параметра page_size и поддержкой mine_only."""

    mine_only = False
    owner_field = ""      # 'seller' или 'buyer' — задаётся в подклассе
    public_status = ""    # статус для публичного списка — задаётся в подклассе
    filter_form_class = None  # форма фильтрации — задаётся в подклассе
    status_choices = None     # класс choices для фильтрации по статусу (AdStatus / RequestStatus)
    default_status = None     # статус по умолчанию для "моих" (published / active)

    def _get_mine_qs(self):
        """Вернуть queryset «Мои объявления/запросы»."""
        if not self.request.user.is_authenticated or not self.owner_field:
            return self.model.objects.none()
        return self.model.objects.filter(**{self.owner_field: self.request.user})

    def _get_public_qs(self):
        """Вернуть публичный queryset."""
        return self.model.objects.filter(status=self.public_status)

    def _apply_filters(self, qs):
        """Применить фильтры из формы к queryset. Переопределяется в подклассе."""
        return qs

    def get_queryset(self):
        self.show_mine = self.mine_only or self.request.GET.get("mine") == "1"
        qs = self._get_mine_qs() if self.show_mine else self._get_public_qs()
        if self.show_mine:
            # В режиме «мои» показывается кнопка «Совпадений: N», а в шапке —
            # автор, поэтому тянем владельца и счётчик совпадений одним запросом.
            if self.owner_field:
                qs = qs.select_related(self.owner_field)
            qs = qs.annotate(matches_count=Count("matches"))
            # Аннотация с агрегатом переводит запрос в GROUP BY, и Django
            # отбрасывает Meta.ordering — возвращаем его явно, иначе
            # пагинация может «плыть» между страницами.
            ordering = self.model._meta.ordering
            if ordering:
                qs = qs.order_by(*ordering)
        if self.show_mine and self.status_choices:
            status_filter = self.request.GET.get("status", self.default_status)
            if status_filter in dict(self.status_choices.choices):
                qs = qs.filter(status=status_filter)
            self.status_filter = status_filter
        qs = self._apply_filters(qs)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["mine"] = getattr(self, "show_mine", False)
        ctx["status_filter"] = getattr(self, "status_filter", self.default_status)
        ctx["page_size"] = self.get_page_size()
        if self.filter_form_class is not None:
            ctx["filter_form"] = getattr(self, "filter_form", self.filter_form_class())
        return ctx


def home_view(request):
    if request.GET.get("q_submit"):
        search_type = request.GET.get("search_type", "ads")
        target = "ads:list" if search_type == "ads" else "buyrequests:list"
        params = {
            key: request.GET[key]
            for key in ("product", "price_from", "price_to", "payment_method")
            if request.GET.get(key)
        }
        url = reverse(target)
        if params:
            url += "?" + urlencode(params)
        return redirect(url)

    context = {
        "active_ads_count": Ad.objects.filter(status=AdStatus.PUBLISHED).count(),
        "active_requests_count": BuyRequest.objects.filter(status=RequestStatus.ACTIVE).count(),
        "payment_methods": PaymentMethod.choices,
    }
    return render(request, "core/home.html", context)


@login_required
def archive_view(request):
    user = request.user
    archived_ads = Ad.objects.filter(
        seller=user, status=AdStatus.ARCHIVED
    ).select_related("seller")
    archived_requests = BuyRequest.objects.filter(
        buyer=user, status=RequestStatus.ARCHIVED
    ).select_related("buyer")
    deals = Deal.objects.filter(
        Q(match__ad__seller=user) | Q(match__request__buyer=user)
    ).distinct().select_related(
        "match__ad__seller", "match__request__buyer"
    )

    return render(request, "core/archive.html", {
        "archived_ads": archived_ads,
        "archived_requests": archived_requests,
        "deals": deals,
    })


@admin_required
@never_cache
def admin_dashboard_view(request):
    reported_reviews_count = Review.objects.filter(reported=True).count()
    context = {
        "reported_reviews_count": reported_reviews_count,
        "cards": [
            {
                "value": Ad.objects.filter(status=AdStatus.MODERATION).count(),
                "label": "объявлений на модерации",
                "url": "ads:moderation",
            },
            {
                "value": BuyRequest.objects.filter(status=RequestStatus.MODERATION).count(),
                "label": "запросов на модерации",
                "url": "buyrequests:moderation",
            },
            {
                "value": reported_reviews_count,
                "label": "отзывов на модерации",
                "url": "deals:reported_reviews",
            },
            {
                "value": User.objects.count(),
                "label": "зарегистрированных пользователей",
                "url": "accounts:user_list",
            },
            {
                "value": BannedContact.objects.count(),
                "label": "заблокированных контактов",
                "url": "accounts:banned_contacts",
            },
        ],
    }
    return render(request, "core/admin_dashboard.html", context)
