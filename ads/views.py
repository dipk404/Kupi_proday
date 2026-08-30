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
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from accounts.permissions import AdminRequiredMixin, SellerRequiredMixin

from .forms import AdFilterForm, AdForm
from .models import Ad, AdStatus


class AdListView(ListView):
    model = Ad
    template_name = "ads/ad_list.html"
    context_object_name = "ads"
    mine_only = False

    def get_paginate_by(self, queryset):
        try:
            size = int(self.request.GET.get("page_size", 10))
        except (TypeError, ValueError):
            size = 10
        return size if size in (10, 20, 50) else 10

    def get_queryset(self):
        show_mine = self.mine_only or self.request.GET.get("mine") == "1"
        if show_mine and self.request.user.is_authenticated and self.request.user.is_seller:
            qs = Ad.objects.filter(seller=self.request.user).exclude(status=AdStatus.DELETED)
        else:
            show_mine = False
            qs = Ad.objects.filter(status=AdStatus.PUBLISHED)

        self.show_mine = show_mine
        self.filter_form = AdFilterForm(self.request.GET or None)
        if self.filter_form.is_valid():
            data = self.filter_form.cleaned_data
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
        ctx["filter_form"] = self.filter_form
        ctx["mine"] = self.show_mine
        ctx["page_size"] = self.get_paginate_by(None)
        return ctx


class AdCreateView(SellerRequiredMixin, CreateView):
    model = Ad
    form_class = AdForm
    template_name = "ads/ad_form.html"
    success_url = reverse_lazy("ads:my_ads")

    def form_valid(self, form):
        form.instance.seller = self.request.user
        messages.success(
            self.request,
            "Предложение отправлено на модерацию и появится в общем списке "
            "после проверки администратором.",
        )
        return super().form_valid(form)


class AdOwnerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        ad = self.get_object()
        return self.request.user.is_superuser or ad.seller_id == self.request.user.id


class AdUpdateView(AdOwnerRequiredMixin, UpdateView):
    model = Ad
    form_class = AdForm
    template_name = "ads/ad_form.html"
    success_url = reverse_lazy("ads:my_ads")

    def form_valid(self, form):
        # После правки объявление снова уходит на модерацию.
        form.instance.status = AdStatus.MODERATION
        messages.success(self.request, "Изменения сохранены и отправлены на модерацию.")
        return super().form_valid(form)


class AdDeleteView(AdOwnerRequiredMixin, DeleteView):
    """Полное удаление (используется при отказе от услуг, п. ТЗ)."""

    model = Ad
    template_name = "ads/ad_confirm_delete.html"
    success_url = reverse_lazy("ads:my_ads")

    def form_valid(self, form):
        messages.success(self.request, "Объявление полностью удалено.")
        return super().form_valid(form)


@login_required
def ad_archive_view(request, pk):
    ad = get_object_or_404(Ad, pk=pk)
    if not (request.user.is_superuser or ad.seller_id == request.user.id):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("ads:my_ads")
    ad.archive()
    messages.success(request, "Объявление перенесено в архив.")
    return redirect("ads:my_ads")


@login_required
def ad_print_view(request, pk):
    """
    «Сформировать объявление» (Экран 2, LABA_21.html) — версия объявления
    для печати, доступна автору объявления (или администратору).
    """
    ad = get_object_or_404(Ad, pk=pk)
    if not (request.user.is_superuser or request.user.is_admin_role or ad.seller_id == request.user.id):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("ads:my_ads")
    return render(request, "ads/ad_print.html", {"ad": ad})


# --- Модерация объявлений (Администратор, ТЗ ЛР2-3 п.1.1.1) --------------------

class AdModerationListView(AdminRequiredMixin, ListView):
    model = Ad
    template_name = "ads/ad_moderation_list.html"
    context_object_name = "ads"
    paginate_by = 20
    queryset = Ad.objects.filter(status=AdStatus.MODERATION).select_related("seller")


@login_required
def ad_moderate_approve_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("core:home")
    ad = get_object_or_404(Ad, pk=pk)
    ad.publish()
    messages.success(request, f"Объявление «{ad.product_name}» опубликовано.")
    return redirect("ads:moderation")


@login_required
def ad_moderate_reject_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("core:home")
    ad = get_object_or_404(Ad, pk=pk)
    ad.reject()
    messages.info(request, f"Объявление «{ad.product_name}» отклонено.")
    return redirect("ads:moderation")
