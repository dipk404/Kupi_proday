"""
core/tests_api.py

Тесты публичного REST API.

Главное, что здесь проверяется:

- анонимному и чужому пользователю не показываются контактные данные
  (поле contact и email продавца/покупателя);
- запись в чужие объекты невозможна (404, а не 403 — перебором id ничего
  не узнать);
- модерация обязательна: новое объявление и запрос уходят в статус
  moderation, и опубликовать себя «из тела запроса» нельзя;
- бан и блокировка администрацией запрещают доступ к API, как и на сайте;
- работают пагинация, фильтры, throttling и OpenAPI-схема.
"""

import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.test_utils import make_test_image
from notifications.models import Notification, NotificationType

# Загрузки в API не должны попадать в настоящий media/: на всё время тестов
# модуля подменяем MEDIA_ROOT временным каталогом.
TEST_MEDIA_ROOT = tempfile.mkdtemp()


def tearDownModule():
    shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)


def make_user(username="user", email=None, password="AlicePass123!", **kwargs):
    return User.objects.create_user(
        username=username, email=email or f"{username}@test.local", password=password, **kwargs
    )


def make_ad(seller, status=AdStatus.PUBLISHED, contact="+375291112233", **kwargs):
    defaults = {
        "product_name": "Пшеница",
        "volume": Decimal("10.000"),
        "unit": "kg",
        "price": Decimal("250.00"),
        "payment_method": "cash",
        "contact": contact,
    }
    defaults.update(kwargs)
    return Ad.objects.create(seller=seller, status=status, **defaults)


def make_request(buyer, status=RequestStatus.ACTIVE, contact="buyer@test.local", **kwargs):
    defaults = {
        "product_name": "Мука",
        "volume": Decimal("5.000"),
        "unit": "kg",
        "price_min": Decimal("100.00"),
        "price_max": Decimal("300.00"),
        "payment_method": "cash",
        "contact": contact,
    }
    defaults.update(kwargs)
    return BuyRequest.objects.create(buyer=buyer, status=status, **defaults)


class ApiTestMixin:
    """Общие хелперы: сброс кэша (throttling) и готовые адреса."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @property
    def ad_list_url(self):
        return reverse("api:ad-list")

    @property
    def request_list_url(self):
        return reverse("api:request-list")


class AnonymousReadTests(ApiTestMixin, TestCase):
    """Публичное чтение открыто, но контакты скрыты."""

    def setUp(self):
        super().setUp()
        self.seller = make_user("seller")
        self.ad = make_ad(self.seller, contact="+375291112233")

    def test_list_is_available_without_login(self):
        response = self.client.get(self.ad_list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)

    def test_anonymous_does_not_see_contact(self):
        response = self.client.get(self.ad_list_url)
        self.assertNotIn("contact", response.data["results"][0])
        self.assertNotIn("+375291112233", str(response.data))

    def test_anonymous_detail_does_not_see_contact(self):
        response = self.client.get(reverse("api:ad-detail", args=[self.ad.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("contact", response.data)
        self.assertNotIn("+375291112233", str(response.data))

    def test_anonymous_does_not_see_owner_email(self):
        response = self.client.get(self.ad_list_url)
        serialized = str(response.data)
        self.assertNotIn("seller@test.local", serialized)
        # Логин и id владельца при этом доступны — это не персональные данные.
        self.assertEqual(response.data["results"][0]["seller"]["username"], "seller")

    def test_published_only(self):
        make_ad(self.seller, status=AdStatus.MODERATION, product_name="Скрытое")
        make_ad(self.seller, status=AdStatus.REJECTED, product_name="Отклонённое")
        make_ad(self.seller, status=AdStatus.ARCHIVED, product_name="Архивное")
        response = self.client.get(self.ad_list_url)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["product_name"], "Пшеница")

    def test_unpublished_detail_is_not_found(self):
        hidden = make_ad(self.seller, status=AdStatus.MODERATION)
        response = self.client.get(reverse("api:ad-detail", args=[hidden.pk]))
        self.assertEqual(response.status_code, 404)

    def test_search_filter(self):
        make_ad(self.seller, product_name="Кукуруза")
        response = self.client.get(self.ad_list_url, {"search": "куку"})
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["product_name"], "Кукуруза")


class PaginationTests(ApiTestMixin, TestCase):
    """Пагинация и размер страницы — как на сайте."""

    def setUp(self):
        super().setUp()
        self.seller = make_user("seller")
        for number in range(25):
            make_ad(self.seller, product_name=f"Товар {number:02d}")

    def test_default_page_size_is_twenty(self):
        response = self.client.get(self.ad_list_url)
        self.assertEqual(response.data["count"], 25)
        self.assertEqual(len(response.data["results"]), 20)

    def test_second_page(self):
        response = self.client.get(self.ad_list_url, {"page": 2})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 5)

    def test_page_size_from_allowed_set(self):
        response = self.client.get(self.ad_list_url, {"page_size": 10})
        self.assertEqual(len(response.data["results"]), 10)

    def test_page_size_is_capped_at_maximum(self):
        # Размер страницы больше максимального усекается, а не запрашивается
        # из базы целиком: max_page_size = 50.
        response = self.client.get(self.ad_list_url, {"page_size": 500})
        self.assertEqual(len(response.data["results"]), 25)


class WriteRequiresAuthenticationTests(ApiTestMixin, TestCase):
    """Аноним не может создавать и менять объекты."""

    def setUp(self):
        super().setUp()
        self.seller = make_user("seller")
        self.ad = make_ad(self.seller)

    def test_anonymous_create_is_rejected(self):
        response = self.client.post(
            reverse("api:my-ad-list"),
            {"product_name": "Рожь", "volume": "1.000", "price": "100.00", "contact": "+37529"},
        )
        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(Ad.objects.count(), 1)

    def test_anonymous_patch_is_rejected(self):
        response = self.client.patch(
            reverse("api:my-ad-detail", args=[self.ad.pk]),
            data=json.dumps({"price": "1.00"}),
            content_type="application/json",
        )
        self.assertIn(response.status_code, (401, 403))
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.price, Decimal("250.00"))

    def test_anonymous_delete_is_rejected(self):
        response = self.client.delete(reverse("api:my-ad-detail", args=[self.ad.pk]))
        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(Ad.objects.filter(pk=self.ad.pk).exists())

    def test_anonymous_my_list_is_rejected(self):
        response = self.client.get(reverse("api:my-ad-list"))
        self.assertIn(response.status_code, (401, 403))


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class OwnerWriteTests(ApiTestMixin, TestCase):
    """Владелец создаёт и правит свои объекты; чужие ему не принадлежат."""

    payload = {
        "product_name": "Пшеница",
        "volume": "10.000",
        "unit": "kg",
        "price": "250.00",
        "payment_method": "cash",
        "contact": "+375291112233",
    }

    def setUp(self):
        super().setUp()
        self.owner = make_user("owner")
        self.stranger = make_user("stranger")
        self.own_ad = make_ad(self.owner, status=AdStatus.MODERATION)
        self.foreign_ad = make_ad(self.stranger, status=AdStatus.MODERATION)

    def test_owner_sees_own_contact(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("api:my-ad-list"))
        self.assertEqual(response.data["results"][0]["contact"], "+375291112233")

    def test_owner_does_not_see_foreign_contact_in_public_list(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.ad_list_url)
        # Чужое объявление на модерации в публичном списке отсутствует вовсе.
        self.assertEqual(response.data["count"], 0)

    def test_stranger_does_not_see_contact_of_published_ad(self):
        published = make_ad(self.stranger, status=AdStatus.PUBLISHED, contact="+375297778899")
        self.client.force_login(self.owner)
        response = self.client.get(reverse("api:ad-detail", args=[published.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("contact", response.data)
        self.assertNotIn("+375297778899", str(response.data))

    def test_create_ad_goes_to_moderation(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("api:my-ad-list"),
            {**self.payload, "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["status"], AdStatus.MODERATION)
        self.assertEqual(Ad.objects.filter(seller=self.owner).count(), 2)

    def test_cannot_create_published_ad_directly(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("api:my-ad-list"),
            {**self.payload, "status": "published", "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["errors"]["status"], ["Объявление публикуется только после модерации."]
        )

    def test_owner_can_patch_own_ad(self):
        self.client.force_login(self.owner)
        response = self.client.patch(
            reverse("api:my-ad-detail", args=[self.own_ad.pk]),
            data=json.dumps({"price": "300.00"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.own_ad.refresh_from_db()
        self.assertEqual(self.own_ad.price, Decimal("300.00"))

    def test_owner_patch_returns_to_moderation(self):
        published = make_ad(self.owner, status=AdStatus.PUBLISHED)
        self.client.force_login(self.owner)
        response = self.client.patch(
            reverse("api:my-ad-detail", args=[published.pk]),
            data=json.dumps({"price": "300.00"}),
            content_type="application/json",
        )
        self.assertEqual(response.data["status"], AdStatus.MODERATION)
        published.refresh_from_db()
        self.assertEqual(published.status, AdStatus.MODERATION)

    def test_cannot_patch_foreign_ad(self):
        self.client.force_login(self.owner)
        response = self.client.patch(
            reverse("api:my-ad-detail", args=[self.foreign_ad.pk]),
            data=json.dumps({"price": "1.00"}),
            content_type="application/json",
        )
        # 404, а не 403: перебором id нельзя узнать о существовании чужой записи.
        self.assertEqual(response.status_code, 404)
        self.foreign_ad.refresh_from_db()
        self.assertEqual(self.foreign_ad.price, Decimal("250.00"))

    def test_cannot_delete_foreign_ad(self):
        self.client.force_login(self.owner)
        response = self.client.delete(reverse("api:my-ad-detail", args=[self.foreign_ad.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Ad.objects.filter(pk=self.foreign_ad.pk).exists())

    def test_owner_can_delete_own_ad(self):
        self.client.force_login(self.owner)
        response = self.client.delete(reverse("api:my-ad-detail", args=[self.own_ad.pk]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Ad.objects.filter(pk=self.own_ad.pk).exists())


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class BuyRequestApiTests(ApiTestMixin, TestCase):
    """Запросы покупателей: те же правила, что у объявлений."""

    payload = {
        "product_name": "Мука",
        "volume": "5.000",
        "unit": "kg",
        "price_min": "100.00",
        "price_max": "300.00",
        "payment_method": "cash",
        "contact": "buyer@test.local",
    }

    def setUp(self):
        super().setUp()
        self.buyer = make_user("buyer")
        self.stranger = make_user("stranger")
        self.own_request = make_request(self.buyer, status=RequestStatus.MODERATION)

    def test_anonymous_list_hides_contact(self):
        make_request(self.buyer, status=RequestStatus.ACTIVE)
        response = self.client.get(self.request_list_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("contact", response.data["results"][0])
        self.assertNotIn("buyer@test.local", str(response.data))

    def test_anonymous_does_not_see_buyer_email(self):
        make_request(self.buyer, status=RequestStatus.ACTIVE)
        response = self.client.get(self.request_list_url)
        self.assertNotIn("buyer@test.local", str(response.data))

    def test_active_only(self):
        make_request(self.buyer, status=RequestStatus.MODERATION, product_name="Скрытый")
        make_request(self.buyer, status=RequestStatus.ARCHIVED, product_name="Архивный")
        response = self.client.get(self.request_list_url)
        self.assertEqual(response.data["count"], 0)

    def test_owner_creates_request_goes_to_moderation(self):
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse("api:my-request-list"),
            {**self.payload, "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["status"], RequestStatus.MODERATION)

    def test_cannot_create_active_request_directly(self):
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse("api:my-request-list"),
            {**self.payload, "status": "active", "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["errors"]["status"],
            ["Запрос публикуется только после модерации."],
        )

    def test_owner_sees_own_request_contact(self):
        self.client.force_login(self.buyer)
        response = self.client.get(reverse("api:my-request-list"))
        self.assertEqual(response.data["results"][0]["contact"], "buyer@test.local")

    def test_cannot_patch_foreign_request(self):
        foreign = make_request(self.stranger, status=RequestStatus.MODERATION)
        self.client.force_login(self.buyer)
        response = self.client.patch(
            reverse("api:my-request-detail", args=[foreign.pk]),
            data=json.dumps({"price_max": "1.00"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)

    def test_owner_can_delete_own_request(self):
        self.client.force_login(self.buyer)
        response = self.client.delete(reverse("api:my-request-detail", args=[self.own_request.pk]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(BuyRequest.objects.filter(pk=self.own_request.pk).exists())


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ImageUploadApiTests(ApiTestMixin, TestCase):
    """Фото обязательно при создании; при правке можно не перезагружать."""

    ad_payload = {
        "product_name": "Пшеница",
        "volume": "10.000",
        "unit": "kg",
        "price": "250.00",
        "payment_method": "cash",
        "contact": "+375291112233",
    }
    request_payload = {
        "product_name": "Мука",
        "volume": "5.000",
        "unit": "kg",
        "price_min": "100.00",
        "price_max": "300.00",
        "payment_method": "cash",
        "contact": "buyer@test.local",
    }

    def setUp(self):
        super().setUp()
        self.user = make_user("uploader")
        self.client.force_login(self.user)

    def test_create_ad_without_image_is_rejected(self):
        response = self.client.post(reverse("api:my-ad-list"), self.ad_payload, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("image", response.data["errors"])

    def test_create_request_without_image_is_rejected(self):
        response = self.client.post(
            reverse("api:my-request-list"), self.request_payload, format="multipart"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("image", response.data["errors"])

    def test_create_ad_returns_absolute_image_url(self):
        response = self.client.post(
            reverse("api:my-ad-list"),
            {**self.ad_payload, "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["image"].startswith("http"))
        self.assertIn("/media/ads/", response.data["image"])

    def test_create_request_stores_uuid_image_and_returns_url(self):
        response = self.client.post(
            reverse("api:my-request-list"),
            {**self.request_payload, "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["image"].startswith("http"))
        self.assertRegex(response.data["image"], r"/media/requests/\d{4}/\d{2}/[0-9a-f]{32}\.png$")

    def test_patch_ad_without_new_image_keeps_existing(self):
        ad = make_ad(self.user, status=AdStatus.MODERATION)
        ad.image.name = "ads/2026/01/existing.png"
        ad.save(update_fields=["image"])
        response = self.client.patch(
            reverse("api:my-ad-detail", args=[ad.pk]),
            data=json.dumps({"price": "300.00"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        ad.refresh_from_db()
        self.assertEqual(ad.image.name, "ads/2026/01/existing.png")

    def test_patch_request_without_new_image_keeps_existing(self):
        obj = make_request(self.user, status=RequestStatus.MODERATION)
        obj.image.name = "requests/2026/01/existing.png"
        obj.save(update_fields=["image"])
        response = self.client.patch(
            reverse("api:my-request-detail", args=[obj.pk]),
            data=json.dumps({"price_max": "350.00"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        obj.refresh_from_db()
        self.assertEqual(obj.image.name, "requests/2026/01/existing.png")


class BannedUserApiTests(ApiTestMixin, TestCase):
    """Бан и блокировка закрывают API так же, как сайт."""

    def setUp(self):
        super().setUp()
        self.user = make_user("banned")
        self.stranger = make_user("stranger")
        self.own_ad = make_ad(self.user, status=AdStatus.MODERATION)
        make_ad(self.stranger, status=AdStatus.PUBLISHED)

    def _ban(self):
        from django.utils import timezone

        self.user.banned_until = timezone.now() + timedelta(days=2)
        self.user.save(update_fields=["banned_until"])
        self.client.force_login(self.user)

    def _block(self):
        self.user.is_blocked = True
        self.user.save(update_fields=["is_blocked"])
        self.client.force_login(self.user)

    def test_banned_user_gets_403_instead_of_redirect(self):
        self._ban()
        response = self.client.get(self.ad_list_url)
        self.assertEqual(response.status_code, 403)
        self.assertIn("detail", response.data)

    def test_banned_user_cannot_create(self):
        self._ban()
        response = self.client.post(
            reverse("api:my-ad-list"),
            {
                "product_name": "Рожь",
                "volume": "1.000",
                "price": "100.00",
                "contact": "+37529",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Ad.objects.filter(seller=self.user).count(), 1)

    def test_banned_user_cannot_patch_own_ad(self):
        self._ban()
        response = self.client.patch(
            reverse("api:my-ad-detail", args=[self.own_ad.pk]),
            data=json.dumps({"price": "1.00"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_blocked_user_gets_403(self):
        self._block()
        response = self.client.get(self.ad_list_url)
        self.assertEqual(response.status_code, 403)

    def test_ban_of_one_user_does_not_affect_others(self):
        # Бан — свойство аккаунта, а не всего сайта: под другим пользователем
        # каталог по-прежнему отдаётся.
        self._ban()
        stranger = make_user("innocent")
        self.client.force_login(stranger)
        response = self.client.get(self.ad_list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)

    def test_web_pages_still_redirect_banned_user_home(self):
        # Правило сайта не изменилось: это по-прежнему редирект, а не 403.
        self._ban()
        response = self.client.get(reverse("ads:list"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("core:home"))


class NonTraderApiTests(ApiTestMixin, TestCase):
    """Администратор и прочие роли не создают объекты через API."""

    def setUp(self):
        super().setUp()
        self.admin = make_user("admin", role=User.Role.ADMIN, is_staff=True)

    def test_admin_cannot_create_ad(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("api:my-ad-list"),
            {
                "product_name": "Рожь",
                "volume": "1.000",
                "price": "100.00",
                "contact": "+37529",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Ad.objects.count(), 0)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class ThrottlingTests(ApiTestMixin, TestCase):
    """Ограничение частоты запросов."""

    def setUp(self):
        super().setUp()
        self.seller = make_user("seller")
        self.ad = make_ad(self.seller)

    @staticmethod
    def _throttled(rates: dict):
        """Временно подменяет лимиты частоты.

        DRF читает DEFAULT_THROTTLE_RATES один раз и хранит в атрибуте
        класса THROTTLE_RATES, поэтому override_settings здесь не помогает —
        подменяем атрибут у самих классов и возвращаем как было. Короткая
        запись "3/min" понятна DRF сама (синоним minute).
        """
        from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

        from api.throttles import WriteRateThrottle

        classes = (AnonRateThrottle, UserRateThrottle, WriteRateThrottle)
        original = {cls: cls.THROTTLE_RATES for cls in classes}
        for cls in classes:
            cls.THROTTLE_RATES = rates

        def restore():
            for cls, saved in original.items():
                cls.THROTTLE_RATES = saved

        return restore

    def test_anonymous_read_is_throttled(self):
        restore = self._throttled({"anon": "3/min", "user": "100/min", "write": "100/min"})
        try:
            statuses = [self.client.get(self.ad_list_url).status_code for _ in range(5)]
        finally:
            restore()
        self.assertEqual(statuses[0], 200)
        self.assertIn(429, statuses)

    def test_write_has_its_own_throttle_scope(self):
        payload = {
            "product_name": "Рожь",
            "volume": "1.000",
            "price": "100.00",
            "contact": "+37529",
        }
        restore = self._throttled({"anon": "100/min", "user": "1000/min", "write": "2/min"})
        try:
            self.client.force_login(make_user("writer"))
            statuses = [
                self.client.post(
                    reverse("api:my-ad-list"),
                    {**payload, "image": make_test_image()},
                    format="multipart",
                ).status_code
                for _ in range(4)
            ]
        finally:
            restore()
        self.assertEqual(statuses[0], 201)
        self.assertIn(429, statuses)
        # Лимит сработал: в базе только разрешённые создания.
        self.assertEqual(Ad.objects.filter(product_name="Рожь").count(), 2)

    def test_read_requests_are_not_limited_by_write_scope(self):
        restore = self._throttled({"anon": "100/min", "user": "1000/min", "write": "1/min"})
        try:
            self.client.force_login(make_user("reader"))
            statuses = [self.client.get(self.ad_list_url).status_code for _ in range(5)]
        finally:
            restore()
        self.assertEqual(set(statuses), {200})

    def test_default_rates_are_configured(self):
        rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
        self.assertEqual(set(rates), {"anon", "user", "write"})
        for value in rates.values():
            self.assertRegex(value, r"^\d+/(second|minute|hour|day)$")


class SchemaTests(ApiTestMixin, TestCase):
    """OpenAPI-схема и документация доступны."""

    def test_schema_is_served(self):
        response = self.client.get(reverse("api:schema"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")
        self.assertIn("/api/ads/", content)
        self.assertIn("/api/my/ads/", content)

    def test_swagger_docs_are_served(self):
        response = self.client.get(reverse("api:docs"))
        self.assertEqual(response.status_code, 200)

    def test_redoc_is_served(self):
        response = self.client.get(reverse("api:redoc"))
        self.assertEqual(response.status_code, 200)

    def test_schema_generates_without_errors(self):
        from drf_spectacular.generators import SchemaGenerator

        schema = SchemaGenerator().get_schema(request=None, public=True)
        self.assertIn("/api/ads/", schema["paths"])
        self.assertIn("/api/requests/", schema["paths"])


class ApiValidationTests(ApiTestMixin, TestCase):
    """Ошибки приходят в едином формате."""

    def setUp(self):
        super().setUp()
        self.user = make_user("trader")
        self.client.force_login(self.user)

    def test_missing_fields_report_errors_key(self):
        response = self.client.post(reverse("api:my-ad-list"), {})
        self.assertEqual(response.status_code, 400)
        self.assertIn("errors", response.data)
        self.assertIn("product_name", response.data["errors"])

    def test_short_product_name_is_rejected(self):
        response = self.client.post(
            reverse("api:my-ad-list"),
            {"product_name": "Рж", "volume": "1.000", "price": "100.00", "contact": "+37529"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("product_name", response.data["errors"])

    def test_price_above_maximum_is_rejected(self):
        response = self.client.post(
            reverse("api:my-ad-list"),
            {
                "product_name": "Рожь",
                "volume": "1.000",
                "price": "99999999.00",
                "contact": "+37529",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("price", response.data["errors"])


class ApiRootTests(ApiTestMixin, TestCase):
    """Корень API перечисляет разделы."""

    def test_root_lists_sections(self):
        response = self.client.get(reverse("api:root"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("ads", response.data)
        self.assertIn("schema", response.data)

    def test_root_urls_resolve(self):
        from urllib.parse import urlparse

        from django.urls import resolve

        response = self.client.get(reverse("api:root"))
        for url in response.data.values():
            with self.subTest(url=url):
                # reverse() с request= отдаёт абсолютный URL — разбираем путь.
                self.assertTrue(resolve(urlparse(url).path))


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class BuyRequestPriceRangeApiTests(ApiTestMixin, TestCase):
    """Цена «до» не может быть меньше цены «от»: 400 вместо 500."""

    payload = {
        "product_name": "Мука",
        "volume": "5.000",
        "unit": "kg",
        "price_min": "100.00",
        "price_max": "300.00",
        "payment_method": "cash",
        "contact": "buyer@test.local",
    }

    def setUp(self):
        super().setUp()
        self.buyer = make_user("buyer")
        self.client.force_login(self.buyer)

    def test_create_with_inverted_range_is_rejected(self):
        resp = self.client.post(
            reverse("api:my-request-list"),
            {
                **self.payload,
                "price_min": "90.00",
                "price_max": "70.00",
                "image": make_test_image(),
            },
            format="multipart",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("price_max", resp.data["errors"])
        self.assertFalse(BuyRequest.objects.filter(buyer=self.buyer).exists())

    def test_patch_price_max_below_saved_min_is_rejected(self):
        obj = make_request(self.buyer, status=RequestStatus.MODERATION)  # 100–300
        resp = self.client.patch(
            reverse("api:my-request-detail", args=[obj.pk]),
            data=json.dumps({"price_max": "50.00"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        obj.refresh_from_db()
        self.assertEqual(obj.price_max, Decimal("300.00"))

    def test_valid_range_still_works(self):
        resp = self.client.post(
            reverse("api:my-request-list"),
            {**self.payload, "image": make_test_image()},
            format="multipart",
        )
        self.assertEqual(resp.status_code, 201)


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class AdminNotifiedOnModerationTests(ApiTestMixin, TestCase):
    """Любая отправка на модерацию уведомляет администратора."""

    def setUp(self):
        super().setUp()
        self.admin = make_user("boss", role=User.Role.ADMIN)
        self.owner = make_user("owner")
        self.client.force_login(self.owner)

    def _pending(self):
        return Notification.objects.filter(
            user=self.admin,
            notif_type__in=[NotificationType.NEW_AD_PENDING, NotificationType.NEW_REQUEST_PENDING],
        ).count()

    def test_api_create_ad(self):
        before = self._pending()
        resp = self.client.post(
            reverse("api:my-ad-list"),
            {
                "product_name": "Пшеница",
                "volume": "10.000",
                "unit": "kg",
                "price": "250.00",
                "payment_method": "cash",
                "contact": "+375291112233",
                "image": make_test_image(),
            },
            format="multipart",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(self._pending(), before + 1)

    def test_api_patch_ad(self):
        ad = make_ad(self.owner, status=AdStatus.PUBLISHED)
        before = self._pending()
        resp = self.client.patch(
            reverse("api:my-ad-detail", args=[ad.pk]),
            data=json.dumps({"price": "300.00"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._pending(), before + 1)

    def test_api_create_request(self):
        before = self._pending()
        resp = self.client.post(
            reverse("api:my-request-list"),
            {
                "product_name": "Мука",
                "volume": "5.000",
                "unit": "kg",
                "price_min": "100.00",
                "price_max": "300.00",
                "payment_method": "cash",
                "contact": "buyer@test.local",
                "image": make_test_image(),
            },
            format="multipart",
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(self._pending(), before + 1)

    def test_api_patch_request(self):
        request_obj = make_request(self.owner, status=RequestStatus.ACTIVE)
        before = self._pending()
        resp = self.client.patch(
            reverse("api:my-request-detail", args=[request_obj.pk]),
            data=json.dumps({"price_max": "350.00"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._pending(), before + 1)


class ApiProductSearchTests(ApiTestMixin, TestCase):
    """API-поиск использует ту же нормализацию, что и веб-списки."""

    def setUp(self):
        super().setUp()
        self.user = make_user("api_searcher")
        self.watermelons = [
            make_ad(self.user, product_name="Арбуз Гладкий"),
            make_ad(self.user, product_name="Арбузы Сочные"),
            make_ad(self.user, product_name="Арбузы Нежные"),
        ]
        make_ad(self.user, product_name="Яблоки")
        make_ad(self.user, product_name="Ёж лесной")

    def _names(self, url, query):
        response = self.client.get(url, {"search": query})
        self.assertEqual(response.status_code, 200)
        return {item["product_name"] for item in response.data["results"]}

    def test_case_and_word_forms_give_the_same_ads(self):
        expected = {ad.product_name for ad in self.watermelons}
        for query in ("арбузы", "Арбузы", "АРБУЗЫ", "арбуз", "АрБуЗ"):
            with self.subTest(query=query):
                self.assertEqual(self._names(self.ad_list_url, query), expected)

    def test_and_across_tokens(self):
        self.assertEqual(self._names(self.ad_list_url, "арбуз сочные"), {"Арбузы Сочные"})

    def test_single_yo_letter_is_equivalent_to_e(self):
        make_ad(self.user, product_name="Ёж лесной")
        for query in ("ё", "е", "Ё", "Е"):
            with self.subTest(query=query):
                self.assertEqual(self._names(self.ad_list_url, query), {"Ёж лесной"})

    def test_request_search_uses_the_same_rules(self):
        for name in ("Арбуз Гладкий", "Арбузы Сочные", "Яблоки"):
            make_request(self.user, product_name=name)
        expected = {"Арбуз Гладкий", "Арбузы Сочные"}
        for query in ("арбузы", "АРБУЗЫ", "арбуз"):
            with self.subTest(query=query):
                self.assertEqual(self._names(self.request_list_url, query), expected)
