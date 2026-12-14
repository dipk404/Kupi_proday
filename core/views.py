"""
core/views.py

home_view      — Экран 1 из вайрфреймов (ЛР21 / LABA_21.html): «Главная
                 страница (поиск)». Форма быстрого поиска перенаправляет
                 на список предложений или запросов с применёнными
                 GET-параметрами фильтра.
archive_view   — «Архив» (пункт навигации Экрана 1): архивные объявления,
                 и запросы текущего пользователя. Сделки больше не создаются,
                  старые строки Deal в интерфейсе не показываются.
admin_dashboard_view — единая панель администратора: модерация
                  объявлений/запросов и управление учётными записями
                  (ТЗ ЛР2-3, п.1.1.1 «для администратора»).
AuditLogListView — «Журнал действий»: кто, что и с каким объектом сделал
                   (только для чтения, записи создаёт core.audit.log_action).
healthz_view  — healthcheck для Docker и балансировщика: приложение живо,
                база отвечает.
"""

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db import DatabaseError, connection
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.views.generic import ListView
from django_ratelimit.decorators import ratelimit
from django_ratelimit.exceptions import Ratelimited

from accounts.models import BannedContact, User
from accounts.permissions import AdminRequiredMixin, admin_required
from ads.models import Ad, AdStatus, FavoriteAd
from buyrequests.models import BuyRequest, FavoriteRequest, RequestStatus
from core.audit import log_action
from core.choices import PAYMENT_FILTER_CHOICES
from core.formatting import day, money, price_range, volume
from core.limits import TEXT_MAX, check_text, other_filters_filled
from core.models import AuditLog
from core.params import parse_int
from core.safety import is_my_list_path, safe_next, safe_referer
from core.search import SEARCH_MEANINGLESS_MESSAGE, validate_search_filter, validate_search_query
from core.validators import plain_text_error
from deals.models import Review
from notifications.models import Notification

logger = logging.getLogger("security")


class PageSizeMixin:
    """Миксин: пагинация из GET-параметра page_size с понятной ошибкой."""

    PAGE_SIZES = (10, 20, 50)
    DEFAULT_PAGE_SIZE = 10
    PAGE_SIZE_ERROR = "Допустимые значения страницы: 10, 20, 50"

    def get_page_size(self):
        self.page_size_error = ""
        raw = self.request.GET.get("page_size")
        if raw in (None, ""):
            return self.DEFAULT_PAGE_SIZE
        size = parse_int(raw, None, minimum=1, maximum=max(self.PAGE_SIZES))
        if size not in self.PAGE_SIZES:
            self.page_size_error = self.PAGE_SIZE_ERROR
            return self.DEFAULT_PAGE_SIZE
        return size

    def _sanitize_page(self):
        self.page_error = ""
        raw = self.request.GET.get("page")
        if raw in (None, ""):
            return
        if parse_int(raw, None, minimum=1) is not None:
            return
        self.page_error = "Некорректный номер страницы. Показана первая страница"
        params = self.request.GET.copy()
        params["page"] = "1"
        self.request.GET = params

    def paginate_queryset(self, queryset, page_size=None):
        self.get_page_size()
        self._sanitize_page()
        return super().paginate_queryset(queryset, page_size)

    def get_paginate_by(self, queryset):
        return self.get_page_size()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("page_size", self.get_page_size())
        ctx.setdefault("page_sizes", self.PAGE_SIZES)
        ctx.setdefault("min_page_size", self.PAGE_SIZES[0])
        ctx.setdefault("page_size_error", getattr(self, "page_size_error", ""))
        ctx.setdefault("page_error", getattr(self, "page_error", ""))
        page_obj = ctx.get("page_obj")
        if page_obj is not None:
            ctx["page_window"] = page_window(page_obj.number, page_obj.paginator.num_pages)
        return ctx


def page_window(current, total, radius=2):
    """Номера страниц для кнопок пагинации с многоточиями."""
    if total <= 1:
        return []
    first = max(1, current - radius)
    last = min(total, current + radius)
    window = []
    if first > 1:
        window.append(1)
        if first > 2:
            window.append(None)
    window.extend(range(first, last + 1))
    if last < total:
        if last < total - 1:
            window.append(None)
        window.append(total)
    return window


def anonymous_catalog_rate(group, request):
    """Ограничивать частоту GET-запросов только для гостей."""
    if request.user.is_authenticated:
        return None
    return settings.ANON_CATALOG_RATE_LIMIT


@method_decorator(
    ratelimit(
        group="anonymous_catalog",
        key="ip",
        rate=anonymous_catalog_rate,
        method="GET",
        block=True,
    ),
    name="dispatch",
)
@method_decorator(never_cache, name="dispatch")
class FilterListView(PageSizeMixin, ListView):
    """Базовый ListView с пагинацией из GET-параметра page_size и поддержкой mine_only."""

    mine_only = False
    owner_field = ""  # 'seller' или 'buyer' — задаётся в подклассе
    public_status = ""  # статус для публичного списка — задаётся в подклассе
    filter_form_class = None  # форма фильтрации — задаётся в подклассе
    status_choices = None  # класс choices для фильтрации по статусу (AdStatus / RequestStatus)
    default_status = None  # статус по умолчанию для "моих" (published / active)
    list_url_name = None  # имя URL списка для кнопки «Сброс» — задаётся в подклассе
    my_list_section = None  # 'ads' или 'requests' — для запоминания вкладки

    def dispatch(self, request, *args, **kwargs):
        """Публичные списки открыты всем, а режим «Мои» требует входа."""
        if not request.user.is_authenticated and (self.mine_only or request.GET.get("mine") == "1"):
            return redirect_to_login(request.get_full_path())
        return super().dispatch(request, *args, **kwargs)

    def _get_mine_qs(self):
        """Вернуть queryset «Мои предложения/запросы»."""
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
            allowed_statuses = dict(self.status_choices.choices)
            if status_filter in allowed_statuses:
                qs = qs.filter(status=status_filter)
            self.status_filter = status_filter
        qs = self._apply_filters(qs)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["mine"] = getattr(self, "show_mine", False)
        ctx["status_filter"] = getattr(self, "status_filter", self.default_status)
        ctx["active_status"] = self.default_status
        if self.filter_form_class is not None:
            form = getattr(self, "filter_form", self.filter_form_class())
            ctx["filter_form"] = form
            # Блок фильтров принудительно разворачивается, если в GET есть
            # хотя бы одно непустое значение поля фильтра.
            ctx["filters_active"] = any(
                form[name].value() not in (None, "") for name in form.fields
            )
        if self.list_url_name is not None:
            ctx["list_url"] = reverse(self.list_url_name)
        if getattr(self, "show_mine", False) and self.request.user.is_authenticated:
            section = self.my_list_section
            path = self.request.get_full_path()
            if section and is_my_list_path(path, section):
                self.request.session[f"last_my_list:{section}"] = path
        return ctx


class VisibleDetailViewMixin:
    """DetailView, показывающий опубликованный объект всем, а свой — владельцу.

    Наследники задают public_status (статус для публичного показа),
    owner_field («seller»/«buyer») и not_found_kind для страницы 404.
    """

    public_status = ""
    owner_field = ""
    not_found_kind = "объявления"

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.is_authenticated:
            return qs.filter(Q(status=self.public_status) | Q(**{self.owner_field: user}))
        return qs.filter(status=self.public_status)

    def get(self, request, *args, **kwargs):
        # Своя страница «не существует» работает и при DEBUG=True: Http404
        # перехватывается здесь, до технической страницы Django.
        try:
            return super().get(request, *args, **kwargs)
        except Http404:
            return render(
                request,
                "core/object_not_found.html",
                {"kind": self.not_found_kind},
                status=404,
            )


@method_decorator(never_cache, name="dispatch")
class ModerationListView(AdminRequiredMixin, PageSizeMixin, ListView):
    """Очередь модерации: объекты на модерации или с активной жалобой.

    Наследники задают model, template_name, context_object_name, owner_field,
    moderation_status и параметры карточек (заголовок, имена URL, пустой текст).
    """

    owner_field = ""
    moderation_status = ""
    moderation_title = ""
    kind = ""
    detail_url_name = ""
    approve_url_name = ""
    reject_url_name = ""
    modal_title = ""
    empty = ""

    def get_queryset(self):
        # Явная сортировка по pk исключает «прыжки» объектов между страницами,
        # когда у нескольких записей совпадает created_at.
        return (
            self.model.objects.filter(
                Q(status=self.moderation_status) | Q(has_pending_complaint=True)
            )
            .select_related(self.owner_field)
            .order_by("-created_at", "-pk")
            .distinct()
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            moderation_cards(
                title=self.moderation_title,
                objects=ctx[self.context_object_name],
                owner_field=self.owner_field,
                kind=self.kind,
                detail_url_name=self.detail_url_name,
                approve_url_name=self.approve_url_name,
                reject_url_name=self.reject_url_name,
                modal_title=self.modal_title,
                empty=self.empty,
            )
        )
        return ctx


class RequireFirstNameMixin:
    """Перед размещением объекта требует заполнить имя в настройках профиля.

    document_label — «объявление» или «запрос», подставляется в сообщение.
    """

    document_label = ""

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if (
            request.user.is_authenticated
            and request.method == "GET"
            and not request.user.first_name.strip()
        ):
            messages.warning(
                request,
                f"Чтобы разместить {self.document_label}, сначала укажите "
                f"ваше имя в настройках профиля.",
            )
            return redirect("accounts:settings")
        return response


class RequestFormKwargsMixin:
    """Передаёт request в форму, чтобы она работала с сессией загрузок."""

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["request"] = self.request
        return kwargs


class IdempotentDeleteMixin:
    """Повторный POST по уже удалённой записи даёт 302, а не 404.

    Нужен первым в bases представлений удаления: проверка идёт до миксинов
    прав доступа, которые иначе поднимут Http404 в test_func().
    """

    already_deleted_message = "Запись уже удалена."

    def dispatch(self, request, *args, **kwargs):
        if request.method == "POST" and kwargs.get("pk") is not None:
            if not self.model.objects.filter(pk=kwargs["pk"]).exists():
                messages.info(request, self.already_deleted_message)
                return redirect(reverse(self.fallback_url))
        return super().dispatch(request, *args, **kwargs)


class SafeNextDeleteViewMixin:
    """DeleteView с безопасным `next` и сообщением об удалении.

    Наследники задают fallback_url (имя маршрута) и owner_field; текст
    сообщения выбирается по тому, действовал ли администратор.
    """

    owner_field = ""
    fallback_url = ""
    admin_message = ""
    owner_message = ""

    object = None

    def _safe_next(self):
        return safe_next(self.request, reverse_lazy(self.fallback_url))

    def get_success_url(self):
        return self._safe_next()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cancel_url"] = self._safe_next()
        return ctx

    def form_valid(self, form):
        user = self.request.user
        owner_id = getattr(self.object, f"{self.owner_field}_id", None)
        if (user.is_admin_role or user.is_superuser) and owner_id != user.id:
            messages.success(self.request, self.admin_message)
        else:
            messages.success(self.request, self.owner_message)
        return super().form_valid(form)

    def get_object(self, queryset=None):
        if self.object is None:
            self.object = super().get_object(queryset)
        return self.object


def toggle_favorite(request, pk, *, model, status, favorite_model, field, list_url_name):
    """Переключить объект (объявление/запрос) в избранном текущего пользователя.

    field — имя FK модели избранного на объект («ad» или «request»),
    list_url_name — резервный маршрут для безопасного редиректа.
    """
    if request.method != "POST":
        return redirect(list_url_name)
    obj = get_object_or_404(model, pk=pk, status=status)
    fav, created = favorite_model.objects.get_or_create(user=request.user, **{field: obj})
    if created:
        messages.success(request, "Добавлено в избранное.")
    else:
        fav.delete()
        messages.info(request, "Убрано из избранного.")
    return redirect(safe_referer(request, list_url_name))


def admin_delete_view(
    request,
    pk,
    *,
    model,
    owner_field,
    list_url_name,
    action,
    target_type,
    notification_type,
    notification_text,
    success_message,
):
    """Удаление объекта администратором: причина, уведомление автору, журнал.

    notification_text — шаблон строки уведомления с полями {name} и {reason}
    (тексты у объявления и запроса отличаются родом существительного).
    """
    if request.method != "POST":
        # GET несуществующей записи остаётся привычной 404-страницей.
        get_object_or_404(model, pk=pk)
        return redirect(list_url_name)
    obj = model.objects.filter(pk=pk).first()
    if obj is None:
        # Повторная отправка формы после успешного удаления: объект уже
        # удалён, но пользователю нужен понятный редирект, а не 404.
        messages.info(request, "Запись уже удалена.")
        return redirect(list_url_name)
    reason = request.POST.get("reason", "").strip()
    error = plain_text_error(reason, "Причина", multiline=True) or check_text(
        reason, "Причина", TEXT_MAX
    )
    if error:
        messages.error(request, error if reason else "Укажите причину удаления.")
        return redirect(safe_referer(request, list_url_name))
    owner = getattr(obj, owner_field)
    product_name = obj.product_name
    status_before = obj.status
    obj_pk = obj.pk
    obj.delete()
    Notification.objects.create(
        user=owner,
        notif_type=notification_type,
        text=notification_text.format(name=product_name, reason=reason),
    )
    log_action(
        request,
        action,
        None,
        target_type=target_type,
        target_id=obj_pk,
        product_name=product_name,
        previous_status=status_before,
        reason=reason,
    )
    messages.success(request, success_message)
    return redirect(list_url_name)


def home_view(request):
    search_error = ""
    if request.GET.get("q_submit"):
        raw = request.GET.get("product", "")
        raw_text = "" if raw is None else str(raw)
        clean, search_error = validate_search_query(raw_text)
        search_error = plain_text_error(raw_text, "Товар") or search_error
        has_other_filters = other_filters_filled(request.GET)
        if raw_text == "" and not has_other_filters:
            # Нажали «Найти» с пустым полем и пустыми остальными фильтрами.
            search_error = search_error or SEARCH_MEANINGLESS_MESSAGE
        if not search_error and (raw_text or has_other_filters):
            params = {
                key: request.GET[key]
                for key in ("price_from", "price_to", "payment_method")
                if request.GET.get(key)
            }
            if clean:
                params["product"] = clean
            search_type = request.GET.get("search_type", "ads")
            target = "ads:list" if search_type == "ads" else "buyrequests:list"
            url = reverse(target)
            if params:
                url += "?" + urlencode(params)
            return redirect(url)

    context = {
        "payment_methods": PAYMENT_FILTER_CHOICES,
        "search_error": search_error,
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


def detail_specs(obj):
    """
    Строки карточки характеристик: объявление или запрос.

    Обе карточки рисовали почти одинаковую таблицу сами, а числа в ней были
    сырыми («500 kg», «80 руб.»), хотя в архиве, избранном и очереди модерации
    они уже выводятся локализованно. Здесь значения форматируются теми же
    помощниками, а строки различаются только ценой и условиями продажи.

    Строка «Контакт» помечена contact=True: её значение рисуется шаблоном
    partials/contact_cell.html (там живёт правило видимости контакта).
    """
    has_price = hasattr(obj, "price")
    rows = [
        {"label": "Объём партии", "value": volume(obj.volume, obj.get_unit_display())},
        {
            "label": "Цена за единицу" if has_price else "Приемлемая цена",
            "value": money(obj.price) if has_price else price_range(obj.price_min, obj.price_max),
        },
    ]
    if hasattr(obj, "shipping_conditions"):
        rows.append({"label": "Условия продажи-отгрузки", "value": obj.shipping_conditions or "—"})
    rows.append({"label": "Форма оплаты", "value": obj.get_payment_method_display()})
    rows.append({"label": "Контакт", "value": None, "contact": True})
    if obj.note:
        rows.append({"label": "Примечание", "value": obj.note})
    rows.append({"label": "Дата размещения", "value": day(obj.created_at)})
    return rows


def listing_tabs(counts):
    """Вкладки «Все / Предложения / Запросы» для избранного и архива."""
    return [
        {"key": "all", "label": "Все", "count": counts["all"]},
        {"key": "ads", "label": "Предложения", "count": counts["ads"]},
        {"key": "requests", "label": "Запросы", "count": counts["requests"]},
    ]


@method_decorator(never_cache, name="dispatch")
@method_decorator(login_required, name="dispatch")
class FavoritesView(PageSizeMixin, ListView):
    """Единый раздел избранного: предложения и запросы в одном списке.

    Оба типа избранного читаются двумя запросами с select_related, объединяются
    и сортируются по дате добавления. Paginator из ListView работает с готовым
    списком, поэтому N+1-запросов при рендере карточек нет.
    """

    template_name = "core/favorites.html"
    context_object_name = "entries"
    counts = {"all": 0, "ads": 0, "requests": 0}
    tab = "all"

    def get_queryset(self):
        ad_favorites = list(
            FavoriteAd.objects.filter(user=self.request.user)
            .select_related("ad")
            .order_by("-created_at", "-pk")
        )
        request_favorites = list(
            FavoriteRequest.objects.filter(user=self.request.user)
            .select_related("request")
            .order_by("-created_at", "-pk")
        )
        self.counts = {
            "all": len(ad_favorites) + len(request_favorites),
            "ads": len(ad_favorites),
            "requests": len(request_favorites),
        }
        requested_tab = self.request.GET.get("tab", "all")
        self.tab = requested_tab if requested_tab in self.counts else "all"

        entries = []
        for favorite in ad_favorites:
            entries.append(
                {
                    "obj": favorite.ad,
                    "added": day(favorite.created_at),
                    "added_at": favorite.created_at,
                    "kind": "ad",
                    "detail_name": "ads:detail",
                    "toggle_name": "ads:toggle_favorite",
                    "admin_delete_name": "ads:admin_delete",
                    "delete_url": reverse("ads:admin_delete", args=[favorite.ad_id]),
                    "delete_title": "Удалить объявление?",
                }
            )
        for favorite in request_favorites:
            entries.append(
                {
                    "obj": favorite.request,
                    "added": day(favorite.created_at),
                    "added_at": favorite.created_at,
                    "kind": "request",
                    "detail_name": "buyrequests:detail",
                    "toggle_name": "buyrequests:toggle_favorite",
                    "admin_delete_name": "buyrequests:admin_delete",
                    "delete_url": reverse("buyrequests:admin_delete", args=[favorite.request_id]),
                    "delete_title": "Удалить запрос?",
                }
            )
        entries.sort(key=lambda item: item["added_at"], reverse=True)
        if self.tab == "ads":
            return [entry for entry in entries if entry["kind"] == "ad"]
        if self.tab == "requests":
            return [entry for entry in entries if entry["kind"] == "request"]
        return entries

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["counts"] = self.counts
        ctx["tab"] = self.tab
        ctx["tabs"] = listing_tabs(self.counts)
        ctx["catalog_url"] = reverse("buyrequests:list" if self.tab == "requests" else "ads:list")
        ctx["catalog_label"] = (
            "Перейти к запросам" if self.tab == "requests" else "Перейти к предложениям"
        )
        return ctx


def moderation_cards(
    title,
    objects,
    owner_field,
    kind,
    detail_url_name,
    approve_url_name,
    reject_url_name,
    modal_title,
    empty,
):
    """
    Контекст для partials/moderation_grid.html.

    Очереди модерации объявлений и запросов собираются здесь одним набором
    карточек: автора показываем e-mail, пометку «Жалоба»/«Новое» — общим
    бейджем, а действия остаются теми же POST-маршрутами и модалкой.
    """
    entries = []
    for obj in objects:
        has_complaint = obj.has_pending_complaint
        entries.append(
            {
                "obj": obj,
                "owner": getattr(obj, owner_field).email,
                "label_status": "complaint" if has_complaint else "new",
                "label": "Жалоба" if has_complaint else "Новое",
            }
        )
    return {
        "title": title,
        "kind": kind,
        "entries": entries,
        "count": len(entries),
        "detail_name": detail_url_name,
        "approve_name": approve_url_name,
        "reject_name": reject_url_name,
        "modal_title": modal_title,
        "empty": empty,
    }


def _archive_section(title, url_name, url_label, columns, rows, empty, **cards):
    """Описание одной секции архива: таблицы или сетки карточек."""
    section = {
        "title": title,
        "url": reverse(url_name),
        "url_label": url_label,
        "columns": columns,
        "rows": rows,
        "count": len(rows),
        "empty": empty,
    }
    section.update(cards)
    if "objects" in cards:
        section["count"] = len(cards["objects"])
    return section


@never_cache
@login_required
def archive_view(request):
    """
    «Архив» — архивные объявления и запросы текущего пользователя.

    Сделки убраны из интерфейса: старые строки Deal остаются только в базе.
    Представление собирает единообразные секции (заголовок + карточки),
    а шаблон рисует их одним циклом.
    """
    user = request.user
    archived_ads = list(
        Ad.objects.filter(seller=user, status=AdStatus.ARCHIVED).select_related("seller")
    )
    archived_requests = list(
        BuyRequest.objects.filter(buyer=user, status=RequestStatus.ARCHIVED).select_related("buyer")
    )
    sections = [
        _archive_section(
            "Мои архивные предложения",
            "ads:list",
            "Все объявления",
            (),
            (),
            "Архив объявлений пуст.",
            objects=archived_ads,
            card_mode="archive",
            kind="ad",
            detail_name="ads:detail",
            archive_toggle_name="ads:archive",
        ),
        _archive_section(
            "Мои архивные запросы",
            "buyrequests:list",
            "Все запросы",
            (),
            (),
            "Архив запросов пуст.",
            objects=archived_requests,
            card_mode="archive",
            kind="request",
            detail_name="buyrequests:detail",
            archive_toggle_name="buyrequests:archive",
        ),
    ]
    requested_tab = request.GET.get("tab", "all")
    tab = requested_tab if requested_tab in ("all", "ads", "requests") else "all"
    if tab == "ads":
        sections = sections[:1]
    elif tab == "requests":
        sections = sections[1:]
    counts = {
        "all": len(archived_ads) + len(archived_requests),
        "ads": len(archived_ads),
        "requests": len(archived_requests),
    }
    return render(
        request,
        "core/archive.html",
        {"sections": sections, "tabs": listing_tabs(counts), "tab": tab},
    )


@admin_required
@never_cache
def admin_dashboard_view(request):
    """Панель администратора.

    Показатели сгруппированы по смыслу, очереди на модерацию/жалобы помечены
    как требующие внимания.
    """
    cards = [
        {
            "value": Ad.objects.filter(status=AdStatus.MODERATION).count(),
            "label": "объявлений на модерации",
            "url": "ads:moderation",
            "alert": True,
        },
        {
            "value": BuyRequest.objects.filter(status=RequestStatus.MODERATION).count(),
            "label": "запросов на модерации",
            "url": "buyrequests:moderation",
            "alert": True,
        },
        {
            "value": Review.objects.filter(reported=True).count(),
            "label": "отзывов на модерации",
            "url": "deals:reported_reviews",
            "alert": True,
        },
    ]
    users = [
        {
            "value": User.objects.count(),
            "label": "зарегистрированных пользователей",
            "url": "accounts:user_list",
            "alert": False,
        },
        {
            "value": BannedContact.objects.count(),
            "label": "заблокированных контактов",
            "url": "accounts:banned_contacts",
            "alert": True,
        },
    ]
    activity = [
        {
            "value": AuditLog.objects.filter(created_at__date=timezone.now().date()).count(),
            "label": "действий в журнале за сегодня",
            "url": "core:audit_log",
            "alert": False,
        },
    ]
    context = {
        "groups": [
            {"title": "Требуют внимания", "cards": cards},
            {"title": "Участники и безопасность", "cards": users},
            {"title": "Активность", "cards": activity},
        ],
        "attention_count": sum(c["value"] for c in cards + users if c["alert"]),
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
        self.action = self.request.GET.get("action", "")
        action_clean, action_error = validate_search_filter(self.action, max_length=100)
        self.action_error = plain_text_error(self.action, "Действие") or action_error
        self.actor_q = self.request.GET.get("actor", "")
        actor_clean, actor_error = validate_search_filter(self.actor_q, max_length=100)
        self.actor_error = plain_text_error(self.actor_q, "Кто") or actor_error
        self.target_q = self.request.GET.get("target", "")
        target_clean, target_error = validate_search_filter(self.target_q, max_length=64)
        self.target_error = plain_text_error(self.target_q, "Цель") or target_error
        invalid = any(
            error and raw
            for raw, error in (
                (self.action, self.action_error),
                (self.actor_q, self.actor_error),
                (self.target_q, self.target_error),
            )
        )
        if invalid:
            # Невалидный непустой фильтр даёт пустой результат, а не весь журнал.
            return qs.none()
        if action_clean:
            qs = qs.filter(action=action_clean)
        if actor_clean:
            qs = qs.filter(
                Q(actor__email__icontains=actor_clean)
                | Q(actor__username__icontains=actor_clean)
            )
        if target_clean:
            qs = qs.filter(
                Q(target_type__icontains=target_clean)
                | Q(target_id__in=[value for value in [target_clean] if value.isdigit()])
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["action_filter"] = getattr(self, "action", "")
        ctx["actor_q"] = getattr(self, "actor_q", "")
        ctx["target_q"] = getattr(self, "target_q", "")
        ctx["action_choices"] = (
            AuditLog.objects.order_by("action").values_list("action", flat=True).distinct()
        )
        ctx["filter_fields"] = [
            {
                "name": "action",
                "label": "Действие",
                "col": "col-md-4",
                "value": ctx["action_filter"],
                "error": getattr(self, "action_error", ""),
                "choices": [(action, action) for action in ctx["action_choices"]],
                "empty_label": "все действия",
            },
            {
                "name": "actor",
                "label": "Кто (email или логин)",
                "col": "col-md-3",
                "value": ctx["actor_q"],
                "error": getattr(self, "actor_error", ""),
                "maxlength": 100,
            },
            {
                "name": "target",
                "label": "Объект",
                "col": "col-md-3",
                "value": ctx["target_q"],
                "error": getattr(self, "target_error", ""),
                "placeholder": "например ads.ad или 12",
                "maxlength": 64,
            },
        ]
        ctx["filters_active"] = any(field.get("value") for field in ctx["filter_fields"])
        ctx["filter_submit_label"] = "Применить"
        ctx["filter_submit_col"] = "col-md-2"
        ctx["filter_reset_url"] = reverse("core:audit_log")
        return ctx


def csrf_failure(request, reason=""):
    """Понятная страница вместо технического «CSRF verification failed»."""
    logger.warning("403: %s, причина: %s", request.path, reason)
    return render(
        request,
        "403_csrf.html",
        {"referer": safe_referer(request, reverse("core:home"))},
        status=403,
    )


def permission_denied_view(request, exception=None):
    """Различаем лимит частоты и отсутствие прав; оба случая пишем в консоль."""
    rate_limited = isinstance(exception, Ratelimited)
    reason = (
        getattr(request, "rate_limit_message", "") or "Слишком много запросов"
        if rate_limited
        else "Нет доступа"
    )
    logger.warning("403: %s, причина: %s", request.path, reason)
    return render(
        request,
        "403.html",
        {"rate_limited": rate_limited, "reason": str(exception or "")},
        status=403,
    )
