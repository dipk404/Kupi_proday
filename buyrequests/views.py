"""
buyrequests/views.py — по аналогии с ads/views.py, но для запросов
покупателей.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, UpdateView
from django_ratelimit.decorators import ratelimit

from accounts.permissions import (
    NotBannedMixin,
    ObjectOwnerRequiredMixin,
    OwnerOrAdminRequiredMixin,
    TraderRequiredMixin,
    admin_required,
    object_owner_required,
)
from core.audit import log_action
from core.choices import PaymentMethod, payments_intersect
from core.complaints import complaint_limit_error
from core.limits import (
    REQUEST_CREATE_RATE,
    REQUEST_UPDATE_RATE,
    TEXT_MAX,
    TOO_MANY_REQUESTS,
    check_text,
)
from core.models import Complaint
from core.ratelimits import method_post_limit
from core.search import product_search
from core.validators import plain_text_error
from core.views import (
    FilterListView,
    IdempotentDeleteMixin,
    ModerationListView,
    RequireFirstNameMixin,
    SafeNextDeleteViewMixin,
    VisibleDetailViewMixin,
    admin_delete_view,
    detail_specs,
    toggle_favorite,
)
from deals.models import Review
from notifications.models import Notification, NotificationType
from notifications.services import notify_admins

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
    my_list_section = "requests"

    def _apply_filters(self, qs):
        self.filter_form = self.filter_form_class(self.request.GET)
        form = self.filter_form
        form.is_valid()
        raw_product = self.request.GET.get("product", "")
        if "product" in form.errors and raw_product:
            return qs.none()
        data = form.cleaned_data
        if data.get("product"):
            qs = product_search(qs, data["product"])
        if data.get("price_from") is not None:
            qs = qs.filter(price_max__gte=data["price_from"])
        if data.get("price_to") is not None:
            qs = qs.filter(price_min__lte=data["price_to"])
        if data.get("payment_method"):
            methods = [
                method.value
                for method in PaymentMethod
                if payments_intersect(method.value, data["payment_method"])
            ]
            qs = qs.filter(payment_method__in=methods)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.request.user.is_authenticated:
            ctx["favorite_request_ids"] = set(
                FavoriteRequest.objects.filter(user=self.request.user).values_list(
                    "request_id", flat=True
                )
            )
        else:
            ctx["favorite_request_ids"] = set()
        return ctx


class BuyRequestDetailView(VisibleDetailViewMixin, DetailView):
    model = BuyRequest
    template_name = "buyrequests/request_detail.html"
    context_object_name = "req"
    public_status = RequestStatus.ACTIVE
    owner_field = "buyer"
    not_found_kind = "запроса"

    def get_context_data(self, **kwargs):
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


@method_post_limit(
    "request_create",
    REQUEST_CREATE_RATE,
    "user",
    TOO_MANY_REQUESTS,
    skip_superuser=True,
    skip_anonymous=True,
)
class BuyRequestCreateView(RequireFirstNameMixin, NotBannedMixin, TraderRequiredMixin, CreateView):
    model = BuyRequest
    form_class = BuyRequestForm
    template_name = "buyrequests/request_form.html"
    success_url = reverse_lazy("buyrequests:my_requests")
    document_label = "запрос"

    def form_valid(self, form):
        form.instance.buyer = self.request.user
        response = super().form_valid(form)
        admin_count = notify_admins(
            notif_type=NotificationType.NEW_REQUEST_PENDING,
            text=f"Новый запрос «{self.object.product_name}» ожидает модерации.",
            buy_request=self.object,
        )
        if not admin_count:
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


@method_post_limit(
    "request_update",
    REQUEST_UPDATE_RATE,
    "user",
    TOO_MANY_REQUESTS,
    skip_superuser=True,
    skip_anonymous=True,
)
class BuyRequestUpdateView(RequestOwnerMixin, UpdateView):
    model = BuyRequest
    form_class = BuyRequestForm
    template_name = "buyrequests/request_form.html"
    success_url = reverse_lazy("buyrequests:my_requests")

    def form_valid(self, form):
        form.instance.status = RequestStatus.MODERATION
        messages.success(self.request, "Изменения сохранены и отправлены на модерацию.")
        response = super().form_valid(form)
        notify_admins(
            notif_type=NotificationType.NEW_REQUEST_PENDING,
            text=f"Запрос «{self.object.product_name}» изменён и ожидает модерации.",
            buy_request=self.object,
        )
        return response


class BuyRequestDeleteView(
    IdempotentDeleteMixin, OwnerOrAdminRequiredMixin, SafeNextDeleteViewMixin, DeleteView
):
    owner_field = "buyer"
    fallback_url = "buyrequests:my_requests"
    admin_message = "Запрос удалён администратором."
    owner_message = "Запрос полностью удалён."

    model = BuyRequest
    template_name = "buyrequests/request_confirm_delete.html"


@object_owner_required(BuyRequest, "buyer", "buyrequests:my_requests", select_related=("buyer",))
def request_archive_toggle_view(request, pk, obj):
    if request.method != "POST":
        return redirect("buyrequests:my_requests")
    if obj.status == RequestStatus.ARCHIVED:
        if obj.unarchive():
            messages.success(request, "Запрос возвращён из архива.")
        else:
            messages.info(request, "Запрос отправлен на повторную модерацию.")
    elif obj.status == RequestStatus.MODERATION:
        messages.error(
            request,
            "Архивировать можно только после решения администратора (принять или отклонить).",
        )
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
    error = complaint_limit_error(request.user, obj)
    if error:
        messages.error(request, error)
        return redirect("buyrequests:detail", pk=pk)
    reason = request.POST.get("reason", "").strip()
    error = plain_text_error(reason, "Причина", multiline=True) or check_text(
        reason, "Причина", TEXT_MAX
    )
    if error:
        messages.error(request, error if reason else "Опишите суть жалобы.")
        return redirect("buyrequests:detail", pk=pk)

    Complaint.objects.create(user=request.user, content_object=obj, reason=reason)
    obj.has_pending_complaint = True
    obj.save(update_fields=["has_pending_complaint"])

    admin_count = notify_admins(
        notif_type=NotificationType.COMPLAINT_RECEIVED,
        text=(f"Жалоба от {request.user.username} на запрос «{obj.product_name}»: {reason}"),
        buy_request=obj,
    )
    if not admin_count:
        messages.warning(request, "Жалоба принята, но в системе нет администраторов.")
        return redirect("buyrequests:detail", pk=pk)
    messages.success(request, "Жалоба отправлена администратору.")
    return redirect("buyrequests:detail", pk=pk)


# --- Модерация запросов (Администратор) -----------------------------------------


@admin_required
def request_admin_delete_view(request, pk):
    return admin_delete_view(
        request,
        pk,
        model=BuyRequest,
        owner_field="buyer",
        list_url_name="buyrequests:list",
        action="request.delete_by_admin",
        target_type="buyrequests.buyrequest",
        notification_type=NotificationType.REQUEST_DELETED_BY_ADMIN,
        notification_text="Ваш запрос «{name}» удалён администратором. Причина: {reason}",
        success_message="Запрос удалён, пользователь уведомлён.",
    )


class RequestModerationListView(ModerationListView):
    model = BuyRequest
    template_name = "buyrequests/request_moderation_list.html"
    context_object_name = "requests"
    owner_field = "buyer"
    moderation_status = RequestStatus.MODERATION
    moderation_title = "Запросы на модерации"
    kind = "request"
    detail_url_name = "buyrequests:detail"
    approve_url_name = "buyrequests:moderate_approve"
    reject_url_name = "buyrequests:moderate_reject"
    modal_title = "Отклонить запрос?"
    empty = "Нет запросов на модерации."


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
    error = plain_text_error(reason, "Причина", multiline=True) or check_text(
        reason, "Причина", TEXT_MAX
    )
    if error:
        messages.error(request, error if reason else "Укажите причину отклонения.")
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
    return toggle_favorite(
        request,
        pk,
        model=BuyRequest,
        status=RequestStatus.ACTIVE,
        favorite_model=FavoriteRequest,
        field="request",
        list_url_name="buyrequests:list",
    )


@login_required
def favorites_view(request):
    """Старый адрес живёт как редирект на единый раздел избранного."""
    return redirect(f"{reverse('core:favorites')}?tab=requests")
