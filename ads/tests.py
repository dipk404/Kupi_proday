import io
import os
import re
import shutil
import tempfile
import time
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import User
from buyrequests.models import BuyRequest, RequestStatus
from core.models import AuditLog, Complaint
from core.templatetags.ui_tags import status_class
from core.test_utils import make_test_image
from notifications import signals
from notifications.models import Notification, NotificationType

from .forms import AdForm
from .models import Ad, AdStatus, FavoriteAd, process_image


def make_published_ad(seller, **kwargs):
    defaults = {
        "product_name": "Яблоки сорт Фуджи",
        "volume": 500,
        "unit": "kg",
        "price": 80,
        "shipping_conditions": "Самовывоз",
        "payment_method": "cash",
        "contact": "+375000000000",
        "status": AdStatus.PUBLISHED,
    }
    defaults.update(kwargs)
    return Ad.objects.create(seller=seller, **defaults)


class AdContactVisibilityTests(TestCase):
    """Контакт объявления виден только аутентифицированным пользователям."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.ad = make_published_ad(self.seller)

    def test_anonymous_detail_hides_contact(self):
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, self.ad.contact)

    def test_authenticated_detail_shows_contact(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.ad.contact)

    def test_anonymous_list_is_public_and_hides_contact(self):
        resp = self.client.get(reverse("ads:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.ad.product_name)
        self.assertNotContains(resp, self.ad.contact)
        self.assertContains(resp, "Контакт виден после входа")

    def test_authenticated_list_shows_contact(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("ads:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.ad.contact)


class AdFavoritesTableTests(TestCase):
    """Избранное: карточка показывает ссылку, статус и дату добавления."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="fav_seller", email="fav_seller@test.local", password="FavSeller123!"
        )
        self.buyer = User.objects.create_user(
            username="fav_buyer", email="fav_buyer@test.local", password="FavBuyer123!"
        )
        self.ad = make_published_ad(self.seller)
        FavoriteAd.objects.create(user=self.buyer, ad=self.ad)

    def test_card_links_to_object_and_shows_added_date(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(f"{reverse('core:favorites')}?tab=ads")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="{reverse("ads:detail", args=[self.ad.pk])}"')
        self.assertContains(resp, 'aria-label="Убрать из избранного"')
        self.assertContains(resp, "fav-icon-on")
        self.assertContains(resp, "Добавлено:")
        self.assertContains(resp, "80 руб.")
        self.assertContains(resp, self.ad.contact)

    def test_archived_favorite_is_marked(self):
        self.ad.status = AdStatus.ARCHIVED
        self.ad.save(update_fields=["status"])
        self.client.force_login(self.buyer)
        resp = self.client.get(f"{reverse('core:favorites')}?tab=ads")
        self.assertContains(resp, status_class(AdStatus.ARCHIVED))

    def test_empty_state_offers_catalog_link(self):
        self.client.force_login(self.seller)
        resp = self.client.get(f"{reverse('core:favorites')}?tab=ads")
        self.assertContains(resp, "Здесь пока ничего нет")
        self.assertContains(resp, f'href="{reverse("ads:list")}"')

    def test_toggle_url_present(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(f"{reverse('core:favorites')}?tab=ads")
        self.assertContains(resp, f'action="{reverse("ads:toggle_favorite", args=[self.ad.pk])}"')

    def test_old_url_redirects_to_unified_page(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("ads:favorites"))
        self.assertRedirects(resp, f"{reverse('core:favorites')}?tab=ads")


class OpenRedirectTests(TestCase):
    """next и HTTP_REFERER валидируются через url_has_allowed_host_and_scheme."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.ad = make_published_ad(self.seller)

    def test_confirm_delete_does_not_echo_external_next(self):
        self.client.force_login(self.seller)
        url = reverse("ads:delete", args=[self.ad.pk]) + "?next=https://evil.example.com"
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "https://evil.example.com")
        self.assertContains(resp, "/ads/my/")

    def test_delete_post_with_external_next_redirects_to_fallback(self):
        self.client.force_login(self.seller)
        resp = self.client.post(
            reverse("ads:delete", args=[self.ad.pk]),
            {"next": "https://evil.example.com"},
        )
        self.assertRedirects(resp, reverse("ads:my_ads"))

    def test_admin_delete_bad_referer_redirects_to_list(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("ads:admin_delete", args=[self.ad.pk]),
            {},
            HTTP_REFERER="https://evil.example.com",
        )
        self.assertRedirects(resp, reverse("ads:list"))


class AdminDeleteWithUnavailableBrokerTests(TestCase):
    """Удаление администратором не ждёт недоступный брокер.

    Недоступность имитируется падением send_notification_email.delay: само
    уведомление в БД уже создано, а письмо — побочный канал, поэтому
    операция завершается успешно и быстро.
    """

    def setUp(self):
        self.seller = User.objects.create_user(
            username="broker_seller",
            email="broker_seller@test.local",
            password="BrokerPass123!",
        )
        self.buyer = User.objects.create_user(
            username="broker_buyer",
            email="broker_buyer@test.local",
            password="BrokerPass123!",
        )
        self.admin = User.objects.create_superuser(
            username="broker_root",
            email="broker_root@test.local",
            password="BrokerPass123!",
        )
        self.client.force_login(self.admin)
        # Предохранитель живёт между тестами: каждый тест начинает с одной
        # попытки .delay(), чтобы проверка «быстро при сбое» осталась честной.
        signals.reset_email_queue_breaker()

    def _delete_ad_with_broken_broker(self):
        ad = make_published_ad(self.seller)
        ad_pk = ad.pk
        started = time.perf_counter()
        with (
            self.assertLogs("notifications", level="ERROR"),
            mock.patch(
                "accounts.tasks.send_notification_email.delay",
                side_effect=OSError("брокер недоступен"),
            ) as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(
                reverse("ads:admin_delete", args=[ad_pk]),
                {"reason": "спам"},
            )
        elapsed = time.perf_counter() - started
        return response, elapsed, delay, ad_pk

    def test_ad_delete_succeeds_quickly_when_broker_is_down(self):
        response, elapsed, delay, ad_pk = self._delete_ad_with_broken_broker()
        self.assertRedirects(response, reverse("ads:list"))
        self.assertEqual(delay.call_count, 1)
        self.assertFalse(Ad.objects.filter(pk=ad_pk).exists())
        self.assertTrue(
            Notification.objects.filter(
                user=self.seller, notif_type=NotificationType.AD_DELETED_BY_ADMIN
            ).exists()
        )
        self.assertLess(elapsed, 0.5)

    def test_request_delete_succeeds_when_broker_is_down(self):
        buy_request = BuyRequest.objects.create(
            buyer=self.buyer,
            product_name="Груши",
            volume=400,
            unit="kg",
            price_min=70,
            price_max=90,
            payment_method="cash",
            contact="+375000000001",
            status=RequestStatus.ACTIVE,
        )
        request_pk = buy_request.pk
        with (
            self.assertLogs("notifications", level="ERROR"),
            mock.patch(
                "accounts.tasks.send_notification_email.delay",
                side_effect=OSError("брокер недоступен"),
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(
                reverse("buyrequests:admin_delete", args=[request_pk]),
                {"reason": "спам"},
            )
        self.assertRedirects(response, reverse("buyrequests:list"))
        self.assertFalse(BuyRequest.objects.filter(pk=request_pk).exists())
        self.assertTrue(
            Notification.objects.filter(
                user=self.buyer, notif_type=NotificationType.REQUEST_DELETED_BY_ADMIN
            ).exists()
        )


class RepeatedDeleteTests(TestCase):
    """Повторный POST после успешного удаления не должен давать 404."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="delete_owner",
            email="delete_owner@test.local",
            password="DeleteOwner123!",
        )
        self.admin = User.objects.create_superuser(
            username="delete_root",
            email="delete_root@test.local",
            password="DeleteRoot123!",
        )
        cache.clear()

    def test_second_admin_delete_post_redirects_with_message(self):
        ad = make_published_ad(self.owner)
        url = reverse("ads:admin_delete", args=[ad.pk])
        self.client.force_login(self.admin)
        first = self.client.post(url, {"reason": "спам"})
        self.assertRedirects(first, reverse("ads:list"))
        second = self.client.post(url, {"reason": "спам"})
        self.assertEqual(second.status_code, 302)
        self.assertRedirects(second, reverse("ads:list"))
        messages = list(second.wsgi_request._messages)
        self.assertIn("уже удалена", str(messages[-1]))
        self.assertEqual(AuditLog.objects.filter(action="ad.delete_by_admin").count(), 1)

    def test_get_of_deleted_ad_still_returns_404(self):
        ad = make_published_ad(self.owner)
        pk = ad.pk
        ad.delete()
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:admin_delete", args=[pk]))
        self.assertEqual(resp.status_code, 404)

    def test_second_owner_delete_post_redirects_with_message(self):
        ad = make_published_ad(self.owner)
        url = reverse("ads:delete", args=[ad.pk])
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(url), reverse("ads:my_ads"))
        second = self.client.post(url)
        self.assertEqual(second.status_code, 302)
        messages = list(second.wsgi_request._messages)
        self.assertIn("уже удалена", str(messages[-1]))


class EmailQueueBreakerTests(TestCase):
    """После сбоя брокера 60 секунд не обращаемся к .delay()."""

    def setUp(self):
        signals.reset_email_queue_breaker()

    def tearDown(self):
        signals.reset_email_queue_breaker()

    def test_delay_is_not_called_during_cooldown(self):
        with (
            mock.patch(
                "accounts.tasks.send_notification_email.delay",
                side_effect=OSError("брокер недоступен"),
            ) as delay,
            self.assertLogs("notifications", level="ERROR"),
        ):
            signals._enqueue_notification_email(1)
            self.assertEqual(delay.call_count, 1)
            signals._enqueue_notification_email(2)
            signals._enqueue_notification_email(3)
            self.assertEqual(delay.call_count, 1)

    def test_delay_is_called_again_after_cooldown(self):
        clock = {"now": 0.0}
        with (
            mock.patch(
                "accounts.tasks.send_notification_email.delay",
                side_effect=OSError("брокер недоступен"),
            ) as delay,
            self.assertLogs("notifications", level="ERROR"),
            mock.patch.object(signals.time, "monotonic", side_effect=lambda: clock["now"]),
        ):
            signals._enqueue_notification_email(1)
            signals._enqueue_notification_email(2)
            self.assertEqual(delay.call_count, 1)
            clock["now"] = 61.0
            signals._enqueue_notification_email(3)
            self.assertEqual(delay.call_count, 2)


class AdComplaintTests(TestCase):
    """Жалобы: только POST, повторные разрешены, только по активному объекту."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.complainant = User.objects.create_user(
            username="complainant",
            email="complainant@test.local",
            password="ComplaintPass123!",
        )
        self.ad = make_published_ad(self.seller)
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="complaint_admin",
            email="complaint_admin@test.local",
            password="AdminPass123!",
            role=User.Role.ADMIN,
        )

    def test_get_returns_405(self):
        self.client.force_login(self.complainant)
        resp = self.client.get(reverse("ads:complain", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 405)

    def test_complain_on_own_ad_forbidden(self):
        self.client.force_login(self.seller)
        resp = self.client.post(reverse("ads:complain", args=[self.ad.pk]), {"reason": "Спам"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Complaint.objects.filter(user=self.seller, object_id=self.ad.pk).exists())

    def test_complain_on_non_published_ad_forbidden(self):
        self.ad.status = AdStatus.ARCHIVED
        self.ad.save(update_fields=["status"])
        self.client.force_login(self.complainant)
        resp = self.client.post(reverse("ads:complain", args=[self.ad.pk]), {"reason": "Спам"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            Complaint.objects.filter(user=self.complainant, object_id=self.ad.pk).exists()
        )

    def test_repeat_complaint_creates_two_entries_and_two_notifications(self):
        self.client.force_login(self.complainant)
        url = reverse("ads:complain", args=[self.ad.pk])
        detail_url = reverse("ads:detail", args=[self.ad.pk])
        self.assertRedirects(self.client.post(url, {"reason": "Спам"}), detail_url)
        self.ad.refresh_from_db()
        self.assertTrue(self.ad.has_pending_complaint)

        moment = timezone.now() + timedelta(seconds=181)
        with mock.patch("django.utils.timezone.now", return_value=moment):
            self.assertRedirects(self.client.post(url, {"reason": "Мошенничество"}), detail_url)
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.ad.pk).count(),
            2,
        )
        self.assertEqual(
            Notification.objects.filter(
                user=self.admin, notif_type=NotificationType.COMPLAINT_RECEIVED, ad=self.ad
            ).count(),
            2,
        )

    def test_three_complaints_are_accepted_and_fourth_is_rejected(self):
        self.client.force_login(self.complainant)
        url = reverse("ads:complain", args=[self.ad.pk])
        base = timezone.now() - timedelta(seconds=900)
        for index in range(3):
            moment = base + timedelta(seconds=index * 181)
            with mock.patch("django.utils.timezone.now", return_value=moment):
                resp = self.client.post(url, {"reason": f"Жалоба {index}"})
            self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.ad.pk).count(), 3
        )

        resp = self.client.post(url, {"reason": "Ещё одна"}, follow=True)
        self.assertContains(
            resp, "Вы уже отправили 3 жалобы на эту запись: больше отправлять нельзя"
        )
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.ad.pk).count(), 3
        )

    def test_complaint_before_cooldown_is_rejected_with_wait_time(self):
        self.client.force_login(self.complainant)
        url = reverse("ads:complain", args=[self.ad.pk])
        moment = timezone.now() - timedelta(seconds=60)
        with mock.patch("django.utils.timezone.now", return_value=moment):
            self.client.post(url, {"reason": "Спам"})
        resp = self.client.post(url, {"reason": "Опять"}, follow=True)
        self.assertContains(resp, "Следующую жалобу на эту запись можно отправить через 2 мин")
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.ad.pk).count(), 1
        )


class AdModerationPostOnlyTests(TestCase):
    """Одобрение/отклонение объявления — только POST."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.casual = User.objects.create_user(
            username="casual", email="casual@test.local", password="CasualPass123!"
        )
        self.ad = Ad.objects.create(
            seller=self.seller,
            product_name="Яблоки сорт Фуджи",
            volume=500,
            unit="kg",
            price=80,
            shipping_conditions="Самовывоз",
            payment_method="cash",
            contact="+375000000000",
            status=AdStatus.MODERATION,
        )

    def test_get_approve_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("ads:moderate_approve", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 405)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.MODERATION)

    def test_get_reject_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("ads:moderate_reject", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 405)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.MODERATION)

    def test_post_approve_publishes(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("ads:moderate_approve", args=[self.ad.pk]))
        self.assertRedirects(resp, reverse("ads:moderation"))
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)

    def test_post_reject_without_reason_does_not_change_status(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("ads:moderate_reject", args=[self.ad.pk]))
        self.assertRedirects(resp, reverse("ads:moderation"))
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.MODERATION)

    def test_regular_user_has_no_access(self):
        self.client.force_login(self.casual)
        resp = self.client.post(reverse("ads:moderate_approve", args=[self.ad.pk]))
        self.assertRedirects(resp, reverse("core:home"))
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.MODERATION)


def _valid_ad_form_data(**overrides):
    data = {
        "product_name": "Яблоки свежие",
        "volume": "500",
        "unit": "kg",
        "price": "80",
        "shipping_conditions": "",
        "payment_method": ["cash"],
        "contact": "+375000000000",
        "note": "",
    }
    data.update(overrides)
    return data


class AdCreateRateLimitTests(TestCase):
    """Создание и правка объявлений: 10/h и 20/h, суперпользователь без лимита."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.seller = User.objects.create_user(
            username="rate_seller",
            email="rate_seller@test.local",
            password="SellerPass123!",
            first_name="Иван",
        )
        self.client.force_login(self.seller)

    def _post(self, name, **extra):
        data = _valid_ad_form_data(product_name=name)
        data.update(extra)
        data["image"] = make_test_image()
        return self.client.post(reverse("ads:add"), data)

    def test_eleventh_create_post_is_blocked(self):
        for index in range(10):
            self.assertEqual(self._post(f"Яблоки-{chr(0x410 + index)}").status_code, 302)
        resp = self._post("Арбуз")
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Слишком много запросов. Попробуйте позже.", status_code=403)
        self.assertEqual(Ad.objects.filter(seller=self.seller).count(), 10)

    def test_twenty_first_update_post_is_blocked(self):
        ad = Ad.objects.create(
            seller=self.seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=100,
            shipping_conditions="Самовывоз",
            payment_method="cash",
            status=AdStatus.PUBLISHED,
        )
        url = reverse("ads:edit", args=[ad.pk])
        for index in range(20):
            data = _valid_ad_form_data(product_name=f"Груши-{chr(0x410 + index)}")
            data["image"] = make_test_image()
            resp = self.client.post(url, data)
            self.assertEqual(resp.status_code, 302)
        data = _valid_ad_form_data(product_name="Арбуз")
        data["image"] = make_test_image()
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Слишком много запросов. Попробуйте позже.", status_code=403)

    def test_superuser_is_not_rate_limited(self):
        admin = User.objects.create_superuser(
            username="rate_admin",
            email="rate_admin@test.local",
            password="AdminPass123!",
            first_name="Админ",
        )
        self.client.force_login(admin)
        for index in range(11):
            data = _valid_ad_form_data(product_name=f"Груши-{chr(0x410 + index)}")
            data["image"] = make_test_image()
            resp = self.client.post(reverse("ads:add"), data)
            self.assertEqual(resp.status_code, 302)
        self.assertEqual(Ad.objects.filter(seller=admin).count(), 11)


class AdImageValidationTests(TestCase):
    """Загрузка изображения: формат, размеры и пересохранение без EXIF."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _png(self, size, name="photo.png", color=(255, 0, 0)):
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, format="PNG")
        return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")

    def test_non_image_file_rejected(self):
        file = SimpleUploadedFile(
            "photo.jpg", b"hello, this is not an image", content_type="image/jpeg"
        )
        form = AdForm(data=_valid_ad_form_data(), files={"image": file})
        self.assertFalse(form.is_valid())
        self.assertIn("изображен", form.errors.get("image", [""])[0].lower())

    def test_unsupported_extension_rejected(self):
        file = SimpleUploadedFile("photo.txt", b"data", content_type="text/plain")
        form = AdForm(data=_valid_ad_form_data(), files={"image": file})
        self.assertFalse(form.is_valid())

    def test_oversized_dimensions_rejected(self):
        file = self._png((4001, 10))
        with self.settings(MEDIA_ROOT=self.tmpdir):
            form = AdForm(data=_valid_ad_form_data(), files={"image": file})
        self.assertFalse(form.is_valid())
        self.assertIn("4000", form.errors.get("image", [""])[0])

    def test_decompression_bomb_is_rejected_before_load(self):
        upload = self._png((5000, 5000))
        Image.init()
        with mock.patch.object(Image.Image, "load", side_effect=AssertionError("load вызван")):
            with self.assertRaises(ValidationError) as caught:
                process_image(upload)
        self.assertIn("4000", str(caught.exception))

    def test_valid_image_stored_with_uuid_name(self):
        with self.settings(MEDIA_ROOT=self.tmpdir):
            form = AdForm(
                data=_valid_ad_form_data(),
                files={"image": self._png((10, 10))},
            )
            self.assertTrue(form.is_valid(), form.errors)
            ad = form.save(commit=False)
            ad.seller = self.seller
            ad.save()
        self.assertRegex(ad.image.name, re.compile(r"ads/\d{4}/\d{2}/[0-9a-f]{32}\.png"))

    def test_exif_is_stripped_when_saved(self):
        buf = io.BytesIO()
        img = Image.new("RGB", (10, 10), (255, 0, 0))
        exif = Image.Exif()
        exif[0x010F] = "TestCamera"
        img.save(buf, format="JPEG", exif=exif)
        file = SimpleUploadedFile("camera.jpg", buf.getvalue(), content_type="image/jpeg")
        with self.settings(MEDIA_ROOT=self.tmpdir):
            form = AdForm(data=_valid_ad_form_data(), files={"image": file})
            self.assertTrue(form.is_valid(), form.errors)
            ad = form.save(commit=False)
            ad.seller = self.seller
            ad.save()
            saved_path = ad.image.path
        with Image.open(saved_path) as reopened:
            self.assertNotIn(0x010F, reopened.getexif())

    def test_image_is_required_on_create(self):
        form = AdForm(data=_valid_ad_form_data())
        self.assertFalse(form.is_valid())
        self.assertIn("image", form.errors)

    def test_clear_checkbox_is_hidden_for_required_image(self):
        ad = Ad()
        ad.image.name = "ads/2026/01/existing.png"
        html = AdForm(instance=ad).as_p()
        self.assertIn("existing.png", html)
        self.assertNotIn("image-clear", html)

    def test_existing_image_is_kept_when_editing_without_upload(self):
        with self.settings(MEDIA_ROOT=self.tmpdir):
            form = AdForm(data=_valid_ad_form_data(), files={"image": self._png((10, 10))})
            self.assertTrue(form.is_valid(), form.errors)
            ad = form.save(commit=False)
            ad.seller = self.seller
            ad.save()
            original_name = ad.image.name
            edit_form = AdForm(instance=ad, data=_valid_ad_form_data(product_name="Яблоки новые"))
            self.assertTrue(edit_form.is_valid(), edit_form.errors)
            edit_form.save()
        ad.refresh_from_db()
        self.assertEqual(ad.image.name, original_name)


class AdPendingImageTests(TestCase):
    """При ошибке в другом поле сохраняются текст формы и выбранное фото."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="pending_seller",
            email="pending_seller@test.local",
            password="PendingPass123!",
            first_name="Продавец",
        )
        self.tmpdir = tempfile.mkdtemp()
        self.media_override = override_settings(MEDIA_ROOT=self.tmpdir)
        self.media_override.enable()
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.addCleanup(self.media_override.disable)
        self.client.force_login(self.seller)
        self.url = reverse("ads:add")

    def _bad_payload(self):
        return _valid_ad_form_data(
            volume="12.5",
            unit="t",
            payment_method=["card"],
            price="-1",
            note="Примечание сохранилось",
        )

    def _token_from(self, html):
        match = re.search(r'name="image_token" value="([0-9a-f]{32})"', html)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_invalid_form_keeps_values_and_reuses_saved_photo(self):
        payload = self._bad_payload()
        payload["image"] = make_test_image("photo.png")
        resp = self.client.post(self.url, payload)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Яблоки свежие")
        self.assertContains(resp, 'name="volume" value="12.5"')
        self.assertContains(resp, '<option value="t" selected>')
        self.assertRegex(resp.content.decode(), r'value="card"[^>]*checked')
        self.assertContains(resp, "Примечание сохранилось")
        self.assertContains(resp, "Выбранное фото сохранено: photo.png")

        token = self._token_from(resp.content.decode())
        path = self.client.session["pending_uploads"][token]
        self.assertTrue(default_storage.exists(path))

        data = _valid_ad_form_data(
            volume="12.5",
            unit="t",
            payment_method=["card"],
            price="80",
            note="Примечание сохранилось",
        )
        data["image_token"] = token
        resp = self.client.post(self.url, data)
        self.assertRedirects(resp, reverse("ads:my_ads"))

        ad = Ad.objects.get(product_name="Яблоки свежие")
        self.assertRegex(ad.image.name, r"^ads/\d{4}/\d{2}/[0-9a-f]{32}\.png$")
        self.assertFalse(default_storage.exists(path))
        self.assertNotIn("pending_uploads", self.client.session)

    def test_forged_token_does_not_restore_photo(self):
        data = _valid_ad_form_data()
        data["image_token"] = "f" * 32
        resp = self.client.post(self.url, data)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Фото обязательно")
        self.assertFalse(Ad.objects.exists())

    def test_new_upload_removes_stale_temporary_file(self):
        old_token = "a" * 32
        old_path = f"tmp_uploads/{old_token}.png"
        default_storage.save(old_path, ContentFile(make_test_image().read()))
        old_time = time.time() - 25 * 60 * 60
        os.utime(default_storage.path(old_path), (old_time, old_time))

        session = self.client.session
        session["pending_uploads"] = {old_token: old_path}
        session.save()

        payload = self._bad_payload()
        payload["image"] = make_test_image("fresh.png")
        resp = self.client.post(self.url, payload)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(default_storage.exists(old_path))
        pending = self.client.session["pending_uploads"]
        self.assertEqual(len(pending), 1)
        self.assertNotIn(old_token, pending)


class AdFieldValidatorTests(TestCase):
    """Валидация названия, объёма и цены в форме объявления."""

    def test_short_product_name_rejected(self):
        form = AdForm(
            data=_valid_ad_form_data(product_name="АБ"), files={"image": make_test_image()}
        )
        self.assertFalse(form.is_valid())
        self.assertIn("product_name", form.errors)

    def test_oversized_volume_rejected(self):
        form = AdForm(data=_valid_ad_form_data(volume="100001"), files={"image": make_test_image()})
        self.assertFalse(form.is_valid())
        self.assertIn("volume", form.errors)

    def test_oversized_price_rejected(self):
        form = AdForm(
            data=_valid_ad_form_data(price="10000001"), files={"image": make_test_image()}
        )
        self.assertFalse(form.is_valid())
        self.assertIn("price", form.errors)

    def test_zero_price_allowed(self):
        form = AdForm(data=_valid_ad_form_data(price="0"), files={"image": make_test_image()})
        self.assertTrue(form.is_valid(), form.errors)


class AdAdminActionTests(TestCase):
    """Действие админки «Опубликовать» — переход publish() и уведомление автору."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.ad = make_published_ad(
            self.seller, product_name="Яблоки сорт Фуджи", status=AdStatus.MODERATION
        )
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _run_action(self, action):
        return self.client.post(
            reverse("admin:ads_ad_changelist"),
            {"action": action, "_selected_action": [str(self.ad.pk)], "index": "0"},
        )

    def test_make_published_uses_publish_and_notifies(self):
        with mock.patch.object(
            Ad,
            "publish",
            autospec=True,
            side_effect=lambda ad: Ad.objects.filter(pk=ad.pk).update(status=AdStatus.PUBLISHED),
        ) as publish_mock:
            self.client.force_login(self.superuser)
            resp = self._run_action("make_published")
        self.assertEqual(resp.status_code, 302)
        publish_mock.assert_called_once()
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)
        note = Notification.objects.filter(
            user=self.seller, notif_type=NotificationType.AD_APPROVED
        ).first()
        self.assertIsNotNone(note, "автор не получил AD_APPROVED")
        self.assertEqual(note.ad_id, self.ad.pk)

    def test_make_published_without_complaint_sends_notification(self):
        self.client.force_login(self.superuser)
        self._run_action("make_published")
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)
        self.assertTrue(
            Notification.objects.filter(
                user=self.seller, notif_type=NotificationType.AD_APPROVED, ad=self.ad
            ).exists()
        )

    def test_make_published_clears_pending_complaint_without_extra_notification(self):
        self.ad.has_pending_complaint = True
        self.ad.save(update_fields=["has_pending_complaint"])
        self.client.force_login(self.superuser)
        self._run_action("make_published")
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)
        self.assertFalse(self.ad.has_pending_complaint)
        self.assertFalse(
            Notification.objects.filter(
                user=self.seller, notif_type=NotificationType.AD_APPROVED
            ).exists()
        )


def test_already_published_ad_is_not_touched(self):
    self.ad.status = AdStatus.PUBLISHED
    self.ad.save(update_fields=["status"])
    self.client.force_login(self.superuser)
    self._run_action("make_published")
    self.assertFalse(
        Notification.objects.filter(
            user=self.seller, notif_type=NotificationType.AD_APPROVED
        ).exists()
    )


class AdComplaintModerationTests(TestCase):
    """
    Разделение модерации и жалоб: «Оставить» снимает жалобу, но не публикует
    заново архивное или отклонённое объявление.
    """

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )

    def _approve(self, ad):
        return self.client.post(reverse("ads:moderate_approve", args=[ad.pk]))

    def test_complaint_on_archived_ad_only_clears_complaint(self):
        ad = make_published_ad(self.seller, status=AdStatus.ARCHIVED, has_pending_complaint=True)
        self.client.force_login(self.superuser)
        resp = self._approve(ad)
        self.assertRedirects(resp, reverse("ads:moderation"))
        ad.refresh_from_db()
        self.assertEqual(ad.status, AdStatus.ARCHIVED)
        self.assertFalse(ad.has_pending_complaint)
        self.assertFalse(
            Notification.objects.filter(
                user=self.seller, notif_type=NotificationType.AD_APPROVED
            ).exists()
        )

    def test_complaint_on_rejected_ad_keeps_rejected(self):
        ad = make_published_ad(self.seller, status=AdStatus.REJECTED, has_pending_complaint=True)
        self.client.force_login(self.superuser)
        self._approve(ad)
        ad.refresh_from_db()
        self.assertEqual(ad.status, AdStatus.REJECTED)
        self.assertFalse(ad.has_pending_complaint)

    def test_moderation_ad_is_published_and_notified(self):
        ad = make_published_ad(self.seller, status=AdStatus.MODERATION, has_pending_complaint=True)
        self.client.force_login(self.superuser)
        self._approve(ad)
        ad.refresh_from_db()
        self.assertEqual(ad.status, AdStatus.PUBLISHED)
        self.assertFalse(ad.has_pending_complaint)
        self.assertTrue(
            Notification.objects.filter(
                user=self.seller, notif_type=NotificationType.AD_APPROVED, ad=ad
            ).exists()
        )

    def test_reject_with_complaint_unpublishes(self):
        ad = make_published_ad(self.seller, status=AdStatus.PUBLISHED, has_pending_complaint=True)
        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("ads:moderate_reject", args=[ad.pk]),
            {"reason": "недостоверное описание"},
        )
        self.assertRedirects(resp, reverse("ads:moderation"))
        ad.refresh_from_db()
        self.assertEqual(ad.status, AdStatus.REJECTED)
        self.assertFalse(ad.has_pending_complaint)

    def test_moderation_list_shows_complaint_labels(self):
        make_published_ad(
            self.seller,
            product_name="Архивное",
            status=AdStatus.ARCHIVED,
            has_pending_complaint=True,
        )
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertContains(resp, "Оставить")
        self.assertContains(resp, "Снять с публикации")

    def test_moderation_action_logged(self):
        ad = make_published_ad(self.seller, status=AdStatus.ARCHIVED, has_pending_complaint=True)
        self.client.force_login(self.superuser)
        self._approve(ad)
        entry = AuditLog.objects.filter(action="ad.complaint_dismissed", target_id=ad.pk).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.superuser)
        self.assertEqual(entry.target_type, "ads.ad")
        self.assertEqual(entry.details["status"], AdStatus.ARCHIVED)

    def test_admin_delete_is_audited(self):
        ad = make_published_ad(self.seller, status=AdStatus.PUBLISHED)
        ad_pk = ad.pk
        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("ads:admin_delete", args=[ad_pk]),
            {"reason": "спам"},
            HTTP_REFERER=reverse("ads:list"),
        )
        self.assertRedirects(resp, reverse("ads:list"))
        entry = AuditLog.objects.filter(
            action="ad.delete_by_admin", target_type="ads.ad", target_id=ad_pk
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.superuser)
        self.assertEqual(entry.details["reason"], "спам")
        self.assertEqual(entry.details["previous_status"], AdStatus.PUBLISHED)
        self.assertFalse(Ad.objects.filter(pk=ad_pk).exists())


class AdIdorAndOwnershipTests(TestCase):
    """
    Чужое объявление нельзя править и удалить, архивировать и добавлять
    в избранное можно только по POST, а «мои объявления» показывают
    только собственные записи.
    """

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller",
            email="seller@test.local",
            password="SellerPass123!",
            first_name="Продавец",
        )
        self.stranger = User.objects.create_user(
            username="stranger",
            email="stranger@test.local",
            password="StrangerPass123!",
            first_name="Посторонний",
        )
        self.admin = User.objects.create_user(
            username="root",
            email="root@test.local",
            password="RootPass123!",
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])
        self.tmpdir = tempfile.mkdtemp()
        media_override = override_settings(MEDIA_ROOT=self.tmpdir)
        media_override.enable()
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.addCleanup(media_override.disable)
        self.ad = make_published_ad(self.seller)
        self.ad.image.save("existing.png", make_test_image(), save=True)
        self.ad_image_name = self.ad.image.name
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _edit_payload(self, **overrides):
        payload = {
            "product_name": "Яблоки Фуджи новый урожай",
            "volume": 500,
            "unit": "kg",
            "price": 90,
            "shipping_conditions": "Самовывоз",
            "payment_method": ["cash"],
            "contact": "+375000000000",
        }
        payload.update(overrides)
        return payload

    def test_stranger_cannot_open_edit_form(self):
        self.client.force_login(self.stranger)
        resp = self.client.get(reverse("ads:edit", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_stranger_cannot_edit_by_post(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("ads:edit", args=[self.ad.pk]), self._edit_payload())
        self.assertEqual(resp.status_code, 403)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.product_name, "Яблоки сорт Фуджи")

    def test_owner_can_open_edit_form(self):
        self.client.force_login(self.seller)
        self.assertEqual(self.client.get(reverse("ads:edit", args=[self.ad.pk])).status_code, 200)

    def test_owner_post_edit_resets_status_to_moderation(self):
        self.client.force_login(self.seller)
        resp = self.client.post(reverse("ads:edit", args=[self.ad.pk]), self._edit_payload())
        self.assertEqual(resp.status_code, 302)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.MODERATION)
        self.assertEqual(self.ad.product_name, "Яблоки Фуджи новый урожай")

    def test_owner_post_edit_notifies_admin(self):
        self.client.force_login(self.seller)
        self.client.post(reverse("ads:edit", args=[self.ad.pk]), self._edit_payload())
        self.assertTrue(
            Notification.objects.filter(
                user=self.admin,
                notif_type=NotificationType.NEW_AD_PENDING,
                ad=self.ad,
            ).exists()
        )

    def test_owner_post_edit_keeps_existing_image_without_upload(self):
        self.client.force_login(self.seller)
        resp = self.client.post(reverse("ads:edit", args=[self.ad.pk]), self._edit_payload())
        self.assertEqual(resp.status_code, 302)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.image.name, self.ad_image_name)

    def test_anonymous_cannot_edit(self):
        # ObjectOwnerRequiredMixin поднимает PermissionDenied и для анонимов.
        resp = self.client.get(reverse("ads:edit", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_stranger_cannot_delete(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("ads:delete", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Ad.objects.filter(pk=self.ad.pk).exists())

    def test_delete_get_shows_confirm_page_and_post_deletes(self):
        self.client.force_login(self.seller)
        get_resp = self.client.get(reverse("ads:delete", args=[self.ad.pk]))
        self.assertEqual(get_resp.status_code, 200)
        self.assertTrue(Ad.objects.filter(pk=self.ad.pk).exists())
        post_resp = self.client.post(reverse("ads:delete", args=[self.ad.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.assertFalse(Ad.objects.filter(pk=self.ad.pk).exists())

    def test_admin_may_delete_foreign_ad(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("ads:delete", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Ad.objects.filter(pk=self.ad.pk).exists())

    def test_archive_requires_post(self):
        self.client.force_login(self.seller)
        get_resp = self.client.get(reverse("ads:archive", args=[self.ad.pk]))
        self.assertEqual(get_resp.status_code, 302)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)
        post_resp = self.client.post(reverse("ads:archive", args=[self.ad.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.ARCHIVED)

    def test_any_authenticated_user_may_favorite_own_list(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("ads:toggle_favorite", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(FavoriteAd.objects.filter(user=self.stranger, ad=self.ad).exists())
        favorites = self.client.get(reverse("core:favorites"))
        self.assertContains(favorites, self.ad.product_name)

    def test_owner_can_toggle_favorite_twice(self):
        self.client.force_login(self.seller)
        self.client.post(reverse("ads:toggle_favorite", args=[self.ad.pk]))
        self.assertTrue(FavoriteAd.objects.filter(user=self.seller, ad=self.ad).exists())
        self.client.post(reverse("ads:toggle_favorite", args=[self.ad.pk]))
        self.assertFalse(FavoriteAd.objects.filter(user=self.seller, ad=self.ad).exists())

    def test_my_ads_only_lists_own_objects(self):
        other_ad = make_published_ad(self.stranger, product_name="Груши свежие")
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:my_ads"))
        self.assertContains(resp, self.ad.product_name)
        self.assertNotContains(resp, other_ad.product_name)

    def test_complain_requires_authentication(self):
        self.assertEqual(self.client.get(reverse("ads:detail", args=[self.ad.pk])).status_code, 200)
        resp = self.client.post(
            reverse("ads:complain", args=[self.ad.pk]),
            {
                "reason": "спам",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])


class AdProductSearchTests(TestCase):
    """Поиск предложений: регистр, ё/е и формы слова дают один результат."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="search_seller", email="search_seller@test.local", password="SearchPass123!"
        )
        cls.watermelons = [
            make_published_ad(cls.seller, product_name="Арбуз Гладкий"),
            make_published_ad(cls.seller, product_name="Арбузы Сочные"),
            make_published_ad(cls.seller, product_name="Арбузы Нежные"),
        ]
        cls.apples = make_published_ad(cls.seller, product_name="Яблоки")
        cls.hedgehog = make_published_ad(cls.seller, product_name="Ёж лесной")

    def _names(self, query):
        resp = self.client.get(reverse("ads:list"), {"product": query})
        self.assertEqual(resp.status_code, 200)
        return {ad.product_name for ad in resp.context["ads"]}

    def test_all_case_and_number_variants_match_the_same_ads(self):
        expected = {ad.product_name for ad in self.watermelons}
        for query in ("арбузы", "Арбузы", "АРБУЗЫ", "арбуз", "АрБуЗ"):
            with self.subTest(query=query):
                self.assertEqual(self._names(query), expected)

    def test_other_product_is_not_matched(self):
        self.assertEqual(self._names("яблоки"), {"Яблоки"})

    def test_tokens_are_combined_with_and(self):
        self.assertEqual(self._names("арбуз сочные"), {"Арбузы Сочные"})

    def test_yo_and_e_are_equivalent(self):
        # Подстрока «еж» есть и в «Нежные», и в «Ёж лесной».
        expected = {"Ёж лесной", "Арбузы Нежные"}
        for query in ("ёж", "ЕЖ", "еж", "Еж"):
            with self.subTest(query=query):
                self.assertEqual(self._names(query), expected)
