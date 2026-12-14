"""
ads/views.py

AdListView    — Экран 3 (LABA_21.html): список предложений продавцов
                с фильтрами и пагинацией. Публично доступен (видны
                только объявления со статусом «Опубликовано»), кроме
                продавца, который на странице «Мои предложения» видит
                все свои объявления независимо от статуса.
AdCreateView  — Экран 2: форма добавления предложения (только продавец).
AdUpdateView  — тот же Экран 2 в режиме редактирования (только автор).
AdDeleteView  — полное удаление (только автор). Архивация выполняется
                отдельным простым представлением ad_archive_view.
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
    AD_CREATE_RATE,
    AD_UPDATE_RATE,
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
    RequestFormKwargsMixin,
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

from .forms import AdFilterForm, AdForm
from .models import Ad, AdStatus, FavoriteAd


class AdListView(FilterListView):
    model = Ad
    template_name = "ads/ad_list.html"
    context_object_name = "ads"
    owner_field = "seller"
    public_status = AdStatus.PUBLISHED
    filter_form_class = AdFilterForm
    list_url_name = "ads:list"
    status_choices = AdStatus
    default_status = "published"
    my_list_section = "ads"

    def _apply_filters(self, qs):
        self.filter_form = self.filter_form_class(self.request.GET)
        form = self.filter_form
        form.is_valid()
        raw_product = self.request.GET.get("product", "")
        if "product" in form.errors and raw_product:
            # Невалидный непустой поиск не должен порождать SELECT по таблице
            # объявлений: результат пустой, а не «все товары».
            return qs.none()
        # Ошибка под полем «Товар» не отменяет остальные фильтры: они уже
        # очищены и применяются даже при невалидной форме целиком.
        data = form.cleaned_data
        if data.get("product"):
            qs = product_search(qs, data["product"])
        if data.get("price_from") is not None:
            qs = qs.filter(price__gte=data["price_from"])
        if data.get("price_to") is not None:
            qs = qs.filter(price__lte=data["price_to"])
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
            ctx["favorite_ad_ids"] = set(
                FavoriteAd.objects.filter(user=self.request.user).values_list("ad_id", flat=True)
            )
        else:
            ctx["favorite_ad_ids"] = set()
        return ctx


class AdDetailView(VisibleDetailViewMixin, DetailView):
    model = Ad
    template_name = "ads/ad_detail.html"
    context_object_name = "ad"
    public_status = AdStatus.PUBLISHED
    owner_field = "seller"
    not_found_kind = "объявления"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        seller = self.object.seller
        ctx["spec_rows"] = detail_specs(self.object)
        ctx["seller_reviews_count"] = Review.objects.filter(target=seller).count()
        ctx["seller_ads_count"] = Ad.objects.filter(
            seller=seller, status=AdStatus.PUBLISHED
        ).count()
        if self.request.user.is_authenticated:
            ctx["is_favorited"] = FavoriteAd.objects.filter(
                user=self.request.user, ad=self.object
            ).exists()
        return ctx


@method_post_limit(
    "ad_create",
    AD_CREATE_RATE,
    "user",
    TOO_MANY_REQUESTS,
    skip_superuser=True,
    skip_anonymous=True,
)
class AdCreateView(
    RequireFirstNameMixin, NotBannedMixin, TraderRequiredMixin, RequestFormKwargsMixin, CreateView
):
    model = Ad
    form_class = AdForm
    template_name = "ads/ad_form.html"
    success_url = reverse_lazy("ads:my_ads")
    document_label = "объявление"

    def form_valid(self, form):
        form.instance.seller = self.request.user
        response = super().form_valid(form)
        admin_count = notify_admins(
            notif_type=NotificationType.NEW_AD_PENDING,
            text=f"Новое объявление «{self.object.product_name}» ожидает модерации.",
            ad=self.object,
        )
        if not admin_count:
            messages.warning(
                self.request,
                "Предложение отправлено на модерацию, но в системе нет "
                "администраторов — уведомить о нём некого.",
            )
        messages.success(
            self.request,
            "Предложение отправлено на модерацию и появится в общем списке "
            "после проверки администратором.",
        )
        return response


class AdOwnerMixin(ObjectOwnerRequiredMixin):
    owner_field = "seller"


@method_post_limit(
    "ad_update",
    AD_UPDATE_RATE,
    "user",
    TOO_MANY_REQUESTS,
    skip_superuser=True,
    skip_anonymous=True,
)
class AdUpdateView(AdOwnerMixin, RequestFormKwargsMixin, UpdateView):
    model = Ad
    form_class = AdForm
    template_name = "ads/ad_form.html"
    success_url = reverse_lazy("ads:my_ads")

    def form_valid(self, form):
        # После правки объявление снова уходит на модерацию.
        form.instance.status = AdStatus.MODERATION
        messages.success(self.request, "Изменения сохранены и отправлены на модерацию.")
        response = super().form_valid(form)
        notify_admins(
            notif_type=NotificationType.NEW_AD_PENDING,
            text=f"Объявление «{self.object.product_name}» изменено и ожидает модерации.",
            ad=self.object,
        )
        return response


class AdDeleteView(
    IdempotentDeleteMixin, OwnerOrAdminRequiredMixin, SafeNextDeleteViewMixin, DeleteView
):
    """Полное удаление (используется при отказе от услуг, п. ТЗ)."""

    owner_field = "seller"
    fallback_url = "ads:my_ads"
    admin_message = "Объявление удалено администратором."
    owner_message = "Объявление полностью удалено."

    model = Ad
    template_name = "ads/ad_confirm_delete.html"


@object_owner_required(Ad, "seller", "ads:my_ads", select_related=("seller",))
def ad_archive_toggle_view(request, pk, obj):
    if request.method != "POST":
        return redirect("ads:my_ads")
    if obj.status == AdStatus.ARCHIVED:
        if obj.unarchive():
            messages.success(request, "Объявление возвращено из архива.")
        else:
            messages.info(request, "Предложение отправлено на повторную модерацию.")
    elif obj.status == AdStatus.MODERATION:
        messages.error(
            request,
            "Архивировать можно только после решения администратора (принять или отклонить).",
        )
    else:
        obj.archive()
        messages.success(request, "Объявление перенесено в архив.")
    return redirect("ads:my_ads")


@ratelimit(key="user", rate="10/h", method="POST", block=True)
@require_POST
@login_required
def ad_complain_view(request, pk):
    ad = get_object_or_404(Ad, pk=pk)
    if request.user == ad.seller:
        messages.error(request, "Нельзя пожаловаться на своё же объявление.")
        return redirect("ads:detail", pk=pk)
    if ad.status != AdStatus.PUBLISHED:
        messages.error(request, "На это объявление нельзя пожаловаться.")
        return redirect("ads:detail", pk=pk)
    error = complaint_limit_error(request.user, ad)
    if error:
        messages.error(request, error)
        return redirect("ads:detail", pk=pk)
    reason = request.POST.get("reason", "").strip()
    error = plain_text_error(reason, "Причина", multiline=True) or check_text(
        reason, "Причина", TEXT_MAX
    )
    if error:
        messages.error(request, error if reason else "Опишите суть жалобы.")
        return redirect("ads:detail", pk=pk)

    Complaint.objects.create(user=request.user, content_object=ad, reason=reason)
    ad.has_pending_complaint = True
    ad.save(update_fields=["has_pending_complaint"])

    admin_count = notify_admins(
        notif_type=NotificationType.COMPLAINT_RECEIVED,
        text=(f"Жалоба от {request.user.username} на объявление «{ad.product_name}»: {reason}"),
        ad=ad,
    )
    if not admin_count:
        messages.warning(request, "Жалоба принята, но в системе нет администраторов.")
        return redirect("ads:detail", pk=pk)
    messages.success(request, "Жалоба отправлена администратору.")
    return redirect("ads:detail", pk=pk)


# --- Модерация объявлений (Администратор, ТЗ ЛР2-3 п.1.1.1) --------------------


@admin_required
def ad_admin_delete_view(request, pk):
    return admin_delete_view(
        request,
        pk,
        model=Ad,
        owner_field="seller",
        list_url_name="ads:list",
        action="ad.delete_by_admin",
        target_type="ads.ad",
        notification_type=NotificationType.AD_DELETED_BY_ADMIN,
        notification_text=("Ваше объявление «{name}» удалено администратором. Причина: {reason}"),
        success_message="Объявление удалено, пользователь уведомлён.",
    )


class AdModerationListView(ModerationListView):
    model = Ad
    template_name = "ads/ad_moderation_list.html"
    context_object_name = "ads"
    owner_field = "seller"
    moderation_status = AdStatus.MODERATION
    moderation_title = "Объявления на модерации"
    kind = "ad"
    detail_url_name = "ads:detail"
    approve_url_name = "ads:moderate_approve"
    reject_url_name = "ads:moderate_reject"
    modal_title = "Отклонить объявление?"
    empty = "Нет объявлений на модерации."


@require_POST
@admin_required
def ad_moderate_approve_view(request, pk):
    """
    «Одобрить» для строки на модерации и «Оставить» для жалобы.

    Объявление, ожидающее модерации (status = MODERATION), публикуется, его
    автор получает уведомление. Если же строка попала в список из-за жалобы,
    статус не меняется — жалоба просто снимается: архивное или уже
    отклонённое объявление не должно возвращаться на публикацию.
    """
    ad = get_object_or_404(Ad, pk=pk)
    was_complaint = ad.has_pending_complaint
    previous_status = ad.status

    if ad.status == AdStatus.MODERATION:
        ad.publish()
        ad.has_pending_complaint = False
        ad.save(update_fields=["has_pending_complaint"])
        Notification.objects.create(
            user=ad.seller,
            notif_type=NotificationType.AD_APPROVED,
            ad=ad,
            text=f"Ваше объявление «{ad.product_name}» одобрено администратором.",
        )
        log_action(
            request,
            "ad.publish",
            ad,
            previous_status=previous_status,
            was_complaint=was_complaint,
        )
        messages.success(request, f"Объявление «{ad.product_name}» опубликовано.")
    else:
        if was_complaint:
            ad.has_pending_complaint = False
            ad.save(update_fields=["has_pending_complaint"])
        log_action(
            request,
            "ad.complaint_dismissed",
            ad,
            status=previous_status,
        )
        messages.success(
            request,
            f"Жалоба на объявление «{ad.product_name}» снята, статус не изменён.",
        )
    return redirect("ads:moderation")


@require_POST
@admin_required
def ad_moderate_reject_view(request, pk):
    ad = get_object_or_404(Ad, pk=pk)
    reason = request.POST.get("reason", "").strip()
    error = plain_text_error(reason, "Причина", multiline=True) or check_text(
        reason, "Причина", TEXT_MAX
    )
    if error:
        messages.error(request, error if reason else "Укажите причину отклонения.")
        return redirect("ads:moderation")
    previous_status = ad.status
    was_complaint = ad.has_pending_complaint
    ad.reject()
    ad.has_pending_complaint = False
    ad.save(update_fields=["has_pending_complaint"])
    Notification.objects.create(
        user=ad.seller,
        notif_type=NotificationType.AD_REJECTED,
        ad=ad,
        text=f"Ваше объявление «{ad.product_name}» отклонено. Причина: {reason}",
    )
    log_action(
        request,
        "ad.reject",
        ad,
        previous_status=previous_status,
        reason=reason,
        was_complaint=was_complaint,
    )
    messages.info(request, f"Объявление «{ad.product_name}» отклонено.")
    return redirect("ads:moderation")


@login_required
def ad_toggle_favorite_view(request, pk):
    return toggle_favorite(
        request,
        pk,
        model=Ad,
        status=AdStatus.PUBLISHED,
        favorite_model=FavoriteAd,
        field="ad",
        list_url_name="ads:list",
    )


@login_required
def favorites_view(request):
    """Старый адрес живёт как редирект на единый раздел избранного."""
    return redirect(f"{reverse('core:favorites')}?tab=ads")
