"""
core/tests.py

Тесты общих списков (core.views.FilterListView) и контроля числа
SQL-запросов на страницах со списками.
"""

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from deals.models import Deal
from matching.models import Match, MatchStatus
from notifications.models import Notification, NotificationType


def make_ad(seller, name="Яблоки сорт Фуджи", status=AdStatus.PUBLISHED):
    return Ad.objects.create(
        seller=seller,
        product_name=name,
        volume=500,
        unit="kg",
        price=80,
        shipping_conditions="Самовывоз",
        payment_method="cash",
        contact="+375000000000",
        status=status,
    )


def make_request(buyer, name="Яблоки сорт Фуджи", status=RequestStatus.ACTIVE):
    return BuyRequest.objects.create(
        buyer=buyer,
        product_name=name,
        volume=400,
        unit="kg",
        price_min=70,
        price_max=90,
        payment_method="cash",
        contact="+375000000001",
        status=status,
    )


class MatchesCountInMineListsTests(TestCase):
    """Кнопка «Совпадений: N» в режиме «мои» (matches_count)."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.ad = make_ad(self.seller)
        self.buy_request = make_request(self.buyer)
        self.match = Match.objects.create(
            ad=self.ad,
            request=self.buy_request,
            match_percentage=100,
            status=MatchStatus.FOUND,
        )
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_matches_button_shown_in_my_ads(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:my_ads"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Совпадений: 1")
        objects = list(resp.context["ads"])
        self.assertEqual(
            next(o for o in objects if o.pk == self.ad.pk).matches_count, 1
        )

    def test_matches_button_shown_in_my_requests(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:my_requests"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Совпадений: 1")
        objects = list(resp.context["requests"])
        self.assertEqual(
            next(o for o in objects if o.pk == self.buy_request.pk).matches_count, 1
        )

    def test_matches_button_hidden_without_matches(self):
        second_ad = make_ad(self.seller, name="Гречневая крупа")
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:my_ads"))
        self.assertEqual(resp.status_code, 200)
        # Кнопка рендерится только при ненулевом счётчике.
        self.assertNotContains(resp, "Совпадений: 0")
        objects = list(resp.context["ads"])
        self.assertEqual(
            next(o for o in objects if o.pk == second_ad.pk).matches_count, 0
        )


class ListQueryCountTests(TestCase):
    """Число SELECT-запросов на страницах-списках не растёт вместе с числом строк.

    Набор данных — 12 объявлений/запросов/совпадений/уведомлений: при N+1
    счётчик запросов был бы в разы больше указанного.
    """

    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        cls.trader = User.objects.create_user(
            username="trader", email="trader@test.local", password="TraderPass123!"
        )
        cls.other = User.objects.create_user(
            username="other", email="other@test.local", password="OtherPass123!"
        )
        cls.admin = User.objects.create_user(
            username="boss", email="boss@test.local", password="BossPass123!",
            role=User.Role.ADMIN,
        )
        first_match = None
        for i in range(12):
            ad = make_ad(cls.trader, name=f"Яблоки сорт Фуджи {i}")
            if i % 3 == 0:
                ad.status = AdStatus.MODERATION
                ad.save(update_fields=["status"])
            if i % 4 == 0:
                ad.status = AdStatus.ARCHIVED
                ad.save(update_fields=["status"])
            buy_request = make_request(cls.other, name=f"Яблоки сорт Фуджи {i}")
            if i % 5 == 0:
                buy_request.status = RequestStatus.MODERATION
                buy_request.save(update_fields=["status"])
            match = Match.objects.create(
                ad=ad, request=buy_request,
                match_percentage=90, status=MatchStatus.FOUND,
            )
            first_match = first_match or match
            if i % 4 == 0:
                Deal.objects.create(match=match, amount=1000)
        for i in range(12):
            Notification.objects.create(
                user=cls.trader,
                notif_type=NotificationType.MATCH_FOUND,
                text=f"Совпадение {i}",
                ad=ad,
                match=first_match,
            )
        # Участник торговли — одновременно продавец и покупатель.
        for i in range(3):
            make_request(cls.trader, name=f"Гречневая крупа {i}")
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _selects(self, path, user):
        """Число SELECT-запросов на странице (без служебных SAVEPOINT/UPDATE сессии)."""
        self.client.force_login(user)
        self.client.get(path)  # прогрев: логин, сессия и кэш уже загружены
        client = self.client_class()
        client.force_login(user)
        with CaptureQueriesContext(connection) as ctx:
            resp = client.get(path)
        self.assertEqual(resp.status_code, 200)
        return sum(
            1 for q in ctx.captured_queries
            if q["sql"].lstrip().upper().startswith("SELECT")
        )

    def test_my_ads_list_query_count(self):
        self.assertEqual(self._selects(reverse("ads:my_ads"), self.trader), 6)

    def test_my_requests_list_query_count(self):
        self.assertEqual(
            self._selects(reverse("buyrequests:my_requests"), self.trader), 6
        )

    def test_matching_list_query_count(self):
        self.assertEqual(self._selects(reverse("matching:list"), self.trader), 5)

    def test_notification_list_query_count(self):
        self.assertEqual(
            self._selects(reverse("notifications:list"), self.trader), 5
        )

    def test_ad_moderation_list_query_count(self):
        self.assertEqual(self._selects(reverse("ads:moderation"), self.admin), 5)

    def test_archive_query_count(self):
        self.assertEqual(self._selects(reverse("core:archive"), self.trader), 6)

    def test_user_list_query_count(self):
        self.assertEqual(self._selects(reverse("accounts:user_list"), self.admin), 4)