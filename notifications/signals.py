"""
notifications/signals.py

Письмо-дубль уведомления ставится в очередь автоматически при создании
Notification. Так письма о совпадениях и решениях модерации не нужно
прописывать в каждом месте, где создаётся уведомление, — сигнал покрывает
их все.
"""

import logging
import time

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Notification, NotificationType

logger = logging.getLogger("notifications")

# «Предохранитель» для недоступного брокера: после первой неудачи не
# обращаемся к очереди 60 секунд. Состояние модульное — pause обязателен,
# чтобы временный сбой Redis не замедлял каждую бизнес-операцию.
EMAIL_QUEUE_COOLDOWN_SECONDS = 60
_email_queue_last_failure = None
_email_queue_pause_announced = False


def reset_email_queue_breaker():
    """Сбросить состояние предохранителя (тесты и ручное восстановление)."""
    global _email_queue_last_failure, _email_queue_pause_announced
    _email_queue_last_failure = None
    _email_queue_pause_announced = False


# Типы уведомлений, о которых стоит писать на email: совпадения, решения
# модерации и блокировки. Жалобы и служебные сообщения остаются внутри сайта.
EMAIL_NOTIFICATION_TYPES = {
    NotificationType.MATCH_FOUND,
    NotificationType.AD_APPROVED,
    NotificationType.AD_REJECTED,
    NotificationType.REQUEST_APPROVED,
    NotificationType.REQUEST_REJECTED,
    NotificationType.AD_DELETED_BY_ADMIN,
    NotificationType.REQUEST_DELETED_BY_ADMIN,
    NotificationType.ACCOUNT_BANNED,
    NotificationType.ACCOUNT_UNBANNED,
}


def _enqueue_notification_email(notification_id):
    """Поставить письмо в очередь, не ломая бизнес-операцию при сбое брокера."""
    from accounts.tasks import send_notification_email

    global _email_queue_last_failure, _email_queue_pause_announced
    now = time.monotonic()
    if (
        _email_queue_last_failure is not None
        and now - _email_queue_last_failure < EMAIL_QUEUE_COOLDOWN_SECONDS
    ):
        if not _email_queue_pause_announced:
            logger.warning(
                "Очередь уведомлений недоступна: письма не ставятся в очередь "
                "в течение %s с после последней ошибки",
                EMAIL_QUEUE_COOLDOWN_SECONDS,
            )
            _email_queue_pause_announced = True
        return

    try:
        send_notification_email.delay(notification_id=notification_id)
    except Exception:
        # Уведомление уже создано, письмо не критично: падение очереди не
        # должно ломать бизнес-операцию, но должно быть заметно в логах.
        _email_queue_last_failure = time.monotonic()
        _email_queue_pause_announced = False
        logger.exception("Не удалось поставить письмо-уведомление в очередь")


@receiver(post_save, sender=Notification, dispatch_uid="notify_email_on_notification")
def send_email_for_notification(sender, instance, created, **kwargs):
    """Поставить письмо в очередь после коммита, только если уведомление новое."""
    if not created or instance.notif_type not in EMAIL_NOTIFICATION_TYPES:
        return
    if not instance.user_id or not instance.user.email:
        return

    # on_commit: если создание уведомления откатят, письмо не уйдёт.
    transaction.on_commit(lambda: _enqueue_notification_email(instance.pk))
