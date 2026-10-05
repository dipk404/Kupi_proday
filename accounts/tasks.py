"""
accounts/tasks.py

Письма отправляются через очередь Celery, а не прямо из view: регистрация
и сброс пароля не должны зависеть от почтового сервера и не должны падать,
если SMTP недоступен.

Общие правила для задач:
- autoretry с backoff: временная ошибка SMTP повторяется автоматически;
- после исчерпания попыток исключение логируется, но не «проглатывается
  молча» — результат виден в логах и в состоянии задачи;
- все аргументы — только id и примитивы, чтобы не тащить в Redis
  сериализованные объекты Django.
"""

import logging

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives, send_mail
from django.template.loader import render_to_string

logger = logging.getLogger("accounts.tasks")

# 5, 15, 45, 135 секунд — примерно 5 минут суммарно.
EMAIL_RETRY_BACKOFF = 5
EMAIL_MAX_RETRIES = 4


def _send(task, subject, body, recipient, html=None):
    """Отправить письмо с повторами при временных ошибках."""
    if html:
        message = EmailMultiAlternatives(
            subject=subject,
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[recipient],
        )
        message.attach_alternative(html, "text/html")
    else:
        message = None

    try:
        if message is None:
            send_mail(
                subject=subject,
                message=body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[recipient],
                fail_silently=False,
            )
        else:
            message.send(fail_silently=False)
    except Exception as exc:
        logger.warning("Не удалось отправить письмо «%s» на %s: %s", subject, recipient, exc)
        try:
            raise task.retry(exc=exc, countdown=EMAIL_RETRY_BACKOFF**task.request.retries)
        except MaxRetriesExceededError:
            logger.exception(
                "Письмо «%s» на %s не отправлено после всех попыток", subject, recipient
            )
            raise
    return True


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=EMAIL_RETRY_BACKOFF,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=EMAIL_MAX_RETRIES,
    name="accounts.tasks.send_registration_confirmation",
)
def send_registration_confirmation(self, user_id, confirm_url):
    """Письмо со ссылкой подтверждения регистрации."""
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        logger.info("Пользователь %s удалён до отправки подтверждения", user_id)
        return False
    context = {"username": user.username, "confirm_url": confirm_url}
    return _send(
        self,
        subject="Подтверждение регистрации на Купи-Продай",
        body=render_to_string("accounts/email/registration_confirmation.txt", context),
        recipient=user.email,
        html=render_to_string("accounts/email/registration_confirmation.html", context),
    )


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=EMAIL_RETRY_BACKOFF,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=EMAIL_MAX_RETRIES,
    name="accounts.tasks.send_already_registered_notice",
)
def send_already_registered_notice(self, email, username, login_url):
    """Письмо владельцу аккаунта о попытке регистрации чужого email."""
    context = {"username": username, "email": email, "login_url": login_url}
    return _send(
        self,
        subject="Попытка регистрации — Купи-Продай",
        body=render_to_string("accounts/email/already_registered.txt", context),
        recipient=email,
        html=render_to_string("accounts/email/already_registered.html", context),
    )


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=EMAIL_RETRY_BACKOFF,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=EMAIL_MAX_RETRIES,
    name="accounts.tasks.send_password_reset",
)
def send_password_reset(self, user_id, reset_url, token):
    """Письмо для сброса пароля.

    Пишется свой task вместо готового PasswordResetForm.send_mail(), чтобы
    отправка ушла в очередь; контекст собирается так же, как это делает
    Django (protocol, domain, uid, token).
    """
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        logger.info("Пользователь %s удалён до отправки сброса пароля", user_id)
        return False
    # reset_url уже собран во view (полный URL с протоколом и доменом),
    # поэтому шаблону достаточно его самого.
    context = {
        "user": user,
        "email": user.email,
        "username": user.username,
        "uid": user.pk,
        "token": token,
        "reset_url": reset_url,
    }
    return _send(
        self,
        subject=render_to_string("accounts/email/password_reset_subject.txt", context).strip(),
        body=render_to_string("accounts/email/password_reset_email.txt", context),
        recipient=user.email,
        html=render_to_string("accounts/email/password_reset_email.html", context),
    )


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=EMAIL_RETRY_BACKOFF,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=EMAIL_MAX_RETRIES,
    name="accounts.tasks.send_email_change_confirmation",
)
def send_email_change_confirmation(self, user_id, new_email, confirm_url):
    """Подтверждение смены email на новый адрес."""
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        logger.info("Пользователь %s удалён до отправки подтверждения смены email", user_id)
        return False
    context = {
        "username": user.username,
        "current_email": user.email,
        "new_email": new_email,
        "confirm_url": confirm_url,
    }
    return _send(
        self,
        subject="Подтвердите новый email — Купи-Продай",
        body=render_to_string("accounts/email/email_change_confirmation.txt", context),
        recipient=new_email,
        html=render_to_string("accounts/email/email_change_confirmation.html", context),
    )


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=EMAIL_RETRY_BACKOFF,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=EMAIL_MAX_RETRIES,
    name="accounts.tasks.send_email_changed_notice",
)
def send_email_changed_notice(self, old_email, new_email, username):
    """Уведомление на старый адрес: email аккаунта изменился."""
    context = {"old_email": old_email, "new_email": new_email, "username": username}
    return _send(
        self,
        subject="Email изменён — Купи-Продай",
        body=render_to_string("accounts/email/email_changed.txt", context),
        recipient=old_email,
        html=render_to_string("accounts/email/email_changed.html", context),
    )


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=EMAIL_RETRY_BACKOFF,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=EMAIL_MAX_RETRIES,
    name="accounts.tasks.send_notification_email",
)
def send_notification_email(self, notification_id):
    """Письмо-дубль уведомления о совпадении или решении модерации.

    Внутри приложения уведомления остаются главным каналом, письма — только
    напоминание, поэтому текст берётся из готового Notification.
    """
    from notifications.models import Notification

    notification = (
        Notification.objects.select_related("user")
        .filter(pk=notification_id, user__isnull=False)
        .first()
    )
    if notification is None:
        return False
    user = notification.user
    if not user.email or not user.is_active:
        return False
    context = {
        "username": user.username,
        "notification_text": notification.text,
        "notification_type": notification.get_notif_type_display(),
        "notifications_url": getattr(
            settings, "CELERY_NOTIFICATIONS_URL", "/accounts/notifications/"
        ),
    }
    return _send(
        self,
        subject=f"Купи-Продай: {notification.get_notif_type_display()}",
        body=render_to_string("accounts/email/notification.txt", context),
        recipient=user.email,
        html=render_to_string("accounts/email/notification.html", context),
    )


@shared_task(name="accounts.tasks.cleanup_unconfirmed_accounts")
def cleanup_unconfirmed_accounts(max_age_days=2):
    """Удалить аккаунты, которые не подтвердили email дольше двух суток.

    Вызывается по расписанию beat. Удаляются только заведомо «мусорные»
    учётные записи: неактивные и с неподтверждённым email.
    """
    from django.utils import timezone

    User = get_user_model()
    deadline = timezone.now() - timezone.timedelta(days=max_age_days)
    stale = User.objects.filter(
        is_active=False,
        email_confirmed=False,
        date_joined__lt=deadline,
    )
    deleted = stale.count()
    if deleted:
        stale.delete()
    logger.info(
        "Очистка неподтверждённых аккаунтов: удалено %s (старше %s суток)", deleted, max_age_days
    )
    return deleted
