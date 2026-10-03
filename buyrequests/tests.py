from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from .models import BuyRequest, RequestStatus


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
        resp = self.client.get(
            reverse("buyrequests:moderate_approve", args=[self.req.pk])
        )
        self.assertEqual(resp.status_code, 405)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_get_reject_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(
            reverse("buyrequests:moderate_reject", args=[self.req.pk])
        )
        self.assertEqual(resp.status_code, 405)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_post_approve_activates(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("buyrequests:moderate_approve", args=[self.req.pk])
        )
        self.assertRedirects(resp, reverse("buyrequests:moderation"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.ACTIVE)

    def test_post_reject_without_reason_does_not_change_status(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("buyrequests:moderate_reject", args=[self.req.pk])
        )
        self.assertRedirects(resp, reverse("buyrequests:moderation"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)

    def test_regular_user_has_no_access(self):
        self.client.force_login(self.casual)
        resp = self.client.post(
            reverse("buyrequests:moderate_approve", args=[self.req.pk])
        )
        self.assertRedirects(resp, reverse("core:home"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.MODERATION)