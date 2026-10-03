from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models


class StatusTransitionMixin:
    """Миксин для моделей со статусными переходами.

    Модель должна иметь поле `status` и класс `Status` с атрибутами
    REJECTED, ARCHIVED, PUBLISHED и полем updated_at.
    """

    def reject(self):
        self.status = self.Status.REJECTED
        self.save(update_fields=["status", "updated_at"])

    def archive(self):
        self.status = self.Status.ARCHIVED
        self.save(update_fields=["status", "updated_at"])

    def unarchive(self):
        self.status = self.Status.PUBLISHED
        self.save(update_fields=["status", "updated_at"])


class Complaint(models.Model):
    """Жалоба пользователя на объект (объявление, запрос, отзыв).

    Позволяет запрещать повторные жалобы одного пользователя на один объект
    через UniqueConstraint (user, content_type, object_id).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="complaints",
        verbose_name="Автор жалобы",
    )
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField("ID объекта")
    content_object = GenericForeignKey("content_type", "object_id")
    reason = models.TextField("Причина жалобы", blank=True)
    created_at = models.DateTimeField("Дата жалобы", auto_now_add=True)

    class Meta:
        verbose_name = "Жалоба"
        verbose_name_plural = "Жалобы"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "content_type", "object_id"],
                name="unique_user_object_complaint",
            )
        ]

    def __str__(self):
        return f"Жалоба от {self.user_id} на объект #{self.object_id}"
