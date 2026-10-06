"""
ads/views.py

AdListView    — Экран 3 (LABA_21.html): список предложений продавцов
                с фильтрами и пагинацией. Публично доступен (видны
                только объявления со статусом «Опубликовано»), кроме
                продавца, который на странице «Мои объявления» видит
                все свои объявления независимо от статуса.
AdCreateView  — Экран 2: форма добавления предложения (только продавец).
AdUpdateView  — тот же Экран 2 в режиме редактирования (только автор).
AdDeleteView  — полное удаление (только автор). Архивация выполняется
                отдельным простым представлением ad_archive_view.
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

    def _apply_filters(self, qs):
        self.filter_form = self.filter_form_class(self.request.GET or None)
        if self.filter_form.is_valid():
            data = self.filter_form.cleaned_data
            if data.get("category"):
                qs = qs.filter(category=data["category"])
            if data.get("product"):
                qs = qs.filter(product_name__icontains=data["product"])
            if data.get("price_from") is not None:
                qs = qs.filter(price__gte=data["price_from"])
            if data.get("price_to") is not None:
                qs = qs.filter(price__lte=data["price_to"])
            if data.get("payment_method"):
                qs = qs.filter(payment_method=data["payment_method"])
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.request.user.is_authenticated:
            from .models import FavoriteAd

            ctx["favorite_ad_ids"] = set(
                FavoriteAd.objects.filter(user=self.request.user).values_list("ad_id", flat=True)
            )
        else:
            ctx["favorite_ad_ids"] = set()
        return ctx


class AdDetailView(DetailView):
    model = Ad
    template_name = "ads/ad_detail.html"
    context_object_name = "ad"

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.user.is_authenticated:
            return qs.filter(
                models.Q(status=AdStatus.PUBLISHED) | models.Q(seller=self.request.user)
            )
        return qs.filter(status=AdStatus.PUBLISHED)

    def get_context_data(self, **kwargs):
        from deals.models import Review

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


class AdCreateView(NotBannedMixin, TraderRequiredMixin, CreateView):
    model = Ad
    form_class = AdForm
    template_name = "ads/ad_form.html"
    success_url = reverse_lazy("ads:my_ads")

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if (
            request.user.is_authenticated
            and request.method == "GET"
            and not request.user.first_name.strip()
        ):
            messages.warning(
                request,
                "Чтобы разместить объявление, сначала укажите ваше имя в настройках профиля.",
            )
            return redirect("accounts:settings")
        return response

    def form_valid(self, form):
        form.instance.seller = self.request.user
        response = super().form_valid(form)
        admins = list(User.objects.filter(role=User.Role.ADMIN))
        for admin in admins:
            Notification.objects.create(
                user=admin,
                notif_type=NotificationType.NEW_AD_PENDING,
                ad=self.object,
                text=f"Новое объявление «{self.object.product_name}» ожидает модерации.",
            )
        if not admins:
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


class AdUpdateView(AdOwnerMixin, UpdateView):
    model = Ad
    form_class = AdForm
    template_name = "ads/ad_form.html"
    success_url = reverse_lazy("ads:my_ads")

    def form_valid(self, form):
        # После правки объявление снова уходит на модерацию.
        form.instance.status = AdStatus.MODERATION
        messages.success(self.request, "Изменения сохранены и отправлены на модерацию.")
        return super().form_valid(form)


class AdDeletePermissionMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        ad = self.get_object()
        return (
            self.request.user.is_superuser
            or self.request.user.is_admin_role
            or ad.seller_id == self.request.user.id
        )


class AdDeleteView(AdDeletePermissionMixin, DeleteView):
    """Полное удаление (используется при отказе от услуг, п. ТЗ)."""

    object = None

    model = Ad
    template_name = "ads/ad_confirm_delete.html"

    def _safe_next(self):
        next_url = self.request.GET.get("next") or self.request.POST.get("next")
        if next_url and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return next_url
        return reverse_lazy("ads:my_ads")

    def get_success_url(self):
        return self._safe_next()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cancel_url"] = self._safe_next()
        return ctx

    def form_valid(self, form):
        is_admin_action = self.request.user.is_admin_role or self.request.user.is_superuser
        if is_admin_action and self.object.seller_id != self.request.user.id:
            messages.success(self.request, "Объявление удалено администратором.")
        else:
            messages.success(self.request, "Объявление полностью удалено.")
        return super().form_valid(form)

    def get_object(self, queryset=None):
        if self.object is None:
            self.object = super().get_object(queryset)
        return self.object


@object_owner_required(Ad, "seller", "ads:my_ads", select_related=("seller",))
def ad_archive_toggle_view(request, pk, obj):
    if request.method != "POST":
        return redirect("ads:my_ads")
    if obj.status == AdStatus.ARCHIVED:
        obj.unarchive()
        messages.success(request, "Объявление возвращено из архива.")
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
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Опишите суть жалобы.")
        return redirect("ads:detail", pk=pk)

    content_type = ContentType.objects.get_for_model(Ad)
    if Complaint.objects.filter(
        user=request.user, content_type=content_type, object_id=ad.pk
    ).exists():
        messages.error(request, "Вы уже отправили жалобу на это объявление.")
        return redirect("ads:detail", pk=pk)

    Complaint.objects.create(user=request.user, content_object=ad, reason=reason)
    ad.has_pending_complaint = True
    ad.save(update_fields=["has_pending_complaint"])

    admins = list(User.objects.filter(role=User.Role.ADMIN))
    if not admins:
        messages.warning(request, "Жалоба принята, но в системе нет администраторов.")
        return redirect("ads:detail", pk=pk)

    for admin in admins:
        Notification.objects.create(
            user=admin,
            notif_type=NotificationType.COMPLAINT_RECEIVED,
            ad=ad,
            text=(f"Жалоба от {request.user.username} на объявление «{ad.product_name}»: {reason}"),
        )
    messages.success(request, "Жалоба отправлена администратору.")
    return redirect("ads:detail", pk=pk)


# --- Модерация объявлений (Администратор, ТЗ ЛР2-3 п.1.1.1) --------------------


@admin_required
def ad_admin_delete_view(request, pk):
    ad = get_object_or_404(Ad, pk=pk)
    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Укажите причину удаления.")
            return redirect(safe_referer(request, "ads:list"))
        seller, product_name = ad.seller, ad.product_name
        status_before = ad.status
        ad_pk = ad.pk
        ad.delete()
        Notification.objects.create(
            user=seller,
            notif_type=NotificationType.AD_DELETED_BY_ADMIN,
            text=f"Ваше объявление «{product_name}» удалено администратором. Причина: {reason}",
        )
        log_action(
            request,
            "ad.delete_by_admin",
            None,
            target_type="ads.ad",
            target_id=ad_pk,
            product_name=product_name,
            previous_status=status_before,
            reason=reason,
        )
        messages.success(request, "Объявление удалено, продавец уведомлён.")
    return redirect("ads:list")


@method_decorator(never_cache, name="dispatch")
class AdModerationListView(AdminRequiredMixin, PageSizeMixin, ListView):
    model = Ad
    template_name = "ads/ad_moderation_list.html"
    context_object_name = "ads"

    def get_queryset(self):
        return (
            Ad.objects.filter(Q(status=AdStatus.MODERATION) | Q(has_pending_complaint=True))
            .select_related("seller")
            .distinct()
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            moderation_table(
                title="Объявления на модерации",
                objects=ctx["ads"],
                owner_field="seller",
                detail_url_name="ads:detail",
                approve_url_name="ads:moderate_approve",
                reject_url_name="ads:moderate_reject",
                modal_title="Отклонить объявление?",
                empty="Нет объявлений на модерации.",
            )
        )
        return ctx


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
    if not reason:
        messages.error(request, "Укажите причину отклонения.")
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
    if request.method != "POST":
        return redirect("ads:list")
    ad = get_object_or_404(Ad, pk=pk, status=AdStatus.PUBLISHED)
    from .models import FavoriteAd

    fav, created = FavoriteAd.objects.get_or_create(user=request.user, ad=ad)
    if not created:
        fav.delete()
        messages.info(request, "Убрано из избранного.")
    else:
        messages.success(request, "Добавлено в избранное.")
    return redirect(safe_referer(request, "ads:list"))


@login_required
def favorites_view(request):
    from .models import FavoriteAd

    favorites = FavoriteAd.objects.filter(user=request.user).select_related("ad")
    return render(
        request,
        "ads/favorites.html",
        favorites_table(
            title="Избранное — Предложения",
            entries=[(favorite.ad, favorite.created_at) for favorite in favorites],
            detail_url_name="ads:detail",
            toggle_url_name="ads:toggle_favorite",
            empty="Нет избранных объявлений.",
            catalog_url_name="ads:list",
        ),
    )
