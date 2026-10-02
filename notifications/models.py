"""
notifications/models.py

Соответствует классу «Уведомление» из диаграммы классов (ЛР16).
Используется для уведомлений о найденных совпадениях, решениях
модерации и статусах сделок (диаграмма деятельности ЛР14, диаграмма
состояний ЛР15).
"""

from django.conf import settings
from django.db import models

from matching.models import Match


class NotificationType(models.TextChoices):
    MATCH_FOUND = "match_found", "Найдено совпадение"
    DEAL_CONFIRMED = "deal_confirmed", "Сделка подтверждена"
    SYSTEM = "system", "Системное сообщение"
    NEW_AD_PENDING = "new_ad_pending", "Новое объявление на модерации"
    NEW_REQUEST_PENDING = "new_request_pending", "Новый запрос на модерации"
    AD_APPROVED = "ad_approved", "Объявление одобрено"
    AD_REJECTED = "ad_rejected", "Объявление отклонено"
    REQUEST_APPROVED = "request_approved", "Запрос одобрен"
    REQUEST_REJECTED = "request_rejected", "Запрос отклонён"
    ACCOUNT_BANNED = "account_banned", "Аккаунт заблокирован"
    ACCOUNT_UNBANNED = "account_unbanned", "Блокировка аккаунта снята"
    ACCOUNT_BLOCKED = "account_blocked", "Аккаунт деактивирован"
    ACCOUNT_UNBLOCKED = "account_unblocked", "Аккаунт активирован"
    AD_DELETED_BY_ADMIN = "ad_deleted_by_admin", "Объявление удалено администратором"
    REQUEST_DELETED_BY_ADMIN = "request_deleted_by_admin", "Запрос удалён администратором"
    COMPLAINT_RECEIVED = "complaint_received", "Получена жалоба"
    REVIEW_COMPLAINT_RECEIVED = "review_complaint_received", "Жалоба на отзыв"


class Notification(models.Model):
    """Уведомление пользователю («Уведомление» в ЛР16)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        verbose_name="Получатель",
    )
    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
        verbose_name="Связанное сопоставление",
    )
    ad = models.ForeignKey(
        "ads.Ad",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    buy_request = models.ForeignKey(
        "buyrequests.BuyRequest",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="profile_notifications",
        verbose_name="Связанный профиль",
    )

    text = models.CharField("Текст уведомления", max_length=500)
    notif_type = models.CharField(
        "Тип", max_length=32, choices=NotificationType.choices,
        default=NotificationType.SYSTEM,
    )
    is_read = models.BooleanField("Прочитано", default=False, db_index=True)
    created_at = models.DateTimeField("Дата отправки", auto_now_add=True)

    class Meta:
        verbose_name = "Уведомление"
        verbose_name_plural = "Уведомления"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_notif_type_display()} → {self.user.email}"

    def mark_as_read(self):
        self.is_read = True
        self.save(update_fields=["is_read"])
