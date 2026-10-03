from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from accounts.models import BuyerProfile, SellerProfile, User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from deals.models import Deal
from notifications.models import Notification

from .models import Match, MatchStatus
from .services import _product_names_match, find_matches_for_ad


class ProductNameMatchTests(TestCase):
    """Нормализация названий: регистр, ё→е, полные/подстроковые и токенные совпадения."""

    def test_exact_and_substring_match(self):
        self.assertTrue(_product_names_match("Яблоки свежие", "Яблоки"))

    def test_yo_is_normalized_to_e(self):
        self.assertTrue(_product_names_match("Мёд липовый", "мед липовый"))

    def test_token_overlap_matches(self):
        self.assertTrue(_product_names_match("Яблоки свежие", "яблоки оптом"))

    def test_no_common_tokens_do_not_match(self):
        self.assertFalse(_product_names_match("Яблоки свежие", "картофель"))

    def test_empty_names_do_not_match(self):
        self.assertFalse(_product_names_match("", "Яблоки"))
        self.assertFalse(_product_names_match("   ", "   "))


class SelfMatchPreventionTests(TestCase):
    """Пара «кол-объявление ↔ свой запрос» не создаётся."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", email="alice@test.local", password="AlicePass123!"
        )
        self.ad = Ad.objects.create(
            seller=self.user,
            product_name="Яблоки свежие",
            volume=500,
            unit="kg",
            price=80,
            payment_method="cash",
            contact="+375290000001",
            status=AdStatus.PUBLISHED,
        )
        self.req = BuyRequest.objects.create(
            buyer=self.user,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price_min=70,
            price_max=90,
            payment_method="cash",
            contact="+375290000002",
            status=RequestStatus.ACTIVE,
        )

    def test_own_pair_is_not_created(self):
        find_matches_for_ad(self.ad)
        self.assertFalse(Match.objects.filter(ad=self.ad, request=self.req).exists())


class MatchConfirmTwoSideTests(TestCase):
    """Сделка создаётся только при согласии обеих сторон; отказ сбрасывает согласия."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        cls.outsider = User.objects.create_user(
            username="outsider", email="outsider@test.local", password="OutsiderPass123!"
        )
        cls.ad = Ad.objects.create(
            seller=cls.seller,
            product_name="Яблоки сорт Фуджи",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000000",
            status=AdStatus.PUBLISHED,
        )
        cls.req = BuyRequest.objects.create(
            buyer=cls.buyer,
            product_name="Яблоки",
            volume=60,
            unit="kg",
            price_min=40,
            price_max=60,
            payment_method="cash",
            contact="+375000000001",
            status=RequestStatus.ACTIVE,
        )
        cls.match = Match.objects.create(ad=cls.ad, request=cls.req, status=MatchStatus.FOUND)
        cls.confirm_url = reverse("matching:confirm", args=[cls.match.pk])
        cls.decline_url = reverse("matching:decline", args=[cls.match.pk])

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    def test_confirm_requires_post(self):
        self.client.force_login(self.seller)
        resp = self.client.get(self.confirm_url)
        self.assertEqual(resp.status_code, 405)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.FOUND)

    def test_single_confirm_does_not_create_deal(self):
        self.client.force_login(self.seller)
        resp = self.client.post(self.confirm_url)
        self.assertRedirects(resp, reverse("matching:detail", args=[self.match.pk]))
        self.match.refresh_from_db()
        self.assertTrue(self.match.seller_confirmed)
        self.assertFalse(self.match.buyer_confirmed)
        self.assertEqual(self.match.status, MatchStatus.FOUND)
        self.assertFalse(Deal.objects.filter(match=self.match).exists())
        self.assertEqual(Notification.objects.filter(user=self.buyer).count(), 1)

    def test_second_confirm_creates_deal_with_min_volume_amount(self):
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        self.client.force_login(self.buyer)
        resp = self.client.post(self.confirm_url)
        self.assertRedirects(resp, reverse("matching:detail", args=[self.match.pk]))

        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.CONFIRMED)
        deal = Deal.objects.get(match=self.match)
        # 50 руб × min(100, 60) = 3000
        self.assertEqual(deal.amount, 3000)
        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.ARCHIVED)
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)
        SellerProfile.objects.get(user=self.seller)
        self.assertEqual(SellerProfile.objects.get(user=self.seller).deals_count, 1)
        self.assertEqual(BuyerProfile.objects.get(user=self.buyer).requests_count, 1)

    def test_double_confirm_by_same_side_is_ignored(self):
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        before = Notification.objects.filter(user=self.buyer).count()
        self.client.post(self.confirm_url)
        self.assertEqual(
            Notification.objects.filter(user=self.buyer).count(), before
        )

    def test_decline_resets_both_confirmations(self):
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        self.client.force_login(self.buyer)
        self.client.post(self.decline_url)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.DECLINED)
        self.assertFalse(self.match.seller_confirmed)
        self.assertFalse(self.match.buyer_confirmed)
        self.assertFalse(Deal.objects.filter(match=self.match).exists())

    def test_decline_after_confirmed_is_blocked(self):
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        self.client.force_login(self.buyer)
        self.client.post(self.confirm_url)
        self.client.force_login(self.seller)
        self.client.post(self.decline_url)
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.CONFIRMED)
        self.assertTrue(Deal.objects.filter(match=self.match).exists())

    def test_non_participant_cannot_confirm(self):
        self.client.force_login(self.outsider)
        resp = self.client.post(self.confirm_url)
        self.assertRedirects(resp, reverse("matching:list"))
        self.match.refresh_from_db()
        self.assertFalse(self.match.seller_confirmed)
        self.assertFalse(self.match.buyer_confirmed)
        self.assertEqual(self.match.status, MatchStatus.FOUND)

    def test_confirm_archived_ad_is_blocked(self):
        self.ad.archive()
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        self.match.refresh_from_db()
        self.assertFalse(self.match.seller_confirmed)