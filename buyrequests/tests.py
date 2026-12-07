import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import AuditLog, Complaint
from core.test_utils import make_test_image
from notifications.models import Notification, NotificationType

from .forms import BuyRequestForm
from .models import BuyRequest, FavoriteRequest, RequestStatus


def make_active_request(buyer, **kwargs):
    defaults = {
        "product_name": "Яблоки",
        "volume": 300,
        "unit": "kg",
        "price_min": 70,
        "price_max": 90,
        "payment_method": "card",
        "contact": "+375000000001",
        "status": RequestStatus.ACTIVE,
    }
    defaults.update(kwargs)
    return BuyRequest.objects.create(buyer=buyer, **defaults)


class RequestModerationPostOnlyTests(TestCase):
    """Одобрение/отклонение запроса — только POST."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.casual = User.objects.create_user(
            username="casual", email="casual@test.local", password="CasualPass123!"
        )
        self.req = BuyRequest.objects.create(
            buyer=self.buyer,
            product_name="Яблоки",
            volume=300,
            unit="kg",
            price_min=70,
            price_max=90,
            payment_method="card",
            contact="+375000000001",
            status=RequestStatus.MODERATION,
        )

    def test_get_approve_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("buyrequests:moderate_approve", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 405)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_get_reject_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("buyrequests:moderate_reject", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 405)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_post_approve_activates(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("buyrequests:moderate_approve", args=[self.req.pk]))
        self.assertRedirects(resp, reverse("buyrequests:moderation"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.ACTIVE)

    def test_post_reject_without_reason_does_not_change_status(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("buyrequests:moderate_reject", args=[self.req.pk]))
        self.assertRedirects(resp, reverse("buyrequests:moderation"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_regular_user_has_no_access(self):
        self.client.force_login(self.casual)
        resp = self.client.post(reverse("buyrequests:moderate_approve", args=[self.req.pk]))
        self.assertRedirects(resp, reverse("core:home"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)


class RequestContactVisibilityTests(TestCase):
    """Контакт запроса виден только аутентифицированным пользователям."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.other = User.objects.create_user(
            username="other", email="other@test.local", password="OtherPass123!"
        )
        self.req = make_active_request(self.buyer)

    def test_anonymous_detail_hides_contact(self):
        resp = self.client.get(reverse("buyrequests:detail", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, self.req.contact)

    def test_authenticated_detail_shows_contact(self):
        self.client.force_login(self.other)
        resp = self.client.get(reverse("buyrequests:detail", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.req.contact)


class RequestFavoritesTableTests(TestCase):
    """Избранное запросов рисуется той же карточкой, что и избранное объявлений."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.other = User.objects.create_user(
            username="other", email="other@test.local", password="OtherPass123!"
        )
        self.req = make_active_request(self.buyer)
        FavoriteRequest.objects.create(user=self.other, request=self.req)

    def test_card_links_to_object_and_shows_price_range(self):
        self.client.force_login(self.other)
        resp = self.client.get(f"{reverse('core:favorites')}?tab=requests")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="{reverse("buyrequests:detail", args=[self.req.pk])}"')
        self.assertContains(resp, 'aria-label="Убрать из избранного"')
        self.assertContains(resp, "fav-icon-on")
        self.assertContains(resp, "70–90 руб.")
        self.assertContains(resp, self.req.contact)

    def test_empty_state_offers_catalog_link(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(f"{reverse('core:favorites')}?tab=requests")
        self.assertContains(resp, "Здесь пока ничего нет")
        self.assertContains(resp, f'href="{reverse("buyrequests:list")}"')

    def test_old_url_redirects_to_unified_page(self):
        self.client.force_login(self.other)
        resp = self.client.get(reverse("buyrequests:favorites"))
        self.assertRedirects(resp, f"{reverse('core:favorites')}?tab=requests")


class RequestComplaintTests(TestCase):
    """Жалобы: только POST, повторные разрешены, только по активному объекту."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.complainant = User.objects.create_user(
            username="complainant",
            email="complainant@test.local",
            password="ComplaintPass123!",
        )
        self.req = make_active_request(self.buyer)
        self.admin = User.objects.create_user(
            username="request_complaint_admin",
            email="request_complaint_admin@test.local",
            password="AdminPass123!",
            role=User.Role.ADMIN,
        )

    def test_repeat_complaint_creates_two_entries_and_two_notifications(self):
        self.client.force_login(self.complainant)
        url = reverse("buyrequests:complain", args=[self.req.pk])
        detail_url = reverse("buyrequests:detail", args=[self.req.pk])
        self.assertRedirects(self.client.post(url, {"reason": "Спам"}), detail_url)
        self.req.refresh_from_db()
        self.assertTrue(self.req.has_pending_complaint)

        moment = timezone.now() + timedelta(seconds=181)
        with mock.patch("django.utils.timezone.now", return_value=moment):
            self.assertRedirects(self.client.post(url, {"reason": "Спам вновь"}), detail_url)
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).count(),
            2,
        )
        self.assertEqual(
            Notification.objects.filter(
                user=self.admin,
                notif_type=NotificationType.COMPLAINT_RECEIVED,
                buy_request=self.req,
            ).count(),
            2,
        )

    def test_three_complaints_are_accepted_and_fourth_is_rejected(self):
        self.client.force_login(self.complainant)
        url = reverse("buyrequests:complain", args=[self.req.pk])
        base = timezone.now() - timedelta(seconds=900)
        for index in range(3):
            moment = base + timedelta(seconds=index * 181)
            with mock.patch("django.utils.timezone.now", return_value=moment):
                resp = self.client.post(url, {"reason": f"Жалоба {index}"})
            self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).count(), 3
        )

        resp = self.client.post(url, {"reason": "Ещё одна"}, follow=True)
        self.assertContains(
            resp, "Вы уже отправили 3 жалобы на эту запись: больше отправлять нельзя"
        )
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).count(), 3
        )

    def test_complaint_before_cooldown_is_rejected_with_wait_time(self):
        self.client.force_login(self.complainant)
        url = reverse("buyrequests:complain", args=[self.req.pk])
        moment = timezone.now() - timedelta(seconds=60)
        with mock.patch("django.utils.timezone.now", return_value=moment):
            self.client.post(url, {"reason": "Спам"})
        resp = self.client.post(url, {"reason": "Опять"}, follow=True)
        self.assertContains(resp, "Следующую жалобу на эту запись можно отправить через 2 мин")
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).count(), 1
        )

    def test_complain_on_non_active_request_forbidden(self):
        self.req.status = RequestStatus.ARCHIVED
        self.req.save(update_fields=["status"])
        self.client.force_login(self.complainant)
        resp = self.client.post(
            reverse("buyrequests:complain", args=[self.req.pk]), {"reason": "Спам"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).exists()
        )


def _valid_request_form_data(**overrides):
    data = {
        "product_name": "Яблоки",
        "volume": "300",
        "unit": "kg",
        "price_min": "70",
        "price_max": "90",
        "payment_method": ["card"],
        "contact": "+375000000001",
        "note": "",
    }
    data.update(overrides)
    return data


class BuyRequestCreateRateLimitTests(TestCase):
    """Создание запроса ограничено десятью POST в час для обычного пользователя."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.buyer = User.objects.create_user(
            username="rate_buyer",
            email="rate_buyer@test.local",
            password="BuyerPass123!",
            first_name="Иван",
        )
        self.client.force_login(self.buyer)

    def test_eleventh_create_post_is_blocked(self):
        url = reverse("buyrequests:add")
        for index in range(10):
            resp = self.client.post(
                url, _valid_request_form_data(product_name=f"Яблоки-{chr(0x410 + index)}")
            )
            self.assertEqual(resp.status_code, 302)
        resp = self.client.post(url, _valid_request_form_data(product_name="Арбуз"))
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Слишком много запросов. Попробуйте позже.", status_code=403)
        self.assertEqual(BuyRequest.objects.filter(buyer=self.buyer).count(), 10)

    def test_twenty_first_update_post_is_blocked(self):
        request_obj = BuyRequest.objects.create(
            buyer=self.buyer,
            product_name="Яблоки",
            volume=300,
            unit="kg",
            price_min=70,
            price_max=90,
            payment_method="card",
            contact="+375000000001",
        )
        url = reverse("buyrequests:edit", args=[request_obj.pk])
        for index in range(20):
            resp = self.client.post(
                url, _valid_request_form_data(product_name=f"Груши-{chr(0x410 + index)}")
            )
            self.assertEqual(resp.status_code, 302)
        resp = self.client.post(url, _valid_request_form_data(product_name="Арбуз"))
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Слишком много запросов. Попробуйте позже.", status_code=403)


class BuyRequestFieldValidatorTests(TestCase):
    """Валидация названия, объёма и цены в форме запроса."""

    def test_short_product_name_rejected(self):
        form = BuyRequestForm(data=_valid_request_form_data(product_name="АБ"))
        self.assertFalse(form.is_valid())
        self.assertIn("product_name", form.errors)

    def test_oversized_volume_rejected(self):
        form = BuyRequestForm(data=_valid_request_form_data(volume="100001"))
        self.assertFalse(form.is_valid())
        self.assertIn("volume", form.errors)

    def test_oversized_price_rejected(self):
        form = BuyRequestForm(data=_valid_request_form_data(price_max="10000001"))
        self.assertFalse(form.is_valid())
        self.assertIn("price_max", form.errors)

    def test_price_max_below_min_rejected_by_db(self):
        buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        with self.assertRaises(IntegrityError):
            BuyRequest.objects.create(
                buyer=buyer,
                product_name="Яблоки",
                volume=300,
                unit="kg",
                price_min=90,
                price_max=70,
                payment_method="card",
                contact="+375000000001",
            )

    def test_inverted_range_error_is_attached_to_price_max_field(self):
        form = BuyRequestForm(data=_valid_request_form_data(price_min="1000", price_max="10"))
        self.assertFalse(form.is_valid())
        self.assertIn("price_max", form.errors)
        self.assertIn("Значение «до» не может быть меньше «от»", form.errors["price_max"][0])

    def test_inverted_range_post_shows_field_error(self):
        buyer = User.objects.create_user(
            username="range_buyer", email="range_buyer@test.local", password="BuyerPass123!"
        )
        self.client.force_login(buyer)
        resp = self.client.post(
            reverse("buyrequests:add"),
            _valid_request_form_data(price_min="1000", price_max="10"),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Значение «до» не может быть меньше «от»")
        self.assertFalse(BuyRequest.objects.filter(buyer=buyer).exists())


class BuyRequestNoImageTests(TestCase):
    """Запрос создаётся без фотографии: ни формы, ни поля ввода файла."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            username="no_image_buyer",
            email="no_image_buyer@test.local",
            password="BuyerPass123!",
            first_name="Покупатель",
        )
        self.client.force_login(self.buyer)

    def test_form_is_valid_without_file(self):
        form = BuyRequestForm(data=_valid_request_form_data())
        self.assertNotIn("image", form.fields)
        self.assertTrue(form.is_valid(), form.errors)

    def test_create_page_has_no_file_input_or_multipart(self):
        resp = self.client.get(reverse("buyrequests:add"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Добавить запрос")
        self.assertNotContains(resp, 'type="file"')
        self.assertNotContains(resp, "multipart/form-data")

    def test_create_request_without_file(self):
        resp = self.client.post(reverse("buyrequests:add"), _valid_request_form_data())
        self.assertRedirects(resp, reverse("buyrequests:my_requests"))
        self.assertTrue(BuyRequest.objects.filter(product_name="Яблоки").exists())


class BuyRequestImageMigrationTests(SimpleTestCase):
    """Миграция 0013 добавляет только поле image."""

    def test_migration_only_adds_image_field(self):
        from django.db.migrations.loader import MigrationLoader

        migration = MigrationLoader(None).disk_migrations[("buyrequests", "0013_buyrequest_image")]
        self.assertEqual(len(migration.operations), 1)
        operation = migration.operations[0]
        self.assertEqual(operation.__class__.__name__, "AddField")
        self.assertEqual(operation.model_name, "buyrequest")
        self.assertEqual(operation.name, "image")


class RequestAdminActionTests(TestCase):
    """Действие админки «Активировать» — переход activate() и уведомление автору."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.buy_request = make_active_request(
            self.buyer, product_name="Яблоки сорт Фуджи", status=RequestStatus.MODERATION
        )
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _run_action(self, action):
        return self.client.post(
            reverse("admin:buyrequests_buyrequest_changelist"),
            {
                "action": action,
                "_selected_action": [str(self.buy_request.pk)],
                "index": "0",
            },
        )

    def test_make_active_uses_activate_and_notifies(self):
        with mock.patch.object(
            BuyRequest,
            "activate",
            autospec=True,
            side_effect=lambda obj: BuyRequest.objects.filter(pk=obj.pk).update(
                status=RequestStatus.ACTIVE
            ),
        ) as activate_mock:
            self.client.force_login(self.superuser)
            resp = self._run_action("make_active")
        self.assertEqual(resp.status_code, 302)
        activate_mock.assert_called_once()
        self.buy_request.refresh_from_db()
        self.assertEqual(self.buy_request.status, RequestStatus.ACTIVE)
        note = Notification.objects.filter(
            user=self.buyer, notif_type=NotificationType.REQUEST_APPROVED
        ).first()
        self.assertIsNotNone(note, "автор не получил REQUEST_APPROVED")
        self.assertEqual(note.buy_request_id, self.buy_request.pk)

    def test_make_active_without_complaint_sends_notification(self):
        self.client.force_login(self.superuser)
        self._run_action("make_active")
        self.buy_request.refresh_from_db()
        self.assertEqual(self.buy_request.status, RequestStatus.ACTIVE)
        self.assertTrue(
            Notification.objects.filter(
                user=self.buyer,
                notif_type=NotificationType.REQUEST_APPROVED,
                buy_request=self.buy_request,
            ).exists()
        )

    def test_make_active_clears_pending_complaint_without_extra_notification(self):
        self.buy_request.has_pending_complaint = True
        self.buy_request.save(update_fields=["has_pending_complaint"])
        self.client.force_login(self.superuser)
        self._run_action("make_active")
        self.buy_request.refresh_from_db()
        self.assertEqual(self.buy_request.status, RequestStatus.ACTIVE)
        self.assertFalse(self.buy_request.has_pending_complaint)
        self.assertFalse(
            Notification.objects.filter(
                user=self.buyer, notif_type=NotificationType.REQUEST_APPROVED
            ).exists()
        )


def test_already_active_request_is_not_touched(self):
    self.buy_request.status = RequestStatus.ACTIVE
    self.buy_request.save(update_fields=["status"])
    self.client.force_login(self.superuser)
    self._run_action("make_active")
    self.assertFalse(
        Notification.objects.filter(
            user=self.buyer,
            notif_type=NotificationType.REQUEST_APPROVED,
        ).exists()
    )


class RequestComplaintModerationTests(TestCase):
    """
    «Оставить» снимает жалобу на запрос, но не возвращает архивный или
    отклонённый запрос в работу.
    """

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )

    def test_complaint_on_archived_request_only_clears_complaint(self):
        req = make_active_request(
            self.buyer, status=RequestStatus.ARCHIVED, has_pending_complaint=True
        )
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("buyrequests:moderate_approve", args=[req.pk]))
        self.assertRedirects(resp, reverse("buyrequests:moderation"))
        req.refresh_from_db()
        self.assertEqual(req.status, RequestStatus.ARCHIVED)
        self.assertFalse(req.has_pending_complaint)
        self.assertFalse(
            Notification.objects.filter(
                user=self.buyer, notif_type=NotificationType.REQUEST_APPROVED
            ).exists()
        )

    def test_complaint_on_rejected_request_keeps_rejected(self):
        req = make_active_request(
            self.buyer, status=RequestStatus.REJECTED, has_pending_complaint=True
        )
        self.client.force_login(self.superuser)
        self.client.post(reverse("buyrequests:moderate_approve", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, RequestStatus.REJECTED)
        self.assertFalse(req.has_pending_complaint)

    def test_moderation_request_is_activated_and_notified(self):
        req = make_active_request(
            self.buyer, status=RequestStatus.MODERATION, has_pending_complaint=True
        )
        self.client.force_login(self.superuser)
        self.client.post(reverse("buyrequests:moderate_approve", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, RequestStatus.ACTIVE)
        self.assertFalse(req.has_pending_complaint)
        self.assertTrue(
            Notification.objects.filter(
                user=self.buyer,
                notif_type=NotificationType.REQUEST_APPROVED,
                buy_request=req,
            ).exists()
        )

    def test_moderation_list_shows_complaint_labels(self):
        make_active_request(
            self.buyer,
            product_name="Архивный запрос",
            status=RequestStatus.ARCHIVED,
            has_pending_complaint=True,
        )
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("buyrequests:moderation"))
        self.assertContains(resp, "Оставить")
        self.assertContains(resp, "Снять с публикации")

    def test_moderation_action_logged(self):
        req = make_active_request(
            self.buyer, status=RequestStatus.ARCHIVED, has_pending_complaint=True
        )
        self.client.force_login(self.superuser)
        self.client.post(reverse("buyrequests:moderate_approve", args=[req.pk]))
        entry = AuditLog.objects.filter(
            action="request.complaint_dismissed", target_id=req.pk
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.superuser)
        self.assertEqual(entry.target_type, "buyrequests.buyrequest")


class RequestIdorAndOwnershipTests(TestCase):
    """
    Запрос на закупку: правка, удаление и архивирование доступны только
    владельцу (или админу), опасные действия — только по POST, а жалоба
    требует аутентификации.
    """

    def setUp(self):
        self.buyer = User.objects.create_user(
            username="buyer",
            email="buyer@test.local",
            password="BuyerPass123!",
            first_name="Покупатель",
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
        self.req = make_active_request(self.buyer)
        self.req.image.save("existing.png", make_test_image(), save=True)
        self.req_image_name = self.req.image.name
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _edit_payload(self, **overrides):
        payload = {
            "product_name": "Яблоки оптом",
            "volume": 400,
            "unit": "kg",
            "price_min": 60,
            "price_max": 100,
            "payment_method": ["card"],
            "contact": "+375000000001",
        }
        payload.update(overrides)
        return payload

    def test_stranger_cannot_open_edit_form(self):
        self.client.force_login(self.stranger)
        resp = self.client.get(reverse("buyrequests:edit", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_stranger_cannot_edit_by_post(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(
            reverse("buyrequests:edit", args=[self.req.pk]), self._edit_payload()
        )
        self.assertEqual(resp.status_code, 403)
        self.req.refresh_from_db()
        self.assertEqual(self.req.product_name, "Яблоки")

    def test_owner_can_edit_and_status_returns_to_moderation(self):
        self.client.force_login(self.buyer)
        resp = self.client.post(
            reverse("buyrequests:edit", args=[self.req.pk]), self._edit_payload()
        )
        self.assertEqual(resp.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.product_name, "Яблоки оптом")
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_owner_edit_notifies_admin(self):
        self.client.force_login(self.buyer)
        self.client.post(reverse("buyrequests:edit", args=[self.req.pk]), self._edit_payload())
        self.assertTrue(
            Notification.objects.filter(
                user=self.admin,
                notif_type=NotificationType.NEW_REQUEST_PENDING,
                buy_request=self.req,
            ).exists()
        )

    def test_owner_edit_keeps_existing_image_without_upload(self):
        self.client.force_login(self.buyer)
        resp = self.client.post(
            reverse("buyrequests:edit", args=[self.req.pk]), self._edit_payload()
        )
        self.assertEqual(resp.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.image.name, self.req_image_name)

    def test_stranger_cannot_delete(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("buyrequests:delete", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(BuyRequest.objects.filter(pk=self.req.pk).exists())

    def test_delete_get_shows_confirm_page_and_post_deletes(self):
        self.client.force_login(self.buyer)
        get_resp = self.client.get(reverse("buyrequests:delete", args=[self.req.pk]))
        self.assertEqual(get_resp.status_code, 200)
        self.assertTrue(BuyRequest.objects.filter(pk=self.req.pk).exists())
        post_resp = self.client.post(reverse("buyrequests:delete", args=[self.req.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.assertFalse(BuyRequest.objects.filter(pk=self.req.pk).exists())

    def test_admin_may_delete_foreign_request(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("buyrequests:delete", args=[self.req.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(BuyRequest.objects.filter(pk=self.req.pk).exists())

    def test_archive_requires_post(self):
        self.client.force_login(self.buyer)
        get_resp = self.client.get(reverse("buyrequests:archive", args=[self.req.pk]))
        self.assertEqual(get_resp.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.ACTIVE)
        post_resp = self.client.post(reverse("buyrequests:archive", args=[self.req.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)

    def test_my_requests_only_lists_own_objects(self):
        other = make_active_request(self.stranger, product_name="Груши оптом")
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:my_requests"))
        self.assertContains(resp, self.req.product_name)
        self.assertNotContains(resp, other.product_name)

    def test_complain_requires_authentication(self):
        self.assertEqual(
            self.client.get(reverse("buyrequests:detail", args=[self.req.pk])).status_code,
            200,
        )
        resp = self.client.post(
            reverse("buyrequests:complain", args=[self.req.pk]), {"reason": "спам"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])

    def test_owner_cannot_complain_about_own_request(self):
        self.client.force_login(self.buyer)
        resp = self.client.post(
            reverse("buyrequests:complain", args=[self.req.pk]), {"reason": "спам"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Complaint.objects.filter(object_id=self.req.pk).exists())


class RequestProductSearchTests(TestCase):
    """Поиск запросов: регистр, ё/е и формы слова дают один результат."""

    @classmethod
    def setUpTestData(cls):
        cls.buyer = User.objects.create_user(
            username="request_searcher",
            email="request_searcher@test.local",
            password="SearchPass123!",
        )
        cls.watermelons = [
            make_active_request(cls.buyer, product_name="Арбуз Гладкий"),
            make_active_request(cls.buyer, product_name="Арбузы Сочные"),
            make_active_request(cls.buyer, product_name="Арбузы Нежные"),
        ]
        cls.apples = make_active_request(cls.buyer, product_name="Яблоки")
        cls.hedgehog = make_active_request(cls.buyer, product_name="Ёж лесной")

    def _names(self, query):
        resp = self.client.get(reverse("buyrequests:list"), {"product": query})
        self.assertEqual(resp.status_code, 200)
        return {obj.product_name for obj in resp.context["requests"]}

    def test_all_case_and_number_variants_match_the_same_requests(self):
        expected = {obj.product_name for obj in self.watermelons}
        for query in ("арбузы", "Арбузы", "АРБУЗЫ", "арбуз", "АрБуЗ"):
            with self.subTest(query=query):
                self.assertEqual(self._names(query), expected)

    def test_other_product_is_not_matched(self):
        self.assertEqual(self._names("яблоки"), {"Яблоки"})

    def test_tokens_are_combined_with_and(self):
        self.assertEqual(self._names("арбуз сочные"), {"Арбузы Сочные"})

    def test_yo_and_e_are_equivalent(self):
        expected = {"Ёж лесной", "Арбузы Нежные"}
        for query in ("ёж", "ЕЖ", "еж", "Еж"):
            with self.subTest(query=query):
                self.assertEqual(self._names(query), expected)
