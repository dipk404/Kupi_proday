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
AuditLogListView — «Журнал действий»: кто, что и с каким объектом сделал
                   (только для чтения, записи создаёт core.audit.log_action).
healthz_view  — healthcheck для Docker и балансировщика: приложение живо,
                база отвечает.
"""

from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import DatabaseError, connection
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.views.generic import ListView

from accounts.models import BannedContact, User
from accounts.permissions import AdminRequiredMixin, admin_required
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.choices import PaymentMethod
from core.models import AuditLog
from deals.models import Deal, Review


class PageSizeMixin:
    """Миксин: пагинация из GET-параметра page_size."""

    PAGE_SIZES = (10, 20, 50)
    DEFAULT_PAGE_SIZE = 10

    def get_page_size(self):
        try:
            size = int(self.request.GET.get("page_size", self.DEFAULT_PAGE_SIZE))
        except TypeError, ValueError:
            size = self.DEFAULT_PAGE_SIZE
        return size if size in self.PAGE_SIZES else self.DEFAULT_PAGE_SIZE

    def get_paginate_by(self, queryset):
        return self.get_page_size()

    def get_context_data(self, **kwargs):
        """
        Кладёт в контекст всё, что нужно partials/pagination.html.

        Раньше каждое представление повторяло строку
        ctx["page_size"] = self.get_page_size(), а список размеров страницы
        и окно номеров страниц шаблон был обязан повторить сам.
        """
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("page_size", self.get_page_size())
        ctx.setdefault("page_sizes", self.PAGE_SIZES)
        page_obj = ctx.get("page_obj")
        if page_obj is not None:
            ctx["page_window"] = page_window(page_obj.number, page_obj.paginator.num_pages)
        return ctx


def page_window(current, total, radius=2):
    """
    Номера страниц для кнопок пагинации с многоточиями.

    Возвращает список чисел и None на месте разрыва:
    [1, None, 5, 6, 7, None, 20]. Благодаря этому шаблону не нужно знать
    арифметику, а нумерация остаётся короткой на любом количестве страниц.
    """
    if total <= 1:
        return []
    first = max(1, current - radius)
    last = min(total, current + radius)
    pages = list(range(first, last + 1))
    window = []
    if first > 1:
        window.append(1)
        if first > 2:
            window.append(None)
    window.extend(pages)
    if last < total:
        if last < total - 1:
            window.append(None)
        window.append(total)
    return window


class FilterListView(LoginRequiredMixin, PageSizeMixin, ListView):
    """Базовый ListView с пагинацией из GET-параметра page_size и поддержкой mine_only."""

    mine_only = False
    owner_field = ""  # 'seller' или 'buyer' — задаётся в подклассе
    public_status = ""  # статус для публичного списка — задаётся в подклассе
    filter_form_class = None  # форма фильтрации — задаётся в подклассе
    status_choices = None  # класс choices для фильтрации по статусу (AdStatus / RequestStatus)
    default_status = None  # статус по умолчанию для "моих" (published / active)
    list_url_name = None  # имя URL списка для кнопки «Сброс» — задаётся в подклассе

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
        if self.filter_form_class is not None:
            ctx["filter_form"] = getattr(self, "filter_form", self.filter_form_class())
        if self.list_url_name is not None:
            ctx["list_url"] = reverse(self.list_url_name)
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


@require_GET
def healthz_view(request):
    """
    Healthcheck для Docker и балансировщика: приложение отвечает и база доступна.
    Ответ не содержит данных о версии и настройках.
    """
    db_ok = True
    try:
        connection.ensure_connection()
    except DatabaseError:
        db_ok = False
    if not db_ok:
        return JsonResponse({"status": "error", "database": "unavailable"}, status=503)
    return JsonResponse({"status": "ok", "database": "ok"})


@login_required
def archive_view(request):
    user = request.user
    archived_ads = Ad.objects.filter(seller=user, status=AdStatus.ARCHIVED).select_related("seller")
    archived_requests = BuyRequest.objects.filter(
        buyer=user, status=RequestStatus.ARCHIVED
    ).select_related("buyer")
    deals = (
        Deal.objects.filter(Q(match__ad__seller=user) | Q(match__request__buyer=user))
        .distinct()
        .select_related("match__ad__seller", "match__request__buyer")
    )

    return render(
        request,
        "core/archive.html",
        {
            "archived_ads": archived_ads,
            "archived_requests": archived_requests,
            "deals": deals,
        },
    )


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
            {
                "value": AuditLog.objects.filter(created_at__date=timezone.now().date()).count(),
                "label": "действий в журнале за сегодня",
                "url": "core:audit_log",
            },
        ],
    }
    return render(request, "core/admin_dashboard.html", context)


@method_decorator(never_cache, name="dispatch")
class AuditLogListView(AdminRequiredMixin, PageSizeMixin, ListView):
    """
    «Журнал действий» — история административных решений.

    Фильтры: по действию (GET action) и по актору (GET actor — email или
    логин). Записи только читаются, поэтому ни удаления, ни правки в
    интерфейсе нет.
    """

    model = AuditLog
    template_name = "core/audit_log_list.html"
    context_object_name = "entries"

    def get_queryset(self):
        qs = AuditLog.objects.select_related("actor").order_by("-created_at", "-pk")
        self.action = self.request.GET.get("action", "").strip()
        if self.action:
            qs = qs.filter(action=self.action)
        self.actor_q = self.request.GET.get("actor", "").strip()
        if self.actor_q:
            qs = qs.filter(
                Q(actor__email__icontains=self.actor_q) | Q(actor__username__icontains=self.actor_q)
            )
        self.target_q = self.request.GET.get("target", "").strip()
        if self.target_q:
            qs = qs.filter(
                Q(target_type__icontains=self.target_q)
                | Q(target_id__in=[value for value in [self.target_q] if value.isdigit()])
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["action_filter"] = getattr(self, "action", "")
        ctx["actor_q"] = getattr(self, "actor_q", "")
        ctx["target_q"] = getattr(self, "target_q", "")
        ctx["action_choices"] = AuditLog.objects.values_list("action", flat=True).distinct()
        return ctx
