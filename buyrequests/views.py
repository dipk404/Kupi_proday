"""
buyrequests/views.py — по аналогии с ads/views.py, но для запросов
покупателей.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView
from django_ratelimit.decorators import ratelimit

from accounts.models import User
from accounts.permissions import (
    AdminRequiredMixin,
    NotBannedMixin,
    ObjectOwnerRequiredMixin,
    TraderRequiredMixin,
    admin_required,
    object_owner_required,
)
from core.audit import log_action
from core.models import Complaint
from core.safety import safe_referer
from core.views import (
    FilterListView,
    PageSizeMixin,
    detail_specs,
    favorites_table,
    moderation_table,
)
from notifications.models import Notification, NotificationType

from .forms import BuyRequestFilterForm, BuyRequestForm
from .models import BuyRequest, FavoriteRequest, RequestStatus


class BuyRequestListView(FilterListView):
    model = BuyRequest
    template_name = "buyrequests/request_list.html"
    context_object_name = "requests"
    owner_field = "buyer"
    public_status = RequestStatus.ACTIVE
    filter_form_class = BuyRequestFilterForm
    list_url_name = "buyrequests:list"
    status_choices = RequestStatus
    default_status = "active"

    def _apply_filters(self, qs):
        self.filter_form = self.filter_form_class(self.request.GET or None)
        if self.filter_form.is_valid():
            data = self.filter_form.cleaned_data
            if data.get("category"):
                qs = qs.filter(category=data["category"])
            if data.get("product"):
                qs = qs.filter(product_name__icontains=data["product"])
            if data.get("price_from") is not None:
                qs = qs.filter(price_max__gte=data["price_from"])
            if data.get("price_to") is not None:
                qs = qs.filter(price_min__lte=data["price_to"])
            if data.get("payment_method"):
                qs = qs.filter(payment_method=data["payment_method"])
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.request.user.is_authenticated:
            from .models import FavoriteRequest

            ctx["favorite_request_ids"] = set(
                FavoriteRequest.objects.filter(user=self.request.user).values_list(
                    "request_id", flat=True
                )
            )
        else:
            ctx["favorite_request_ids"] = set()
        return ctx


class BuyRequestDetailView(DetailView):
    model = BuyRequest
    template_name = "buyrequests/request_detail.html"
    context_object_name = "req"

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.user.is_authenticated:
            return qs.filter(
                models.Q(status=RequestStatus.ACTIVE) | models.Q(buyer=self.request.user)
            )
        return qs.filter(status=RequestStatus.ACTIVE)

    def get_context_data(self, **kwargs):
        from deals.models import Review

        ctx = super().get_context_data(**kwargs)
        buyer = self.object.buyer
        ctx["spec_rows"] = detail_specs(self.object)
        ctx["buyer_reviews_count"] = Review.objects.filter(target=buyer).count()
        ctx["buyer_requests_count"] = BuyRequest.objects.filter(
            buyer=buyer, status=RequestStatus.ACTIVE
        ).count()
        if self.request.user.is_authenticated:
            ctx["is_favorited"] = FavoriteRequest.objects.filter(
                user=self.request.user, request=self.object
            ).exists()
        return ctx


class BuyRequestCreateView(NotBannedMixin, TraderRequiredMixin, CreateView):
    model = BuyRequest
    form_class = BuyRequestForm
    template_name = "buyrequests/request_form.html"
    success_url = reverse_lazy("buyrequests:my_requests")

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if (
            request.user.is_authenticated
            and request.method == "GET"
            and not request.user.first_name.strip()
        ):
            messages.warning(
                request,
                "Чтобы разместить запрос, сначала укажите ваше имя в настройках профиля.",
            )
            return redirect("accounts:settings")
        return response

    def form_valid(self, form):
        form.instance.buyer = self.request.user
        response = super().form_valid(form)
        admins = list(User.objects.filter(role=User.Role.ADMIN))
        for admin in admins:
            Notification.objects.create(
                user=admin,
                notif_type=NotificationType.NEW_REQUEST_PENDING,
                buy_request=self.object,
                text=f"Новый запрос «{self.object.product_name}» ожидает модерации.",
            )
        if not admins:
            messages.warning(
                self.request,
                "Запрос отправлен на модерацию, но в системе нет "
                "администраторов — уведомить о нём некого.",
            )
        messages.success(
            self.request,
            "Запрос отправлен на модерацию и появится в общем списке "
            "после проверки администратором.",
        )
        return response


class RequestOwnerMixin(ObjectOwnerRequiredMixin):
    owner_field = "buyer"


class BuyRequestUpdateView(RequestOwnerMixin, UpdateView):
    model = BuyRequest
    form_class = BuyRequestForm
    template_name = "buyrequests/request_form.html"
    success_url = reverse_lazy("buyrequests:my_requests")

    def form_valid(self, form):
        form.instance.status = RequestStatus.MODERATION
        messages.success(self.request, "Изменения сохранены и отправлены на модерацию.")
        return super().form_valid(form)


class RequestDeletePermissionMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        req = self.get_object()
        return (
            self.request.user.is_superuser
            or self.request.user.is_admin_role
            or req.buyer_id == self.request.user.id
        )


class BuyRequestDeleteView(RequestDeletePermissionMixin, DeleteView):
    object = None

    model = BuyRequest
    template_name = "buyrequests/request_confirm_delete.html"

    def _safe_next(self):
        next_url = self.request.GET.get("next") or self.request.POST.get("next")
        if next_url and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return next_url
        return reverse_lazy("buyrequests:my_requests")

    def get_success_url(self):
        return self._safe_next()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cancel_url"] = self._safe_next()
        return ctx

    def form_valid(self, form):
        is_admin_action = self.request.user.is_admin_role or self.request.user.is_superuser
        if is_admin_action and self.object.buyer_id != self.request.user.id:
            messages.success(self.request, "Запрос удалён администратором.")
        else:
            messages.success(self.request, "Запрос полностью удалён.")
        return super().form_valid(form)

    def get_object(self, queryset=None):
        if self.object is None:
            self.object = super().get_object(queryset)
        return self.object


@object_owner_required(BuyRequest, "buyer", "buyrequests:my_requests", select_related=("buyer",))
def request_archive_toggle_view(request, pk, obj):
    if request.method != "POST":
        return redirect("buyrequests:my_requests")
    if obj.status == RequestStatus.ARCHIVED:
        obj.unarchive()
        messages.success(request, "Запрос возвращён из архива.")
    else:
        obj.archive()
        messages.success(request, "Запрос перенесён в архив.")
    return redirect("buyrequests:my_requests")


@ratelimit(key="user", rate="10/h", method="POST", block=True)
@require_POST
@login_required
def request_complain_view(request, pk):
    obj = get_object_or_404(BuyRequest, pk=pk)
    if request.user == obj.buyer:
        messages.error(request, "Нельзя пожаловаться на свой же запрос.")
        return redirect("buyrequests:detail", pk=pk)
    if obj.status != RequestStatus.ACTIVE:
        messages.error(request, "На этот запрос нельзя пожаловаться.")
        return redirect("buyrequests:detail", pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Опишите суть жалобы.")
        return redirect("buyrequests:detail", pk=pk)

    content_type = ContentType.objects.get_for_model(BuyRequest)
    if Complaint.objects.filter(
        user=request.user, content_type=content_type, object_id=obj.pk
    ).exists():
        messages.error(request, "Вы уже отправили жалобу на этот запрос.")
        return redirect("buyrequests:detail", pk=pk)

    Complaint.objects.create(user=request.user, content_object=obj, reason=reason)
    obj.has_pending_complaint = True
    obj.save(update_fields=["has_pending_complaint"])

    admins = list(User.objects.filter(role=User.Role.ADMIN))
    if not admins:
        messages.warning(request, "Жалоба принята, но в системе нет администраторов.")
        return redirect("buyrequests:detail", pk=pk)

    for admin in admins:
        Notification.objects.create(
            user=admin,
            notif_type=NotificationType.COMPLAINT_RECEIVED,
            buy_request=obj,
            text=(f"Жалоба от {request.user.username} на запрос «{obj.product_name}»: {reason}"),
        )
    messages.success(request, "Жалоба отправлена администратору.")
    return redirect("buyrequests:detail", pk=pk)


# --- Модерация запросов (Администратор) -----------------------------------------


@admin_required
def request_admin_delete_view(request, pk):
    obj = get_object_or_404(BuyRequest, pk=pk)
    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Укажите причину удаления.")
            return redirect(safe_referer(request, "buyrequests:list"))
        buyer, product_name = obj.buyer, obj.product_name
        status_before = obj.status
        obj_pk = obj.pk
        obj.delete()
        Notification.objects.create(
            user=buyer,
            notif_type=NotificationType.REQUEST_DELETED_BY_ADMIN,
            text=f"Ваш запрос «{product_name}» удалён администратором. Причина: {reason}",
        )
        log_action(
            request,
            "request.delete_by_admin",
            None,
            target_type="buyrequests.buyrequest",
            target_id=obj_pk,
            product_name=product_name,
            previous_status=status_before,
            reason=reason,
        )
        messages.success(request, "Запрос удалён, покупатель уведомлён.")
    return redirect("buyrequests:list")


@method_decorator(never_cache, name="dispatch")
class RequestModerationListView(AdminRequiredMixin, PageSizeMixin, ListView):
    model = BuyRequest
    template_name = "buyrequests/request_moderation_list.html"
    context_object_name = "requests"

    def get_queryset(self):
        return (
            BuyRequest.objects.filter(
                Q(status=RequestStatus.MODERATION) | Q(has_pending_complaint=True)
            )
            .select_related("buyer")
            .distinct()
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            moderation_table(
                title="Запросы на модерации",
                objects=ctx["requests"],
                owner_field="buyer",
                detail_url_name="buyrequests:detail",
                approve_url_name="buyrequests:moderate_approve",
                reject_url_name="buyrequests:moderate_reject",
                modal_title="Отклонить запрос?",
                empty="Нет запросов на модерации.",
            )
        )
        return ctx


@require_POST
@admin_required
def request_moderate_approve_view(request, pk):
    """
    «Одобрить» для строки на модерации и «Оставить» для жалобы.

    Запрос в статусе MODERATION активируется, его автор получает
    уведомление. Для строки, попавшей в список из-за жалобы, статус не
    меняется — архивный или отклонённый запрос не возвращается в работу.
    """
    obj = get_object_or_404(BuyRequest, pk=pk)
    was_complaint = obj.has_pending_complaint
    previous_status = obj.status

    if obj.status == RequestStatus.MODERATION:
        obj.activate()
        obj.has_pending_complaint = False
        obj.save(update_fields=["has_pending_complaint"])
        Notification.objects.create(
            user=obj.buyer,
            notif_type=NotificationType.REQUEST_APPROVED,
            buy_request=obj,
            text=f"Ваш запрос «{obj.product_name}» одобрен администратором.",
        )
        log_action(
            request,
            "request.publish",
            obj,
            previous_status=previous_status,
            was_complaint=was_complaint,
        )
        messages.success(request, f"Запрос «{obj.product_name}» активирован.")
    else:
        if was_complaint:
            obj.has_pending_complaint = False
            obj.save(update_fields=["has_pending_complaint"])
        log_action(
            request,
            "request.complaint_dismissed",
            obj,
            status=previous_status,
        )
        messages.success(
            request,
            f"Жалоба на запрос «{obj.product_name}» снята, статус не изменён.",
        )
    return redirect("buyrequests:moderation")


@require_POST
@admin_required
def request_moderate_reject_view(request, pk):
    obj = get_object_or_404(BuyRequest, pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Укажите причину отклонения.")
        return redirect("buyrequests:moderation")
    previous_status = obj.status
    was_complaint = obj.has_pending_complaint
    obj.reject()
    obj.has_pending_complaint = False
    obj.save(update_fields=["has_pending_complaint"])
    Notification.objects.create(
        user=obj.buyer,
        notif_type=NotificationType.REQUEST_REJECTED,
        buy_request=obj,
        text=f"Ваш запрос «{obj.product_name}» отклонён. Причина: {reason}",
    )
    log_action(
        request,
        "request.reject",
        obj,
        previous_status=previous_status,
        reason=reason,
        was_complaint=was_complaint,
    )
    messages.info(request, f"Запрос «{obj.product_name}» отклонён.")
    return redirect("buyrequests:moderation")


@login_required
def request_toggle_favorite_view(request, pk):
    if request.method != "POST":
        return redirect("buyrequests:list")
    obj = get_object_or_404(BuyRequest, pk=pk, status=RequestStatus.ACTIVE)
    from .models import FavoriteRequest

    fav, created = FavoriteRequest.objects.get_or_create(user=request.user, request=obj)
    if not created:
        fav.delete()
        messages.info(request, "Убрано из избранного.")
    else:
        messages.success(request, "Добавлено в избранное.")
    return redirect(safe_referer(request, "buyrequests:list"))


@login_required
def favorites_view(request):
    from .models import FavoriteRequest

    favorites = FavoriteRequest.objects.filter(user=request.user).select_related("request")
    return render(
        request,
        "buyrequests/favorites.html",
        favorites_table(
            title="Избранное — Запросы",
            entries=[(favorite.request, favorite.created_at) for favorite in favorites],
            detail_url_name="buyrequests:detail",
            toggle_url_name="buyrequests:toggle_favorite",
            empty="Нет избранных запросов.",
            catalog_url_name="buyrequests:list",
        ),
    )
