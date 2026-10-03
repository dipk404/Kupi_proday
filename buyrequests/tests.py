from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from core.models import Complaint
from .forms import BuyRequestForm
from .models import BuyRequest, RequestStatus


def make_active_request(buyer, **kwargs):
    defaults = dict(
        product_name="Яблоки",
        volume=300,
        unit="kg",
        price_min=70,
        price_max=90,
        payment_method="card",
        contact="+375000000001",
        status=RequestStatus.ACTIVE,
    )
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


class RequestComplaintTests(TestCase):
    """Жалобы: только POST, по одной на пользователя, только по активному объекту."""

    def setUp(self):
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.complainant = User.objects.create_user(
            username="complainant", email="complainant@test.local",
            password="ComplaintPass123!",
        )
        self.req = make_active_request(self.buyer)

    def test_repeat_complaint_blocked(self):
        self.client.force_login(self.complainant)
        resp = self.client.post(
            reverse("buyrequests:complain", args=[self.req.pk]), {"reason": "Спам"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).exists()
        )
        self.req.refresh_from_db()
        self.assertTrue(self.req.has_pending_complaint)

        resp = self.client.post(
            reverse("buyrequests:complain", args=[self.req.pk]), {"reason": "Спам вновь"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            Complaint.objects.filter(user=self.complainant, object_id=self.req.pk).count(),
            1,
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
        "payment_method": "card",
        "contact": "+375000000001",
        "note": "",
    }
    data.update(overrides)
    return data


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