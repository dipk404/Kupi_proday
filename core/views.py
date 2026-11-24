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

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.db import DatabaseError, connection
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.views.generic import ListView
from django_ratelimit.decorators import ratelimit

from accounts.models import BannedContact, User
from accounts.permissions import AdminRequiredMixin, admin_required
from ads.models import Ad, AdStatus, FavoriteAd
from buyrequests.models import BuyRequest, FavoriteRequest, RequestStatus
from core.audit import log_action
from core.choices import PaymentMethod
from core.formatting import day, money, price_range, volume
from core.models import AuditLog
from core.safety import is_my_list_path, safe_next, safe_referer
from deals.models import Deal, Review
from notifications.models import Notification


class PageSizeMixin:
    """Миксин: пагинация из GET-параметра page_size."""

    PAGE_SIZES = (10, 20, 50)
    DEFAULT_PAGE_SIZE = 10

    def get_page_size(self):
        try:
            size = int(self.request.GET.get("page_size", self.DEFAULT_PAGE_SIZE))
        except (TypeError, ValueError):
            size = self.DEFAULT_PAGE_SIZE
        return size if size in self.PAGE_SIZES else self.DEFAULT_PAGE_SIZE

    def get_paginate_by(self, queryset):
        return self.get_page_size()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.setdefault("page_size", self.get_page_size())
        ctx.setdefault("page_sizes", self.PAGE_SIZES)
        ctx.setdefault("min_page_size", self.PAGE_SIZES[0])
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

    Наследники задают public_status (статус для публичного показа) и
    owner_field («seller»/«buyer»).
    """

    public_status = ""
    owner_field = ""

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.is_authenticated:
            return qs.filter(Q(status=self.public_status) | Q(**{self.owner_field: user}))
        return qs.filter(status=self.public_status)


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
        messages.success(request, "Добавлено в избранное.", extra_tags="toast")
    else:
        fav.delete()
        messages.info(request, "Убрано из избранного.", extra_tags="toast")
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
    obj = get_object_or_404(model, pk=pk)
    if request.method != "POST":
        return redirect(list_url_name)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Укажите причину удаления.")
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


@login_required
def archive_view(request):
    """
    «Архив» — архивные объявления, запросы и завершённые сделки.

    Таблицы почти совпадали, различаясь лишь выводом цены, поэтому
    представление собирает единообразные секции (заголовок + колонки +
    готовые строки), а шаблон рисует их одним циклом.
    """
    user = request.user
    sections = []
    if not user.is_admin_role:
        archived_ads = list(
            Ad.objects.filter(seller=user, status=AdStatus.ARCHIVED).select_related("seller")
        )
        sections.append(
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
            )
        )
        archived_requests = list(
            BuyRequest.objects.filter(buyer=user, status=RequestStatus.ARCHIVED).select_related(
                "buyer"
            )
        )
        sections.append(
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
            )
        )
    deals = (
        Deal.objects.filter(Q(match__ad__seller=user) | Q(match__request__buyer=user))
        .distinct()
        .select_related("match__ad__seller", "match__request__buyer")
    )
    sections.append(
        _archive_section(
            "Завершённые сделки",
            "matching:list",
            "Мои совпадения",
            ("Товар", "Продавец", "Покупатель", "Объём", "Сумма", "Дата"),
            [
                (
                    deal.match.ad.product_name,
                    deal.match.ad.seller.email,
                    deal.match.request.buyer.email,
                    volume(deal.volume, deal.get_unit_display()),
                    money(deal.amount),
                    day(deal.created_at),
                )
                for deal in deals
            ],
            "Сделок пока нет.",
        )
    )
    return render(request, "core/archive.html", {"sections": sections})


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
        ctx["action_choices"] = (
            AuditLog.objects.order_by("action").values_list("action", flat=True).distinct()
        )
        ctx["filter_fields"] = [
            {
                "name": "action",
                "label": "Действие",
                "col": "col-md-4",
                "value": ctx["action_filter"],
                "choices": [(action, action) for action in ctx["action_choices"]],
                "empty_label": "все действия",
            },
            {
                "name": "actor",
                "label": "Кто (email или логин)",
                "col": "col-md-3",
                "value": ctx["actor_q"],
                "maxlength": 100,
            },
            {
                "name": "target",
                "label": "Объект",
                "col": "col-md-3",
                "value": ctx["target_q"],
                "placeholder": "например ads.ad или 12",
                "maxlength": 64,
            },
        ]
        ctx["filters_active"] = any(field.get("value") for field in ctx["filter_fields"])
        ctx["filter_submit_label"] = "Применить"
        ctx["filter_submit_col"] = "col-md-2"
        ctx["filter_reset_url"] = reverse("core:audit_log")
        return ctx
