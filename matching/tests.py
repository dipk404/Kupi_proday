from decimal import Decimal

from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus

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


def make_pair(
    name="Яблоки Фудзи",
    ad_volume=100,
    ad_unit="kg",
    ad_price=50,
    req_volume=60,
    req_unit="kg",
    price_min=40,
    price_max=60,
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
        qs = _prefilter_queryset(Ad.objects.all(), "Яблоки Фудзи")
        self.assertEqual(set(qs), {self.apple, self.fuji})

    def test_name_without_significant_tokens_gives_no_candidates(self):
        qs = _prefilter_queryset(Ad.objects.all(), "Я а")
        self.assertEqual(list(qs), [])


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
        self.assertEqual(mismatches["price"]["seller"], "50000 руб.")
        self.assertEqual(mismatches["price"]["converted_seller"], "50 руб.")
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
        self.assertEqual(converted["ad_price_in_request_unit"], "80 руб.")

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
    покупателю запроса); посторонний получает редирект, аноним — на логин.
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

    def test_deal_routes_are_gone(self):
        for name in ("confirm", "decline"):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                reverse(f"matching:{name}", args=[self.match.pk])

    def test_deal_urls_return_404(self):
        self.client.force_login(self.seller)
        for suffix in ("confirm", "decline"):
            with self.subTest(suffix=suffix):
                url = f"/matches/{self.match.pk}/{suffix}/"
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url).status_code, 404)

    def test_detail_has_no_deal_buttons(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:detail", args=[self.match.pk]))
        self.assertEqual(resp.status_code, 200)
        for text in ("Подтвердить сделку", "Отклонить", "Подтверждение сделки", "Ваше согласие"):
            self.assertNotContains(resp, text)
        self.assertContains(resp, "Показать контакт")
        self.assertContains(resp, "Параметр")
        self.assertContains(resp, "Покупатель")
        self.assertContains(resp, "Продавец")

    def test_legacy_pair_status_is_neutral(self):
        self.match.status = MatchStatus.CONFIRMED
        self.match.save(update_fields=["status"])
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:detail", args=[self.match.pk]))
        self.assertContains(resp, "Архивная пара")
        self.assertNotContains(resp, "Сделка подтверждена")

    def test_filter_by_own_ad_and_request(self):
        url = reverse("matching:list")
        self.client.force_login(self.seller)
        resp = self.client.get(url, {"ad": self.ad.pk})
        self.assertEqual(list(resp.context["matches"]), [self.match])
        self.assertContains(resp, f"Совпадения: {self.ad.product_name}")
        self.client.force_login(self.buyer)
        resp = self.client.get(url, {"request": self.req.pk})
        self.assertEqual(list(resp.context["matches"]), [self.match])

    def test_foreign_id_is_ignored(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"), {"ad": 999999})
        self.assertEqual(list(resp.context["matches"]), [self.match])
        self.assertContains(resp, "Мои совпадения")


class MatchCardListTests(TestCase):
    """Список пар — две карточки и блок совпадения между ними."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="cards_seller",
            email="cards_seller@test.local",
            password="SellerPass123!",
        )
        cls.buyer = User.objects.create_user(
            username="cards_buyer",
            email="cards_buyer@test.local",
            password="BuyerPass123!",
        )
        cls.ad = Ad.objects.create(
            seller=cls.seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=100,
            shipping_conditions="Самовывоз",
            payment_method="cash",
            contact="+375000000020",
            status=AdStatus.PUBLISHED,
        )
        cls.req = BuyRequest.objects.create(
            buyer=cls.buyer,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price_min=80,
            price_max=120,
            payment_method="cash",
            contact="+375000000021",
            status=RequestStatus.ACTIVE,
        )
        cls.match = Match.objects.create(
            ad=cls.ad,
            request=cls.req,
            status=MatchStatus.NOTIFIED,
            match_percentage=75,
        )

    def test_pair_renders_two_cards_and_match_block(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/card_page.html")
        self.assertTemplateUsed(resp, "partials/listing_card.html")
        html = resp.content.decode()
        self.assertEqual(html.count('class="card h-100 listing-card'), 2)
        self.assertIn("row row-cols-1 row-cols-lg-3", html)
        self.assertContains(resp, "Предложение")
        self.assertContains(resp, "Запрос")
        self.assertContains(resp, f'href="{reverse("ads:detail", args=[self.ad.pk])}"')
        self.assertContains(resp, f'href="{reverse("buyrequests:detail", args=[self.req.pk])}"')
        self.assertContains(resp, f'href="{reverse("matching:detail", args=[self.match.pk])}"')
        self.assertContains(resp, "Открыть сравнение")
        self.assertContains(resp, "75%")
        self.assertContains(resp, "text-bg-info")

    def test_match_block_is_between_cards(self):
        self.client.force_login(self.buyer)
        html = self.client.get(reverse("matching:list")).content.decode()
        ad_position = html.index("listing-card-badge-ad")
        pair_position = html.index("match-card-pair")
        request_position = html.index("listing-card-badge-request")
        self.assertLess(ad_position, pair_position)
        self.assertLess(pair_position, request_position)

    def test_match_cards_have_no_favorite_or_actions(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"))
        self.assertNotContains(resp, "card-favorite")
        self.assertNotContains(resp, "Совпадений: 1")
        self.assertNotContains(resp, "stretched-link")

    def test_empty_list_uses_shared_empty_state(self):
        self.match.delete()
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"))
        self.assertTemplateUsed(resp, "partials/empty_state.html")
        self.assertContains(resp, "Совпадений пока нет.")

    def test_page_size_and_filter_survive_card_layout(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"), {"ad": self.ad.pk, "page_size": 20})
        self.assertEqual(list(resp.context["matches"]), [self.match])
        self.assertContains(resp, f"Совпадения: {self.ad.product_name}")
        self.assertEqual(resp.context["page_size"], 20)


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
        self.assertEqual(volume_row["buyer"], "60 кг")
        self.assertEqual(volume_row["seller"], "100 кг")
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
        self.assertEqual(volume_row["note"], "пересчитано: 0,5 т = 500 кг")

    def test_matched_count_is_passed_to_template(self):
        self.client.force_login(self.ad.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.context["matched_count"], len(resp.context["rows"]))
        self.assertContains(resp, "Совпадает 4 из 4 параметров")
