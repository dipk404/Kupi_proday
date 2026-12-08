"""
core/tests.py

Тесты общих списков (core.views.FilterListView) и контроля числа
SQL-запросов на страницах со списками.
"""

import mimetypes
import re
from datetime import timedelta
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.views import serve as serve_static
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import escape

from accounts.models import BannedContact, User
from ads.models import Ad, AdStatus, FavoriteAd
from buyrequests.models import BuyRequest, FavoriteRequest, RequestStatus
from core.audit import log_action
from core.formatting import money, price_range, volume
from core.models import AuditLog
from core.templatetags.ui_tags import (
    FALLBACK_BADGE_CLASS,
    STATUS_BADGE_CLASSES,
    percentage_class,
    percentage_tone,
    status_class,
)
from core.units import (
    are_compatible,
    convert_price,
    convert_volume,
    format_price,
    format_volume,
    to_base,
)
from core.views import detail_specs, page_window
from deals.models import Review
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


class ModalAncestorParser(HTMLParser):
    """Находит элемент по id и запоминает классы всех его предков."""

    def __init__(self, target_id):
        super().__init__()
        self.target_id = target_id
        self.stack = []
        self.ancestors = []
        self.found = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("id") == self.target_id and not self.found:
            self.found = True
            self.ancestors = list(self.stack)
        self.stack.append((tag, attributes.get("class", "").split()))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return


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
        self.assertEqual(next(o for o in objects if o.pk == self.ad.pk).matches_count, 1)

    def test_matches_button_shown_in_my_requests(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:my_requests"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Совпадений: 1")
        objects = list(resp.context["requests"])
        self.assertEqual(next(o for o in objects if o.pk == self.buy_request.pk).matches_count, 1)

    def test_matches_button_hidden_without_matches(self):
        second_ad = make_ad(self.seller, name="Гречневая крупа")
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:my_ads"))
        self.assertEqual(resp.status_code, 200)
        # Кнопка рендерится только при ненулевом счётчике.
        self.assertNotContains(resp, "Совпадений: 0")
        objects = list(resp.context["ads"])
        self.assertEqual(next(o for o in objects if o.pk == second_ad.pk).matches_count, 0)


class MyListTabsTests(TestCase):
    """Вкладки «Мои…»: четыре статуса, псевдостатус «Совпадения» убран."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="tab_seller", email="tab_seller@test.local", password="SellerPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="tab_buyer", email="tab_buyer@test.local", password="BuyerPass123!"
        )
        cls.matched_ad = make_ad(cls.seller, name="Яблоки")
        cls.other_ad = make_ad(cls.seller, name="Груши")
        cls.archived_ad = make_ad(cls.seller, name="Арбуз", status=AdStatus.ARCHIVED)
        cls.buy_request = make_request(cls.buyer)
        cls.match = Match.objects.create(
            ad=cls.matched_ad,
            request=cls.buy_request,
            match_percentage=100,
            status=MatchStatus.FOUND,
        )
        Match.objects.create(
            ad=cls.archived_ad,
            request=cls.buy_request,
            match_percentage=100,
            status=MatchStatus.FOUND,
        )

    def test_tabs_are_in_required_order(self):
        self.client.force_login(self.seller)
        for url in (reverse("ads:my_ads"), reverse("buyrequests:my_requests")):
            with self.subTest(url=url):
                resp = self.client.get(url)
                html = resp.content.decode()
                labels = ["Активные", "На модерации", "Отклонённые", "В архиве"]
                positions = [html.index(label) for label in labels]
                self.assertEqual(positions, sorted(positions))
                self.assertEqual(html.count('href="?mine=1&status='), 4)
                self.assertNotContains(resp, "Совпадения")
                self.assertNotContains(resp, 'href="?mine=1&status=matches"')

    def test_unknown_matches_status_is_ignored(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:my_ads"), {"mine": "1", "status": "matches"})
        self.assertEqual(
            {obj.pk for obj in resp.context["ads"]},
            {self.matched_ad.pk, self.other_ad.pk, self.archived_ad.pk},
        )
        self.assertContains(resp, "Совпадений: 1")

    def test_matches_button_still_links_to_match_list(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:my_requests"))
        self.assertContains(
            resp, f'href="{reverse("matching:list")}?request={self.buy_request.pk}"'
        )

    def test_profile_menu_has_no_matches_item(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("core:archive"))
        self.assertNotContains(resp, f'href="{reverse("matching:list")}"')
        self.assertEqual(resp.status_code, 200)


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
            username="boss",
            email="boss@test.local",
            password="BossPass123!",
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
                ad=ad,
                request=buy_request,
                match_percentage=90,
                status=MatchStatus.FOUND,
            )
            first_match = first_match or match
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
        """Число SELECT-зазросов на странице (без служебных SAVEPOINT/UPDATE сессии)."""
        self.client.force_login(user)
        self.client.get(path)  # прогрев: логин, сессия и кэш уже загружены
        client = self.client_class()
        client.force_login(user)
        with CaptureQueriesContext(connection) as ctx:
            resp = client.get(path)
        self.assertEqual(resp.status_code, 200)
        return sum(
            1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")
        )

    def test_my_ads_list_query_count(self):
        self.assertEqual(self._selects(reverse("ads:my_ads"), self.trader), 6)

    def test_my_requests_list_query_count(self):
        self.assertEqual(self._selects(reverse("buyrequests:my_requests"), self.trader), 6)

    def test_matching_list_query_count(self):
        self.assertEqual(self._selects(reverse("matching:list"), self.trader), 5)

    def test_notification_list_query_count(self):
        self.assertEqual(self._selects(reverse("notifications:list"), self.trader), 5)

    def test_ad_moderation_list_query_count(self):
        self.assertEqual(self._selects(reverse("ads:moderation"), self.admin), 5)

    def test_archive_query_count(self):
        self.assertEqual(self._selects(reverse("core:archive"), self.trader), 5)

    def test_user_list_query_count(self):
        self.assertEqual(self._selects(reverse("accounts:user_list"), self.admin), 5)


class UnitConversionTests(TestCase):
    """Перевод объёмов и цен: только кг ↔ т, остальные пары несопоставимы."""

    def test_volume_kg_to_t_and_back(self):
        self.assertEqual(convert_volume(Decimal("500"), "kg", "t"), Decimal("0.5"))
        self.assertEqual(convert_volume(Decimal("0.3"), "t", "kg"), Decimal("300.000"))
        self.assertEqual(
            convert_volume(convert_volume(Decimal("0.3"), "t", "kg"), "kg", "t"),
            Decimal("0.3"),
        )

    def test_volume_same_unit_is_identity(self):
        self.assertEqual(convert_volume(Decimal("12.5"), "l", "l"), Decimal("12.5"))
        self.assertEqual(convert_volume(Decimal("7"), "pcs", "pcs"), Decimal("7"))

    def test_incompatible_units_raise(self):
        with self.assertRaises(ValueError):
            convert_volume(Decimal("1"), "kg", "l")
        with self.assertRaises(ValueError):
            convert_volume(Decimal("1"), "pcs", "kg")
        with self.assertRaises(ValueError):
            convert_volume(Decimal("1"), "t", "pcs")

    def test_are_compatible(self):
        self.assertTrue(are_compatible("kg", "t"))
        self.assertTrue(are_compatible("t", "kg"))
        self.assertTrue(are_compatible("l", "l"))
        self.assertFalse(are_compatible("kg", "l"))
        self.assertFalse(are_compatible("pcs", "t"))

    def test_price_conversion_is_inverse_to_volume(self):
        # 80 ???/?? = 80000 ???/?
        self.assertEqual(convert_price(Decimal("80"), "kg", "t"), Decimal("80000.00"))
        self.assertEqual(convert_price(Decimal("80000"), "t", "kg"), Decimal("80.00"))
        # ???? ? ? ???????????? ? ???????? ?????????? 70000?90000 ???/?
        ad_price_in_t = convert_price(Decimal("80"), "kg", "t")
        self.assertTrue(Decimal("70000") <= ad_price_in_t <= Decimal("90000"))

    def test_maximum_volume_and_price_conversion(self):
        self.assertEqual(convert_volume(Decimal("100000"), "kg", "t"), Decimal("100"))
        self.assertEqual(convert_volume(Decimal("100"), "t", "kg"), Decimal("100000.000"))
        converted = convert_price(Decimal("10000000"), "kg", "t")
        self.assertEqual(converted, Decimal("10000000000.00"))
        self.assertEqual(money(converted), "10000000000,00 ???.")
        self.assertEqual(volume(Decimal("100000"), "??"), "100000 ??")

    def test_price_incompatible_raises(self):
        with self.assertRaises(ValueError):
            convert_price(Decimal("80"), "kg", "l")

    def test_to_base_and_formatting(self):
        self.assertEqual(to_base(Decimal("0.3"), "t"), Decimal("300.000"))
        self.assertIsNone(to_base(Decimal("10"), "l"))
        self.assertEqual(format_volume(Decimal("0.3")), "0.3")
        self.assertEqual(format_volume(Decimal("500")), "500")
        self.assertEqual(format_price(convert_price(Decimal("80"), "kg", "t")), "80000.00")


class AuditLogTests(TestCase):
    """Журнал действий: запись создаётся, страница доступна администратору."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper", email="helper@test.local", password="HelperPass123!"
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])
        self.user = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )
        self.url = reverse("core:audit_log")

    def test_log_action_stores_actor_target_details_and_ip(self):
        request = RequestFactory().post("/", REMOTE_ADDR="203.0.113.7")
        request.user = self.admin
        entry = log_action(request, "user.block", self.user, reason="спам", retries=2)
        self.assertIsNotNone(entry)
        entry.refresh_from_db()
        self.assertEqual(entry.actor, self.admin)
        self.assertEqual(entry.action, "user.block")
        self.assertEqual(entry.target_type, "accounts.user")
        self.assertEqual(entry.target_id, self.user.pk)
        self.assertEqual(entry.details, {"reason": "спам", "retries": 2})
        self.assertEqual(entry.ip, "203.0.113.7")

    def test_log_action_without_target_uses_explicit_type_and_id(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        entry = log_action(
            request,
            "ads.ad.delete_by_admin",
            None,
            target_type="ads.ad",
            target_id=42,
            product_name="Яблоки",
        )
        entry.refresh_from_db()
        self.assertEqual(entry.target_type, "ads.ad")
        self.assertEqual(entry.target_id, 42)
        self.assertEqual(entry.details["product_name"], "Яблоки")

    def test_log_action_converts_details_to_json(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        entry = log_action(
            request,
            "user.ban",
            self.user,
            banned_until=self.user.date_joined,
            tags={"a", "b"},
            price=Decimal("10.50"),
            roles=[self.admin, None],
        )
        entry.refresh_from_db()
        self.assertIsInstance(entry.details["banned_until"], str)
        self.assertIsInstance(entry.details["price"], str)
        self.assertEqual(len(entry.details["tags"]), 2)
        self.assertEqual(entry.details["roles"][0], str(self.admin))

    def test_log_action_without_actor_and_invalid_ip(self):
        request = RequestFactory().post("/", REMOTE_ADDR="не-ip")
        entry = log_action(request, "system.cleanup")
        self.assertIsNone(entry.actor)
        self.assertIsNone(entry.ip)
        self.assertEqual(entry.details, {})

    def test_log_action_does_not_break_action_on_error(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        with mock.patch.object(AuditLog, "save", side_effect=RuntimeError("db down")):
            with self.assertLogs("audit", level="ERROR"):
                self.assertIsNone(log_action(request, "user.block", self.user))
        self.assertEqual(AuditLog.objects.count(), 0)

    def test_moderation_creates_entry_shown_on_page(self):
        ad = make_ad(self.user, status=AdStatus.MODERATION)
        self.client.force_login(self.admin)
        self.client.post(reverse("ads:moderate_approve", args=[ad.pk]))
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "ad.publish")
        self.assertContains(resp, self.admin.email)

    def test_page_filters_by_action_and_actor(self):
        log_action(RequestFactory().post("/"), "user.block", self.user, email=self.user.email)
        other_request = RequestFactory().post("/")
        other_request.user = self.admin
        log_action(other_request, "user.ban", self.user, days=5)

        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"action": "user.ban"})
        self.assertEqual([entry.action for entry in resp.context["entries"]], ["user.ban"])
        resp = self.client.get(self.url, {"actor": "helper"})
        self.assertEqual(len(resp.context["entries"]), 1)
        resp = self.client.get(self.url, {"actor": "root"})
        self.assertEqual(len(resp.context["entries"]), 0)
        resp = self.client.get(self.url, {"target": "accounts.user"})
        self.assertEqual(len(resp.context["entries"]), 2)
        resp = self.client.get(self.url, {"target": str(self.user.pk)})
        self.assertEqual(len(resp.context["entries"]), 2)

    def test_page_requires_admin(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_dashboard_card_links_to_audit_log_without_button(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="{self.url}"')
        self.assertContains(resp, "действий в журнале за сегодня")
        self.assertNotContains(resp, "Журнал действий</a>")
        self.assertNotContains(resp, "кто, что и с каким объектом сделал")

    def test_page_paginates(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        for index in range(12):
            log_action(request, "user.block", self.user, index=index)
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 10})
        self.assertTrue(resp.context["is_paginated"])
        self.assertEqual(len(resp.context["entries"]), 10)
        self.assertContains(resp, 'aria-current="page"')
        self.assertContains(resp, "page=2")

    def test_action_choices_are_unique_and_sorted(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        for action in ("user.ban", "user.block", "user.block", "ad.publish"):
            log_action(request, action, self.user)
        self.client.force_login(self.admin)
        resp = self.client.get(self.url)
        self.assertEqual(
            list(resp.context["action_choices"]),
            ["ad.publish", "user.ban", "user.block"],
        )
        html = resp.content.decode()
        self.assertEqual(html.count('<option value="user.block"'), 1)
        self.assertLess(
            html.index('<option value="user.ban"'), html.index('<option value="user.block"')
        )

    def test_page_size_panel_stays_when_single_page_but_many_rows(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        for index in range(12):
            log_action(request, "user.block", self.user, index=index)
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 50})
        self.assertFalse(resp.context["is_paginated"])
        self.assertContains(resp, "Записей на странице:")
        self.assertContains(resp, 'name="page_size"')
        self.assertContains(resp, 'autocomplete="off"')
        self.assertContains(resp, '<option value="50" selected>50</option>')
        self.assertNotContains(resp, 'aria-current="page"')

    def test_page_size_panel_is_hidden_for_short_lists(self):
        request = RequestFactory().post("/")
        request.user = self.admin
        for index in range(5):
            log_action(request, "user.block", self.user, index=index)
        self.client.force_login(self.admin)
        resp = self.client.get(self.url)
        self.assertFalse(resp.context["is_paginated"])
        self.assertNotContains(resp, "Записей на странице:")
        self.assertNotContains(resp, 'name="page_size"')

    def test_admin_panel_is_read_only(self):
        self.client.force_login(self.superuser)
        changelist = self.client.get(reverse("admin:core_auditlog_changelist"))
        self.assertEqual(changelist.status_code, 200)
        self.assertNotContains(changelist, "core_auditlog_add")
        self.assertEqual(self.client.get(reverse("admin:core_auditlog_add")).status_code, 403)
        entry = log_action(RequestFactory().post("/"), "user.block", self.user)
        change = self.client.get(reverse("admin:core_auditlog_change", args=[entry.pk]))
        self.assertEqual(change.status_code, 200)
        self.assertNotContains(change, 'name="action"')


class BannedUserRestrictionMiddlewareTests(TestCase):
    """
    BannedUserRestrictionMiddleware: бан (banned_until) и блокировка
    (is_blocked) закрывают весь сайт, кроме главной, уведомлений и выхода,
    но не затрагивают анонимных посетителей.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="restricted",
            email="restricted@test.local",
            password="RestrictedPass123!",
            first_name="Ограниченный",
        )
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )

    def _ban(self, days=3):
        self.user.banned_until = timezone.now() + timedelta(days=days)
        self.user.save(update_fields=["banned_until"])

    def _block(self):
        self.user.is_blocked = True
        self.user.save(update_fields=["is_blocked"])

    def test_home_and_notifications_stay_available_while_banned(self):
        self._ban()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("core:home")).status_code, 200)
        self.assertEqual(self.client.get(reverse("notifications:list")).status_code, 200)

    def test_ads_list_redirects_while_banned(self):
        self._ban()
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:list"))
        self.assertRedirects(resp, reverse("core:home"))

    def test_ads_create_redirects_while_banned(self):
        self._ban()
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:add"))
        self.assertRedirects(resp, reverse("core:home"))

    def test_not_banned_mixin_blocks_new_objects(self):
        self._ban()
        self.client.force_login(self.user)
        resp = self.client.post(reverse("ads:add"), {})
        self.assertRedirects(resp, reverse("core:home"))

    def test_blocked_user_is_redirected_too(self):
        self._block()
        self.client.force_login(self.user)
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertRedirects(resp, reverse("core:home"))

    def test_expired_ban_lifts_restrictions(self):
        self._ban(days=-1)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("ads:list")).status_code, 200)

    def test_admin_can_still_moderate_while_user_is_banned(self):
        self._ban()
        admin = User.objects.create_user(
            username="helper", email="helper@test.local", password="HelperPass123!"
        )
        admin.role = User.Role.ADMIN
        admin.save(update_fields=["role"])
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse("ads:moderation")).status_code, 200)

    def test_logout_available_while_banned(self):
        self._ban()
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("accounts:logout")).status_code, 302)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_anonymous_not_restricted(self):
        self.assertEqual(self.client.get(reverse("core:home")).status_code, 200)
        self.assertEqual(self.client.get(reverse("accounts:login")).status_code, 200)
        # Публичные списки доступны анонимам: это не сообщение о блокировке.
        resp = self.client.get(reverse("ads:list"))
        self.assertEqual(resp.status_code, 200)


class HealthzTests(TestCase):
    """Healthcheck ??? Docker: 200 ? JSON, ????? ???? ????????; 503 - ????? ???."""

    def test_healthz_is_public_and_json(self):
        resp = self.client.get(reverse("core:healthz"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertEqual(resp.json(), {"status": "ok", "database": "ok"})

    def test_health_alias_is_public_and_json(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok", "database": "ok"})
        self.assertEqual(self.client.get("/health/").status_code, 200)
        self.assertEqual(self.client.get(reverse("core:health_alias")).status_code, 200)

    def test_healthz_requires_get_only(self):
        self.assertEqual(self.client.post(reverse("core:healthz")).status_code, 405)
        self.assertEqual(self.client.post("/health").status_code, 405)

    def test_healthz_reports_unavailable_database(self):
        with mock.patch(
            "core.views.connection.ensure_connection", side_effect=DatabaseError("down")
        ):
            resp = self.client.get(reverse("core:healthz"))
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["database"], "unavailable")
        with mock.patch(
            "core.views.connection.ensure_connection", side_effect=DatabaseError("down")
        ):
            self.assertEqual(self.client.get("/health").status_code, 503)

    def test_healthz_does_not_leak_details(self):
        body = self.client.get(reverse("core:healthz")).content.decode()
        self.assertNotIn("mysql", body.lower())
        self.assertNotIn("password", body.lower())


class UiTagsTests(SimpleTestCase):
    """
    Словарь «состояние → цвет» — единственный источник правды о цветах
    статусов: все шаблоны берут класс отсюда.
    """

    def test_every_project_status_has_a_colour(self):
        statuses = {
            *(choice.value for choice in AdStatus),
            *(choice.value for choice in RequestStatus),
            *(choice.value for choice in MatchStatus),
        }
        for status in statuses:
            with self.subTest(status=status):
                self.assertIn(status, STATUS_BADGE_CLASSES)

    def test_known_colours(self):
        self.assertEqual(status_class("published"), "text-bg-success")
        self.assertEqual(status_class("moderation"), "text-bg-warning")
        self.assertEqual(status_class("rejected"), "text-bg-danger")
        self.assertEqual(status_class("archived"), "text-bg-secondary")
        self.assertEqual(status_class("found"), "text-bg-primary")
        self.assertEqual(status_class("notified"), "text-bg-info")
        # Старые статусы пар выглядят нейтрально, без «зелёной сделки».
        self.assertEqual(status_class("confirmed"), "text-bg-secondary")
        self.assertEqual(status_class("declined"), "text-bg-secondary")

    def test_unknown_status_falls_back_to_neutral(self):
        self.assertEqual(status_class("что-то новое"), FALLBACK_BADGE_CLASS)
        self.assertEqual(status_class(None), FALLBACK_BADGE_CLASS)

    def test_percentage_tones(self):
        self.assertEqual(percentage_tone(100), "success")
        self.assertEqual(percentage_tone(75), "success")
        self.assertEqual(percentage_tone(50), "warning")
        self.assertEqual(percentage_tone(25), "danger")
        self.assertEqual(percentage_tone("не число"), "danger")

    def test_percentage_class_wraps_tone(self):
        self.assertEqual(percentage_class(100), "text-bg-success")
        self.assertEqual(percentage_class(50), "text-bg-warning")


class StatusBadgeRenderingTests(TestCase):
    """Все страницы со статусными бейджами рендерятся и берут цвет из словаря."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(
            username="badge_admin",
            email="badge_admin@test.local",
            password="BadgeAdmin123!",
            is_staff=True,
            is_superuser=True,
        )
        cls.trader = User.objects.create_user(
            username="badge_trader",
            email="badge_trader@test.local",
            password="BadgeTrader123!",
        )
        ad = Ad.objects.create(
            seller=cls.trader,
            product_name="Пшеница",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000010",
            status=AdStatus.MODERATION,
        )
        buy_request = BuyRequest.objects.create(
            buyer=cls.trader,
            product_name="Пшеница",
            volume=80,
            unit="kg",
            price_min=40,
            price_max=60,
            payment_method="cash",
            contact="+375000000011",
            status=RequestStatus.ACTIVE,
        )
        Match.objects.create(
            ad=ad,
            request=buy_request,
            status=MatchStatus.FOUND,
            match_percentage=75,
            mismatches={},
        )

    def test_pages_with_status_badges_render(self):
        urls = [
            reverse("ads:list"),
            reverse("buyrequests:list"),
            reverse("matching:list"),
            reverse("notifications:list"),
            reverse("ads:moderation"),
            reverse("buyrequests:moderation"),
            reverse("accounts:user_list"),
            reverse("accounts:sessions"),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.client.force_login(self.admin)
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_moderation_badge_uses_shared_palette(self):
        Ad.objects.create(
            seller=self.trader,
            product_name="Рожь",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000012",
            status=AdStatus.ARCHIVED,
            has_pending_complaint=True,
        )
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertContains(resp, status_class("new"))
        self.assertContains(resp, status_class("complaint"))

    def test_match_status_badge_uses_shared_palette(self):
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("matching:list"))
        self.assertContains(resp, status_class("found"))
        self.assertContains(resp, percentage_class(75))

    def test_user_state_badge_uses_shared_palette(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_list"))
        self.assertContains(resp, status_class("active"))


class PageWindowTests(SimpleTestCase):
    """core.views.page_window — номера страниц с многоточиями для пагинации."""

    def test_single_page_has_no_page_buttons(self):
        self.assertEqual(page_window(1, 1), [])

    def test_all_pages_shown_when_there_are_few(self):
        self.assertEqual(page_window(1, 3), [1, 2, 3])

    def test_first_page_has_leading_gap(self):
        self.assertEqual(page_window(1, 10), [1, 2, 3, None, 10])

    def test_middle_page_has_both_gaps(self):
        self.assertEqual(page_window(5, 10), [1, None, 3, 4, 5, 6, 7, None, 10])

    def test_last_page_has_trailing_gap(self):
        self.assertEqual(page_window(10, 10), [1, None, 8, 9, 10])

    def test_window_stays_short_on_huge_paginator(self):
        window = page_window(500, 10_000)
        self.assertEqual(window, [1, None, 498, 499, 500, 501, 502, None, 10_000])
        self.assertEqual(len(window), 9)


class PaginationRenderingTests(TestCase):
    """Пагинация: номера страниц, диапазон показа и размер страницы."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="page_trader", email="page_trader@test.local", password="PageTrader123!"
        )
        for i in range(25):
            make_ad(cls.trader, name=f"Пшеница {i}")

    def setUp(self):
        self.client.force_login(self.trader)

    def test_page_numbers_and_range_are_rendered(self):
        resp = self.client.get(reverse("ads:my_ads"), {"page_size": 10, "page": 2})
        self.assertContains(resp, 'aria-current="page"')
        self.assertContains(resp, "page=3")
        self.assertContains(resp, "page_size=10")
        self.assertContains(resp, "11&ndash;20")
        self.assertContains(resp, "из 25")

    def test_page_links_preserve_other_query_params(self):
        resp = self.client.get(reverse("ads:my_ads"), {"page_size": 10, "status": "published"})
        self.assertContains(resp, "page=2")
        self.assertContains(resp, "status=published")

    def test_context_is_provided_by_page_size_mixin(self):
        resp = self.client.get(reverse("ads:my_ads"), {"page_size": 20, "page": 2})
        self.assertEqual(resp.context["page_size"], 20)
        self.assertEqual(list(resp.context["page_sizes"]), [10, 20, 50])
        self.assertEqual(resp.context["page_window"], [1, 2])

    def test_page_size_options_come_from_mixin(self):
        resp = self.client.get(reverse("ads:my_ads"), {"page_size": 20})
        self.assertContains(resp, '<option value="20" selected>20</option>')

    def test_single_page_has_no_pagination(self):
        resp = self.client.get(reverse("ads:my_ads"), {"page_size": 50})
        self.assertFalse(resp.context["is_paginated"])
        self.assertNotContains(resp, 'aria-current="page"')
        # Страница одна, но записей больше 10 — выбор размера должен остаться.
        self.assertContains(resp, "Записей на странице:")
        self.assertContains(resp, '<option value="50" selected>50</option>')


class ModerationPaginationTests(TestCase):
    """Очереди модерации используют общий выбор размера страницы."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="moderation_pager",
            email="moderation_pager@test.local",
            password="ModerationPager123!",
        )
        cls.seller = User.objects.create_user(
            username="moderation_seller",
            email="moderation_seller@test.local",
            password="ModerationSeller123!",
        )
        for index in range(12):
            make_ad(
                cls.seller,
                name=f"На модерации {index}",
                status=AdStatus.MODERATION,
            )

    def test_ads_moderation_has_page_size_and_second_page(self):
        self.client.force_login(self.admin)
        url = reverse("ads:moderation")
        resp = self.client.get(url, {"page_size": 10})
        self.assertTrue(resp.context["is_paginated"])
        self.assertEqual(resp.context["page_obj"].paginator.per_page, 10)
        self.assertContains(resp, "Записей на странице:")
        self.assertContains(resp, "page=2")
        second = self.client.get(url, {"page_size": 10, "page": 2})
        self.assertEqual(second.context["page_obj"].number, 2)
        self.assertEqual(len(second.context["ads"]), 2)


class FilterBarRenderingTests(TestCase):
    """Общий блок «Фильтры»: поля формы выводятся циклом, ошибки больше не молчат."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="filter_trader",
            email="filter_trader@test.local",
            password="FilterTrader123!",
        )
        make_ad(cls.trader, name="Яблоки сорт Фуджи")
        make_ad(cls.trader, name="Гречневая крупа")

    def setUp(self):
        self.client.force_login(self.trader)

    def test_invalid_filter_shows_error_instead_of_silent_reset(self):
        resp = self.client.get(reverse("ads:list"), {"price_from": "не-цена"})
        self.assertEqual(resp.status_code, 200)
        errors = resp.context["filter_form"].errors
        self.assertIn("price_from", errors)
        self.assertContains(resp, "invalid-feedback d-block")
        self.assertContains(resp, str(errors["price_from"][0]))

    def test_reset_url_and_mine_flag(self):
        public = self.client.get(reverse("ads:list"))
        self.assertEqual(public.context["list_url"], reverse("ads:list"))
        self.assertContains(public, f'href="{reverse("ads:list")}"')

        mine = self.client.get(reverse("ads:my_ads"))
        self.assertEqual(mine.context["list_url"], reverse("ads:list"))
        # Режим «мои» сохраняется и при сбросе фильтров, и в самой форме.
        self.assertContains(mine, f'href="{reverse("ads:list")}?mine=1"')
        self.assertContains(mine, '<input type="hidden" name="mine" value="1">')

    def test_requests_list_uses_the_same_partial(self):
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertEqual(resp.context["list_url"], reverse("buyrequests:list"))
        self.assertContains(resp, f'href="{reverse("buyrequests:list")}"')
        self.assertContains(resp, 'name="payment_method"')

    def test_filter_errors_render_through_shared_partial(self):
        # Форма фильтра больше не рисует alert вручную: используется общий
        # partials/non_field_errors.html (тот же, что в формах входа и объекта).
        resp = self.client.get(reverse("ads:list"))
        self.assertTemplateUsed(resp, "partials/non_field_errors.html")

    def test_filter_header_is_compact(self):
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, 'class="card-body py-2"')
        self.assertContains(resp, 'class="d-flex justify-content-between align-items-center"')
        self.assertContains(resp, "filters-title")
        self.assertContains(resp, "data-filters-toggle")


class SectionLabelPartialTests(TestCase):
    """Мелкие подписи секций выводятся общим partials/section_label.html."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="label_trader", email="label_trader@test.local", password="LabelTrader123!"
        )

    def setUp(self):
        self.client.force_login(self.trader)

    def test_home_search_label(self):
        resp = self.client.get(reverse("core:home"))
        self.assertTemplateUsed(resp, "partials/section_label.html")
        self.assertContains(
            resp, '<p class="text-uppercase text-muted small mb-3">Быстрый поиск</p>'
        )

    def test_filter_bar_label_uses_its_own_class(self):
        resp = self.client.get(reverse("ads:list"))
        self.assertTemplateUsed(resp, "partials/section_label.html")
        self.assertContains(resp, '<p class="text-uppercase filters-title mb-0">Фильтры</p>')

    def test_settings_extra_label_uses_default_margin(self):
        resp = self.client.get(reverse("accounts:settings"))
        self.assertContains(resp, '<p class="text-uppercase text-muted small mb-2">Отзывы</p>')


class SectionHeadingPartialTests(TestCase):
    """Подзаголовки разделов выводятся общим partials/section_heading.html."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="heading_admin", email="heading_admin@test.local", password="HeadingAdmin123!"
        )
        cls.trader = User.objects.create_user(
            username="heading_trader",
            email="heading_trader@test.local",
            password="HeadingTrader123!",
        )

    def test_admin_dashboard_uses_shared_heading(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertTemplateUsed(resp, "partials/section_heading.html")
        self.assertContains(resp, '<h2 class="h6 text-uppercase text-muted">Требуют внимания</h2>')

    def test_settings_uses_shared_heading_and_extra_class(self):
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("accounts:settings"))
        self.assertTemplateUsed(resp, "partials/section_heading.html")
        self.assertContains(resp, '<h2 class="h6 text-uppercase text-muted">Контактные данные</h2>')
        self.assertContains(
            resp, '<h2 class="h6 text-uppercase text-muted mt-4">Данные продавца</h2>'
        )


class ArchiveSectionsTests(TestCase):
    """Архив собирается из двух однотипных секций, шаблон рисует их одним циклом."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="arch_trader", email="arch_trader@test.local", password="ArchTrader123!"
        )
        make_ad(cls.trader, name="Яблоки", status=AdStatus.ARCHIVED)
        make_request(cls.trader, name="Груша", status=RequestStatus.ARCHIVED)

    def setUp(self):
        self.client.force_login(self.trader)

    def test_sections_have_uniform_shape(self):
        resp = self.client.get(reverse("core:archive"))
        sections = resp.context["sections"]
        self.assertEqual(
            [section["title"] for section in sections],
            ["Мои архивные предложения", "Мои архивные запросы"],
        )
        for section in sections:
            with self.subTest(title=section["title"]):
                self.assertEqual(section["card_mode"], "archive")
                self.assertEqual(section["count"], len(section["objects"]))
                self.assertTrue(section["detail_name"])
                self.assertTrue(section["archive_toggle_name"])
                self.assertTrue(section["url"])

    def test_archived_sections_use_cards_with_return_button(self):
        resp = self.client.get(reverse("core:archive"))
        ad_pk = resp.context["sections"][0]["objects"][0].pk
        self.assertContains(resp, "В архиве")
        self.assertContains(resp, "Дата архивирования")
        self.assertContains(resp, "Вернуть из архива")
        self.assertContains(resp, f'href="{reverse("ads:detail", args=[ad_pk])}"')

    def test_rows_are_preformatted_and_localized(self):
        resp = self.client.get(reverse("core:archive"))
        self.assertContains(resp, "500 кг")
        self.assertContains(resp, "80 руб.")
        self.assertContains(resp, "70–90 руб.")

    def test_no_deal_section_in_archive(self):
        resp = self.client.get(reverse("core:archive"))
        self.assertNotContains(resp, "Завершённые сделки")
        self.assertNotContains(resp, "Сделок пока нет.")
        self.assertEqual(len(resp.context["sections"]), 2)

    def test_each_section_has_its_own_empty_state(self):
        empty = User.objects.create_user(
            username="arch_empty", email="arch_empty@test.local", password="ArchEmpty123!"
        )
        self.client.force_login(empty)
        resp = self.client.get(reverse("core:archive"))
        self.assertContains(resp, "Архив объявлений пуст.")
        self.assertContains(resp, "Архив запросов пуст.")
        self.assertEqual([section["count"] for section in resp.context["sections"]], [0, 0])

    def test_admin_sees_own_archive_without_deals(self):
        admin = User.objects.create_superuser(
            username="arch_admin", email="arch_admin@test.local", password="ArchAdmin123!"
        )
        self.client.force_login(admin)
        resp = self.client.get(reverse("core:archive"))
        titles = [section["title"] for section in resp.context["sections"]]
        self.assertEqual(titles, ["Мои архивные предложения", "Мои архивные запросы"])


class AdminDashboardGroupsTests(TestCase):
    """Панель администратора: показатели сгруппированы, очереди подсвечены."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="dash_admin", email="dash_admin@test.local", password="DashAdmin123!"
        )
        cls.trader = User.objects.create_user(
            username="dash_trader", email="dash_trader@test.local", password="DashTrader123!"
        )

    def _cards_by_label(self, resp):
        return {card["label"]: card for group in resp.context["groups"] for card in group["cards"]}

    def test_groups_are_rendered(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(
            [group["title"] for group in resp.context["groups"]],
            ["Требуют внимания", "Участники и безопасность", "Активность"],
        )
        for title in ("Требуют внимания", "Участники и безопасность", "Активность"):
            self.assertContains(resp, title)
        self.assertContains(resp, f'href="{reverse("ads:moderation")}"')

    def test_empty_queues_have_no_alert_badge(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(resp.context["attention_count"], 0)
        self.assertNotContains(resp, "Требуют внимания:")
        self.assertNotContains(resp, "border-warning")

    def test_pending_queues_are_highlighted(self):
        make_ad(self.trader, name="Пшеница", status=AdStatus.MODERATION)
        make_request(self.trader, name="Рожь", status=RequestStatus.MODERATION)
        BannedContact.objects.create(phone="+375290000099", reason="спам")
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:admin_dashboard"))
        cards = self._cards_by_label(resp)
        self.assertEqual(cards["объявлений на модерации"]["value"], 1)
        self.assertTrue(cards["объявлений на модерации"]["alert"])
        self.assertEqual(cards["запросов на модерации"]["value"], 1)
        self.assertEqual(cards["заблокированных контактов"]["value"], 1)
        # 3 показателя требуют внимания: объявление, запрос и контакт.
        self.assertEqual(resp.context["attention_count"], 3)
        self.assertContains(resp, "Требуют внимания: 3")
        self.assertContains(resp, "border-warning")

    def test_informational_cards_are_not_alerts(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:admin_dashboard"))
        cards = self._cards_by_label(resp)
        self.assertFalse(cards["зарегистрированных пользователей"]["alert"])
        self.assertEqual(cards["зарегистрированных пользователей"]["value"], 2)
        self.assertFalse(cards["действий в журнале за сегодня"]["alert"])


class ContactCellRuleTests(TestCase):
    """partials/contact_cell.html — единственное место, где решается видимость контакта."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="cell_trader", email="cell_trader@test.local", password="CellTrader123!"
        )
        cls.ad = make_ad(cls.trader)
        cls.buy_request = make_request(cls.trader)

    def test_anonymous_detail_offers_login_instead_of_contact(self):
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertNotContains(resp, self.ad.contact)
        self.assertContains(resp, "Контакт виден после входа")
        self.assertContains(resp, f'href="{reverse("accounts:login")}"')

    def test_authenticated_sees_contact_on_both_detail_pages(self):
        self.client.force_login(self.trader)
        cases = [
            (reverse("ads:detail", args=[self.ad.pk]), self.ad.contact),
            (reverse("buyrequests:detail", args=[self.buy_request.pk]), self.buy_request.contact),
        ]
        for url, contact in cases:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, contact)
                self.assertContains(resp, "font-monospace")

    def test_empty_contact_renders_placeholder_for_authenticated(self):
        Ad.objects.filter(pk=self.ad.pk).update(contact="")
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertContains(resp, '<span class="text-muted">—</span>')

    def test_partial_without_request_hides_contact(self):
        html = render_to_string("partials/contact_cell.html", {"contact": "+375000000000"})
        self.assertNotIn("+375000000000", html)
        self.assertIn("—", html)


class ConfirmPageLayoutTests(TestCase):
    """
    Страницы подтверждения удаления рисуются одним шаблоном.

    Раньше каждая из них копировала карточку с формой и кнопками, и
    необратимость действия выглядела по-разному: где-то красной рамкой,
    где-то просто заголовком. Теперь карточка, красный заголовок,
    предупреждение и кнопки описаны в partials/confirm_page.html.
    """

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.trader = User.objects.create_user(
            username="trader", email="trader@test.local", password="TraderPass123!"
        )
        self.ad = make_ad(self.trader)
        self.buy_request = make_request(self.trader)

    def test_every_confirm_page_uses_shared_danger_layout(self):
        cases = [
            (reverse("ads:delete", args=[self.ad.pk]), {"ok"}),
            (reverse("buyrequests:delete", args=[self.buy_request.pk]), {"ok"}),
            (reverse("accounts:profile_delete"), {"ok"}),
            (reverse("accounts:user_delete", args=[self.trader.pk]), {"auth"}),
            (reverse("accounts:user_ban_delete", args=[self.trader.pk]), {"auth"}),
        ]
        for url, roles in cases:
            self.client.force_login(self.admin if "auth" in roles else self.trader)
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "card shadow-sm border-danger")
                self.assertContains(resp, "h5 mb-3 text-danger")
                self.assertContains(resp, "alert alert-danger")
                self.assertContains(resp, "d-flex gap-2")

    def test_admin_confirm_pages_name_the_victim_and_cancel_to_user_list(self):
        self.client.force_login(self.admin)
        for name in ("accounts:user_delete", "accounts:user_ban_delete"):
            with self.subTest(name=name):
                resp = self.client.get(reverse(name, args=[self.trader.pk]))
                self.assertContains(resp, self.trader.username)
                self.assertContains(resp, f'href="{reverse("accounts:user_list")}"')

    def test_profile_confirm_asks_for_password_and_keeps_settings_link(self):
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("accounts:profile_delete"))
        self.assertContains(resp, 'name="password"')
        self.assertContains(resp, f'href="{reverse("accounts:settings")}"')

    def test_wrong_password_keeps_confirmation_page(self):
        self.client.force_login(self.trader)
        resp = self.client.post(reverse("accounts:profile_delete"), {"password": "wrong"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Неверный пароль")
        self.assertTrue(User.objects.filter(pk=self.trader.pk).exists())

    def test_object_confirm_pages_keep_next_field(self):
        self.client.force_login(self.trader)
        for name, pk in (("ads:delete", self.ad.pk), ("buyrequests:delete", self.buy_request.pk)):
            with self.subTest(name=name):
                resp = self.client.get(reverse(name, args=[pk]))
                self.assertContains(resp, 'type="hidden" name="next" value="/')


class ModerationTableTests(TestCase):
    """Очереди модерации: карточки с локализованными числами и ссылкой на заявку."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.trader = User.objects.create_user(
            username="trader", email="trader@test.local", password="TraderPass123!"
        )
        self.ad = make_ad(self.trader, status=AdStatus.MODERATION)
        self.buy_request = make_request(self.trader, status=RequestStatus.MODERATION)

    def test_moderation_card_shows_owner_and_label(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertTemplateUsed(resp, "partials/moderation_grid.html")
        self.assertTemplateUsed(resp, "partials/listing_card.html")
        self.assertContains(resp, self.trader.email)
        self.assertContains(resp, "Новое")
        self.assertContains(resp, "Одобрить")
        self.assertContains(resp, "Отклонить")

    def test_ad_row_links_to_ad_and_shows_localized_numbers(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="{reverse("ads:detail", args=[self.ad.pk])}"')
        self.assertContains(resp, "500 кг")
        self.assertContains(resp, "80 руб.")
        self.assertContains(resp, "Объявления на модерации")

    def test_request_row_links_to_request_and_shows_price_range(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("buyrequests:moderation"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, f'href="{reverse("buyrequests:detail", args=[self.buy_request.pk])}"'
        )
        self.assertContains(resp, "70–90 руб.")
        self.assertContains(resp, "Запросы на модерации")

    def test_count_badge_matches_queryset(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertContains(
            resp, '<span class="badge text-bg-secondary align-middle">1</span>', html=True
        )

    def test_empty_queue_says_so(self):
        self.ad.status = AdStatus.PUBLISHED
        self.ad.save(update_fields=["status"])
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertContains(resp, "Нет объявлений на модерации.")


class DetailSpecsTests(TestCase):
    """Карточки характеристик объявления и запроса: одна разметка, локальные числа."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="spec_seller", email="spec_seller@test.local", password="SpecPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="spec_buyer", email="spec_buyer@test.local", password="SpecPass123!"
        )
        cls.ad = make_ad(cls.seller, name="Пшеница отборная")
        cls.buy_request = make_request(cls.buyer, name="Кукуруза срочно")

    def test_ad_card_formats_numbers_locally(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertContains(resp, "500 кг")
        self.assertContains(resp, "80 руб.")
        self.assertNotContains(resp, "500 kg")

    def test_request_card_formats_price_range_locally(self):
        resp = self.client.get(reverse("buyrequests:detail", args=[self.buy_request.pk]))
        self.assertContains(resp, "70–90 руб.")
        self.assertNotContains(resp, "70&ndash;90")

    def test_ad_rows_cover_full_card(self):
        labels = [row["label"] for row in detail_specs(self.ad)]
        self.assertEqual(
            labels,
            [
                "Объём партии",
                "Цена за единицу",
                "Условия продажи-отгрузки",
                "Форма оплаты",
                "Контакт",
                "Дата размещения",
            ],
        )

    def test_request_rows_differ_only_by_price_and_shipping(self):
        labels = [row["label"] for row in detail_specs(self.buy_request)]
        self.assertEqual(
            labels,
            [
                "Объём партии",
                "Приемлемая цена",
                "Форма оплаты",
                "Контакт",
                "Дата размещения",
            ],
        )

    def test_note_row_appears_only_when_note_is_set(self):
        self.assertNotIn("Примечание", [row["label"] for row in detail_specs(self.ad)])
        Ad.objects.filter(pk=self.ad.pk).update(note="Свежий урожай")
        self.ad.refresh_from_db()
        labels = [row["label"] for row in detail_specs(self.ad)]
        self.assertIn("Примечание", labels)

    def test_contact_row_defers_to_contact_cell_partial(self):
        rows = detail_specs(self.ad)
        contact = next(row for row in rows if row.get("contact"))
        self.assertIsNone(contact["value"])

    def test_both_cards_use_the_same_spec_table_markup(self):
        for obj, url in (
            (self.ad, reverse("ads:detail", args=[self.ad.pk])),
            (self.buy_request, reverse("buyrequests:detail", args=[self.buy_request.pk])),
        ):
            with self.subTest(url=url):
                body = self.client.get(url).content.decode()
                self.assertEqual(body.count('class="detail-th"'), len(detail_specs(obj)))
                self.assertEqual(body.count('<table class="table table-borderless mt-3">'), 1)
                self.assertIn("Дата размещения", body)


class AdminDeleteModalTests(TestCase):
    """Модалка удаления: одна на админа и ничего для всех остальных."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        cls.trader = User.objects.create_user(
            username="modal_trader", email="modal_trader@test.local", password="ModalPass123!"
        )
        cls.stranger = User.objects.create_user(
            username="modal_stranger", email="modal_stranger@test.local", password="ModalPass123!"
        )
        cls.ad = make_ad(cls.trader)
        cls.buy_request = make_request(cls.trader)

    def _urls(self):
        return [
            reverse("ads:list"),
            reverse("buyrequests:list"),
            reverse("ads:detail", args=[self.ad.pk]),
            reverse("buyrequests:detail", args=[self.buy_request.pk]),
        ]

    def _modal_count(self, url):
        return self.client.get(url).content.decode().count('id="adminDeleteModal')

    def test_admin_sees_exactly_one_modal_everywhere(self):
        self.client.force_login(self.admin)
        for url in self._urls():
            with self.subTest(url=url):
                self.assertEqual(self._modal_count(url), 1)

    def test_stranger_sees_no_modal(self):
        self.client.force_login(self.stranger)
        for url in self._urls():
            with self.subTest(url=url):
                self.assertEqual(self._modal_count(url), 0)

    def test_owner_in_mine_lists_sees_actions_not_modal_or_star(self):
        self.client.force_login(self.trader)
        for url in (reverse("ads:my_ads"), reverse("buyrequests:my_requests")):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.content.decode().count('id="adminDeleteModal'), 0)
                self.assertNotContains(resp, "В избранное")
                self.assertContains(resp, "Архивировать")

    def test_modal_posts_reason_to_the_matching_delete_url(self):
        self.client.force_login(self.admin)
        cases = [
            (
                reverse("ads:detail", args=[self.ad.pk]),
                reverse("ads:admin_delete", args=[self.ad.pk]),
            ),
            (
                reverse("buyrequests:detail", args=[self.buy_request.pk]),
                reverse("buyrequests:admin_delete", args=[self.buy_request.pk]),
            ),
        ]
        for page_url, delete_url in cases:
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertContains(resp, f'action="{delete_url}"')
                self.assertContains(resp, 'name="reason"')
                self.assertContains(
                    resp, "Удалить объявление?" if "ads" in page_url else "Удалить запрос?"
                )


class VolumeFormattingTests(SimpleTestCase):
    """Объём печатается без лишних нулей, но сохраняет значащие разряды."""

    def test_typical_values(self):
        cases = (
            (68, "68 кг"),
            ("68.000", "68 кг"),
            ("0.5", "0,5 кг"),
            ("12.340", "12,34 кг"),
            (1000, "1000 кг"),
            ("0.001", "0,001 кг"),
            ("2.375", "2,375 кг"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(volume(value, "кг"), expected)

    def test_invalid_values_return_empty_string(self):
        for value in (None, "abc"):
            with self.subTest(value=value):
                self.assertEqual(volume(value, "кг"), "")


class MoneyFormattingTests(SimpleTestCase):
    """Цена повторяет правило объёма: целое без нулей, дробное — два знака."""

    def test_money_values(self):
        cases = (
            (80, "80 руб."),
            (Decimal("80.00"), "80 руб."),
            (80.5, "80,50 руб."),
            (Decimal("80.50"), "80,50 руб."),
            (0, "0 руб."),
            (Decimal("0.05"), "0,05 руб."),
            (1234567.8, "1234567,80 руб."),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(money(value), expected)

    def test_invalid_values_return_empty_string(self):
        for value in (None, "abc"):
            with self.subTest(value=value):
                self.assertEqual(money(value), "")
                self.assertEqual(price_range(value, 10), "")
                self.assertEqual(price_range(10, value), "")

    def test_price_range_values(self):
        self.assertEqual(price_range(70, 90), "70–90 руб.")
        self.assertEqual(price_range(Decimal("70.00"), Decimal("90.50")), "70–90,50 руб.")
        self.assertEqual(price_range(0, Decimal("0.05")), "0–0,05 руб.")


class LocalizedNumberRenderingTests(TestCase):
    """Списки и Экран 4 показывают числа через core.formatting: запятая и «руб.»."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="fmt_seller", email="fmt_seller@test.local", password="FmtPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="fmt_buyer", email="fmt_buyer@test.local", password="FmtPass123!"
        )
        cls.ad = make_ad(cls.seller)
        cls.buy_request = make_request(cls.buyer)
        cls.match = Match.objects.create(
            ad=cls.ad,
            request=cls.buy_request,
            match_percentage=100,
            status=MatchStatus.FOUND,
        )

    def test_ad_list_formats_volume_and_price(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, "500 кг")
        self.assertContains(resp, "80 руб.")
        self.assertNotContains(resp, "80.00 руб.")

    def test_request_list_formats_volume_and_price_range(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertContains(resp, "400 кг")
        self.assertContains(resp, "70–90 руб.")
        self.assertNotContains(resp, "70.00–90.00 руб.")

    def test_match_list_formats_both_prices(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:list"))
        self.assertContains(resp, "80 руб.")
        self.assertContains(resp, "70–90 руб.")
        self.assertNotContains(resp, "80.00 руб.")

    def test_match_detail_formats_comparison_cells(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:detail", args=[self.match.pk]))
        self.assertContains(resp, "400 кг")
        self.assertContains(resp, "500 кг")
        self.assertContains(resp, "80 руб.")
        self.assertNotContains(resp, "500.000 кг")


class MatchDetailPartialTests(TestCase):
    """Экран 4 рисует итог сравнения общими partials."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="mdp_seller", email="mdp_seller@test.local", password="MdpPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="mdp_buyer", email="mdp_buyer@test.local", password="MdpPass123!"
        )
        cls.ad = make_ad(cls.seller)
        cls.buy_request = make_request(cls.buyer)
        cls.match = Match.objects.create(
            ad=cls.ad,
            request=cls.buy_request,
            match_percentage=100,
            status=MatchStatus.FOUND,
        )

    def test_match_detail_uses_result_partials(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("matching:detail", args=[self.match.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/match_result.html")
        self.assertTemplateUsed(resp, "partials/match_mark.html")


class InlineFormPartialTests(TestCase):
    """Кнопки-действия в таблицах и карточках идут из partials/inline_form.html:
    csrf и разметка кнопки больше не дублируются вручную."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="ifp_admin", email="ifp_admin@test.local", password="IfpPass123!"
        )
        cls.author = User.objects.create_user(
            username="ifp_author", email="ifp_author@test.local", password="IfpPass123!"
        )
        cls.target = User.objects.create_user(
            username="ifp_target", email="ifp_target@test.local", password="IfpPass123!"
        )
        cls.review = Review.objects.create(
            author=cls.author, target=cls.target, rating=1, comment="Спам", reported=True
        )

    def test_reported_review_actions_use_shared_partial(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("deals:reported_reviews"))
        self.assertTemplateUsed(resp, "partials/inline_form.html")
        self.assertContains(resp, "csrfmiddlewaretoken")
        self.assertContains(resp, "Удалить отзыв")
        self.assertContains(resp, "Отклонить жалобу")


class ComplainModalTests(TestCase):
    """Жалоба: одна модалка на обе карточки, автору объекта не показывается."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="cmpl_seller", email="cmpl_seller@test.local", password="CmplPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="cmpl_buyer", email="cmpl_buyer@test.local", password="CmplPass123!"
        )
        cls.stranger = User.objects.create_user(
            username="cmpl_stranger", email="cmpl_stranger@test.local", password="CmplPass123!"
        )
        cls.ad = make_ad(cls.seller)
        cls.buy_request = make_request(cls.buyer)

    def _pages(self):
        return [
            (
                reverse("ads:detail", args=[self.ad.pk]),
                reverse("ads:complain", args=[self.ad.pk]),
            ),
            (
                reverse("buyrequests:detail", args=[self.buy_request.pk]),
                reverse("buyrequests:complain", args=[self.buy_request.pk]),
            ),
        ]

    def test_stranger_gets_one_modal_posting_to_complain_url(self):
        self.client.force_login(self.stranger)
        for page_url, complain_url in self._pages():
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertEqual(resp.content.decode().count('id="complainModal"'), 1)
                self.assertContains(resp, f'action="{complain_url}"')
                self.assertContains(resp, 'name="reason"')

    def test_owner_sees_no_complain_control(self):
        for owner, page_url in (
            (self.seller, reverse("ads:detail", args=[self.ad.pk])),
            (self.buyer, reverse("buyrequests:detail", args=[self.buy_request.pk])),
        ):
            with self.subTest(username=owner.username):
                self.client.force_login(owner)
                resp = self.client.get(page_url)
                self.assertNotContains(resp, "Пожаловаться")
                self.assertEqual(resp.content.decode().count('id="complainModal"'), 0)

    def test_anonymous_sees_no_complain_control(self):
        for page_url, _ in self._pages():
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertNotContains(resp, "Пожаловаться")
                self.assertEqual(resp.content.decode().count('id="complainModal"'), 0)


class OwnerCardTests(TestCase):
    """Карточка владельца одна на обе карточки: рейтинг, дата, избранное."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="card_seller", email="card_seller@test.local", password="CardPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="card_buyer", email="card_buyer@test.local", password="CardPass123!"
        )
        cls.stranger = User.objects.create_user(
            username="card_stranger", email="card_stranger@test.local", password="CardPass123!"
        )
        cls.ad = make_ad(cls.seller)
        cls.buy_request = make_request(cls.buyer)

    def setUp(self):
        for profile in (self.seller.seller_profile, self.buyer.buyer_profile):
            profile.rating = 4.35
            profile.save(update_fields=["rating"])

    def _pages(self):
        return [
            (reverse("ads:detail", args=[self.ad.pk]), self.seller, "Все объявления"),
            (
                reverse("buyrequests:detail", args=[self.buy_request.pk]),
                self.buyer,
                "Все запросы",
            ),
        ]

    def test_rating_is_rounded_the_same_way_as_on_profile(self):
        for page_url, _, _ in self._pages():
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertContains(resp, "4,4")
                self.assertNotContains(resp, "4.35")

    def test_registration_date_is_shown_like_on_profile(self):
        for page_url, owner, _ in self._pages():
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertContains(
                    resp, f"На платформе с {date_format(owner.date_joined, 'd.m.Y')}"
                )
                self.assertNotContains(resp, "На сайте с")

    def test_card_links_to_profile_and_counts_objects(self):
        for page_url, owner, count_label in self._pages():
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertContains(
                    resp, f'href="{reverse("accounts:public_profile", args=[owner.pk])}"'
                )
                self.assertContains(resp, f"{count_label}: 1")

    def test_owner_card_is_rendered_exactly_once(self):
        for page_url, _, _ in self._pages():
            with self.subTest(page_url=page_url):
                resp = self.client.get(page_url)
                self.assertEqual(resp.content.decode().count("На платформе с"), 1)

    def test_favorite_button_hidden_from_owner_shown_to_stranger(self):
        for owner, page_url in (
            (self.seller, reverse("ads:detail", args=[self.ad.pk])),
            (self.buyer, reverse("buyrequests:detail", args=[self.buy_request.pk])),
        ):
            with self.subTest(username=owner.username):
                self.client.force_login(owner)
                self.assertNotContains(self.client.get(page_url), "В избранное")
        self.client.force_login(self.stranger)
        for page_url, _, _ in self._pages():
            with self.subTest(page_url=page_url):
                self.assertContains(self.client.get(page_url), "В избранное")


class ListObjectActionsTests(TestCase):
    """Ячейка «Действия» в списках общая для объявлений и запросов."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="act_seller", email="act_seller@test.local", password="ActPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="act_buyer", email="act_buyer@test.local", password="ActPass123!"
        )
        cls.other = User.objects.create_user(
            username="act_other", email="act_other@test.local", password="ActPass123!"
        )
        cls.ad = make_ad(cls.seller)
        cls.buy_request = make_request(cls.buyer)

    def test_owner_sees_manage_actions_on_both_my_lists(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:my_ads"))
        self.assertContains(resp, "Ред.")
        self.assertContains(resp, "Удал.")
        self.assertContains(resp, "Архивировать")
        self.assertContains(resp, f'action="{reverse("ads:archive", args=[self.ad.pk])}"')
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:my_requests"))
        self.assertContains(
            resp, f'action="{reverse("buyrequests:archive", args=[self.buy_request.pk])}"'
        )

    def test_other_user_sees_favorite_action_on_public_lists(self):
        self.client.force_login(self.other)
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, 'aria-label="В избранное"')
        self.assertContains(resp, f'action="{reverse("ads:toggle_favorite", args=[self.ad.pk])}"')
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertContains(
            resp, f'action="{reverse("buyrequests:toggle_favorite", args=[self.buy_request.pk])}"'
        )


class FavoriteButtonPartialTests(TestCase):
    """Кнопка «в избранное» выводится общим partials/favorite_button.html."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="fav_seller", email="fav_seller@test.local", password="FavPass123!"
        )
        cls.viewer = User.objects.create_user(
            username="fav_viewer", email="fav_viewer@test.local", password="FavPass123!"
        )
        cls.ad = make_ad(cls.seller)

    def test_catalog_button_uses_shared_partial(self):
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ads:list"))
        self.assertTemplateUsed(resp, "partials/favorite_button.html")
        self.assertContains(resp, 'aria-label="В избранное"')
        self.assertContains(resp, "fav-icon")
        self.assertContains(resp, "fav-icon-off")
        self.assertContains(resp, 'viewBox="0 0 24 24"')

    def test_favorites_page_uses_shared_partial_with_remove_label(self):
        self.client.force_login(self.viewer)
        self.client.post(reverse("ads:toggle_favorite", args=[self.ad.pk]))
        resp = self.client.get(reverse("core:favorites"))
        self.assertTemplateUsed(resp, "partials/favorite_button.html")
        self.assertContains(resp, 'aria-label="Убрать из избранного"')
        self.assertContains(resp, "fav-icon-on")

    def test_guest_sees_login_link_with_outline_star(self):
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, 'aria-label="Войти, чтобы добавить в избранное"')
        self.assertContains(resp, "fav-icon-off")
        self.assertNotContains(resp, "♡")

    def test_owner_card_uses_shared_partial_with_wide_button(self):
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertTemplateUsed(resp, "partials/favorite_button.html")
        self.assertContains(resp, "btn-outline-secondary w-100")
        self.assertContains(resp, "☆ В избранное")
        self.assertNotContains(resp, "fav-icon")


class FlashMessageToastTests(TestCase):
    """Все flash-сообщения выводятся тёмным тостом в правом нижнем углу."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="toast_user", email="toast_user@test.local", password="ToastPass123!"
        )
        cls.ad = make_ad(cls.user)

    def test_toggle_favorite_shows_toast_instead_of_alert(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("ads:toggle_favorite", args=[self.ad.pk]), follow=True)
        self.assertContains(resp, "toast favorite-toast fade toast-level-success")
        self.assertContains(resp, "Добавлено в избранное.")
        self.assertContains(resp, 'data-bs-delay="3000"')
        self.assertNotContains(resp, "alert-success")
        self.assertContains(resp, "js/toasts.js")
        self.assertIsNotNone(finders.find("js/toasts.js"))

    def test_regular_success_message_is_also_a_toast(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("ads:archive", args=[self.ad.pk]), follow=True)
        self.assertContains(resp, "Объявление перенесено в архив.")
        self.assertContains(resp, "toast-level-success")
        self.assertNotContains(resp, "alert-success")

    def test_all_levels_have_own_duration_and_accessibility(self):
        class FakeMessage:
            def __init__(self, text, tags):
                self.message = text
                self.tags = tags

            def __str__(self):
                return self.message

        messages = [
            FakeMessage("Успех", "success"),
            FakeMessage("Информация", "info"),
            FakeMessage("Предупреждение", "warning"),
            FakeMessage("Ошибка", "error"),
            FakeMessage("Старый тег игнорируется", "success toast"),
        ]
        rendered = render_to_string("partials/toast_messages.html", {"messages": messages})
        for level, delay, role, live in (
            ("success", 3000, "status", "polite"),
            ("info", 3000, "status", "polite"),
            ("warning", 5000, "status", "polite"),
            ("error", 7000, "alert", "assertive"),
        ):
            with self.subTest(level=level):
                self.assertIn(f"toast-level-{level}", rendered)
                self.assertIn(f'data-bs-delay="{delay}"', rendered)
                self.assertIn(f'role="{role}"', rendered)
                self.assertIn(f'aria-live="{live}"', rendered)
        self.assertEqual(rendered.count("toast-level-success"), 2)
        self.assertNotIn("alert alert-", rendered)

    def test_container_is_bottom_right_and_toast_is_larger(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse("ads:toggle_favorite", args=[self.ad.pk]), follow=True)
        self.assertContains(resp, 'class="toast-container toast-container-bottom"')

        css = Path(finders.find("css/site.css")).read_text(encoding="utf-8")
        self.assertIn(".toast-container-bottom {", css)
        self.assertIn("bottom: 1.5rem;", css)
        self.assertIn("min-width: 22rem;", css)
        self.assertIn("padding: 1rem 1.25rem;", css)
        self.assertIn("font-size: 1.1rem;", css)
        for level in ("success", "info", "warning", "error"):
            self.assertIn(f".toast-level-{level} {{", css)

    def test_toast_script_reads_delay_from_element(self):
        js = Path(finders.find("js/toasts.js")).read_text(encoding="utf-8")
        self.assertIn("dataset.bsDelay", js)
        self.assertIn("getOrCreateInstance", js)


class EntityFormTests(TestCase):
    """Карточка формы общая для объявления и запроса (partials/entity_form.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="form_seller",
            email="form_seller@test.local",
            password="FormPass123!",
            first_name="Продавец",
        )
        cls.buyer = User.objects.create_user(
            username="form_buyer",
            email="form_buyer@test.local",
            password="FormPass123!",
            first_name="Покупатель",
        )

    def test_ad_form_groups_fields_into_fieldsets(self):
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("ads:add"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Данные о товаре")
        self.assertContains(resp, "Коммерческие условия и контакт")
        self.assertContains(resp, 'enctype="multipart/form-data"')
        self.assertContains(resp, f'href="{reverse("ads:my_ads")}"')

    def test_request_form_renders_flat_fields(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("buyrequests:add"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Данные о товаре")
        self.assertNotContains(resp, 'enctype="multipart/form-data"')
        self.assertNotContains(resp, 'type="file"')
        self.assertContains(resp, f'href="{reverse("buyrequests:my_requests")}"')


class TableEmptyRowTests(TestCase):
    """Общие пустые состояния: строка для таблиц и блок для карточных сеток."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="empty_admin", email="empty_admin@test.local", password="EmptyPass123!"
        )

    def test_empty_lists_use_shared_row(self):
        self.client.force_login(self.admin)
        cases = [
            (reverse("core:audit_log"), "Записей нет."),
            (reverse("accounts:banned_contacts"), "Заблокированных контактов нет."),
        ]
        for url, text in cases:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, text)
                self.assertContains(resp, 'class="text-center text-muted py-4"')

    def test_trade_lists_use_shared_empty_state(self):
        user = User.objects.create_user(
            username="empty_user", email="empty_user@test.local", password="EmptyPass123!"
        )
        self.client.force_login(user)
        for url in (reverse("ads:my_ads"), reverse("buyrequests:my_requests")):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertTemplateUsed(resp, "partials/empty_state.html")
                self.assertContains(resp, "По вашему запросу ничего не найдено")
                self.assertContains(resp, 'class="empty-state text-muted fs-5"')

    def test_match_list_uses_shared_empty_state(self):
        user = User.objects.create_user(
            username="empty_row_user", email="empty_row_user@test.local", password="EmptyPass123!"
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("matching:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Совпадений пока нет.")
        self.assertTemplateUsed(resp, "partials/empty_state.html")
        self.assertContains(resp, 'class="empty-state text-muted fs-5"')


class CardGridPartialTests(TestCase):
    """Избранное и модерация используют общую сетку карточек listing_card.html."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="card_admin", email="card_admin@test.local", password="CardPass123!"
        )
        cls.buyer = User.objects.create_user(
            username="card_buyer", email="card_buyer@test.local", password="CardPass123!"
        )
        cls.ad = make_ad(cls.buyer, status=AdStatus.MODERATION)

    def test_moderation_uses_card_grid(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/moderation_grid.html")
        self.assertTemplateUsed(resp, "partials/listing_card.html")
        self.assertContains(resp, "row row-cols-1 row-cols-sm-2 row-cols-lg-3 row-cols-xl-4 g-3")

    def test_favorites_use_card_grid_and_shared_empty_state(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(reverse("core:favorites"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "core/favorites.html")
        self.assertTemplateUsed(resp, "partials/card_page.html")
        self.assertTemplateUsed(resp, "partials/empty_state.html")
        self.assertContains(resp, "Здесь пока ничего нет")
        self.assertContains(resp, f'href="{reverse("ads:list")}"')

    def test_carded_pages_have_no_list_header(self):
        cases = (
            (self.buyer, reverse("core:favorites")),
            (self.buyer, f"{reverse('core:favorites')}?tab=ads"),
            (self.buyer, f"{reverse('core:favorites')}?tab=requests"),
            (self.buyer, reverse("core:archive")),
            (self.admin, reverse("ads:moderation")),
            (self.admin, reverse("buyrequests:moderation")),
        )
        for user, url in cases:
            with self.subTest(url=url):
                self.client.force_login(user)
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertTemplateUsed(resp, "partials/card_page.html")
                self.assertTemplateNotUsed(resp, "partials/entity_list.html")
                self.assertTemplateNotUsed(resp, "partials/filter_bar.html")
                self.assertTemplateNotUsed(resp, "partials/status_tabs.html")
                self.assertNotContains(resp, "data-filters-block")
                self.assertNotContains(resp, 'class="nav nav-pills mb-3"')
                self.assertNotContains(resp, "+ Добавить")


class FavoritesViewTests(TestCase):
    """Единый раздел избранного: вкладки, сортировка и старые адреса."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            username="favorites_owner",
            email="favorites_owner@test.local",
            password="FavoritesOwner123!",
        )
        cls.viewer = User.objects.create_user(
            username="favorites_viewer",
            email="favorites_viewer@test.local",
            password="FavoritesViewer123!",
        )
        cls.ad = make_ad(cls.owner, name="Яблоки в избранном")
        cls.buy_request = make_request(cls.owner, name="Груши в избранном")
        FavoriteAd.objects.create(user=cls.viewer, ad=cls.ad)
        FavoriteRequest.objects.create(user=cls.viewer, request=cls.buy_request)
        FavoriteAd.objects.filter(user=cls.viewer, ad=cls.ad).update(
            created_at=timezone.now() - timedelta(days=2)
        )

    def setUp(self):
        self.client.force_login(self.viewer)

    def test_default_tab_contains_both_kinds(self):
        resp = self.client.get(reverse("core:favorites"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "core/favorites.html")
        self.assertEqual(resp.context["tab"], "all")
        self.assertEqual(resp.context["counts"], {"all": 2, "ads": 1, "requests": 1})
        self.assertEqual([entry["kind"] for entry in resp.context["entries"]], ["request", "ad"])
        self.assertContains(resp, self.ad.product_name)
        self.assertContains(resp, self.buy_request.product_name)
        self.assertContains(resp, "Запрос")

    def test_tabs_filter_objects_and_unknown_tab_falls_back_to_all(self):
        cases = (
            ("ads", ["ad"]),
            ("requests", ["request"]),
            ("мусор", ["request", "ad"]),
        )
        for tab, expected in cases:
            with self.subTest(tab=tab):
                resp = self.client.get(reverse("core:favorites"), {"tab": tab})
                expected_tab = "all" if tab == "мусор" else tab
                self.assertEqual(resp.context["tab"], expected_tab)
                self.assertEqual([entry["kind"] for entry in resp.context["entries"]], expected)

    def test_all_tab_sorts_by_favorite_date_not_object_date(self):
        FavoriteRequest.objects.filter(user=self.viewer, request=self.buy_request).update(
            created_at=timezone.now() - timedelta(days=3)
        )
        resp = self.client.get(reverse("core:favorites"))
        self.assertEqual([entry["kind"] for entry in resp.context["entries"]], ["ad", "request"])

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        resp = self.client.get(reverse("core:favorites"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])
        self.assertIn(reverse("core:favorites"), resp["Location"])

    def test_tab_is_preserved_in_pagination(self):
        for index in range(11):
            ad = make_ad(self.owner, name=f"Дополнительное предложение {index}")
            FavoriteAd.objects.create(user=self.viewer, ad=ad)
        resp = self.client.get(reverse("core:favorites"), {"tab": "ads", "page_size": 10})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["is_paginated"])
        self.assertContains(resp, "tab=ads")
        self.assertContains(resp, 'name="tab" value="ads"')


class DetailPageLayoutTests(TestCase):
    """Каркас страницы объекта общий для объявления и запроса (partials/detail_page.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="detail_seller",
            email="detail_seller@test.local",
            password="DetailPass123!",
            first_name="Продавец",
        )
        cls.buyer = User.objects.create_user(
            username="detail_buyer",
            email="detail_buyer@test.local",
            password="DetailPass123!",
            first_name="Покупатель",
        )
        cls.ad = make_ad(cls.seller, name="Слива Волжская")
        cls.request = make_request(cls.buyer, name="Вишня Шпанка")

    def test_ad_detail_uses_shared_layout(self):
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/detail_page.html")
        self.assertContains(resp, "Слива Волжская")

    def test_request_detail_uses_shared_layout(self):
        resp = self.client.get(reverse("buyrequests:detail", args=[self.request.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/detail_page.html")
        self.assertContains(resp, "Вишня Шпанка")

    def test_request_detail_never_shows_photo(self):
        self.request.image = "requests/cherry.jpg"
        self.request.save(update_fields=["image"])
        resp = self.client.get(reverse("buyrequests:detail", args=[self.request.pk]))
        self.assertNotContains(resp, self.request.image.url)

    def test_detail_pages_use_shared_back_link(self):
        for url in (
            reverse("ads:detail", args=[self.ad.pk]),
            reverse("buyrequests:detail", args=[self.request.pk]),
        ):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertTemplateUsed(resp, "partials/back_link.html")
                self.assertContains(resp, "Назад к списку")


class EntityListLayoutTests(TestCase):
    """Каркас страницы-списка общий для объявлений и запросов (partials/entity_list.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="list_user",
            email="list_user@test.local",
            password="ListPass123!",
            first_name="Пользователь",
        )
        cls.viewer = User.objects.create_user(
            username="list_viewer",
            email="list_viewer@test.local",
            password="ListPass123!",
        )
        cls.ad = make_ad(cls.user, name="Яблоки Антоновка")
        cls.ad.image = "ads/apples.jpg"
        cls.ad.save(update_fields=["image"])
        cls.buy_request = make_request(cls.user, name="Груши Лесная")

    def test_ad_list_uses_shared_layout(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/entity_list.html")
        self.assertTemplateUsed(resp, "partials/card_page.html")
        self.assertContains(resp, "Предложения продавцов")

    def test_request_list_uses_shared_layout(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/entity_list.html")
        self.assertTemplateUsed(resp, "partials/card_page.html")
        self.assertContains(resp, "Запросы покупателей")

    def test_main_lists_keep_navigation_and_filters(self):
        self.client.force_login(self.user)
        for url, label in (
            (reverse("ads:list"), "Все предложения"),
            (reverse("buyrequests:list"), "Все запросы"),
        ):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertContains(resp, 'class="nav nav-pills mb-3"')
                self.assertContains(resp, label)
                self.assertContains(resp, "data-filters-block")
                self.assertContains(resp, "+ Добавить")

    def test_my_lists_show_status_tabs(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:my_ads"))
        self.assertTemplateUsed(resp, "partials/status_tabs.html")
        self.assertContains(resp, "На модерации")
        resp = self.client.get(reverse("buyrequests:my_requests"))
        self.assertTemplateUsed(resp, "partials/status_tabs.html")
        self.assertContains(resp, "На модерации")

    def test_ad_card_has_photo_and_detail_link(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:list"))
        self.assertTemplateUsed(resp, "partials/listing_card.html")
        self.assertContains(
            resp,
            'class="row row-cols-1 row-cols-sm-2 row-cols-lg-3 row-cols-xl-4 g-3"',
        )
        self.assertContains(resp, f'href="{reverse("ads:detail", args=[self.ad.pk])}"')
        self.assertContains(resp, self.ad.image.url)
        self.assertContains(resp, "stretched-link")

    def test_ad_card_has_badge(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, "listing-card-badge-ad")
        self.assertContains(resp, "Предложение")

    def test_request_card_has_no_photo_block(self):
        self.buy_request.image = "requests/pears.jpg"
        self.buy_request.save(update_fields=["image"])
        self.client.force_login(self.user)
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertTemplateUsed(resp, "partials/listing_card.html")
        self.assertNotContains(resp, self.buy_request.image.url)
        self.assertNotContains(resp, "listing-card-media")
        self.assertContains(resp, "listing-card-badge-request")
        self.assertContains(resp, "Запрос")

    def test_long_request_name_is_wrapped(self):
        name = "А" * 200
        make_request(self.user, name=name)
        self.client.force_login(self.user)
        resp = self.client.get(reverse("buyrequests:list"))
        self.assertContains(resp, name)
        self.assertContains(resp, "listing-card-title")
        css = Path(finders.find("css/site.css")).read_text(encoding="utf-8")
        self.assertIn("overflow-wrap: anywhere", css)
        self.assertIn("word-break: break-word", css)

    def test_card_shows_price_name_volume_contact_date_and_payment(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, "80 руб.")
        self.assertContains(resp, "Яблоки Антоновка")
        self.assertContains(resp, "— 500 кг")
        self.assertContains(resp, "+375000000000")
        self.assertContains(resp, date_format(self.ad.created_at, "d.m.Y"))
        self.assertContains(resp, "Наличные")

    def test_card_favorite_is_post_form_to_toggle(self):
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, 'aria-label="В избранное"')
        self.assertContains(resp, f'action="{reverse("ads:toggle_favorite", args=[self.ad.pk])}"')
        self.assertContains(resp, "card-favorite")
        self.assertContains(resp, "fav-icon-off")


class TablePageLayoutTests(TestCase):
    """Каркас страницы со списком-таблицей общий для админских и пользовательских списков."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="table_admin", email="table_admin@test.local", password="TablePass123!"
        )
        cls.user = User.objects.create_user(
            username="table_user",
            email="table_user@test.local",
            password="TablePass123!",
            first_name="Пользователь",
        )

    def test_match_list_uses_card_layout(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("matching:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/card_page.html")
        self.assertTemplateNotUsed(resp, "partials/table_page.html")
        self.assertContains(resp, "Мои совпадения")

    def test_user_list_uses_shared_layout(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_list"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/table_page.html")
        self.assertTemplateUsed(resp, "partials/filter_card.html")

    def test_banned_contacts_uses_shared_layout(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:banned_contacts"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/table_page.html")

    def test_audit_log_uses_shared_layout(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:audit_log"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/table_page.html")
        self.assertTemplateUsed(resp, "partials/filter_card.html")


class ModalPartialsTests(TestCase):
    """Крестик и кнопка «Отмена» в модалках выводятся общими партиалами."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="modal_admin", email="modal_admin@test.local", password="ModalPass123!"
        )
        cls.seller = User.objects.create_user(
            username="modal_seller",
            email="modal_seller@test.local",
            password="ModalPass123!",
            first_name="Продавец",
        )
        cls.ad = make_ad(cls.seller, name="Яблоки Антоновка")
        cls.pending_ad = make_ad(cls.seller, name="Груши Лесная", status=AdStatus.MODERATION)

    def test_auth_modal_uses_shared_close(self):
        resp = self.client.get(reverse("accounts:login"))
        self.assertTemplateUsed(resp, "partials/modal_close.html")

    def test_detail_modals_use_shared_chrome(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/modal_close.html")
        self.assertTemplateUsed(resp, "partials/modal_cancel.html")
        self.assertTemplateUsed(resp, "partials/modal_header.html")
        self.assertTemplateUsed(resp, "partials/modal_reason.html")
        self.assertTemplateUsed(resp, "partials/modal_footer.html")
        self.assertTemplateUsed(resp, "partials/modal.html")
        self.assertContains(resp, 'class="btn btn-danger">Удалить</button>')

    def test_moderation_modal_uses_shared_reason_field(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:moderation"))
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/modal_header.html")
        self.assertTemplateUsed(resp, "partials/modal_reason.html")
        self.assertTemplateUsed(resp, "partials/modal.html")


class ModalDragResizeAssetTests(TestCase):
    """Перемещение/растягивание модалок подключается внешним скриптом (CSP)."""

    def test_base_includes_modal_drag_resize_script(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, "js/modal-drag-resize.js")
        self.assertIsNotNone(finders.find("js/modal-drag-resize.js"))

    def test_base_includes_modal_body_mount_script(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, "js/modal-body-mount.js")
        self.assertIsNotNone(finders.find("js/modal-body-mount.js"))

    def test_base_includes_textarea_resize_script(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, "js/textarea-resize.js")
        self.assertIsNotNone(finders.find("js/textarea-resize.js"))

    def test_logout_modal_is_excluded_from_drag_and_resize(self):
        drag_js = Path(finders.find("js/modal-drag-resize.js")).read_text(encoding="utf-8")
        resize_js = Path(finders.find("js/textarea-resize.js")).read_text(encoding="utf-8")
        self.assertIn("data-modal-static", drag_js)
        self.assertIn("data-modal-static", resize_js)


class LogoutConfirmationTests(TestCase):
    """Выход из аккаунта только после подтверждения в модальном окне."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="logout_user",
            email="logout_user@test.local",
            password="LogoutPass123!",
            first_name="Пользователь",
        )
        self.client.force_login(self.user)

    def test_logged_in_base_has_confirmation_modal(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, 'id="logoutModal"')
        self.assertContains(resp, "Вы точно хотите выйти из аккаунта?")
        self.assertContains(resp, 'class="btn btn-danger">Да</button>')
        self.assertContains(resp, 'class="btn btn-dark" data-bs-dismiss="modal">Нет</button>')
        self.assertContains(resp, 'data-bs-target="#logoutModal"')
        self.assertContains(resp, "data-modal-static")
        self.assertContains(resp, f'action="{reverse("accounts:logout")}"')

    def test_guest_does_not_have_confirmation_modal(self):
        self.client.logout()
        resp = self.client.get(reverse("core:home"))
        self.assertNotContains(resp, "logoutModal")
        self.assertNotContains(resp, "Вы точно хотите выйти из аккаунта?")

    def test_post_logout_still_works(self):
        resp = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(resp, reverse("core:home"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_get_logout_is_not_allowed(self):
        resp = self.client.get(reverse("accounts:logout"))
        self.assertEqual(resp.status_code, 405)


class FormSubmitGuardAssetTests(TestCase):
    """Защита от двойной отправки — внешний скрипт и атрибуты на формах."""

    def test_base_includes_form_submit_guard_script(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, "js/form-submit-guard.js")
        self.assertIsNotNone(finders.find("js/form-submit-guard.js"))

    def test_modal_form_has_single_submit_attribute(self):
        html = render_to_string(
            "partials/modal.html",
            {
                "modal_id_prefix": "test",
                "modal_id_key": 1,
                "action": "/somewhere/",
                "title": "Тест",
                "body_template": "partials/modal_reason.html",
            },
        )
        self.assertIn("data-single-submit", html)

    def test_confirm_page_form_has_single_submit_attribute(self):
        resp = self.client.get(reverse("core:home"))
        self.assertEqual(resp.status_code, 200)
        html = (
            Path(__file__).resolve().parent.parent / "templates" / "partials" / "confirm_page.html"
        )
        self.assertIn("data-single-submit", html.read_text(encoding="utf-8"))


class AdminModalPlacementTests(TestCase):
    """Модалки администратора выводятся вне карточек и строк таблиц."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            username="modal_owner", email="modal_owner@test.local", password="ModalOwner123!"
        )
        cls.admin = User.objects.create_user(
            username="modal_admin",
            email="modal_admin@test.local",
            password="ModalAdmin123!",
            role=User.Role.ADMIN,
        )
        cls.ad = make_ad(cls.owner)
        cls.buy_request = make_request(cls.owner)
        cls.moderated_ad = make_ad(
            cls.owner, name="Яблоки на модерации", status=AdStatus.MODERATION
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_admin_delete_modal_is_not_inside_listing_card(self):
        cases = (
            (reverse("ads:list"), f"adminDeleteModal{self.ad.pk}"),
            (reverse("buyrequests:list"), f"adminDeleteModal{self.buy_request.pk}"),
        )
        for url, modal_id in cases:
            with self.subTest(url=url):
                resp = self.client.get(url)
                parser = ModalAncestorParser(modal_id)
                parser.feed(resp.content.decode())
                self.assertTrue(parser.found)
                ancestors = [name for _, classes in parser.ancestors for name in classes]
                self.assertNotIn("listing-card", ancestors)

    def test_moderation_reject_modal_is_not_inside_listing_card(self):
        resp = self.client.get(reverse("ads:moderation"))
        parser = ModalAncestorParser(f"rejectModal{self.moderated_ad.pk}")
        parser.feed(resp.content.decode())
        self.assertTrue(parser.found)
        ancestors = [name for _, classes in parser.ancestors for name in classes]
        self.assertNotIn("listing-card", ancestors)


class FilterCardTests(TestCase):
    """Общая карточка GET-фильтра для админских списков (partials/filter_card.html)."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="filter_admin", email="filter_admin@test.local", password="FilterPass123!"
        )

    def test_user_list_filter_card(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_list"), {"q": "abc", "status": "blocked"})
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/filter_card.html")
        self.assertContains(resp, 'id="id_q"')
        self.assertContains(resp, 'id="id_status"')
        self.assertContains(resp, 'value="abc"')
        self.assertContains(resp, 'value="blocked" selected')

    def test_audit_log_filter_card(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:audit_log"), {"actor": "someone"})
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/filter_card.html")
        self.assertContains(resp, 'id="id_actor"')
        self.assertContains(resp, 'value="someone"')

    def test_filter_card_header_is_compact(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_list"))
        self.assertContains(resp, 'class="card-body py-2"')
        self.assertContains(resp, 'class="d-flex justify-content-between align-items-center"')
        self.assertContains(resp, "filters-title")


class CollapsibleFiltersTests(TestCase):
    """Блок фильтров сворачивается, но при активном фильтре остаётся раскрытым."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="collapse_trader",
            email="collapse_trader@test.local",
            password="CollapsePass123!",
            first_name="Продавец",
        )
        cls.admin = User.objects.create_superuser(
            username="collapse_admin",
            email="collapse_admin@test.local",
            password="CollapsePass123!",
        )
        make_ad(cls.trader, name="Яблоки сорт Фуджи")

    def setUp(self):
        self.client.force_login(self.trader)

    def test_filter_bar_is_collapsed_by_default(self):
        resp = self.client.get(reverse("ads:list"))
        self.assertContains(resp, 'data-bs-toggle="collapse"')
        self.assertContains(resp, 'aria-expanded="false"')
        self.assertContains(resp, 'aria-controls="filterBarBody"')
        self.assertContains(resp, 'class="collapse"')
        self.assertContains(resp, "Развернуть")
        self.assertNotContains(resp, 'data-filters-lock-expanded="1"')
        self.assertContains(resp, "js/filters.js")

    def test_filter_bar_is_expanded_when_filter_is_active(self):
        resp = self.client.get(reverse("ads:list"), {"product": "Яблоки"})
        self.assertContains(resp, 'data-filters-lock-expanded="1"')
        self.assertContains(resp, 'class="collapse show"')
        self.assertContains(resp, 'aria-expanded="true"')
        self.assertContains(resp, "Свернуть")

    def test_filter_bar_is_expanded_when_form_has_errors(self):
        resp = self.client.get(reverse("ads:list"), {"price_from": "не-цена"})
        self.assertContains(resp, 'data-filters-lock-expanded="1"')
        self.assertContains(resp, 'class="collapse show"')
        self.assertContains(resp, 'aria-expanded="true"')

    def test_filter_card_is_collapsed_and_expands_when_active(self):
        self.client.force_login(self.admin)
        plain = self.client.get(reverse("accounts:user_list"))
        self.assertContains(plain, 'aria-controls="filterCardBody"')
        self.assertContains(plain, 'class="collapse"')
        self.assertContains(plain, 'aria-expanded="false"')
        self.assertContains(plain, "js/filters.js")
        self.assertNotContains(plain, 'data-filters-lock-expanded="1"')

        active = self.client.get(reverse("accounts:user_list"), {"q": "abc"})
        self.assertContains(active, 'data-filters-lock-expanded="1"')
        self.assertContains(active, 'class="collapse show"')
        self.assertContains(active, 'aria-expanded="true"')

    def test_filters_script_exists_in_static(self):
        self.assertIsNotNone(finders.find("js/filters.js"))

    def test_filters_script_does_not_remember_state(self):
        path = finders.find("js/filters.js")
        with open(path, encoding="utf-8") as script:
            source = script.read()
        self.assertNotIn("localStorage", source)


class FoundCountAndHomeTests(TestCase):
    """Счётчики убраны с главной, «Найдено: N» показывается только с фильтром."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="found_trader",
            email="found_trader@test.local",
            password="FoundPass123!",
            first_name="Продавец",
        )
        make_ad(cls.trader, name="Яблоки сорт Фуджи")
        make_request(cls.trader, name="Яблоки оптом")

    def setUp(self):
        self.client.force_login(self.trader)

    def test_home_has_no_counter_row(self):
        resp = self.client.get(reverse("core:home"))
        self.assertNotContains(resp, "Предложений активных")
        self.assertNotContains(resp, "Запросов активных")

    def test_lists_without_filter_have_no_found_count(self):
        for url in (reverse("ads:list"), reverse("buyrequests:list")):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertNotContains(resp, "Найдено:")

    def test_filter_with_zero_results_hides_found_count(self):
        for url in (reverse("ads:list"), reverse("buyrequests:list")):
            with self.subTest(url=url):
                resp = self.client.get(url, {"product": "НесуществующийТовар"})
                self.assertEqual(resp.status_code, 200)
                self.assertNotContains(resp, "Найдено:")
                self.assertContains(resp, "По вашему запросу ничего не найдено")

    def test_ad_list_with_filter_shows_found_count(self):
        resp = self.client.get(reverse("ads:list"), {"product": "Яблоки"})
        self.assertContains(resp, "Найдено: <strong>1</strong>")

    def test_request_list_with_filter_shows_found_count(self):
        resp = self.client.get(reverse("buyrequests:list"), {"payment_method": "cash"})
        self.assertContains(resp, "Найдено: <strong>1</strong>")


class CreateButtonsVisibilityTests(TestCase):
    """Кнопки «Добавить» видны всем участникам торговли и не видны админам."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="create_trader",
            email="create_trader@test.local",
            password="CreatePass123!",
            first_name="Продавец",
        )
        cls.nameless = User.objects.create_user(
            username="create_nameless",
            email="create_nameless@test.local",
            password="CreatePass123!",
        )
        cls.admin = User.objects.create_user(
            username="create_admin",
            email="create_admin@test.local",
            password="CreatePass123!",
        )
        cls.admin.role = User.Role.ADMIN
        cls.admin.save(update_fields=["role"])
        cls.superuser = User.objects.create_superuser(
            username="create_root",
            email="create_root@test.local",
            password="CreatePass123!",
        )

    def test_trader_sees_create_buttons_on_home_and_lists(self):
        self.client.force_login(self.trader)
        pages = [
            (reverse("core:home"), "+ Добавить предложение", "+ Добавить запрос"),
            (reverse("ads:list"), "+ Добавить предложение", None),
            (reverse("ads:my_ads"), "+ Добавить предложение", None),
            (reverse("buyrequests:list"), "+ Добавить запрос", None),
            (reverse("buyrequests:my_requests"), "+ Добавить запрос", None),
        ]
        for url, first, second in pages:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertContains(resp, first)
                if second is not None:
                    self.assertContains(resp, second)

    def test_trader_sees_create_links_in_header_menu(self):
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, f'href="{reverse("ads:add")}"')
        self.assertContains(resp, f'href="{reverse("buyrequests:add")}"')

    def test_superuser_sees_create_buttons_on_home_lists_and_profile(self):
        self.client.force_login(self.superuser)
        ads_url = reverse("ads:add")
        requests_url = reverse("buyrequests:add")

        home = self.client.get(reverse("core:home"))
        self.assertContains(home, "+ Добавить предложение")
        self.assertContains(home, "+ Добавить запрос")
        self.assertContains(home, f'href="{ads_url}"')
        self.assertContains(home, f'href="{requests_url}"')

        ads_page = self.client.get(reverse("ads:list"))
        self.assertContains(ads_page, "+ Добавить предложение")
        self.assertContains(ads_page, f'href="{ads_url}"')
        self.assertNotContains(ads_page, requests_url)

        requests_page = self.client.get(reverse("buyrequests:list"))
        self.assertContains(requests_page, "+ Добавить запрос")
        self.assertContains(requests_page, f'href="{requests_url}"')
        self.assertNotContains(requests_page, ads_url)

    def test_guest_sees_login_links_with_next(self):
        resp = self.client.get(reverse("core:home"))
        login_url = reverse("accounts:login")
        self.assertContains(resp, f'href="{login_url}?next={reverse("ads:add")}"')
        self.assertContains(resp, f'href="{login_url}?next={reverse("buyrequests:add")}"')
        self.assertContains(resp, "+ Добавить предложение")
        self.assertContains(resp, "+ Добавить запрос")

    def test_admin_has_no_create_buttons(self):
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse("core:home")), "Добавить предложение")
        self.assertNotContains(self.client.get(reverse("ads:list")), "Добавить предложение")
        self.assertNotContains(self.client.get(reverse("buyrequests:list")), "Добавить запрос")
        self.assertEqual(self.client.get(reverse("ads:add")).status_code, 403)

    def test_nameless_user_is_redirected_to_settings_with_message(self):
        self.client.force_login(self.nameless)
        resp = self.client.get(reverse("ads:add"))
        self.assertRedirects(resp, reverse("accounts:settings"))
        followed = self.client.get(reverse("ads:add"), follow=True)
        self.assertContains(followed, "Чтобы разместить объявление")
        self.assertContains(followed, "сначала укажите ваше имя в настройках профиля")

    def test_nameless_user_request_message_mentions_request(self):
        self.client.force_login(self.nameless)
        followed = self.client.get(reverse("buyrequests:add"), follow=True)
        self.assertContains(followed, "Чтобы разместить запрос")


class FavoritesMenuTerminologyTests(TestCase):
    """В меню один пункт «Избранное», ведущий на единый раздел."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="favorites_trader",
            email="favorites_trader@test.local",
            password="FavoritesPass123!",
            first_name="Продавец",
        )

    def setUp(self):
        self.client.force_login(self.trader)

    def test_menu_has_one_favorites_item(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, f'href="{reverse("core:favorites")}"', count=1)
        self.assertContains(resp, "Избранное</a>")
        self.assertNotContains(resp, "Избранное (предложения)")
        self.assertNotContains(resp, "Избранное (запросы)")

    def test_unified_page_title_and_tabs(self):
        resp = self.client.get(reverse("core:favorites"))
        self.assertContains(resp, "Избранное")
        for label in ("Все", "Предложения", "Запросы"):
            self.assertContains(resp, label)
        self.assertContains(resp, "nav nav-tabs mb-4")


class PromptOneInterfaceTests(TestCase):
    """Правки интерфейса из первого промта: поиск, пустота, меню, архив."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="ui_trader",
            email="ui_trader@test.local",
            password="UiPass123!",
            first_name="Продавец",
        )

    def test_search_type_radios_are_stacked(self):
        resp = self.client.get(reverse("core:home"))
        self.assertNotContains(resp, "form-check-inline")
        self.assertContains(resp, '<div class="form-check">', count=2)
        self.assertContains(resp, 'value="ads" id="typeAds" checked')
        self.assertContains(resp, 'value="requests" id="typeRequests"')

    def test_home_search_form_fits_one_row_on_large_screens(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, 'class="row g-3 align-items-start"')
        for field_class in (
            "col-12 col-md-6 col-lg-3",
            "col-12 col-md-6 col-lg-2",
            "col-12 col-md-6 col-lg-1",
        ):
            self.assertContains(resp, field_class)
        self.assertContains(resp, "search-type-field")
        self.assertContains(resp, '<label class="form-label invisible">&nbsp;</label>')
        self.assertContains(resp, 'class="btn btn-dark w-100 search-submit"')
        for name in ("product", "search_type", "price_from", "price_to", "payment_method"):
            self.assertContains(resp, f'name="{name}"')

    def test_empty_state_partial_is_centered(self):
        html = render_to_string("partials/empty_state.html")
        self.assertIn('class="empty-state text-muted fs-5"', html)
        self.assertIn("По вашему запросу ничего не найдено", html)

    def test_profile_menu_has_no_add_items(self):
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("core:archive"))
        self.assertNotContains(resp, "+ Добавить предложение")
        self.assertNotContains(resp, "+ Добавить запрос")
        self.assertContains(resp, "Мои предложения")

    def test_archive_has_help_badge_with_css_tooltip(self):
        self.client.force_login(self.trader)
        resp = self.client.get(reverse("core:archive"))
        self.assertContains(resp, 'class="help-badge" tabindex="0" role="img"')
        self.assertContains(resp, 'class="help-tooltip" role="tooltip"')
        self.assertContains(resp, "В архиве их не видят другие пользователи")


class GuestCatalogAccessTests(TestCase):
    """Гость видит только публичные каталоги и не видит контакты."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="guest_seller",
            email="guest_seller@test.local",
            password="GuestPass123!",
            first_name="Продавец",
        )
        cls.ad = make_ad(cls.seller, name="Яблоки для гостя")
        cls.request = make_request(cls.seller, name="Груши для гостя")

    def test_public_lists_are_open_and_contain_only_public_records(self):
        ad_statuses = [AdStatus.MODERATION, AdStatus.REJECTED, AdStatus.ARCHIVED]
        request_statuses = [
            RequestStatus.MODERATION,
            RequestStatus.REJECTED,
            RequestStatus.ARCHIVED,
        ]
        for status in ad_statuses:
            make_ad(self.seller, name=f"Скрытое объявление {status}", status=status)
        for status in request_statuses:
            make_request(self.seller, name=f"Скрытый запрос {status}", status=status)

        ads_page = self.client.get(reverse("ads:list"))
        self.assertEqual(ads_page.status_code, 200)
        self.assertContains(ads_page, "Яблоки для гостя")
        for status in ad_statuses:
            self.assertNotContains(ads_page, f"Скрытое объявление {status}")
        self.assertNotContains(ads_page, self.ad.contact)
        self.assertContains(ads_page, "Контакт виден после входа")

        requests_page = self.client.get(reverse("buyrequests:list"))
        self.assertEqual(requests_page.status_code, 200)
        self.assertContains(requests_page, "Груши для гостя")
        for status in request_statuses:
            self.assertNotContains(requests_page, f"Скрытый запрос {status}")
        self.assertNotContains(requests_page, self.request.contact)
        self.assertContains(requests_page, "Контакт виден после входа")

    def test_guest_can_search_and_change_page_size(self):
        for url, name in (
            (reverse("ads:list"), "Яблоки для гостя"),
            (reverse("buyrequests:list"), "Груши для гостя"),
        ):
            with self.subTest(url=url):
                found = self.client.get(url, {"product": name})
                self.assertEqual(found.status_code, 200)
                self.assertContains(found, name)
                paged = self.client.get(url, {"page_size": 50, "page": 1})
                self.assertEqual(paged.status_code, 200)
                self.assertEqual(paged.context["page_size"], 50)

    def test_my_lists_require_login_with_next(self):
        for url in (reverse("ads:my_ads"), reverse("buyrequests:my_requests")):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 302)
                self.assertIn(reverse("accounts:login"), resp["Location"])
                self.assertIn("next=", resp["Location"])
        resp = self.client.get(reverse("ads:list"), {"mine": "1"})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("next=", resp["Location"])

    def test_home_search_redirect_works_for_guest(self):
        resp = self.client.get(
            reverse("core:home"),
            {"q_submit": "1", "search_type": "requests", "product": "Груши"},
        )
        self.assertRedirects(
            resp, f"{reverse('buyrequests:list')}?product=%D0%93%D1%80%D1%83%D1%88%D0%B8"
        )

    def test_public_profile_is_open_and_hides_private_data(self):
        resp = self.client.get(reverse("accounts:public_profile", args=[self.seller.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, self.seller.username)
        self.assertNotContains(resp, self.seller.email)
        self.assertNotContains(resp, "Оставить отзыв")

    @override_settings(ANON_CATALOG_RATE_LIMIT="1/m")
    def test_guest_catalog_rate_limit_is_configurable(self):
        cache.clear()
        self.addCleanup(cache.clear)
        url = reverse("ads:list")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 403)


class MyListTabMemoryTests(TestCase):
    """Вкладка «Мои…» запоминается в сессии и сбрасывается при выходе."""

    @classmethod
    def setUpTestData(cls):
        cls.trader = User.objects.create_user(
            username="memory_trader",
            email="memory_trader@test.local",
            password="MemoryPass123!",
            first_name="Продавец",
        )

    def setUp(self):
        self.client.force_login(self.trader)

    def test_visited_my_page_is_saved_and_used_in_menu(self):
        path = f"{reverse('ads:my_ads')}?mine=1&status=archived"
        self.client.get(path)
        self.assertEqual(self.client.session["last_my_list:ads"], path)
        home = self.client.get(reverse("core:home"))
        self.assertContains(home, escape(path))
        self.assertContains(home, f'href="{escape(path)}"')

        requests_path = f"{reverse('buyrequests:my_requests')}?status=moderation"
        self.client.get(requests_path)
        home = self.client.get(reverse("core:home"))
        self.assertContains(home, f'href="{escape(requests_path)}"')

    def test_logout_clears_saved_paths(self):
        self.client.get(f"{reverse('ads:my_ads')}?mine=1&status=archived")
        self.client.post(reverse("accounts:logout"))
        self.assertNotIn("last_my_list:ads", self.client.session)
        self.assertNotIn("last_my_list:requests", self.client.session)

    def test_forged_and_foreign_paths_are_ignored(self):
        for saved in (
            "https://evil.example/ads/my/?mine=1",
            reverse("buyrequests:my_requests"),
            reverse("ads:list"),
            "/ads/my/../../admin/",
        ):
            with self.subTest(saved=saved):
                session = self.client.session
                session["last_my_list:ads"] = saved
                session.save()
                resp = self.client.get(reverse("core:home"))
                self.assertNotContains(resp, "evil.example")
                self.assertContains(resp, f'href="{reverse("ads:my_ads")}"')

    def test_list_page_mine_param_is_saved_too(self):
        path = f"{reverse('ads:list')}?mine=1&status=archived&page=1"
        self.client.get(path)
        self.assertEqual(self.client.session["last_my_list:ads"], path)


class ProductSearchSqlTests(SimpleTestCase):
    """Поиск строит выражение SQL, независимое от collation колонки."""

    def test_query_lowercases_and_replaces_yo(self):
        from core.search import product_search

        sql = str(product_search(Ad.objects.all(), "арбузы").query)
        self.assertIn("LOWER", sql.upper())
        self.assertIn("REPLACE", sql.upper())


class RuffExceptStyleTests(SimpleTestCase):
    """Форматтер не должен убирать скобки в except нескольких исключений."""

    def test_target_version_is_py313(self):
        config = (Path(settings.BASE_DIR) / "ruff.toml").read_text(encoding="utf-8")
        self.assertIn('target-version = "py313"', config)
        self.assertNotIn('target-version = "py314"', config)

    def test_no_unparenthesized_except_clauses(self):
        pattern = re.compile(r"^\s*except\s+[A-Za-z_][A-Za-z0-9_.]*\s*,", re.MULTILINE)
        skipped = {".venv", "venv", "htmlcov", "migrations"}
        for path in Path(settings.BASE_DIR).rglob("*.py"):
            if any(part in skipped for part in path.parts):
                continue
            with self.subTest(path=path):
                self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")))


class StaticAssetTests(SimpleTestCase):
    """Локальные Bootstrap и MIME-типы: стили не зависят от реестра Windows и CDN."""

    def test_mime_types_are_explicit(self):
        self.assertEqual(mimetypes.guess_type("x.css")[0], "text/css")
        self.assertEqual(mimetypes.guess_type("x.js")[0], "application/javascript")
        self.assertEqual(mimetypes.guess_type("x.svg")[0], "image/svg+xml")

    def test_static_response_has_css_content_type(self):
        resp = serve_static(
            RequestFactory().get("/static/css/site.css"), "css/site.css", insecure=True
        )
        self.assertEqual(resp["Content-Type"], "text/css")

    def test_vendor_files_exist_with_expected_mime(self):
        cases = (
            ("css/site.css", "text/css"),
            ("vendor/bootstrap/bootstrap.min.css", "text/css"),
            ("vendor/bootstrap/bootstrap.bundle.min.js", "application/javascript"),
            ("vendor/bootstrap-icons/bootstrap-icons.min.css", "text/css"),
        )
        for relative_path, expected_type in cases:
            with self.subTest(path=relative_path):
                path = finders.find(relative_path)
                self.assertIsNotNone(path)
                self.assertEqual(mimetypes.guess_type(path)[0], expected_type)

    def test_pages_use_local_assets_instead_of_cdn(self):
        resp = self.client.get(reverse("core:home"))
        self.assertNotContains(resp, "cdn.jsdelivr.net")
        self.assertContains(resp, "vendor/bootstrap/bootstrap.min.css")
        self.assertContains(resp, "vendor/bootstrap/bootstrap.bundle.min.js")
        info_card = render_to_string("partials/info_card.html")
        self.assertNotIn("cdn.jsdelivr.net", info_card)
        self.assertIn("vendor/bootstrap-icons/bootstrap-icons.min.css", info_card)

    def test_new_styles_are_external_and_have_expected_rules(self):
        css = Path(finders.find("css/site.css")).read_text(encoding="utf-8")
        self.assertIn(".toast-container", css)
        self.assertIn(".favorite-toast", css)
        self.assertIn(".filters-title", css)
        self.assertNotIn("transform: translateY(-2px)", css)

    def test_pagination_script_restores_server_value_on_pageshow(self):
        js = Path(finders.find("js/pagination.js")).read_text(encoding="utf-8")
        self.assertIn("pageshow", js)
        self.assertIn("option[selected]", js)
        self.assertIn("addEventListener('change'", js)


class ArchiveTransitionTests(TestCase):
    """Возврат из архива: одобренные записи публикуются, остальные — на модерацию."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="archive_owner",
            email="archive_owner@test.local",
            password="ArchiveOwner123!",
        )
        self.admin = User.objects.create_user(
            username="archive_admin",
            email="archive_admin@test.local",
            password="ArchiveAdmin123!",
            role=User.Role.ADMIN,
        )
        cache.clear()
        self.addCleanup(cache.clear)

    def test_approved_ad_is_republished(self):
        obj = make_ad(self.owner, status=AdStatus.ARCHIVED)
        Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.AD_APPROVED,
            text="Одобрено",
            ad=obj,
        )
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("ads:archive", args=[obj.pk]))
        self.assertRedirects(resp, reverse("ads:my_ads"))
        obj.refresh_from_db()
        self.assertEqual(obj.status, AdStatus.PUBLISHED)
        messages = list(resp.wsgi_request._messages)
        self.assertIn("возвращено из архива", str(messages[-1]))

    def test_approved_request_is_reactivated(self):
        obj = make_request(self.owner, status=RequestStatus.ARCHIVED)
        Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.REQUEST_APPROVED,
            text="Одобрено",
            buy_request=obj,
        )
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("buyrequests:archive", args=[obj.pk]))
        self.assertRedirects(resp, reverse("buyrequests:my_requests"))
        obj.refresh_from_db()
        self.assertEqual(obj.status, RequestStatus.ACTIVE)
        messages = list(resp.wsgi_request._messages)
        self.assertIn("возвращён из архива", str(messages[-1]))

    def test_match_history_counts_as_approval(self):
        obj = make_ad(self.owner, status=AdStatus.ARCHIVED)
        partner = make_request(self.admin)
        Match.objects.create(ad=obj, request=partner)
        self.assertTrue(obj.was_approved())

    def test_never_approved_ad_goes_to_moderation_and_notifies_admin(self):
        obj = make_ad(self.owner, status=AdStatus.ARCHIVED)
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("ads:archive", args=[obj.pk]), follow=True)
        self.assertEqual(resp.status_code, 200)
        obj.refresh_from_db()
        self.assertEqual(obj.status, AdStatus.MODERATION)
        self.assertTrue(
            Notification.objects.filter(
                notif_type=NotificationType.NEW_AD_PENDING, ad=obj, user=self.admin
            ).exists()
        )
        self.assertContains(resp, "отправлено на повторную модерацию")

    def test_never_approved_request_goes_to_moderation_and_notifies_admin(self):
        obj = make_request(self.owner, status=RequestStatus.ARCHIVED)
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("buyrequests:archive", args=[obj.pk]), follow=True)
        self.assertEqual(resp.status_code, 200)
        obj.refresh_from_db()
        self.assertEqual(obj.status, RequestStatus.MODERATION)
        self.assertTrue(
            Notification.objects.filter(
                notif_type=NotificationType.NEW_REQUEST_PENDING,
                buy_request=obj,
                user=self.admin,
            ).exists()
        )
        self.assertContains(resp, "отправлен на повторную модерацию")

    def test_double_archive_toggle_for_request(self):
        obj = make_request(self.owner)
        Notification.objects.create(
            user=self.admin,
            notif_type=NotificationType.REQUEST_APPROVED,
            text="Одобрено",
            buy_request=obj,
        )
        url = reverse("buyrequests:archive", args=[obj.pk])
        self.client.force_login(self.owner)
        self.client.post(url)
        obj.refresh_from_db()
        self.assertEqual(obj.status, RequestStatus.ARCHIVED)
        self.client.post(url)
        obj.refresh_from_db()
        self.assertEqual(obj.status, RequestStatus.ACTIVE)


class ArchiveModerationGuardTests(TestCase):
    """Архивировать можно только после решения администратора."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="guard_owner",
            email="guard_owner@test.local",
            password="GuardOwner123!",
        )
        self.client.force_login(self.owner)

    def test_moderation_status_cannot_be_archived(self):
        ad = make_ad(self.owner, status=AdStatus.MODERATION)
        obj = make_request(self.owner, status=RequestStatus.MODERATION)
        for url, model, pk in (
            (reverse("ads:archive", args=[ad.pk]), Ad, ad.pk),
            (reverse("buyrequests:archive", args=[obj.pk]), BuyRequest, obj.pk),
        ):
            with self.subTest(url=url):
                resp = self.client.post(url, follow=True)
                self.assertEqual(model.objects.get(pk=pk).status, "moderation")
                self.assertContains(resp, "Архивировать можно только после решения администратора")

    def test_published_rejected_and_active_can_be_archived(self):
        cases = (
            (make_ad(self.owner, status=AdStatus.PUBLISHED), Ad, "ads:archive", AdStatus.ARCHIVED),
            (make_ad(self.owner, status=AdStatus.REJECTED), Ad, "ads:archive", AdStatus.ARCHIVED),
            (
                make_request(self.owner, status=RequestStatus.ACTIVE),
                BuyRequest,
                "buyrequests:archive",
                RequestStatus.ARCHIVED,
            ),
            (
                make_request(self.owner, status=RequestStatus.REJECTED),
                BuyRequest,
                "buyrequests:archive",
                RequestStatus.ARCHIVED,
            ),
        )
        for obj, model, url_name, expected in cases:
            with self.subTest(url_name=url_name, status=obj.status):
                self.client.post(reverse(url_name, args=[obj.pk]))
                self.assertEqual(model.objects.get(pk=obj.pk).status, expected)

    def test_archive_button_is_hidden_for_moderated_listing(self):
        moderated = make_ad(self.owner, name="На модерации", status=AdStatus.MODERATION)
        published = make_ad(self.owner, name="Опубликовано", status=AdStatus.PUBLISHED)
        url = reverse("ads:my_ads")
        resp = self.client.get(url, {"status": "moderation"})
        self.assertContains(resp, moderated.product_name)
        self.assertNotContains(resp, "Архивировать</button>")
        resp = self.client.get(url, {"status": "published"})
        self.assertContains(resp, published.product_name)
        self.assertContains(resp, "Архивировать</button>")


class ComplaintConstraintTests(TestCase):
    """Повторные жалобы разрешены на уровне модели и миграции."""

    def test_model_has_no_unique_complaint_constraint(self):
        from core.models import Complaint

        names = {constraint.name for constraint in Complaint._meta.constraints}
        self.assertNotIn("unique_user_object_complaint", names)

    def test_migration_removes_constraint(self):
        path = (
            Path(__file__).resolve().parent
            / "migrations"
            / "0005_remove_complaint_unique_user_object.py"
        )
        self.assertTrue(path.exists())
        self.assertIn("RemoveConstraint", path.read_text(encoding="utf-8"))


class NotFoundPageTests(TestCase):
    """Своя страница «не найдено» работает и при DEBUG=True."""

    def test_missing_ad_uses_custom_page(self):
        resp = self.client.get(reverse("ads:detail", args=[999999]))
        self.assertEqual(resp.status_code, 404)
        self.assertTemplateUsed(resp, "core/object_not_found.html")
        self.assertContains(resp, "Такого объявления не существует", status_code=404)

    def test_missing_request_uses_custom_page(self):
        resp = self.client.get(reverse("buyrequests:detail", args=[999999]))
        self.assertEqual(resp.status_code, 404)
        self.assertContains(resp, "Такого запроса не существует", status_code=404)

    @override_settings(DEBUG=False)
    def test_unknown_url_uses_common_404_template(self):
        resp = self.client.get("/net-takogo-adresa/")
        self.assertEqual(resp.status_code, 404)
        self.assertTemplateUsed(resp, "404.html")
        self.assertContains(resp, "Страница не найдена", status_code=404)

    def test_error_templates_exist(self):
        templates = Path(__file__).resolve().parent.parent / "templates"
        for name in ("404.html", "403.html", "500.html", "core/object_not_found.html"):
            with self.subTest(name=name):
                self.assertTrue((templates / name).exists())


class DeployChecksTests(SimpleTestCase):
    """Ошибки и предупреждения конфигурации не ломают импорт settings."""

    def _ids(self, **overrides):
        from core.checks import deploy_check

        with override_settings(**overrides):
            return {issue.id for issue in deploy_check(None)}

    def test_console_email_outside_debug_is_error(self):
        ids = self._ids(
            DEBUG=False,
            EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend",
        )
        self.assertIn("core.E001", ids)

    def test_console_email_in_debug_is_allowed(self):
        ids = self._ids(
            DEBUG=True,
            EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend",
        )
        self.assertNotIn("core.E001", ids)

    def test_turnstile_without_secret_is_error(self):
        ids = self._ids(TURNSTILE_ENABLED=True, TURNSTILE_SECRET_KEY="")
        self.assertIn("core.E002", ids)

    def test_root_db_user_warns(self):
        ids = self._ids(DATABASES={"default": {"USER": "root", "PASSWORD": "secret"}})
        self.assertIn("core.W001", ids)

    def test_empty_db_password_warns(self):
        ids = self._ids(DATABASES={"default": {"USER": "deploy", "PASSWORD": ""}})
        self.assertIn("core.W002", ids)

    def test_registered_as_deployment_check(self):
        from django.core.checks.registry import registry

        from core.checks import deploy_check

        self.assertIn(deploy_check, registry.deployment_checks)
