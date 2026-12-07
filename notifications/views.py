"""
notifications/views.py

notification_list_view — список уведомлений текущего пользователя.
notification_read_view — отметить уведомление прочитанным и перейти
    к связанному сопоставлению (Экран 4), если оно есть.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from core.params import parse_int

from .models import Notification, NotificationType


@login_required
def notification_list_view(request):
    # match/ad/buy_request — по одному JOIN, чтобы переход по уведомлению
    # не добирал связанный объект отдельным запросом на каждую строку.
    notifications = request.user.notifications.select_related("match", "ad", "buy_request")
    has_unread = notifications.filter(is_read=False).exists()
    return render(
        request,
        "notifications/notification_list.html",
        {
            "notifications": notifications,
            "has_unread": has_unread,
        },
    )


@login_required
def notification_read_view(request, pk):
    notif = get_object_or_404(Notification, pk=pk, user=request.user)
    if request.method == "POST":
        notif.mark_as_read()
        return _notification_redirect(notif)
    return redirect("notifications:list")


def _notification_redirect(notif):
    """Куда ведёт переход по уведомлению: очередь модерации, жалобы или объект."""
    ntype = notif.notif_type
    if ntype == NotificationType.NEW_AD_PENDING:
        return redirect("ads:moderation")
    if ntype == NotificationType.NEW_REQUEST_PENDING:
        return redirect("buyrequests:moderation")
    if ntype == NotificationType.COMPLAINT_RECEIVED:
        if notif.ad_id:
            return redirect("ads:moderation")
        if notif.buy_request_id:
            return redirect("buyrequests:moderation")
        return redirect("notifications:list")
    if ntype == NotificationType.REVIEW_COMPLAINT_RECEIVED:
        return redirect("deals:reported_reviews")
    if ntype in (
        NotificationType.AD_DELETED_BY_ADMIN,
        NotificationType.REQUEST_DELETED_BY_ADMIN,
    ):
        return redirect("notifications:list")
    if notif.ad_id:
        return redirect("ads:detail", pk=notif.ad_id)
    if notif.buy_request_id:
        return redirect("buyrequests:detail", pk=notif.buy_request_id)
    if notif.match_id:
        return redirect("matching:detail", pk=notif.match_id)
    return redirect("notifications:list")


@login_required
def notification_read_all_view(request):
    if request.method == "POST":
        request.user.notifications.filter(is_read=False).update(is_read=True)
    return redirect("notifications:list")


@login_required
def notification_bulk_delete_view(request):
    if request.method == "POST":
        ids = [
            parsed
            for parsed in (
                parse_int(value, None, minimum=1) for value in request.POST.getlist("notif_ids")
            )
            if parsed is not None
        ]
        if not ids:
            messages.error(request, "Не выбрано ни одного уведомления")
            return redirect("notifications:list")
        deleted_count = request.user.notifications.filter(pk__in=ids).delete()[0]
        if deleted_count:
            messages.success(request, f"Удалено уведомлений: {deleted_count}.")
    return redirect("notifications:list")
