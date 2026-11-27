from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models


class StatusTransitionMixin:
    """Миксин для моделей со статусными переходами.

    Модель должна иметь поле `status`, класс `Status` с атрибутами
    REJECTED, ARCHIVED, MODERATION и полем updated_at. Атрибуты ниже
    описывают, как вернуть запись из архива: в какой статус, через какой
    метод публикации и по каким следам узнать, что администратор уже
    одобрял запись раньше.
    """

    restore_status = None
    restore_method_name = ""
    approved_notification_type = ""
    pending_notification_type = ""
    audit_approve_action = ""
    audit_target_type = ""
    match_target_field = ""
    notification_target_field = ""

    def reject(self):
        self.status = self.Status.REJECTED
        self.save(update_fields=["status", "updated_at"])

    def archive(self):
        self.status = self.Status.ARCHIVED
        self.save(update_fields=["status", "updated_at"])

    def was_approved(self):
        """Было ли одобрение администратором (уведомление, журнал, пара или старая сделка)."""
        from deals.models import Deal
        from matching.models import Match
        from notifications.models import Notification

        notification_filter = {
            self.notification_target_field: self,
            "notif_type": self.approved_notification_type,
        }
        if Notification.objects.filter(**notification_filter).exists():
            return True
        if AuditLog.objects.filter(
            action=self.audit_approve_action,
            target_type=self.audit_target_type,
            target_id=self.pk,
        ).exists():
            return True
        match_filter = {self.match_target_field: self}
        if Match.objects.filter(**match_filter).exists():
            return True
        deal_filter = {f"match__{self.match_target_field}": self}
        return Deal.objects.filter(**deal_filter).exists()

    def unarchive(self):
        """Вернуть в оборот одобренную запись или отправить на модерацию.

        Возвращает True, если запись опубликована/активирована сразу,
        и False, если она ушла на повторную модерацию.
        """
        if self.was_approved():
            # publish()/activate() сами меняют статус и запускают поиск пар.
            getattr(self, self.restore_method_name)()
            return self.status == self.restore_status
        self.status = self.Status.MODERATION
        self.save(update_fields=["status", "updated_at"])
        from notifications.services import notify_admins

        notify_admins(
            notif_type=self.pending_notification_type,
            text=f"Запись «{self.product_name}» возвращена из архива на модерацию.",
            **{self.notification_target_field: self},
        )
        return False


class Complaint(models.Model):
    """Жалоба пользователя на объект (объявление, запрос, отзыв).

    Повторные жалобы от одного пользователя допускаются: каждая жалоба
    фиксируется отдельной записью и отдельно уходит администраторам.
    Частоту жалоб ограничивает @ratelimit в представлениях.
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

    def __str__(self):
        return f"Жалоба от {self.user_id} на объект #{self.object_id}"


class AuditLog(models.Model):
    """
    Журнал административных действий (ТЗ ЛР2-3, п.1.1.1 «для администратора»).

    Текстовый logger остаётся основным сигналом для разработчика, а эта
    таблица даёт администратору наглядную историю: кто, что и с каким
    объектом сделал. Записи только читаются — в админке и на странице
    «Журнал действий» их нельзя изменить или удалить.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Кто выполнил",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_logs",
    )
    action = models.CharField("Действие", max_length=64, db_index=True)
    target_type = models.CharField(
        "Тип объекта", max_length=64, blank=True, default="", db_index=True
    )
    target_id = models.PositiveIntegerField("ID объекта", null=True, blank=True)
    details = models.JSONField("Детали", default=dict, blank=True)
    ip = models.GenericIPAddressField("IP-адрес", null=True, blank=True)
    created_at = models.DateTimeField("Время", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Запись журнала действий"
        verbose_name_plural = "Журнал действий"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        actor = self.actor.username if self.actor_id else "система"
        return f"{self.created_at:%d.%m.%Y %H:%M} — {actor}: {self.action}"
