"""
notifications/tests.py

Постоянные автотесты уведомлений (закрывают пробел покрытия):
    - список показывает только уведомления текущего пользователя;
    - чужие уведомления недоступны (404) — защита от IDOR;
    - переход по уведомлению ведёт на нужный экран по типу;
    - «прочитать всё» и массовое удаление работают только по POST и
      не затрагивают чужие записи.
"""

from unittest import mock

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from matching.models import Match

from . import signals
from .models import Notification, NotificationType


def make_ad(seller):
    return Ad.objects.create(
        seller=seller,
        product_name="Яблоки сорт Фуджи",
        volume=500,
        unit="kg",
        price=80,
        payment_method="cash",
        contact="+375000000000",
        status=AdStatus.PUBLISHED,
    )


def make_request(buyer):
    return BuyRequest.objects.create(
        buyer=buyer,
        product_name="Яблоки",
        volume=300,
        unit="kg",
        price_min=70,
        price_max=90,
        payment_method="card",
        contact="+375000000001",
        status=RequestStatus.ACTIVE,
    )


class NotificationListAccessTests(TestCase):
    """Список уведомлений закрыт для анонимов и не показывает чужие записи."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="user",
            email="user@test.local",
            password="UserPass123!",
            email_confirmed=True,
        )
        self.other = User.objects.create_user(
            username="other",
            email="other@test.local",
            password="OtherPass123!",
            email_confirmed=True,
        )
        self.url = reverse("notifications:list")

    def test_anonymous_is_redirected_to_login(self):
        resp = self.client.get(self.url)
        self.assertRedirects(resp, f"{reverse('accounts:login')}?next={self.url}")

    def test_list_contains_only_own_notifications(self):
        Notification.objects.create(
            user=self.user,
            text="Моё уведомление",
            notif_type=NotificationType.MATCH_FOUND,
        )
        Notification.objects.create(
            user=self.other,
            text="Чужое уведомление",
            notif_type=NotificationType.MATCH_FOUND,
        )
        self.client.force_login(self.user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Моё уведомление")
        self.assertNotContains(resp, "Чужое уведомление")
        self.assertEqual(len(resp.context["notifications"]), 1)

    def test_unread_badge_is_shown(self):
        Notification.objects.create(
            user=self.user,
            text="Прочитать меня",
            notif_type=NotificationType.SYSTEM,
        )
        self.client.force_login(self.user)
        resp = self.client.get(self.url)
        self.assertTrue(resp.context["has_unread"])

        Notification.objects.filter(user=self.user).update(is_read=True)
        resp = self.client.get(self.url)
        self.assertFalse(resp.context["has_unread"])


class NotificationIdorTests(TestCase):
    """Чужое уведомление недоступно ни для чтения, ни для массового удаления."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="user",
            email="user@test.local",
            password="UserPass123!",
            email_confirmed=True,
        )
        self.other = User.objects.create_user(
            username="other",
            email="other@test.local",
            password="OtherPass123!",
            email_confirmed=True,
        )
        self.foreign = Notification.objects.create(
            user=self.other,
            text="Чужое уведомление",
            notif_type=NotificationType.SYSTEM,
        )
        self.client.force_login(self.user)

    def test_read_foreign_notification_returns_404(self):
        resp = self.client.post(reverse("notifications:read", args=[self.foreign.pk]))
        self.assertEqual(resp.status_code, 404)
        self.foreign.refresh_from_db()
        self.assertFalse(self.foreign.is_read)

    def test_bulk_delete_keeps_foreign_notifications(self):
        mine = Notification.objects.create(
            user=self.user,
            text="Моё уведомление",
            notif_type=NotificationType.SYSTEM,
        )
        resp = self.client.post(
            reverse("notifications:bulk_delete"),
            {"notif_ids": [str(mine.pk), str(self.foreign.pk)]},
        )
        self.assertRedirects(resp, reverse("notifications:list"))
        self.assertFalse(Notification.objects.filter(pk=mine.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=self.foreign.pk).exists())

    def test_non_numeric_ids_are_ignored(self):
        mine = Notification.objects.create(
            user=self.user,
            text="Моё уведомление",
            notif_type=NotificationType.SYSTEM,
        )
        resp = self.client.post(
            reverse("notifications:bulk_delete"),
            {"notif_ids": [str(mine.pk), "abc", str(self.foreign.pk)]},
            follow=True,
        )
        self.assertContains(resp, "Удалено уведомлений: 1.")
        self.assertFalse(Notification.objects.filter(pk=mine.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=self.foreign.pk).exists())

    def test_only_non_numeric_id_reports_empty_selection(self):
        resp = self.client.post(
            reverse("notifications:bulk_delete"), {"notif_ids": "abc"}, follow=True
        )
        self.assertContains(resp, "Не выбрано ни одного уведомления")

    def test_bulk_delete_without_post_does_nothing(self):
        mine = Notification.objects.create(
            user=self.user,
            text="Моё уведомление",
            notif_type=NotificationType.SYSTEM,
        )
        resp = self.client.get(reverse("notifications:bulk_delete"))
        self.assertRedirects(resp, reverse("notifications:list"))
        self.assertTrue(Notification.objects.filter(pk=mine.pk).exists())

    def test_read_all_does_not_touch_foreign_notifications(self):
        mine = Notification.objects.create(
            user=self.user,
            text="Моё уведомление",
            notif_type=NotificationType.SYSTEM,
        )
        resp = self.client.post(reverse("notifications:read_all"))
        self.assertRedirects(resp, reverse("notifications:list"))
        mine.refresh_from_db()
        self.foreign.refresh_from_db()
        self.assertTrue(mine.is_read)
        self.assertFalse(self.foreign.is_read)

    def test_read_all_via_get_does_nothing(self):
        mine = Notification.objects.create(
            user=self.user,
            text="Моё уведомление",
            notif_type=NotificationType.SYSTEM,
        )
        self.client.get(reverse("notifications:read_all"))
        mine.refresh_from_db()
        self.assertFalse(mine.is_read)


class NotificationRedirectTests(TestCase):
    """Переход из уведомления зависит от типа и связанного объекта."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller",
            email="seller@test.local",
            password="SellerPass123!",
            email_confirmed=True,
        )
        self.buyer = User.objects.create_user(
            username="buyer",
            email="buyer@test.local",
            password="BuyerPass123!",
            email_confirmed=True,
        )
        self.admin = User.objects.create_user(
            username="root",
            email="root@test.local",
            password="RootPass123!",
            email_confirmed=True,
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])
        self.ad = make_ad(self.seller)
        self.req = make_request(self.buyer)
        self.match = Match.objects.create(ad=self.ad, request=self.req)

    def _read(self, notif, user):
        self.client.force_login(user)
        return self.client.post(reverse("notifications:read", args=[notif.pk]))

    def test_new_ad_pending_goes_to_ads_moderation(self):
        notif = Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.NEW_AD_PENDING,
            ad=self.ad,
            text="Новое объявление",
        )
        resp = self._read(notif, self.admin)
        self.assertRedirects(resp, reverse("ads:moderation"))
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

    def test_new_request_pending_goes_to_requests_moderation(self):
        notif = Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.NEW_REQUEST_PENDING,
            buy_request=self.req,
            text="Новый запрос",
        )
        resp = self._read(notif, self.admin)
        self.assertRedirects(resp, reverse("buyrequests:moderation"))

    def test_complaint_on_ad_goes_to_ads_moderation(self):
        notif = Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.COMPLAINT_RECEIVED,
            ad=self.ad,
            text="Жалоба на объявление",
        )
        resp = self._read(notif, self.admin)
        self.assertRedirects(resp, reverse("ads:moderation"))

    def test_complaint_on_request_goes_to_requests_moderation(self):
        notif = Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.COMPLAINT_RECEIVED,
            buy_request=self.req,
            text="Жалоба на запрос",
        )
        resp = self._read(notif, self.admin)
        self.assertRedirects(resp, reverse("buyrequests:moderation"))

    def test_complaint_without_object_stays_in_list(self):
        notif = Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.COMPLAINT_RECEIVED,
            text="Жалоба без объекта",
        )
        resp = self._read(notif, self.admin)
        self.assertRedirects(resp, reverse("notifications:list"))

    def test_review_complaint_goes_to_reviews_moderation(self):
        notif = Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.REVIEW_COMPLAINT_RECEIVED,
            text="Жалоба на отзыв",
        )
        resp = self._read(notif, self.admin)
        self.assertRedirects(resp, reverse("deals:reported_reviews"))

    def test_ad_deleted_by_admin_stays_in_list(self):
        notif = Notification.objects.create(
            user=self.seller,
            notif_type=NotificationType.AD_DELETED_BY_ADMIN,
            text="Объявление удалено",
        )
        resp = self._read(notif, self.seller)
        self.assertRedirects(resp, reverse("notifications:list"))

    def test_request_deleted_by_admin_stays_in_list(self):
        notif = Notification.objects.create(
            user=self.buyer,
            notif_type=NotificationType.REQUEST_DELETED_BY_ADMIN,
            text="Запрос удалён",
        )
        resp = self._read(notif, self.buyer)
        self.assertRedirects(resp, reverse("notifications:list"))

    def test_ad_notification_opens_ad_detail(self):
        notif = Notification.objects.create(
            user=self.seller,
            notif_type=NotificationType.AD_APPROVED,
            ad=self.ad,
            text="Объявление одобрено",
        )
        resp = self._read(notif, self.seller)
        self.assertRedirects(resp, reverse("ads:detail", args=[self.ad.pk]))

    def test_request_notification_opens_request_detail(self):
        notif = Notification.objects.create(
            user=self.buyer,
            notif_type=NotificationType.REQUEST_APPROVED,
            buy_request=self.req,
            text="Запрос одобрен",
        )
        resp = self._read(notif, self.buyer)
        self.assertRedirects(resp, reverse("buyrequests:detail", args=[self.req.pk]))

    def test_match_notification_opens_match_detail(self):
        notif = Notification.objects.create(
            user=self.seller,
            notif_type=NotificationType.MATCH_FOUND,
            match=self.match,
            text="Найдено совпадение",
        )
        resp = self._read(notif, self.seller)
        self.assertRedirects(resp, reverse("matching:detail", args=[self.match.pk]))

    def test_system_notification_stays_in_list(self):
        notif = Notification.objects.create(
            user=self.seller,
            notif_type=NotificationType.SYSTEM,
            text="Система",
        )
        resp = self._read(notif, self.seller)
        self.assertRedirects(resp, reverse("notifications:list"))
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

    def test_get_does_not_mark_as_read(self):
        notif = Notification.objects.create(
            user=self.seller,
            notif_type=NotificationType.AD_APPROVED,
            ad=self.ad,
            text="Объявление одобрено",
        )
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("notifications:read", args=[notif.pk]))
        self.assertRedirects(resp, reverse("notifications:list"))
        notif.refresh_from_db()
        self.assertFalse(notif.is_read)


class NotificationModelTests(TestCase):
    def test_mark_as_read_and_str(self):
        user = User.objects.create_user(
            username="user", email="user@test.local", password="UserPass123!"
        )
        notif = Notification.objects.create(
            user=user, text="Текст", notif_type=NotificationType.MATCH_FOUND
        )
        self.assertIn("Найдено совпадение", str(notif))
        self.assertIn(user.email, str(notif))
        notif.mark_as_read()
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

    def test_notification_deleted_with_user(self):
        user = User.objects.create_user(
            username="user", email="user@test.local", password="UserPass123!"
        )
        Notification.objects.create(user=user, text="Текст")
        user.delete()
        self.assertEqual(Notification.objects.count(), 0)


class NotificationEmailCommitTests(TestCase):
    """Письмо ставится в очередь только после коммита уведомления.

    Если транзакцию откатят, письма быть не должно; поэтому сигнал
    регистрирует on_commit, а не отправляет задачу сразу.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="commit_user",
            email="commit_user@test.local",
            password="CommitPass123!",
        )

    def test_email_type_is_enqueued_only_after_commit(self):
        with mock.patch.object(signals, "_enqueue_notification_email") as enqueue:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                notification = Notification.objects.create(
                    user=self.user,
                    notif_type=NotificationType.MATCH_FOUND,
                    text="Найдено совпадение",
                )
            enqueue.assert_not_called()
            self.assertEqual(len(callbacks), 1)
            callbacks[0]()
            enqueue.assert_called_once_with(notification.pk)

    def test_system_notification_does_not_schedule_email(self):
        with mock.patch.object(signals, "_enqueue_notification_email") as enqueue:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                Notification.objects.create(
                    user=self.user,
                    notif_type=NotificationType.SYSTEM,
                    text="Системное сообщение",
                )
            self.assertEqual(callbacks, [])
            enqueue.assert_not_called()

    def test_user_without_email_is_skipped(self):
        self.user.email = ""
        self.user.save(update_fields=["email"])
        with mock.patch.object(signals, "_enqueue_notification_email") as enqueue:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                Notification.objects.create(
                    user=self.user,
                    notif_type=NotificationType.MATCH_FOUND,
                    text="Найдено совпадение",
                )
            self.assertEqual(callbacks, [])
            enqueue.assert_not_called()

    def test_broken_broker_is_logged_but_does_not_raise(self):
        signals.reset_email_queue_breaker()
        self.addCleanup(signals.reset_email_queue_breaker)
        with (
            mock.patch(
                "accounts.tasks.send_notification_email.delay",
                side_effect=OSError("брокер недоступен"),
            ),
            self.assertLogs("notifications", level="ERROR"),
        ):
            signals._enqueue_notification_email(notification_id=1)
