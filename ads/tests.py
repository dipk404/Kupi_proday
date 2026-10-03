from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from .models import Ad, AdStatus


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
        resp = self.client.get(
            reverse("ads:moderate_approve", args=[self.ad.pk])
        )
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