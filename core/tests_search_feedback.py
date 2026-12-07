"""Тесты_req7: сообщение о коротком поиске показывается только после поиска."""

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus

SEARCH_ERROR = "Введите минимум 2 символа для поиска"


class SearchFeedbackTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="search_seller", email="search_seller@test.local", password="SellerPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="search_buyer", email="search_buyer@test.local", password="BuyerPass123!"
        )
        cls.cheap = Ad.objects.create(
            seller=cls.seller,
            product_name="Яблоки",
            volume=10,
            unit="kg",
            price=Decimal("10"),
            payment_method="cash",
            status=AdStatus.PUBLISHED,
        )
        cls.expensive = Ad.objects.create(
            seller=cls.seller,
            product_name="Груши",
            volume=10,
            unit="kg",
            price=Decimal("100"),
            payment_method="cash",
            status=AdStatus.PUBLISHED,
        )
        cls.request = BuyRequest.objects.create(
            buyer=cls.buyer,
            product_name="Яблоки",
            volume=10,
            unit="kg",
            price_min=Decimal("5"),
            price_max=Decimal("20"),
            payment_method="cash",
            status=RequestStatus.ACTIVE,
        )

    def ids(self, resp, key):
        return {obj.pk for obj in resp.context[key]}

    def test_first_open_has_no_message(self):
        resp = self.client.get(reverse("ads:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, SEARCH_ERROR)

    def test_empty_product_with_no_other_filters_shows_message(self):
        resp = self.client.get(reverse("ads:list"), {"product": ""})
        self.assertContains(resp, SEARCH_ERROR)
        self.assertEqual(self.ids(resp, "ads"), {self.cheap.pk, self.expensive.pk})

    def test_empty_product_with_price_applies_filter_without_message(self):
        resp = self.client.get(reverse("ads:list"), {"product": "", "price_from": "50"})
        self.assertNotContains(resp, SEARCH_ERROR)
        self.assertEqual(self.ids(resp, "ads"), {self.expensive.pk})

    def test_price_without_product_has_no_message_and_applies_filter(self):
        resp = self.client.get(reverse("ads:list"), {"price_from": "50"})
        self.assertNotContains(resp, SEARCH_ERROR)
        self.assertEqual(self.ids(resp, "ads"), {self.expensive.pk})

    def test_one_character_shows_message_and_empty_list(self):
        resp = self.client.get(reverse("ads:list"), {"product": "я"})
        self.assertContains(resp, SEARCH_ERROR)
        self.assertEqual(self.ids(resp, "ads"), set())

    def test_two_characters_do_not_show_message(self):
        resp = self.client.get(reverse("ads:list"), {"product": "яб"})
        self.assertNotContains(resp, SEARCH_ERROR)
        self.assertEqual(self.ids(resp, "ads"), {self.cheap.pk})

    def test_request_list_follows_same_rules(self):
        empty = self.client.get(reverse("buyrequests:list"), {"product": ""})
        self.assertContains(empty, SEARCH_ERROR)
        first = self.client.get(reverse("buyrequests:list"))
        self.assertNotContains(first, SEARCH_ERROR)
        short = self.client.get(reverse("buyrequests:list"), {"product": "я"})
        self.assertContains(short, SEARCH_ERROR)
        self.assertEqual(self.ids(short, "requests"), set())

    def test_home_empty_submit_stays_and_shows_message(self):
        resp = self.client.get(reverse("core:home"), {"q_submit": "1", "product": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, SEARCH_ERROR)

    def test_home_with_price_redirects(self):
        resp = self.client.get(
            reverse("core:home"), {"q_submit": "1", "product": "", "price_from": "50"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("price_from=50", resp["Location"])

    def test_too_long_query_keeps_previous_message(self):
        resp = self.client.get(reverse("ads:list"), {"product": "а" * 101})
        self.assertContains(resp, "Слишком длинный запрос: максимум 100 символов")
        self.assertEqual(self.ids(resp, "ads"), set())
