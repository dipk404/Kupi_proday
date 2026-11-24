from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.views.generic import ListView
from django_ratelimit.decorators import ratelimit

from accounts.models import User
from accounts.permissions import AdminRequiredMixin, admin_required
from core.audit import log_action
from core.models import Complaint
from core.views import PageSizeMixin
from matching.models import MatchStatus
from notifications.models import NotificationType
from notifications.services import notify_admins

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
    deal = get_object_or_404(
        Deal.objects.select_related("match__ad__seller", "match__request__buyer"),
        pk=deal_pk,
    )
    user = request.user
    is_participant = user.pk in (deal.match.ad.seller_id, deal.match.request.buyer_id)
    if not (user.is_superuser or user.is_admin_role) and not is_participant:
        raise PermissionDenied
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

    return render(
        request,
        "deals/deal_reviews.html",
        {
            "deal": deal,
            "reviews": reviews,
            "form": form,
            "author_ids": list(existing_author_ids),
        },
    )


def _get_other_participant(deal, user):
    ad_seller = deal.match.ad.seller
    req_buyer = deal.match.request.buyer
    if user == ad_seller:
        return req_buyer
    if user == req_buyer:
        return ad_seller
    return None


def _parse_rating(value):
    """Оценка 1..5 из POST; None, если значение отсутствует или некорректно."""
    try:
        rating = int(value)
    except (TypeError, ValueError):
        return None
    return rating if 1 <= rating <= 5 else None


@ratelimit(key="user", rate="20/h", method="POST", block=True)
@require_POST
@login_required
def profile_review_create_view(request, target_pk):
    target = get_object_or_404(User, pk=target_pk)
    if request.user == target:
        messages.error(request, "Нельзя оставить отзыв самому себе.")
        return redirect("accounts:public_profile", pk=target_pk)

    # Отзыв на профиль можно оставить только участнику подтверждённой сделки.
    had_deal = (
        Deal.objects.filter(match__status=MatchStatus.CONFIRMED)
        .filter(
            Q(match__ad__seller=request.user, match__request__buyer=target)
            | Q(match__ad__seller=target, match__request__buyer=request.user)
        )
        .exists()
    )
    if not had_deal:
        messages.error(request, "Оставить отзыв можно только участнику завершённой сделки.")
        return redirect("accounts:public_profile", pk=target_pk)

    rating = _parse_rating(request.POST.get("rating"))
    if rating is None:
        messages.error(request, "Выберите оценку от 1 до 5 звёзд.")
        return redirect("accounts:public_profile", pk=target_pk)
    comment = request.POST.get("comment", "").strip()

    Review.objects.create(author=request.user, target=target, rating=rating, comment=comment)
    messages.success(request, "Отзыв опубликован.")
    return redirect("accounts:public_profile", pk=target_pk)


@login_required
def review_update_view(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if request.user != review.author:
        raise PermissionDenied
    if request.method == "POST":
        rating = _parse_rating(request.POST.get("rating"))
        if rating is None:
            messages.error(request, "Выберите оценку от 1 до 5 звёзд.")
            return redirect("accounts:public_profile", pk=review.target_id)
        review.rating = rating
        review.comment = request.POST.get("comment", "").strip()
        review.save(update_fields=["rating", "comment"])
        update_profile_rating(review.target)
        messages.success(request, "Отзыв обновлён.")
    return redirect("accounts:public_profile", pk=review.target_id)


@require_POST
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


@require_POST
@admin_required
def review_delete_view(request, pk):
    review = get_object_or_404(Review.objects.select_related("author"), pk=pk)
    target_pk = review.target_id
    author, rating = review.author, review.rating
    log_action(
        request,
        "review.delete_by_admin",
        review,
        author=author.username,
        target_user_id=target_pk,
        rating=rating,
    )
    review.delete()
    update_profile_rating_by_pk(target_pk)
    messages.success(request, "Отзыв удалён.")
    return redirect("accounts:public_profile", pk=target_pk)


@ratelimit(key="user", rate="10/h", method="POST", block=True)
@require_POST
@login_required
def review_report_view(request, pk):
    review = get_object_or_404(Review, pk=pk)
    if request.user != review.target:
        raise PermissionDenied
    if review.reported:
        messages.error(request, "Жалоба на этот отзыв уже рассматривается.")
        return redirect("accounts:public_profile", pk=review.target_id)
    content_type = ContentType.objects.get_for_model(Review)
    if Complaint.objects.filter(
        user=request.user, content_type=content_type, object_id=review.pk
    ).exists():
        messages.error(request, "Вы уже отправили жалобу на этот отзыв.")
        return redirect("accounts:public_profile", pk=review.target_id)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Опишите суть жалобы.")
        return redirect("accounts:public_profile", pk=review.target_id)
    review.reported = True
    review.report_reason = reason
    review.save(update_fields=["reported", "report_reason"])
    Complaint.objects.create(user=request.user, content_object=review, reason=reason)
    notify_admins(
        notif_type=NotificationType.REVIEW_COMPLAINT_RECEIVED,
        text=(
            f"Жалоба от {request.user.username} на отзыв "
            f"пользователя {review.author.username}: {reason}"
        ),
    )
    messages.success(request, "Жалоба на отзыв отправлена администратору.")
    return redirect("accounts:public_profile", pk=review.target_id)


class ReportedReviewsListView(AdminRequiredMixin, PageSizeMixin, ListView):
    model = Review
    template_name = "deals/reported_reviews_list.html"
    context_object_name = "reviews"
    queryset = (
        Review.objects.filter(reported=True)
        .select_related("author", "target")
        .order_by("-created_at", "-pk")
    )


@require_POST
@admin_required
def review_dismiss_report_view(request, pk):
    review = get_object_or_404(Review.objects.select_related("author"), pk=pk)
    reason = review.report_reason
    review.reported = False
    review.report_reason = ""
    review.save(update_fields=["reported", "report_reason"])
    log_action(
        request,
        "review.complaint_dismissed",
        review,
        author=review.author.username,
        report_reason=reason,
    )
    messages.success(request, "Жалоба на отзыв отклонена.")
    return redirect("deals:reported_reviews")
