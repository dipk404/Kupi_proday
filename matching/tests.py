from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from accounts.models import BuyerProfile, SellerProfile, User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.models import Category
from deals.models import Deal
from notifications.models import Notification

from .models import Match, MatchStatus
from .services import (
    _prefilter_queryset,
    _product_names_match,
    compare,
    find_matches_for_ad,
)


class ProductNameMatchTests(TestCase):
    """Нормализация названий: регистр, ё→е, полные/подстроковые и токенные совпадения."""

    def test_exact_and_substring_match(self):
        self.assertTrue(_product_names_match("Яблоки свежие", "Яблоки"))

    def test_yo_is_normalized_to_e(self):
        self.assertTrue(_product_names_match("Мёд липовый", "мед липовый"))

    def test_common_word_alone_is_not_enough(self):
        # Общего слова «яблоки» недостаточно: token_set_ratio даёт 66.7
        # при пороге FUZZY_THRESHOLD = 80.
        self.assertFalse(_product_names_match("Яблоки свежие", "яблоки оптом"))

    def test_no_common_tokens_do_not_match(self):
        self.assertFalse(_product_names_match("Яблоки свежие", "картофель"))

    def test_fuzzy_match_of_close_spellings(self):
        # token_set_ratio = 83.33 при пороге 80: опечатка/форма слова
        # не мешает найти пару.
        self.assertTrue(_product_names_match("Яблоки Фудзи", "яблоко фуджи"))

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

    def test_second_confirm_creates_partial_deal(self):
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        self.client.force_login(self.buyer)
        resp = self.client.post(self.confirm_url)
        self.assertRedirects(resp, reverse("matching:detail", args=[self.match.pk]))

        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.CONFIRMED)
        deal = Deal.objects.get(match=self.match)
        # Частичная сделка: 50 руб/кг × min(100, 60) = 3000
        self.assertEqual(deal.amount, 3000)
        self.assertEqual(deal.volume, 60)
        self.assertEqual(deal.unit, "kg")
        # Запрос закрыт полностью, объявление уменьшено и осталось опубликованным.
        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)
        self.assertEqual(self.ad.volume, 40)
        SellerProfile.objects.get(user=self.seller)
        self.assertEqual(SellerProfile.objects.get(user=self.seller).deals_count, 1)
        self.assertEqual(BuyerProfile.objects.get(user=self.buyer).requests_count, 1)

    def test_double_confirm_by_same_side_is_ignored(self):
        self.client.force_login(self.seller)
        self.client.post(self.confirm_url)
        before = Notification.objects.filter(user=self.buyer).count()
        self.client.post(self.confirm_url)
        self.assertEqual(Notification.objects.filter(user=self.buyer).count(), before)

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


def make_pair(
    name="Яблоки Фудзи",
    ad_volume=100,
    ad_unit="kg",
    ad_price=50,
    req_volume=60,
    req_unit="kg",
    price_min=40,
    price_max=60,
    ad_category=None,
    req_category=None,
    seller="s",
    buyer="b",
):
    """Создаёт объявление и запрос; возвращает (объявление, запрос)."""
    ad = Ad.objects.create(
        seller=User.objects.create_user(
            username=f"seller_{seller}",
            email=f"seller_{seller}@test.local",
            password="SellerPass123!",
        ),
        product_name=name,
        volume=ad_volume,
        unit=ad_unit,
        price=ad_price,
        payment_method="cash",
        contact="+375000000000",
        category=ad_category,
        status=AdStatus.PUBLISHED,
    )
    buy_request = BuyRequest.objects.create(
        buyer=User.objects.create_user(
            username=f"buyer_{buyer}",
            email=f"buyer_{buyer}@test.local",
            password="BuyerPass123!",
        ),
        product_name=name,
        volume=req_volume,
        unit=req_unit,
        price_min=price_min,
        price_max=price_max,
        payment_method="cash",
        contact="+375000000001",
        category=req_category,
        status=RequestStatus.ACTIVE,
    )
    return ad, buy_request


class PrefilterTests(TestCase):
    """Предварительное сужение выборки средствами БД."""

    @classmethod
    def setUpTestData(cls):
        seller = User.objects.create_user(
            username="prefilter_seller",
            email="prefilter@test.local",
            password="SellerPass123!",
        )
        cls.apple = Ad.objects.create(
            seller=seller,
            product_name="Яблоки Гала",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000010",
            status=AdStatus.PUBLISHED,
        )
        cls.fuji = Ad.objects.create(
            seller=seller,
            product_name="Фудзи Азия",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000011",
            status=AdStatus.PUBLISHED,
        )
        cls.potato = Ad.objects.create(
            seller=seller,
            product_name="Картофель ранний",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000012",
            status=AdStatus.PUBLISHED,
        )

    def test_all_significant_tokens_are_combined_with_or(self):
        # Токены «яблоки» и «фудзи» -> префиксы «ябл» и «фудз», объединены OR.
        qs = _prefilter_queryset(Ad.objects.all(), "Яблоки Фудзи", None)
        self.assertEqual(set(qs), {self.apple, self.fuji})

    def test_category_narrows_candidates_exactly(self):
        fruit = Category.objects.create(name="Фрукты")
        qs = _prefilter_queryset(Ad.objects.all(), "Яблоки Фудзи", fruit)
        self.assertEqual(list(qs), [])

    def test_name_without_significant_tokens_gives_no_candidates(self):
        qs = _prefilter_queryset(Ad.objects.all(), "Я а", None)
        self.assertEqual(list(qs), [])


class CategoryMatchingTests(TestCase):
    """Категории учитываются, только если заданы у обеих сторон."""

    @classmethod
    def setUpTestData(cls):
        cls.fruit = Category.objects.create(name="Фрукты и ягоды")
        cls.vegetables = Category.objects.create(name="Овощи")

    def test_different_categories_do_not_match(self):
        ad, req = make_pair(
            ad_category=self.fruit,
            req_category=self.vegetables,
            seller="cat1",
            buyer="cat1",
        )
        self.assertEqual(find_matches_for_ad(ad), [])
        self.assertFalse(Match.objects.exists())

    def test_same_category_matches(self):
        ad, req = make_pair(
            ad_category=self.fruit,
            req_category=self.fruit,
            seller="cat2",
            buyer="cat2",
        )
        self.assertEqual(len(find_matches_for_ad(ad)), 1)

    def test_category_skipped_when_not_set_on_one_side(self):
        ad, req = make_pair(
            ad_category=None,
            req_category=self.fruit,
            seller="cat3",
            buyer="cat3",
        )
        self.assertEqual(len(find_matches_for_ad(ad)), 1)

    def test_category_skipped_when_not_set_on_both_sides(self):
        ad, req = make_pair(seller="cat4", buyer="cat4")
        self.assertEqual(len(find_matches_for_ad(ad)), 1)


class UnitAwareMatchingTests(TestCase):
    """Объём и цена сравниваются с учётом перевода кг ↔ т."""

    def test_tons_and_kilograms_are_comparable(self):
        # 0.5 т = 500 кг >= 300 кг, 80000 руб/т = 80 руб/кг в коридоре 70–90.
        ad, req = make_pair(
            name="Пшеница",
            ad_volume=Decimal("0.5"),
            ad_unit="t",
            ad_price=Decimal("80000"),
            req_volume=Decimal("300"),
            req_unit="kg",
            price_min=Decimal("70"),
            price_max=Decimal("90"),
            seller="unit1",
            buyer="unit1",
        )
        percentage, mismatches = compare(ad, req)
        self.assertEqual(percentage, 100)
        self.assertEqual(mismatches, {})
        self.assertEqual(len(find_matches_for_ad(ad)), 1)

    def test_volume_mismatch_detected_across_units(self):
        ad, req = make_pair(
            name="Пшеница",
            ad_volume=Decimal("0.2"),
            ad_unit="t",
            ad_price=Decimal("80000"),
            req_volume=Decimal("500"),
            req_unit="kg",
            price_min=Decimal("70"),
            price_max=Decimal("90"),
            seller="unit2",
            buyer="unit2",
        )
        percentage, mismatches = compare(ad, req)
        self.assertIn("volume", mismatches)
        # товар + цена + форма оплаты совпали
        self.assertEqual(percentage, 75)

    def test_price_out_of_range_after_conversion(self):
        ad, req = make_pair(
            name="Пшеница",
            ad_volume=Decimal("1"),
            ad_unit="t",
            ad_price=Decimal("50000"),
            req_volume=Decimal("300"),
            req_unit="kg",
            price_min=Decimal("70"),
            price_max=Decimal("90"),
            seller="unit3",
            buyer="unit3",
        )
        percentage, mismatches = compare(ad, req)
        self.assertIn("price", mismatches)
        # 50000 руб/т показано и в своих единицах, и переведёнными в руб/кг
        self.assertEqual(mismatches["price"]["seller"], "50000,00 руб.")
        self.assertEqual(mismatches["price"]["converted_seller"], "50,00 руб.")
        self.assertEqual(percentage, 75)

    def test_incompatible_units_mark_volume_and_price(self):
        ad, req = make_pair(
            name="Масло подсолнечное",
            ad_volume=Decimal("10"),
            ad_unit="l",
            ad_price=Decimal("120"),
            req_volume=Decimal("200"),
            req_unit="kg",
            price_min=Decimal("100"),
            price_max=Decimal("150"),
            seller="unit4",
            buyer="unit4",
        )
        percentage, mismatches = compare(ad, req)
        self.assertEqual(mismatches["volume"]["note"], "разные единицы измерения")
        self.assertEqual(mismatches["price"]["note"], "разные единицы измерения")
        # учитываются только товар и форма оплаты
        self.assertEqual(percentage, 50)
        self.assertEqual(len(find_matches_for_ad(ad)), 1)

    def test_pieces_are_compared_only_with_pieces(self):
        ad, req = make_pair(
            name="Яйца С1",
            ad_volume=Decimal("1000"),
            ad_unit="pcs",
            ad_price=Decimal("3"),
            req_volume=Decimal("900"),
            req_unit="pcs",
            price_min=Decimal("2"),
            price_max=Decimal("4"),
            seller="unit5",
            buyer="unit5",
        )
        percentage, mismatches = compare(ad, req)
        self.assertEqual(percentage, 100)
        self.assertEqual(mismatches, {})


class PartialDealTests(TestCase):
    """Сделка может быть частичной: объём и остатки пересчитываются."""

    def setUp(self):
        self.ad, self.req = make_pair(seller="part", buyer="part")
        self.match = Match.objects.create(
            ad=self.ad,
            request=self.req,
            status=MatchStatus.FOUND,
        )
        self.url = reverse("matching:confirm", args=[self.match.pk])

    def _confirm_both(self):
        self.client.force_login(self.ad.seller)
        self.client.post(self.url)
        self.client.force_login(self.req.buyer)
        return self.client.post(self.url)

    def test_ad_exhausted_is_archived_and_request_is_reduced(self):
        self.ad.volume = Decimal("60")
        self.ad.save(update_fields=["volume"])
        self.req.volume = Decimal("100")
        self.req.save(update_fields=["volume"])

        self._confirm_both()

        deal = Deal.objects.get(match=self.match)
        self.assertEqual(deal.volume, Decimal("60"))
        self.assertEqual(deal.amount, Decimal("3000"))
        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.ARCHIVED)
        self.assertEqual(self.req.status, RequestStatus.ACTIVE)
        self.assertEqual(self.req.volume, Decimal("40"))

    def test_exact_volume_archives_both_sides(self):
        self.ad.volume = Decimal("60")
        self.ad.save(update_fields=["volume"])

        self._confirm_both()

        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(self.ad.status, AdStatus.ARCHIVED)
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)
        self.assertEqual(Deal.objects.get(match=self.match).volume, Decimal("60"))

    def test_deal_volume_is_stored_in_ad_unit(self):
        self.ad.volume = Decimal("0.5")
        self.ad.unit = "t"
        self.ad.price = Decimal("80000")
        self.ad.save(update_fields=["volume", "unit", "price"])
        self.req.volume = Decimal("300")
        self.req.unit = "kg"
        self.req.price_min, self.req.price_max = Decimal("70000"), Decimal("90000")
        self.req.save(update_fields=["volume", "unit", "price_min", "price_max"])

        self._confirm_both()

        deal = Deal.objects.get(match=self.match)
        self.assertEqual(deal.volume, Decimal("0.3"))
        self.assertEqual(deal.unit, "t")
        self.assertEqual(deal.amount, Decimal("24000.00"))
        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(self.ad.volume, Decimal("0.2"))
        self.assertEqual(self.ad.status, AdStatus.PUBLISHED)
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)

    def test_request_left_is_stored_in_request_unit(self):
        self.ad.volume = Decimal("0.4")
        self.ad.unit = "t"
        self.ad.save(update_fields=["volume", "unit"])
        self.req.volume = Decimal("500")
        self.req.unit = "kg"
        self.req.save(update_fields=["volume", "unit"])

        self._confirm_both()

        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(Deal.objects.get(match=self.match).volume, Decimal("0.4"))
        self.assertEqual(self.ad.status, AdStatus.ARCHIVED)
        self.assertEqual(self.req.status, RequestStatus.ACTIVE)
        self.assertEqual(self.req.volume, Decimal("100"))

    def test_repeated_confirm_does_not_duplicate_deal(self):
        self._confirm_both()
        self.ad.refresh_from_db()
        self.req.refresh_from_db()
        ad_before = self.ad.volume

        self.client.post(self.url)
        self.client.post(self.url)

        self.assertEqual(Deal.objects.filter(match=self.match).count(), 1)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.volume, ad_before)
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)
        self.assertEqual(self.match.__class__.objects.count(), 1)

    def test_other_open_pairs_are_closed_when_ad_is_exhausted(self):
        other = BuyRequest.objects.create(
            buyer=User.objects.create_user(
                username="part_other",
                email="part_other@test.local",
                password="BuyerPass123!",
            ),
            product_name="Яблоки Фудзи",
            volume=Decimal("60"),
            unit="kg",
            price_min=Decimal("40"),
            price_max=Decimal("60"),
            payment_method="cash",
            contact="+375000000020",
            status=RequestStatus.ACTIVE,
        )
        self.ad.volume = Decimal("60")
        self.ad.save(update_fields=["volume"])
        find_matches_for_ad(self.ad)
        other_match = Match.objects.get(ad=self.ad, request=other)
        self.assertEqual(other_match.status, MatchStatus.NOTIFIED)

        self._confirm_both()

        other_match.refresh_from_db()
        self.assertEqual(other_match.status, MatchStatus.DECLINED)

    def test_open_pair_is_recalculated_after_partial_deal(self):
        self.ad.volume = Decimal("100")
        self.ad.save(update_fields=["volume"])
        other = BuyRequest.objects.create(
            buyer=User.objects.create_user(
                username="part_recalc",
                email="part_recalc@test.local",
                password="BuyerPass123!",
            ),
            product_name="Яблоки Фудзи",
            volume=Decimal("90"),
            unit="kg",
            price_min=Decimal("40"),
            price_max=Decimal("60"),
            payment_method="cash",
            contact="+375000000021",
            status=RequestStatus.ACTIVE,
        )
        find_matches_for_ad(self.ad)
        other_match = Match.objects.get(ad=self.ad, request=other)
        self.assertEqual(other_match.status, MatchStatus.NOTIFIED)

        self._confirm_both()

        # 100 − 60 = 40 кг в объявлении: пара остаётся актуальной, но процент
        # и расхождения пересчитаны под новый остаток.
        self.ad.refresh_from_db()
        other_match.refresh_from_db()
        self.assertEqual(self.ad.volume, Decimal("40"))
        self.assertEqual(other_match.status, MatchStatus.NOTIFIED)
        self.assertEqual(other_match.match_percentage, 75)
        self.assertIn("volume", other_match.mismatches)

    def test_pair_with_archived_request_is_closed(self):
        self.ad.volume = Decimal("100")
        self.ad.save(update_fields=["volume"])
        other_ad = Ad.objects.create(
            seller=User.objects.create_user(
                username="part_other_seller",
                email="part_other_seller@test.local",
                password="SellerPass123!",
            ),
            product_name="Яблоки Фудзи",
            volume=Decimal("200"),
            unit="kg",
            price=Decimal("50"),
            payment_method="cash",
            contact="+375000000023",
            status=AdStatus.PUBLISHED,
        )
        find_matches_for_ad(self.ad)
        find_matches_for_ad(other_ad)
        other_pair = Match.objects.get(ad=other_ad, request=self.req)
        self.assertEqual(other_pair.status, MatchStatus.NOTIFIED)

        self._confirm_both()

        # Запрос закрыт полностью — его пара с другим объявлением неактуальна.
        self.req.refresh_from_db()
        other_pair.refresh_from_db()
        self.assertEqual(self.req.status, RequestStatus.ARCHIVED)
        self.assertEqual(other_pair.status, MatchStatus.DECLINED)

    def test_zero_volume_deal_is_blocked(self):
        self.ad.volume = Decimal("0")
        self.ad.save(update_fields=["volume"])

        self._confirm_both()

        self.assertFalse(Deal.objects.exists())
        self.match.refresh_from_db()
        self.assertNotEqual(self.match.status, MatchStatus.CONFIRMED)


class MatchDetailContextTests(TestCase):
    """Экран 4 показывает исходные и приведённые значения."""

    def setUp(self):
        self.ad, self.req = make_pair(
            ad_volume=Decimal("0.5"),
            ad_unit="t",
            ad_price=Decimal("80000"),
            req_volume=Decimal("300"),
            req_unit="kg",
            price_min=Decimal("70000"),
            price_max=Decimal("90000"),
            seller="detail",
            buyer="detail",
        )
        self.match = Match.objects.create(
            ad=self.ad,
            request=self.req,
            status=MatchStatus.FOUND,
        )
        self.url = reverse("matching:detail", args=[self.match.pk])

    def test_converted_values_are_shown_for_different_units(self):
        self.client.force_login(self.ad.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        converted = resp.context["converted"]
        self.assertEqual(converted["ad_volume_base"], "500")
        self.assertEqual(converted["base_unit"], "кг")
        self.assertEqual(converted["ad_price_in_request_unit"], "80,00 руб.")

    def test_no_conversion_block_for_equal_units(self):
        self.ad.unit, self.req.unit = "kg", "kg"
        self.ad.volume, self.req.volume = Decimal("500"), Decimal("300")
        self.ad.save(update_fields=["volume", "unit"])
        self.req.save(update_fields=["volume", "unit"])
        self.client.force_login(self.ad.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["converted"], {})

    def test_no_conversion_block_for_incompatible_units(self):
        self.ad.unit, self.req.unit = "l", "kg"
        self.ad.save(update_fields=["unit"])
        self.req.save(update_fields=["unit"])
        self.client.force_login(self.ad.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["converted"], {})


class MatchIdorTests(TestCase):
    """
    Сопоставление видно только его участникам (продавцу объявления или
    покупателю запроса); посторонний получает редирект, аноним — 403 от
    require_POST-обёрток или редирект на логин.
    """

    def setUp(self):
        self.seller = User.objects.create_user(
            username="m_seller",
            email="m_seller@test.local",
            password="SellerPass123!",
            first_name="Продавец",
        )
        self.buyer = User.objects.create_user(
            username="m_buyer",
            email="m_buyer@test.local",
            password="BuyerPass123!",
            first_name="Покупатель",
        )
        self.stranger = User.objects.create_user(
            username="m_stranger",
            email="m_stranger@test.local",
            password="StrangerPass123!",
            first_name="Посторонний",
        )
        self.ad = Ad.objects.create(
            seller=self.seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=100,
            shipping_conditions="Самовывоз",
            payment_method="cash",
            status=AdStatus.PUBLISHED,
        )
        self.req = BuyRequest.objects.create(
            buyer=self.buyer,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price_min=80,
            price_max=120,
            payment_method="cash",
            status=RequestStatus.ACTIVE,
        )
        self.match = Match.objects.create(ad=self.ad, request=self.req, status=MatchStatus.NOTIFIED)

    def test_seller_and_buyer_see_detail(self):
        for user in (self.seller, self.buyer):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                resp = self.client.get(reverse("matching:detail", args=[self.match.pk]))
                self.assertEqual(resp.status_code, 200)

    def test_stranger_is_redirected_from_detail(self):
        self.client.force_login(self.stranger)
        resp = self.client.get(reverse("matching:detail", args=[self.match.pk]))
        self.assertRedirects(resp, reverse("matching:list"))

    def test_stranger_cannot_confirm_match(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("matching:confirm", args=[self.match.pk]))
        self.assertRedirects(resp, reverse("matching:list"))
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.NOTIFIED)
        self.assertFalse(self.match.seller_confirmed)

    def test_stranger_cannot_decline_match(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("matching:decline", args=[self.match.pk]))
        self.assertRedirects(resp, reverse("matching:list"))
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.NOTIFIED)

    def test_anonymous_cannot_confirm_match(self):
        resp = self.client.post(reverse("matching:confirm", args=[self.match.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])
        self.match.refresh_from_db()
        self.assertEqual(self.match.status, MatchStatus.NOTIFIED)

    def test_list_shows_only_own_matches(self):
        other_ad = Ad.objects.create(
            seller=self.stranger,
            product_name="Груши",
            volume=100,
            unit="kg",
            price=100,
            shipping_conditions="Самовывоз",
            payment_method="cash",
            status=AdStatus.PUBLISHED,
        )
        other_req = BuyRequest.objects.create(
            buyer=self.stranger,
            product_name="Груши",
            volume=100,
            unit="kg",
            price_min=80,
            price_max=120,
            payment_method="cash",
            status=RequestStatus.ACTIVE,
        )
        Match.objects.create(ad=other_ad, request=other_req, status=MatchStatus.NOTIFIED)
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"))
        self.assertEqual(list(resp.context["matches"]), [self.match])

    def test_list_requires_login(self):
        resp = self.client.get(reverse("matching:list"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])

    def test_confirm_requires_post(self):
        self.client.force_login(self.seller)
        get_resp = self.client.get(reverse("matching:confirm", args=[self.match.pk]))
        self.assertEqual(get_resp.status_code, 405)
        self.match.refresh_from_db()
        self.assertFalse(self.match.seller_confirmed)


class MatchDetailRowsTests(TestCase):
    """
    Таблица сравнения строится во view как список строк: у каждой строки
    есть значения обеих сторон и отметка о совпадении.
    """

    def setUp(self):
        self.ad, self.req = make_pair(
            ad_volume=Decimal("100"),
            ad_unit="kg",
            ad_price=Decimal("50"),
            req_volume=Decimal("60"),
            req_unit="kg",
            price_min=Decimal("40"),
            price_max=Decimal("60"),
            seller="rows",
            buyer="rows",
        )
        self.match = Match.objects.create(
            ad=self.ad,
            request=self.req,
            status=MatchStatus.FOUND,
            match_percentage=75,
            mismatches={},
        )
        self.url = reverse("matching:detail", args=[self.match.pk])

    def _rows(self):
        self.client.force_login(self.ad.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        return resp.context["rows"]

    def test_all_criteria_are_rendered_as_rows(self):
        self.assertEqual(
            [row["name"] for row in self._rows()],
            ["product_name", "volume", "price", "payment_method"],
        )

    def test_row_shows_both_sides(self):
        volume_row = next(row for row in self._rows() if row["name"] == "volume")
        self.assertEqual(volume_row["buyer"], "60,000 кг")
        self.assertEqual(volume_row["seller"], "100,000 кг")
        self.assertTrue(volume_row["matched"])

    def test_mismatch_is_flagged_with_a_note(self):
        self.match.mismatches = {
            "price": {
                "buyer": "40–60 руб.",
                "seller": "90 руб.",
                "note": "разные единицы измерения",
            }
        }
        self.match.save(update_fields=["mismatches"])
        price_row = next(row for row in self._rows() if row["name"] == "price")
        self.assertFalse(price_row["matched"])
        self.assertEqual(price_row["note"], "разные единицы измерения")

    def test_converted_volume_is_shown_in_the_note(self):
        self.ad.unit, self.req.unit = "t", "kg"
        self.ad.volume, self.req.volume = Decimal("0.5"), Decimal("300")
        self.ad.save(update_fields=["volume", "unit"])
        self.req.save(update_fields=["volume", "unit"])
        volume_row = next(row for row in self._rows() if row["name"] == "volume")
        self.assertEqual(volume_row["note"], "пересчитано: 0,500 т = 500 кг")

    def test_matched_count_is_passed_to_template(self):
        self.client.force_login(self.ad.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["matched_count"], len(resp.context["rows"]))
        self.assertContains(resp, "Совпадает 4 из 4 параметров")
