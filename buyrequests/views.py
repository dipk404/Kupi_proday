"""
buyrequests/views.py — по аналогии с ads/views.py, но для запросов
покупателей.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from accounts.permissions import AdminRequiredMixin, BuyerRequiredMixin

from .forms import BuyRequestFilterForm, BuyRequestForm
from .models import BuyRequest, RequestStatus


class BuyRequestListView(ListView):
    model = BuyRequest
    template_name = "buyrequests/request_list.html"
    context_object_name = "requests"
    mine_only = False

    def get_paginate_by(self, queryset):
        try:
            size = int(self.request.GET.get("page_size", 10))
        except (TypeError, ValueError):
            size = 10
        return size if size in (10, 20, 50) else 10

    def get_queryset(self):
        show_mine = self.mine_only or self.request.GET.get("mine") == "1"
        if show_mine and self.request.user.is_authenticated and self.request.user.is_buyer:
            qs = BuyRequest.objects.filter(buyer=self.request.user).exclude(
                status=RequestStatus.DELETED
            )
        else:
            show_mine = False
            qs = BuyRequest.objects.filter(status=RequestStatus.ACTIVE)

        self.show_mine = show_mine
        self.filter_form = BuyRequestFilterForm(self.request.GET or None)
        if self.filter_form.is_valid():
            data = self.filter_form.cleaned_data
            if data.get("product"):
                qs = qs.filter(product_name__icontains=data["product"])
            if data.get("payment_method"):
                qs = qs.filter(payment_method=data["payment_method"])
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["filter_form"] = self.filter_form
        ctx["mine"] = self.show_mine
        ctx["page_size"] = self.get_paginate_by(None)
        return ctx


class BuyRequestCreateView(BuyerRequiredMixin, CreateView):
    model = BuyRequest
    form_class = BuyRequestForm
    template_name = "buyrequests/request_form.html"
    success_url = reverse_lazy("buyrequests:my_requests")

    def form_valid(self, form):
        form.instance.buyer = self.request.user
        messages.success(
            self.request,
            "Запрос отправлен на модерацию и появится в общем списке "
            "после проверки администратором.",
        )
        return super().form_valid(form)


class RequestOwnerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    raise_exception = True

    def test_func(self):
        obj = self.get_object()
        return self.request.user.is_superuser or obj.buyer_id == self.request.user.id


class BuyRequestUpdateView(RequestOwnerRequiredMixin, UpdateView):
    model = BuyRequest
    form_class = BuyRequestForm
    template_name = "buyrequests/request_form.html"
    success_url = reverse_lazy("buyrequests:my_requests")

    def form_valid(self, form):
        form.instance.status = RequestStatus.MODERATION
        messages.success(self.request, "Изменения сохранены и отправлены на модерацию.")
        return super().form_valid(form)


class BuyRequestDeleteView(RequestOwnerRequiredMixin, DeleteView):
    model = BuyRequest
    template_name = "buyrequests/request_confirm_delete.html"
    success_url = reverse_lazy("buyrequests:my_requests")

    def form_valid(self, form):
        messages.success(self.request, "Запрос полностью удалён.")
        return super().form_valid(form)


@login_required
def request_archive_view(request, pk):
    obj = get_object_or_404(BuyRequest, pk=pk)
    if not (request.user.is_superuser or obj.buyer_id == request.user.id):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("buyrequests:my_requests")
    obj.archive()
    messages.success(request, "Запрос перенесён в архив.")
    return redirect("buyrequests:my_requests")


# --- Модерация запросов (Администратор) -----------------------------------------

class RequestModerationListView(AdminRequiredMixin, ListView):
    model = BuyRequest
    template_name = "buyrequests/request_moderation_list.html"
    context_object_name = "requests"
    paginate_by = 20
    queryset = BuyRequest.objects.filter(status=RequestStatus.MODERATION).select_related("buyer")


@login_required
def request_moderate_approve_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("core:home")
    obj = get_object_or_404(BuyRequest, pk=pk)
    obj.activate()
    messages.success(request, f"Запрос «{obj.product_name}» активирован.")
    return redirect("buyrequests:moderation")


@login_required
def request_moderate_reject_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет прав на это действие.")
        return redirect("core:home")
    obj = get_object_or_404(BuyRequest, pk=pk)
    obj.reject()
    messages.info(request, f"Запрос «{obj.product_name}» отклонён.")
    return redirect("buyrequests:moderation")
