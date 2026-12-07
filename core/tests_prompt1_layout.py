"""Тесты_req7: вкладки архива и ряд фильтров requirements 3 и 5."""

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus


class ArchiveTabsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="archive_tabs_user",
            email="archive_tabs@test.local",
            password="ArchivePass123!",
        )
        Ad.objects.create(
            seller=cls.user,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=80,
            payment_method="cash",
            contact="+375000000001",
            status=AdStatus.ARCHIVED,
        )
        BuyRequest.objects.create(
            buyer=cls.user,
            product_name="Груши",
            volume=100,
            unit="kg",
            price_min=70,
            price_max=90,
            payment_method="card",
            contact="+375000000002",
            status=RequestStatus.ARCHIVED,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_all_tab_is_default_and_shows_both_sections(self):
        resp = self.client.get(reverse("core:archive"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["tab"], "all")
        self.assertTemplateUsed(resp, "partials/tabs.html")
        self.assertEqual(len(resp.context["sections"]), 2)
        self.assertContains(resp, "Мои архивные предложения")
        self.assertContains(resp, "Мои архивные запросы")
        self.assertContains(resp, 'href="?tab=all"', count=1)
        self.assertContains(resp, "Архив — раздел")

    def test_ads_tab_shows_only_archived_ads(self):
        resp = self.client.get(reverse("core:archive"), {"tab": "ads"})
        self.assertEqual(resp.context["tab"], "ads")
        self.assertEqual(len(resp.context["sections"]), 1)
        self.assertContains(resp, "Мои архивные предложения")
        self.assertNotContains(resp, "Мои архивные запросы")
        self.assertContains(resp, 'class="nav-link active"', count=1)

    def test_requests_tab_shows_only_archived_requests(self):
        resp = self.client.get(reverse("core:archive"), {"tab": "requests"})
        self.assertEqual(resp.context["tab"], "requests")
        self.assertEqual(len(resp.context["sections"]), 1)
        self.assertNotContains(resp, "Мои архивные предложения")
        self.assertContains(resp, "Мои архивные запросы")

    def test_unknown_tab_falls_back_to_all(self):
        resp = self.client.get(reverse("core:archive"), {"tab": "мусор"})
        self.assertEqual(resp.context["tab"], "all")
        self.assertEqual(len(resp.context["sections"]), 2)

    def test_empty_tab_shows_shared_empty_state(self):
        BuyRequest.objects.filter(buyer=self.user).update(status=RequestStatus.ACTIVE)
        resp = self.client.get(reverse("core:archive"), {"tab": "requests"})
        self.assertContains(resp, "Архив запросов пуст.")
        self.assertTemplateUsed(resp, "partials/empty_state.html")


class FilterLayoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seller = User.objects.create_user(
            username="filter_layout_seller",
            email="filter_layout@test.local",
            password="FilterPass123!",
        )
        Ad.objects.create(
            seller=seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=80,
            payment_method="cash",
            contact="+375000000003",
            status=AdStatus.PUBLISHED,
        )

    def html(self, url):
        return self.client.get(reverse(url)).content.decode("utf-8")

    def test_four_filters_are_in_one_row_from_md(self):
        for url in ("ads:list", "buyrequests:list"):
            with self.subTest(url=url):
                html = self.html(url)
                self.assertIn('<form method="get" class="row g-2 align-items-start">', html)
                self.assertEqual(html.count('class="col-12 col-md-3"'), 4)
                self.assertNotIn("align-items-end", html)
                for name in ("product", "price_from", "price_to", "payment_method"):
                    self.assertIn(f'name="{name}"', html)

    def test_search_error_stays_under_its_own_field(self):
        html = self.client.get(reverse("ads:list"), {"product": "я"}).content.decode("utf-8")
        product = html.index('name="product"')
        error = html.index("Введите минимум 2 символа для поиска")
        price = html.index('name="price_from"')
        self.assertLess(product, error)
        self.assertLess(error, price)

    def test_collapse_state_and_counter_are_kept(self):
        html = self.client.get(reverse("ads:list"), {"price_from": "50"}).content.decode("utf-8")
        self.assertIn("data-filters-block", html)
        self.assertIn("data-filters-body", html)
        self.assertIn("data-filters-lock-expanded", html)
        self.assertIn("Найдено:", html)
