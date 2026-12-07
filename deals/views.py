"""
deals/views.py — отзывы пользователей и жалобы на отзывы.

Сделки больше не создаются и не подтверждаются: модель/таблица Deal и
старые отзывы с deal не удаляются. Отзыв на профиль может оставить любой
вошедший пользователь другому пользователю — один раз на пару автор/получатель,
с задержкой 3 минуты после создания или удаления.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from django.views.generic import ListView
from django_ratelimit.decorators import ratelimit

from accounts.models import User
from accounts.permissions import AdminRequiredMixin, admin_required
from core.audit import log_action
from core.complaints import complaint_limit_error
from core.limits import TEXT_MAX, check_text
from core.models import Complaint
from core.params import parse_int
from core.validators import plain_text_error
from core.views import PageSizeMixin
from notifications.models import NotificationType
from notifications.services import notify_admins

from .models import Review
from .review_limits import cooldown_error, remember_review
from .services import update_profile_rating, update_profile_rating_by_pk


def _parse_rating(value):
    """Оценка 1..5 из POST; None, если значение отсутствует или некорректно."""
    return parse_int(value, None, minimum=1, maximum=5)


def _unavailable_target_message(target):
    """Отказ для заблокированного, временно забаненного или неактивного профиля."""
    if not target.is_active or target.is_blocked or target.is_currently_banned:
        return "Нельзя оставить отзыв заблокированному или неактивному пользователю."
    return ""


@ratelimit(key="user", rate="20/h", method="POST", block=True)
@require_POST
@login_required
def profile_review_create_view(request, target_pk):
    target = get_object_or_404(User, pk=target_pk)
    if request.user == target:
        messages.error(request, "Нельзя оставить отзыв самому себе.")
        return redirect("accounts:public_profile", pk=target_pk)

    rating = _parse_rating(request.POST.get("rating"))
    if rating is None:
        messages.error(request, "В поле «Оценка» выберите оценку от 1 до 5 звёзд.")
        return redirect("accounts:public_profile", pk=target_pk)
    comment = request.POST.get("comment", "").strip()
    error = plain_text_error(comment, "Комментарий", multiline=True) or check_text(
        comment, "Комментарий", TEXT_MAX, required_message=""
    )
    if error:
        messages.error(request, error)
        return redirect("accounts:public_profile", pk=target_pk)

    with transaction.atomic():
        # Блокируем получателя и существующий отзыв: два последовательных
        # POST не должны создать вторую запись для одной пары.
        locked_target = User.objects.select_for_update().get(pk=target_pk)
        error = _unavailable_target_message(locked_target)
        if not error:
            existing = (
                Review.objects.select_for_update()
                .filter(author=request.user, target=locked_target)
                .first()
            )
            if existing is not None:
                error = "Вы уже оставили отзыв этому пользователю. Измените или удалите его"
            else:
                error = cooldown_error(request.user.pk, locked_target.pk)
        if error:
            messages.error(request, error)
            return redirect("accounts:public_profile", pk=target_pk)

        Review.objects.create(
            author=request.user,
            target=locked_target,
            rating=rating,
            comment=comment,
        )
        remember_review(request.user.pk, locked_target.pk)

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
            messages.error(request, "В поле «Оценка» выберите оценку от 1 до 5 звёзд.")
            return redirect("accounts:public_profile", pk=review.target_id)
        comment = request.POST.get("comment", "").strip()
        error = plain_text_error(comment, "Комментарий", multiline=True) or check_text(
            comment, "Комментарий", TEXT_MAX, required_message=""
        )
        if error:
            messages.error(request, error)
            return redirect("accounts:public_profile", pk=review.target_id)
        review.rating = rating
        review.comment = comment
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
    with transaction.atomic():
        Review.objects.select_for_update().filter(pk=review.pk).delete()
        remember_review(request.user.pk, target.pk)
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
    error = complaint_limit_error(request.user, review)
    if error:
        messages.error(request, error)
        return redirect("accounts:public_profile", pk=review.target_id)
    reason = request.POST.get("reason", "").strip()
    error = plain_text_error(reason, "Причина", multiline=True) or check_text(
        reason, "Причина", TEXT_MAX
    )
    if error:
        messages.error(request, error if reason else "Опишите суть жалобы.")
        return redirect("accounts:public_profile", pk=review.target_id)
    if review.reported:
        # Повторная жалоба не затирает первую: причина дописывается.
        review.report_reason = f"{review.report_reason}\n— повторная жалоба: {reason}"
    else:
        review.report_reason = reason
    review.reported = True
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
