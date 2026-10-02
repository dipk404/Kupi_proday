from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import ListView

from accounts.models import User
from accounts.permissions import AdminRequiredMixin, NotBannedMixin
from notifications.models import Notification, NotificationType
from .models import Deal, Review

from .services import update_profile_rating, update_profile_rating_by_pk


class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ["rating", "comment"]
        widgets = {
            "rating": forms.Select(attrs={"class": "form-select"}),
            "comment": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }


@login_required
def deal_reviews_view(request, deal_pk):
    deal = get_object_or_404(Deal, pk=deal_pk)
    reviews = deal.reviews.select_related("author", "target")
    existing_author_ids = reviews.values_list("author_id", flat=True)

    if request.method == "POST" and request.user.pk not in existing_author_ids:
        form = ReviewForm(request.POST)
        if form.is_valid():
            other_user = _get_other_participant(deal, request.user)
            if other_user is None:
                messages.error(request, "Невозможно определить второго участника сделки.")
                return redirect("core:archive")
            review = form.save(commit=False)
            review.deal = deal
            review.author = request.user
            review.target = other_user
            review.save()
            messages.success(request, "Отзыв оставлен.")
            return redirect("deals:deal_reviews", deal_pk=deal.pk)
    else:
        form = ReviewForm()

    return render(request, "deals/deal_reviews.html", {
        "deal": deal,
        "reviews": reviews,
        "form": form,
        "author_ids": list(existing_author_ids),
    })


def _get_other_participant(deal, user):
    ad_seller = deal.match.ad.seller
    req_buyer = deal.match.request.buyer
    if user == ad_seller:
        return req_buyer
    if user == req_buyer:
        return ad_seller
    return None


@login_required
def profile_review_create_view(request, target_pk):
    target = get_object_or_404(User, pk=target_pk)
    if request.user == target:
        messages.error(request, "Нельзя оставить отзыв самому себе.")
        return redirect("accounts:public_profile", pk=target_pk)

    if request.method == "POST":
        rating = request.POST.get("rating")
        comment = request.POST.get("comment", "").strip()
        try:
            rating = int(rating)
            assert 1 <= rating <= 5
        except (TypeError, ValueError, AssertionError):
            messages.error(request, "Выберите оценку от 1 до 5 звёзд.")
            return redirect("accounts:public_profile", pk=target_pk)

        Review.objects.create(
            author=request.user, target=target, rating=rating, comment=comment
        )
        messages.success(request, "Отзыв опубликован.")
    return redirect("accounts:public_profile", pk=target_pk)


@login_required
def review_update_view(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if request.user != review.author:
        raise PermissionDenied
    if request.method == "POST":
        rating = request.POST.get("rating")
        try:
            rating = int(rating)
            assert 1 <= rating <= 5
        except (TypeError, ValueError, AssertionError):
            messages.error(request, "Выберите оценку от 1 до 5 звёзд.")
            return redirect("accounts:public_profile", pk=review.target_id)
        review.rating = rating
        review.comment = request.POST.get("comment", "").strip()
        review.save(update_fields=["rating", "comment"])
        update_profile_rating(review.target)
        messages.success(request, "Отзыв обновлён.")
    return redirect("accounts:public_profile", pk=review.target_id)


@login_required
def review_delete_own_view(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if request.user != review.author:
        raise PermissionDenied
    target = review.target
    review.delete()
    update_profile_rating(target)
    messages.success(request, "Ваш отзыв удалён.")
    return redirect("accounts:public_profile", pk=target.pk)


@login_required
def review_delete_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        messages.error(request, "У вас нет доступа к этому действию.")
        return redirect("core:home")
    review = get_object_or_404(Review, pk=pk)
    target_pk = review.target_id
    review.delete()
    update_profile_rating_by_pk(target_pk)
    messages.success(request, "Отзыв удалён.")
    return redirect("accounts:public_profile", pk=target_pk)


@login_required
def review_report_view(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if request.user != review.target:
        raise PermissionDenied
    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Опишите суть жалобы.")
            return redirect("accounts:public_profile", pk=review.target_id)
        review.reported = True
        review.report_reason = reason
        review.save(update_fields=["reported", "report_reason"])
        for admin in User.objects.filter(role=User.Role.ADMIN):
            Notification.objects.create(
                user=admin,
                notif_type=NotificationType.REVIEW_COMPLAINT_RECEIVED,
                text=(
                    f"Жалоба от {request.user.username} на отзыв "
                    f"пользователя {review.author.username}: {reason}"
                ),
            )
        messages.success(request, "Жалоба на отзыв отправлена администратору.")
    return redirect("accounts:public_profile", pk=review.target_id)


class ReportedReviewsListView(AdminRequiredMixin, ListView):
    model = Review
    template_name = "deals/reported_reviews_list.html"
    context_object_name = "reviews"
    queryset = Review.objects.filter(reported=True).select_related("author", "target")


@login_required
def review_dismiss_report_view(request, pk):
    if not (request.user.is_superuser or request.user.is_admin_role):
        raise PermissionDenied
    review = get_object_or_404(Review, pk=pk)
    review.reported = False
    review.report_reason = ""
    review.save(update_fields=["reported", "report_reason"])
    messages.success(request, "Жалоба на отзыв отклонена.")
    return redirect("deals:reported_reviews")
