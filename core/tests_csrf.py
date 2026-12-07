"""Тесты Промта 2: причина 403, CSRF-страница и кэш POST-страниц."""

import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django_ratelimit.exceptions import Ratelimited

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from config.settings import LOCAL_CSRF_ORIGINS, csrf_trusted_origins
from core.views import csrf_failure, permission_denied_view

HOST = "localhost"
TOKEN_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class CsrfPostActionTests(TestCase):
    """POST-действия проходят с токеном и дают понятную 403 без него."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="csrf_admin", email="csrf_admin@test.local", password="CsrfPass123!"
        )
        cls.user = User.objects.create_user(
            username="csrf_user", email="csrf_user@test.local", password="CsrfPass123!"
        )
        cls.seller = User.objects.create_user(
            username="csrf_seller", email="csrf_seller@test.local", password="CsrfPass123!"
        )
        cls.target = User.objects.create_user(
            username="csrf_target", email="csrf_target@test.local", password="CsrfPass123!"
        )

    def _ad(self, status=AdStatus.PUBLISHED, seller=None):
        return Ad.objects.create(
            seller=seller or self.seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=80,
            payment_method="cash",
            contact="+375000000000",
            status=status,
        )

    def _request(self, status=RequestStatus.ACTIVE, buyer=None):
        return BuyRequest.objects.create(
            buyer=buyer or self.seller,
            product_name="Груши",
            volume=100,
            unit="kg",
            price_min=70,
            price_max=90,
            payment_method="cash",
            contact="+375000000001",
            status=status,
        )

    def _actions(self):
        """Каждое действие получает свежий объект, чтобы subTest не влиял на другие."""
        return {
            "одобрение объявления": lambda: (
                self.admin,
                reverse("ads:moderate_approve", args=[self._ad(AdStatus.MODERATION).pk]),
                {},
            ),
            "одобрение запроса": lambda: (
                self.admin,
                reverse(
                    "buyrequests:moderate_approve",
                    args=[self._request(RequestStatus.MODERATION).pk],
                ),
                {},
            ),
            "избранное объявления": lambda: (
                self.user,
                reverse("ads:toggle_favorite", args=[self._ad().pk]),
                {},
            ),
            "избранное запроса": lambda: (
                self.user,
                reverse("buyrequests:toggle_favorite", args=[self._request().pk]),
                {},
            ),
            "удаление объявления": lambda: (
                self.user,
                reverse("ads:delete", args=[self._ad(seller=self.user).pk]),
                {},
            ),
            "архив запроса": lambda: (
                self.user,
                reverse("buyrequests:archive", args=[self._request(buyer=self.user).pk]),
                {},
            ),
            "жалоба": lambda: (
                self.user,
                reverse("ads:complain", args=[self._ad().pk]),
                {"reason": "Спам"},
            ),
            "отзыв": lambda: (
                self.user,
                reverse("deals:profile_review_create", args=[self.target.pk]),
                {"rating": "5", "comment": "Хорошо"},
            ),
            "выход": lambda: (self.user, reverse("accounts:logout"), {}),
        }

    def _client(self, user):
        client = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
        client.force_login(user)
        return client

    def _token(self, client):
        html = client.get(reverse("core:home")).content.decode("utf-8")
        match = TOKEN_RE.search(html)
        self.assertIsNotNone(match, "На странице нет токена CSRF")
        return match.group(1)

    def test_post_with_token_succeeds(self):
        for name, factory in self._actions().items():
            with self.subTest(action=name):
                user, url, data = factory()
                client = self._client(user)
                response = client.post(url, {"csrfmiddlewaretoken": self._token(client), **data})
                self.assertIn(response.status_code, (200, 302), response.content[:500])

    def test_post_without_token_shows_friendly_403(self):
        for name, factory in self._actions().items():
            with self.subTest(action=name):
                user, url, _data = factory()
                response = self._client(user).post(url, {})
                self.assertEqual(response.status_code, 403)
                self.assertTemplateUsed(response, "403_csrf.html")
                html = response.content.decode("utf-8")
                self.assertIn("Обновите страницу и повторите действие", html)
                self.assertNotIn("CSRF verification failed", html)

    def test_null_origin_is_rejected_outside_debug(self):
        user, url, _data = self._actions()["избранное объявления"]()
        with override_settings(DEBUG=False):
            client = self._client(user)
            response = client.post(
                url,
                {"csrfmiddlewaretoken": self._token(client)},
                HTTP_ORIGIN="null",
            )
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, "403_csrf.html")

    def test_null_origin_is_ignored_in_local_debug(self):
        user, url, _data = self._actions()["избранное объявления"]()
        with override_settings(DEBUG=True):
            client = self._client(user)
            response = client.post(
                url,
                {"csrfmiddlewaretoken": self._token(client)},
                HTTP_ORIGIN="null",
            )
        self.assertEqual(response.status_code, 302)


class CsrfTemplateScanTests(TestCase):
    """Все POST-формы шаблонов содержат csrf_token."""

    def _template_files(self):
        root = Path(settings.BASE_DIR) / "templates"
        files = list(root.rglob("*.html"))
        for app_dir in Path(settings.BASE_DIR).iterdir():
            templates = app_dir / "templates"
            if app_dir.is_dir() and templates.is_dir():
                files.extend(templates.rglob("*.html"))
        return files

    def test_every_post_form_has_csrf_token(self):
        missing = []
        for path in self._template_files():
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"<form\b[^>]*>", text, re.I):
                if not re.search(r"method=[\"']post", match.group(0), re.I):
                    continue
                end = text.find("</form>", match.end())
                body = text[match.start() : end if end != -1 else len(text)]
                if "csrf_token" not in body:
                    missing.append(str(path.relative_to(settings.BASE_DIR)))
        self.assertEqual(missing, [], "Формы без csrf_token")


class CsrfSettingsTests(TestCase):
    def test_failure_view_is_custom(self):
        self.assertEqual(settings.CSRF_FAILURE_VIEW, "core.views.csrf_failure")

    def test_local_origins_are_trusted_only_in_debug(self):
        self.assertIn("http://127.0.0.1:8000", LOCAL_CSRF_ORIGINS)
        self.assertIn("http://localhost:8000", LOCAL_CSRF_ORIGINS)
        self.assertEqual(csrf_trusted_origins(False, False, []), [])
        debug_origins = csrf_trusted_origins(True, False, [])
        self.assertTrue(set(LOCAL_CSRF_ORIGINS).issubset(debug_origins))
        self.assertEqual(
            csrf_trusted_origins(True, True, ["https://example.com"]),
            ["https://example.com", *LOCAL_CSRF_ORIGINS],
        )

    def test_js_does_not_disable_hidden_fields(self):
        js_dir = Path(settings.BASE_DIR) / "static" / "js"
        for path in js_dir.glob("*.js"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertNotIn('input[type="hidden"]', text)
                self.assertNotIn("input[type='hidden']", text)
        guard = (js_dir / "form-submit-guard.js").read_text(encoding="utf-8")
        self.assertIn('button[type="submit"]', guard)
        self.assertNotIn("disabled = true", guard)


class ForbiddenPageTests(TestCase):
    def setUp(self):
        self.request = RequestFactory().get("/ads/1/complain/")
        self.request.user = AnonymousUser()
        self.request.session = {}

    def test_ratelimited_page_explains_reason_and_logs(self):
        with self.assertLogs("security", level="WARNING") as logs:
            response = permission_denied_view(self.request, Ratelimited())
        self.assertEqual(response.status_code, 403)
        html = response.content.decode("utf-8")
        self.assertIn("Слишком много запросов", html)
        self.assertNotIn("У вас нет прав", html)
        self.assertIn("403: /ads/1/complain/, причина: Слишком много запросов", logs.output[0])

    def test_permission_page_differs_from_ratelimit(self):
        response = permission_denied_view(self.request, PermissionDenied())
        self.assertEqual(response.status_code, 403)
        html = response.content.decode("utf-8")
        self.assertIn("Доступ запрещён", html)
        self.assertNotIn("Слишком много запросов", html)

    def test_csrf_failure_logs_reason_and_uses_safe_referer(self):
        request = RequestFactory().get("/ads/130/favorite/", HTTP_REFERER="https://evil.example/")
        request.user = AnonymousUser()
        request.session = {}
        with self.assertLogs("security", level="WARNING") as logs:
            response = csrf_failure(request, reason="Origin checking failed - null")
        self.assertEqual(response.status_code, 403)
        html = response.content.decode("utf-8")
        self.assertIn("Обновите страницу и повторите действие", html)
        self.assertNotIn("evil.example", html)
        self.assertIn("Origin checking failed - null", logs.output[0])


class NoStoreHeaderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="cache_admin", email="cache_admin@test.local", password="CachePass123!"
        )
        cls.user = User.objects.create_user(
            username="cache_user", email="cache_user@test.local", password="CachePass123!"
        )

    def _assert_no_store(self, url):
        response = self.client.get(url)
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))

    def test_pages_with_post_forms_are_not_cached(self):
        self.client.force_login(self.user)
        for name in (
            "ads:list",
            "ads:my_ads",
            "buyrequests:my_requests",
            "core:favorites",
            "core:archive",
        ):
            with self.subTest(url=name):
                self._assert_no_store(reverse(name))
        self.client.force_login(self.admin)
        with self.subTest(url="ads:moderation"):
            self._assert_no_store(reverse("ads:moderation"))
