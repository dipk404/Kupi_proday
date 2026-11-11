"""
core/tests_celery.py

Тесты фоновых задач: письма уходят через очередь, повторяются при ошибке
SMTP и не ломают бизнес-операции, а очистка удаляет только «мёртвые»
аккаунты.

В тестах settings выставляют CELERY_TASK_ALWAYS_EAGER (см. config/settings.py,
ветка `if "test" in sys.argv`), поэтому задачи выполняются синхронно, а
mail.outbox остаётся наполненным.
"""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase
from django.utils import timezone

from accounts import tasks
from accounts.models import User


def make_user(email="user@test.local", **kwargs):
    kwargs.setdefault("password", "AlicePass123!")
    return User.objects.create_user(username=email, email=email, **kwargs)


class CelerySettingsTests(TestCase):
    """Настройки очереди в тестовом окружении."""

    def test_tasks_run_eagerly(self):
        from django.conf import settings

        self.assertTrue(settings.CELERY_TASK_ALWAYS_EAGER)

    def test_every_email_task_has_retry_policy(self):
        for name in (
            "send_registration_confirmation",
            "send_already_registered_notice",
            "send_password_reset",
            "send_email_change_confirmation",
            "send_email_changed_notice",
            "send_notification_email",
        ):
            with self.subTest(task=name):
                task = getattr(tasks, name)
                self.assertTrue(task.autoretry_for)
                self.assertEqual(task.max_retries, tasks.EMAIL_MAX_RETRIES)
                self.assertGreater(task.retry_backoff, 0)

    def test_broker_outage_does_not_block_business_operations(self):
        from django.conf import settings

        self.assertFalse(settings.CELERY_TASK_PUBLISH_RETRY)
        self.assertTrue(settings.CELERY_TASK_IGNORE_RESULT)
        self.assertLessEqual(settings.CELERY_BROKER_SOCKET_TIMEOUT, 0.5)
        self.assertLessEqual(settings.CELERY_BROKER_CONNECTION_TIMEOUT, 0.5)
        transport_options = settings.CELERY_BROKER_TRANSPORT_OPTIONS
        self.assertLessEqual(transport_options["socket_connect_timeout"], 0.5)
        self.assertLessEqual(transport_options["socket_timeout"], 0.5)
        self.assertEqual(transport_options["max_retries"], 0)

    def test_cleanup_is_scheduled_daily(self):
        from django.conf import settings

        entry = settings.CELERY_BEAT_SCHEDULE["cleanup-unconfirmed-accounts"]
        self.assertEqual(entry["task"], "accounts.tasks.cleanup_unconfirmed_accounts")
        self.assertEqual(entry["schedule"], 60 * 60 * 24)
        self.assertEqual(entry["args"], (2,))


class EmailTaskTests(TestCase):
    """Письма как задачи Celery."""

    def test_registration_confirmation_is_sent(self):
        user = make_user(email="newbie@test.local")
        result = tasks.send_registration_confirmation.delay(
            user_id=user.pk, confirm_url="https://test/confirm/abc/"
        )
        self.assertTrue(result.get())
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["newbie@test.local"])
        self.assertIn("Подтверждение регистрации", message.subject)
        self.assertIn("https://test/confirm/abc/", message.body)

    def test_task_is_skipped_for_deleted_user(self):
        mail.outbox.clear()
        result = tasks.send_registration_confirmation.delay(
            user_id=999999, confirm_url="https://test/confirm/abc/"
        )
        self.assertFalse(result.get())
        self.assertEqual(len(mail.outbox), 0)

    def test_already_registered_notice_goes_to_owner_only(self):
        result = tasks.send_already_registered_notice.delay(
            email="owner@test.local",
            username="owner",
            login_url="https://test/accounts/login/",
        )
        self.assertTrue(result.get())
        self.assertEqual(mail.outbox[0].to, ["owner@test.local"])
        self.assertIn("Попытка регистрации", mail.outbox[0].subject)

    def test_password_reset_email_contains_reset_link(self):
        user = make_user(email="reset@test.local")
        result = tasks.send_password_reset.delay(
            user_id=user.pk,
            reset_url="https://test/reset/uid/token/",
            token="token",
        )
        self.assertTrue(result.get())
        self.assertEqual(mail.outbox[0].to, ["reset@test.local"])
        self.assertIn("https://test/reset/uid/token/", mail.outbox[0].body)

    def test_notification_email_uses_notification_text(self):
        from notifications.models import Notification, NotificationType

        user = make_user(email="notified@test.local", is_active=True)
        notification = Notification.objects.create(
            user=user,
            notif_type=NotificationType.MATCH_FOUND,
            text="Найдено совпадение по объявлению",
        )
        mail.outbox.clear()
        result = tasks.send_notification_email.delay(notification_id=notification.pk)
        self.assertTrue(result.get())
        self.assertIn("Найдено совпадение по объявлению", mail.outbox[0].body)

    def test_notification_email_skipped_without_email(self):
        from notifications.models import Notification, NotificationType

        user = make_user(email="noemail@test.local", is_active=True)
        notification = Notification.objects.create(
            user=user,
            notif_type=NotificationType.MATCH_FOUND,
            text="Текст",
        )
        # Убираем адрес так, как это бывает после смены почты на пустую.
        User.objects.filter(pk=user.pk).update(email="")
        user.refresh_from_db()

        mail.outbox.clear()
        result = tasks.send_notification_email.delay(notification_id=notification.pk)
        self.assertFalse(result.get())
        self.assertEqual(len(mail.outbox), 0)

    def test_registration_survives_broken_mail_server(self):
        """Регистрация не падает, когда SMTP недоступен.

        Задача повторяется с backoff, затем её ошибка попадает в логи, но
        учётная запись уже создана и пользователь видит страницу
        «проверьте почту» — то есть операция не откатывается.
        """
        mail.outbox.clear()
        with mock.patch(
            "accounts.tasks.EmailMultiAlternatives.send", side_effect=OSError("SMTP недоступен")
        ):
            with self.assertLogs("accounts.tasks", level="WARNING") as logs:
                resp = self.client.post(
                    "/accounts/register/",
                    {
                        "username": "flaky",
                        "email": "flaky@test.local",
                        "phone": "+375290000321",
                        "password1": "S3cretPassw0rd!",
                        "password2": "S3cretPassw0rd!",
                    },
                )

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(User.objects.filter(email="flaky@test.local").exists())
        self.assertTrue(
            any("SMTP недоступен" in line for line in logs.output),
            f"Ожидалась запись в лог о сбое отправки, получено: {logs.output}",
        )


class CleanupUnconfirmedAccountsTests(TestCase):
    """Очистка аккаунтов, не подтвердивших email."""

    def _age_days(self, user, days):
        User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(days=days))

    def test_deletes_old_unconfirmed_inactive(self):
        stale = make_user(email="stale@test.local")
        stale.is_active = False
        stale.save(update_fields=["is_active"])
        self._age_days(stale, 3)

        deleted = tasks.cleanup_unconfirmed_accounts.delay(max_age_days=2).get()

        self.assertEqual(deleted, 1)
        self.assertFalse(User.objects.filter(pk=stale.pk).exists())

    def test_keeps_fresh_unconfirmed(self):
        fresh = make_user(email="fresh@test.local")
        fresh.is_active = False
        fresh.save(update_fields=["is_active"])
        self._age_days(fresh, 1)

        deleted = tasks.cleanup_unconfirmed_accounts.delay(max_age_days=2).get()

        self.assertEqual(deleted, 0)
        self.assertTrue(User.objects.filter(pk=fresh.pk).exists())

    def test_keeps_confirmed_account(self):
        """Подтверждённый email — даже старый аккаунт не удаляется."""
        user = make_user(email="confirmed@test.local", email_confirmed=True)
        self._age_days(user, 10)

        deleted = tasks.cleanup_unconfirmed_accounts.delay(max_age_days=2).get()

        self.assertEqual(deleted, 0)
        self.assertTrue(User.objects.filter(pk=user.pk).exists())

    def test_removes_profiles_of_deleted_account(self):
        from accounts.models import BuyerProfile, SellerProfile

        stale = make_user(email="withprofiles@test.local")
        stale.is_active = False
        stale.save(update_fields=["is_active"])
        self._age_days(stale, 3)
        self.assertTrue(SellerProfile.objects.filter(user=stale).exists())

        tasks.cleanup_unconfirmed_accounts.delay(max_age_days=2).get()

        self.assertFalse(User.objects.filter(pk=stale.pk).exists())
        self.assertFalse(SellerProfile.objects.filter(user=stale).exists())
        self.assertFalse(BuyerProfile.objects.filter(user=stale).exists())
