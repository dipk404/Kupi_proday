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
