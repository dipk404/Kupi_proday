import json
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from urllib.error import URLError

from django.conf import settings
from django.contrib.auth.tokens import (
    PasswordResetTokenGenerator,
    default_token_generator,
)
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.core.signing import Signer, b62_encode
from django.db import IntegrityError
from django.template.loader import render_to_string
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core.models import AuditLog

from . import captcha
from . import forms as accounts_forms
from .models import BannedContact, User, UserSession
from .permissions import can_manage_user


def _form_errors(response):
    """Ошибки формы для сообщения assert: у редиректа context пуст."""
    return response.context["form"].errors if response.context else ""


def _sanitized(html):
    """Убрать CSRF-токены, чтобы сравнивать ответы «байт в байт»."""
    return re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", html.decode("utf-8"))


def _neutralized(html, *values):
    """Ответ без CSRF-токенов; единственное допустимое отличие — сам
    введённый email/логин, который страница эхо-показывает пользователю."""
    result = _sanitized(html)
    for value in values:
        result = result.replace(value, "ECHO_PLACEHOLDER")
    return result


def _extract_confirm_url(message):
    match = re.search(r"(http://\S+confirm-contact/\S+)", message.body)
    assert match, "В письме не найдена ссылка подтверждения email"
    return match.group(1).strip()


class RegistrationSecurityTests(TestCase):
    """Регистрация не раскрывает существующие email/телефоны."""

    def setUp(self):
        self.alice = User.objects.create_user(
            username="alice",
            email="alice@test.local",
            password="AlicePass123!",
            phone="+375290000001",
            email_confirmed=True,
        )
        self.register_url = reverse("accounts:register")
        self.base_payload = {
            "password1": "S3cretPassw0rd!",
            "password2": "S3cretPassw0rd!",
        }

    def _post(self, username, email, phone):
        data = dict(self.base_payload)
        data.update({"username": username, "email": email, "phone": phone})
        return self.client.post(self.register_url, data)

    def tearDown(self):
        # Регистрация и Axes используют кэш — чистим между тестами,
        # чтобы ratelimit/блокировки не «перетекали».
        cache.clear()
        super().tearDown()

    def test_existing_email_response_equals_fresh_response(self):
        existing_after = self._post("first", "alice@test.local", "+375290000002")
        fresh_after = self._post("second", "brand-new@test.local", "+375290000003")
        self.assertEqual(existing_after.status_code, 200)
        self.assertEqual(fresh_after.status_code, 200)
        self.assertEqual(
            _neutralized(existing_after.content, "alice@test.local"),
            _neutralized(fresh_after.content, "brand-new@test.local"),
        )

    def test_existing_email_notifies_owner(self):
        self._post("first", "alice@test.local", "+375290000002")
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "Попытка регистрации — Купи-Продай")
        self.assertEqual(msg.to, ["alice@test.local"])
        self.assertIn("Войти в аккаунт", msg.alternatives[0][0])

    def test_existing_phone_response_equals_fresh_response(self):
        duplicate_phone = self._post("first", "another@test.local", "+375290000001")
        self.assertEqual(duplicate_phone.status_code, 200)
        # Ответ идентичен свежей регистрации (кроме эхо email), писем
        # посторонним нет, аккаунт не создаётся.
        fresh = self._post("second", "brand-new@test.local", "+375290000003")
        self.assertEqual(
            _neutralized(duplicate_phone.content, "another@test.local"),
            _neutralized(fresh.content, "brand-new@test.local"),
        )
        self.assertFalse(User.objects.filter(email="another@test.local").exists())

    def test_existing_email_sends_no_extra_letters(self):
        self._post("first", "alice@test.local", "+375290000002")
        # Письмо только владельцу уже существующего аккаунта.
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["alice@test.local"])

    def test_phone_banned_is_rejected(self):
        BannedContact.objects.create(phone="+375290000009")
        resp = self._post("first", "new@test.local", "+375290000009")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Регистрация с этим номером телефона")

    def test_new_email_creates_unconfirmed_inactive_user(self):
        self._post("first", "new@test.local", "+375290000003")
        user = User.objects.get(email="new@test.local")
        self.assertFalse(user.is_active)
        self.assertFalse(user.email_confirmed)


class BannedContactNormalizationTests(TestCase):
    """Чёрный список сравнивает нормализованные email и телефоны."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def _register(self, username, email, phone):
        cache.clear()
        return self.client.post(
            reverse("accounts:register"),
            {
                "username": username,
                "email": email,
                "phone": phone,
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
        )

    def test_phone_spellings_are_blocked(self):
        BannedContact.objects.create(phone="80291112233", reason="Тест")
        for index, raw in enumerate(("375291112233", "+375291112233", "80291112233")):
            with self.subTest(raw=raw):
                resp = self._register(f"phone_spell_{index}", f"new{index}@test.local", raw)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "Регистрация с этим номером телефона")
        self.assertFalse(User.objects.filter(username__startswith="phone_spell_").exists())

    def test_email_tag_and_case_are_blocked(self):
        BannedContact.objects.create(email="victim+old@example.com", reason="Тест")
        for index, raw in enumerate(("victim+spam@example.com", "Victim@Example.com")):
            with self.subTest(raw=raw):
                resp = self._register(f"email_spell_{index}", raw, "+375290000004")
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "Регистрация с этим email")
        self.assertFalse(User.objects.filter(username__startswith="email_spell_").exists())

    def test_unrelated_email_passes(self):
        resp = self._register("fresh_user", "fresh@example.com", "+375290000005")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(User.objects.filter(email="fresh@example.com").exists())

    def test_user_phone_is_canonical_after_save(self):
        user = User.objects.create_user(
            username="canonical_phone",
            email="canonical@test.local",
            password="CanonicalPass123!",
            phone="80291112233",
        )
        user.refresh_from_db()
        self.assertEqual(user.phone, "+375291112233")

    def test_migration_backfills_legacy_rows(self):
        from importlib import import_module

        from django.apps import apps

        module = import_module("accounts.migrations.0016_bannedcontact_email_normalized_and_more")
        # bulk_create не вызывает save(): как раз такие строки и остались
        # до миграции.
        BannedContact.objects.bulk_create(
            [BannedContact(email="Victim+tag@Example.com", phone="80291112233")]
        )
        module.backfill_normalized(apps, None)
        legacy = BannedContact.objects.get(email="Victim+tag@Example.com")
        self.assertEqual(legacy.email_normalized, "victim@example.com")
        self.assertEqual(legacy.phone_normalized, "+375291112233")


class LoginSecurityTests(TestCase):
    """Логин: единый ответ, запрет для заблокированных и неподтверждённых."""

    def setUp(self):
        self.alice = User.objects.create_user(
            username="alice",
            email="alice@test.local",
            password="AlicePass123!",
            email_confirmed=True,
        )
        self.login_url = reverse("accounts:login")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_unknown_email_and_bad_password_give_same_response(self):
        resp_known = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "wrongpass",
            },
        )
        resp_unknown = self.client.post(
            self.login_url,
            {
                "username": "nobody@test.local",
                "password": "wrongpass",
            },
        )
        self.assertEqual(resp_known.status_code, 200)
        self.assertEqual(resp_unknown.status_code, 200)
        self.assertEqual(
            _neutralized(resp_known.content, "alice@test.local"),
            _neutralized(resp_unknown.content, "nobody@test.local"),
        )

    def test_blocked_user_cannot_login(self):
        self.alice.is_blocked = True
        self.alice.save(update_fields=["is_blocked"])
        resp = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "AlicePass123!",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_unconfirmed_user_cannot_login(self):
        self.alice.is_active = False
        self.alice.email_confirmed = False
        self.alice.save(update_fields=["is_active", "email_confirmed"])
        resp = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "AlicePass123!",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)


class ConfirmEmailTests(TestCase):
    """Подтверждение регистрации размечает email_confirmed."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@test.local",
            password="AlicePass123!",
        )
        self.user.is_active = False
        self.user.email_confirmed = False
        self.user.save(update_fields=["is_active", "email_confirmed"])

    def test_confirm_email_activates_and_marks_confirmed(self):
        uidb64 = urlsafe_base64_encode(force_bytes(self.user.pk))
        from django.contrib.auth.tokens import default_token_generator

        token = default_token_generator.make_token(self.user)
        resp = self.client.get(
            reverse("accounts:confirm_email", kwargs={"uidb64": uidb64, "token": token})
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("accounts:login"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertTrue(self.user.email_confirmed)

    def test_confirm_email_shows_login_message_and_no_referrer(self):
        uidb64 = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        url = reverse("accounts:confirm_email", kwargs={"uidb64": uidb64, "token": token})
        resp = self.client.get(url)
        self.assertEqual(resp["Referrer-Policy"], "no-referrer")
        page = self.client.get(resp["Location"])
        self.assertContains(page, "E-mail подтверждён. Войдите в систему")
        self.assertNotIn("_auth_user_id", self.client.session)


class ContactChangeTests(TestCase):
    """Смена контактов: пароль для email/телефона, email — по ссылке."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@old.local",
            password="AlicePass123!",
            first_name="Алиса",
            phone="+375290000001",
            email_confirmed=True,
        )

    def _post_settings(self, **overrides):
        data = {
            "first_name": "Алиса",
            "email": "alice@old.local",
            "phone": "+375290000001",
            "password": "AlicePass123!",
        }
        data.update(overrides)
        return self.client.post(reverse("accounts:settings"), data)

    def test_email_change_requires_current_password(self):
        self.client.force_login(self.user)
        resp = self._post_settings(
            email="alice@new.local",
            password="wrongpassword",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Для смены email или телефона введите текущий пароль")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@old.local")
        self.assertIsNone(self.user.pending_email)

    def test_email_change_confirms_via_link(self):
        self.client.force_login(self.user)
        resp = self._post_settings(email="alice@new.local")
        self.assertRedirects(resp, reverse("accounts:settings"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@old.local")
        self.assertEqual(self.user.pending_email, "alice@new.local")

        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.to, ["alice@new.local"])
        url = _extract_confirm_url(msg)

        resp = self.client.get(url)
        self.assertRedirects(resp, reverse("accounts:settings"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@new.local")
        self.assertEqual(self.user.pending_email, "")
        # Уведомление на старый адрес.
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ["alice@old.local"])

    def test_confirm_contact_change_invalid_payload(self):
        payload = urlsafe_base64_encode(force_bytes("not-a-valid-token"))
        resp = self.client.get(
            reverse("accounts:confirm_contact_change", kwargs={"payload": payload})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Ссылка недействительна или устарела")

    def test_confirm_contact_change_expired(self):
        self.user.pending_email = "alice@new.local"
        self.user.save(update_fields=["pending_email"])
        raw = f"{self.user.pk}|alice@new.local"
        # Истёкший, но корректно подписанный токен: метка времени = 0.
        old_signed = Signer().sign(f"{raw}:{b62_encode(0)}")
        payload = urlsafe_base64_encode(force_bytes(old_signed))
        resp = self.client.get(
            reverse("accounts:confirm_contact_change", kwargs={"payload": payload})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Ссылка недействительна или устарела")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@old.local")

    def test_confirm_contact_change_requires_same_logged_in_user(self):
        self.client.force_login(self.user)
        self._post_settings(email="alice@new.local")
        url = _extract_confirm_url(mail.outbox[0])

        self.client.logout()
        resp = self.client.get(url, follow=True)
        self.assertContains(resp, "Ссылка недействительна или устарела")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@old.local")
        self.assertEqual(self.user.pending_email, "alice@new.local")

        other = User.objects.create_user(
            username="other_contact", email="other_contact@test.local", password="OtherPass123!"
        )
        self.client.force_login(other)
        resp = self.client.get(url, follow=True)
        self.assertContains(resp, "Ссылка недействительна или устарела")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@old.local")

    def test_phone_change_requires_password(self):
        self.client.force_login(self.user)
        resp = self._post_settings(phone="+375290000002", password="wrongpassword")
        self.assertContains(resp, "Для смены email или телефона введите текущий пароль")
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, "+375290000001")
        self.assertIsNone(self.user.pending_phone)

    def test_phone_change_set_pending_and_applies_later(self):
        self.client.force_login(self.user)
        resp = self._post_settings(phone="+375290000002")
        self.assertRedirects(resp, reverse("accounts:settings"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, "+375290000001")
        self.assertEqual(self.user.pending_phone, "+375290000002")
        self.assertIsNotNone(self.user.pending_change_requested_at)

        # Через 4 дня middleware применяет телефон.
        self.user.pending_change_requested_at = timezone.now() - timedelta(days=4)
        self.user.save(update_fields=["pending_change_requested_at"])
        self.client.get(reverse("core:home"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, "+375290000002")
        self.assertEqual(self.user.pending_phone, "")

    def test_resave_profile_does_not_reset_pending(self):
        self.client.force_login(self.user)
        self._post_settings(email="alice@new.local")
        self.user.refresh_from_db()
        self.assertEqual(self.user.pending_email, "alice@new.local")

        # Повторное сохранение без изменений контактов.
        self._post_settings()
        self.user.refresh_from_db()
        self.assertEqual(self.user.pending_email, "alice@new.local")

    @mock.patch("accounts.views._send_email_change_confirmation", side_effect=RuntimeError("почта"))
    def test_failed_email_letter_keeps_pending_phone_and_timestamp(self, _send):
        self.client.force_login(self.user)
        resp = self._post_settings(email="alice@new.local", phone="+375290000002")
        self.assertEqual(resp.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.pending_email, "")
        self.assertEqual(self.user.pending_phone, "+375290000002")
        self.assertIsNotNone(self.user.pending_change_requested_at)


class PendingContactMiddlewareTests(TestCase):
    """Email не применяется автоматически, телефон — применяется."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@old.local",
            password="AlicePass123!",
            phone="+375290000001",
            email_confirmed=True,
        )

    def test_pending_email_never_applies_automatically(self):
        self.user.pending_email = "alice@new.local"
        self.user.pending_change_requested_at = timezone.now() - timedelta(days=5)
        self.user.save(update_fields=["pending_email", "pending_change_requested_at"])
        self.client.force_login(self.user)
        self.client.get(reverse("core:home"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@old.local")
        self.assertEqual(self.user.pending_email, "alice@new.local")

    def test_pending_phone_applies_after_delay(self):
        self.user.pending_phone = "+375290000002"
        self.user.pending_change_requested_at = timezone.now() - timedelta(days=5)
        self.user.save(update_fields=["pending_phone", "pending_change_requested_at"])
        self.client.force_login(self.user)
        self.client.get(reverse("core:home"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, "+375290000002")
        self.assertEqual(self.user.pending_phone, "")


class UserBlockIsBlockedTests(TestCase):
    """Блокировка переключает is_blocked, не трогая is_active."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.target = User.objects.create_user(
            username="target",
            email="target@test.local",
            password="TargetPass123!",
            email_confirmed=True,
        )

    def test_block_toggles_is_blocked_only(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("accounts:user_block", args=[self.target.pk]))
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_blocked)
        self.assertTrue(self.target.is_active)

        self.client.post(reverse("accounts:user_block", args=[self.target.pk]))
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_blocked)

    def test_blocked_user_redirected_by_middleware(self):
        self.target.is_blocked = True
        self.target.save(update_fields=["is_blocked"])
        self.client.force_login(self.target)
        resp = self.client.get(reverse("ads:list"))
        self.assertRedirects(resp, reverse("core:home"))


class PublicProfileAccessTests(TestCase):
    """Профиль неактивного пользователя не виден, email не раскрывается."""

    def setUp(self):
        self.alice = User.objects.create_user(
            username="alice",
            email="alice@test.local",
            password="AlicePass123!",
            first_name="Алиса",
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@test.local", password="BobPass123!"
        )
        self.bob.is_active = False
        self.bob.save(update_fields=["is_active"])
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )

    def test_anonymous_cannot_view_inactive_profile(self):
        resp = self.client.get(reverse("accounts:public_profile", args=[self.bob.pk]))
        self.assertEqual(resp.status_code, 404)

    def test_regular_user_cannot_view_inactive_profile(self):
        self.client.force_login(self.alice)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.bob.pk]))
        self.assertEqual(resp.status_code, 404)

    def test_admin_can_view_inactive_profile(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.bob.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_email_is_not_displayed(self):
        resp = self.client.get(reverse("accounts:public_profile", args=[self.alice.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "alice@test.local")
        self.assertContains(resp, "@alice")


class PromoteAdminViewTests(TestCase):
    """Смена прав администратора — только POST и только суперпользователь."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper", email="helper@test.local", password="HelperPass123!"
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])

        self.target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )

    def test_get_promote_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("accounts:user_promote", args=[self.target.pk]))
        self.assertEqual(resp.status_code, 405)
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, User.Role.USER)

    def test_get_promote_anonymous_returns_405(self):
        resp = self.client.get(reverse("accounts:user_promote", args=[self.target.pk]))
        self.assertEqual(resp.status_code, 405)
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, User.Role.USER)

    def test_ordinary_admin_cannot_promote(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("accounts:user_promote", args=[self.target.pk]))
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, User.Role.USER)

    def test_superuser_can_promote_and_demote(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("accounts:user_promote", args=[self.target.pk]))
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, User.Role.ADMIN)

        resp = self.client.post(reverse("accounts:user_promote", args=[self.target.pk]))
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, User.Role.USER)


class QuickUnbanViewTests(TestCase):
    """Разбан с профиля — только POST, состояние не меняется по GET."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )
        self.target.banned_until = timezone.now() + timedelta(days=2)
        self.target.save(update_fields=["banned_until"])

    def test_get_quick_unban_returns_405(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_quick_unban", args=[self.target.pk]))
        self.assertEqual(resp.status_code, 405)
        self.target.refresh_from_db()
        self.assertIsNotNone(self.target.banned_until)

    def test_post_quick_unban_removes_ban(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("accounts:user_quick_unban", args=[self.target.pk]))
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.target.refresh_from_db()
        self.assertIsNone(self.target.banned_until)


class UserBanViewTests(TestCase):
    """user_ban_view: GET рендерит форму, POST банит, дублирующий код удалён."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )

    def test_get_ban_renders_form(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_ban", args=[self.target.pk]))
        self.assertEqual(resp.status_code, 200)

    def test_post_ban_applies_ban(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("accounts:user_ban", args=[self.target.pk]), {"days": 3})
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_currently_banned)

    def test_ordinary_user_has_no_access(self):
        casual = User.objects.create_user(
            username="casual", email="casual@test.local", password="CasualPass123!"
        )
        self.client.force_login(casual)
        resp = self.client.get(reverse("accounts:user_ban", args=[self.target.pk]))
        self.assertRedirects(resp, reverse("core:home"))

    def test_invalid_ban_durations_are_rejected_without_exception(self):
        self.client.force_login(self.admin)
        url = reverse("accounts:user_ban", args=[self.target.pk])
        for value in ("0", "-5", "abc", "36501", "999999999999", "x" * 20):
            with self.subTest(days=value):
                resp = self.client.post(url, {"days": value}, follow=True)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "Срок блокировки: от 1 до 36500 дней.")
                self.target.refresh_from_db()
                self.assertIsNone(self.target.banned_until)

    def test_min_and_max_ban_durations_are_accepted(self):
        self.client.force_login(self.admin)
        url = reverse("accounts:user_ban", args=[self.target.pk])
        for days in (1, 36500):
            with self.subTest(days=days):
                resp = self.client.post(url, {"days": str(days)})
                self.assertRedirects(resp, reverse("accounts:user_list"))
                self.target.refresh_from_db()
                self.assertTrue(self.target.is_currently_banned)


class UserPhoneUniqueTests(TestCase):
    """Телефон уникален только у заполненных аккаунтов; пустой хранится как NULL."""

    def test_duplicate_phone_rejected_by_database(self):
        User.objects.create_user(
            username="first",
            email="first@test.local",
            password="FirstPass123!",
            phone="+375290000101",
        )
        with self.assertRaises(IntegrityError):
            User.objects.create_user(
                username="second",
                email="second@test.local",
                password="SecondPass123!",
                phone="+375290000101",
            )

    def test_empty_phone_stored_as_null_and_repeatable(self):
        u1 = User.objects.create_user(
            username="first",
            email="first@test.local",
            password="FirstPass123!",
            phone="",
        )
        u2 = User.objects.create_user(
            username="second",
            email="second@test.local",
            password="SecondPass123!",
        )
        u1.refresh_from_db()
        self.assertIsNone(u1.phone)
        self.assertIsNone(u2.phone)

    def test_save_normalizes_blank_phone_to_null(self):
        user = User.objects.create_user(
            username="user", email="user@test.local", password="UserPass123!"
        )
        user.phone = ""
        user.save(update_fields=["phone"])
        user.refresh_from_db()
        self.assertIsNone(user.phone)


class TokenLifetimeTests(TestCase):
    """Срок действия токена подтверждения email и ссылки сброса пароля — 1 сутки.

    Обе ссылки используют django.contrib.auth.tokens.PasswordResetTokenGenerator,
    поэтому срок задаётся одной настройкой PASSWORD_RESET_TIMEOUT.
    """

    ONE_DAY_SECONDS = 86400

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", email="alice@test.local", password="AlicePass123!"
        )
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _token_issued_ago(self, seconds):
        """Токен, будто выпущенный `seconds` секунд назад."""
        generator = default_token_generator
        issued = generator._num_seconds(generator._now()) - seconds
        return generator._make_token_with_timestamp(self.user, issued, generator.secret)

    def test_setting_is_one_day(self):
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, self.ONE_DAY_SECONDS)

    def test_confirm_email_and_password_reset_share_generator(self):
        # Подтверждение email использует тот же генератор токенов, что и сброс пароля.
        self.assertIsInstance(default_token_generator, PasswordResetTokenGenerator)

    def test_token_valid_within_one_day(self):
        token = self._token_issued_ago(self.ONE_DAY_SECONDS - 60)
        self.assertTrue(default_token_generator.check_token(self.user, token))

    def test_token_expires_after_one_day(self):
        token = self._token_issued_ago(self.ONE_DAY_SECONDS + 60)
        self.assertFalse(default_token_generator.check_token(self.user, token))

    def test_registration_letter_promises_one_day(self):
        expected = "1 сутки (24 часа)"
        self.client.post(
            reverse("accounts:register"),
            {
                "username": "newbie",
                "email": "newbie@test.local",
                "phone": "+375290000123",
                "password1": "S3cretPassw0rd!",
                "password2": "S3cretPassw0rd!",
            },
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(expected, mail.outbox[0].body)

    def test_check_email_page_promises_one_day(self):
        # Страница «проверьте почту» рендерится и при регистрации нового email,
        # и при попытке занять уже существующий (ответ одинаковый).
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "username": "second",
                "email": "alice@test.local",
                "phone": "+375290000124",
                "password1": "S3cretPassw0rd!",
                "password2": "S3cretPassw0rd!",
            },
        )
        self.assertContains(resp, "1 сутки (24 часа)")

    def test_password_reset_letter_promises_one_day(self):
        self.client.post(reverse("accounts:password_reset"), {"email": self.user.email})
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertIn("1 сутки (24 часа)", message.body)
        self.assertIn("1 сутки (24 часа)", message.alternatives[0][0])


class UserListViewTests(TestCase):
    """
    Список пользователей: пагинация, поиск, фильтры и неприкосновенность
    суперпользователя для обычного администратора.
    """

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.other_superuser = User.objects.create_superuser(
            username="root2", email="root2@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper", email="helper@test.local", password="HelperPass123!"
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])

        self.blocked = User.objects.create_user(
            username="blocked",
            email="blocked@test.local",
            password="BlockedPass123!",
            is_blocked=True,
        )
        self.banned = User.objects.create_user(
            username="banned",
            email="banned@test.local",
            password="BannedPass123!",
            phone="+375291112233",
            banned_until=timezone.now() + timedelta(days=3),
        )
        self.plain = User.objects.create_user(
            username="plain",
            email="plain@test.local",
            password="PlainPass123!",
            phone="+375294445566",
        )
        # Хватает, чтобы список разбивался на страницы при page_size=10.
        for index in range(10):
            User.objects.create_user(
                username=f"extra{index}",
                email=f"extra{index}@test.local",
                password="ExtraPass123!",
            )
        self.url = reverse("accounts:user_list")

    def test_list_requires_admin(self):
        self.client.force_login(self.plain)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_list_denied_for_anonymous(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_pagination_splits_users(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(self.url, {"page_size": 10})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["is_paginated"])
        self.assertEqual(resp.context["page_obj"].paginator.per_page, 10)
        self.assertContains(resp, 'aria-current="page"')
        second = self.client.get(self.url, {"page_size": 10, "page": 2})
        self.assertEqual(second.context["page_obj"].number, 2)

    def test_page_size_variants(self):
        self.client.force_login(self.superuser)
        for size in (10, 20, 50):
            resp = self.client.get(self.url, {"page_size": size})
            self.assertEqual(resp.context["page_obj"].paginator.per_page, size)

    def test_search_by_email_username_phone(self):
        self.client.force_login(self.superuser)
        for query, expected in (
            ("banned@test.local", self.banned),
            ("plain", self.plain),
            ("+375294445566", self.plain),
        ):
            resp = self.client.get(self.url, {"q": query})
            self.assertEqual(resp.context["query"], query)
            self.assertIn(expected, resp.context["users"])

    def test_filter_by_status(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(self.url, {"status": "blocked", "page_size": 50})
        self.assertEqual(list(resp.context["users"]), [self.blocked])

        resp = self.client.get(self.url, {"status": "banned", "page_size": 50})
        self.assertEqual(list(resp.context["users"]), [self.banned])

        resp = self.client.get(self.url, {"status": "active", "page_size": 50})
        self.assertIn(self.plain, resp.context["users"])
        self.assertNotIn(self.blocked, resp.context["users"])

    def test_filter_by_role(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(self.url, {"role": User.Role.ADMIN, "page_size": 50})
        self.assertEqual(set(resp.context["users"]), {self.admin, self.other_superuser})

    def test_superuser_sees_other_superusers(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(self.url, {"page_size": 50})
        self.assertContains(resp, self.other_superuser.email)
        self.assertIn(self.other_superuser, resp.context["users"])

    def test_ordinary_admin_does_not_see_superusers(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 50})
        self.assertNotContains(resp, self.other_superuser.email)
        self.assertNotIn(self.other_superuser, resp.context["users"])

    def test_ordinary_admin_cannot_block_superuser(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("accounts:user_block", args=[self.superuser.pk]))
        self.assertRedirects(resp, self.url)
        self.superuser.refresh_from_db()
        self.assertFalse(self.superuser.is_blocked)

    def test_ordinary_admin_cannot_delete_superuser(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("accounts:user_delete", args=[self.superuser.pk]))
        self.assertRedirects(resp, self.url)
        self.assertTrue(User.objects.filter(pk=self.superuser.pk).exists())

    def test_ordinary_admin_cannot_ban_superuser(self):
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse("accounts:user_ban", args=[self.superuser.pk]),
            {"days": 5},
        )
        self.assertRedirects(resp, self.url)
        self.superuser.refresh_from_db()
        self.assertIsNone(self.superuser.banned_until)

    def test_user_block_is_audited(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("accounts:user_block", args=[self.plain.pk]))
        entry = AuditLog.objects.filter(
            action="user.block", target_type="accounts.user", target_id=self.plain.pk
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.admin)
        self.assertEqual(entry.details["email"], self.plain.email)


class AxesLockoutTests(TestCase):
    """
    django-axes: после AXES_FAILURE_LIMIT неудачных попыток вход блокируется,
    успешный вход сбрасывает счётчик (AXES_RESET_ON_SUCCESS).
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@test.local",
            password="AlicePass123!",
            email_confirmed=True,
        )
        self.login_url = reverse("accounts:login")
        self.failure_limit = settings.AXES_FAILURE_LIMIT

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _fail(self, count):
        for _ in range(count):
            self.client.post(
                self.login_url,
                {
                    "username": "alice@test.local",
                    "password": "wrong-password",
                },
            )

    def test_lockout_after_failure_limit(self):
        self._fail(self.failure_limit)
        resp = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "wrong-password",
            },
        )
        self.assertEqual(resp.status_code, 429)

    def test_correct_password_is_refused_while_locked_out(self):
        self._fail(self.failure_limit)
        resp = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "AlicePass123!",
            },
        )
        self.assertEqual(resp.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_successful_login_resets_failure_counter(self):
        self._fail(self.failure_limit - 1)
        resp = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "AlicePass123!",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self._fail(self.failure_limit - 1)
        resp = self.client.post(
            self.login_url,
            {
                "username": "alice@test.local",
                "password": "AlicePass123!",
            },
        )
        self.assertEqual(resp.status_code, 302)

    def test_lockout_is_bound_to_username_and_ip(self):
        self._fail(self.failure_limit)
        User.objects.create_user(
            username="bob",
            email="bob@test.local",
            password="BobPass123!",
            email_confirmed=True,
        )
        # AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]] — блокировка
        # привязана к паре логин+IP, другой логин с того же IP не заблокирован.
        resp = self.client.post(
            self.login_url,
            {
                "username": "bob@test.local",
                "password": "BobPass123!",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)


class LoginRateLimitTests(TestCase):
    """Частота POST на вход ограничена отдельно по IP и по введённому логину."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("accounts:login")

    def test_31st_post_from_same_ip_is_blocked(self):
        for index in range(30):
            self.client.post(
                self.url,
                {"username": f"unknown{index}", "password": "WrongPass123!"},
                REMOTE_ADDR="198.51.100.10",
            )
        resp = self.client.post(
            self.url,
            {"username": "unknown30", "password": "WrongPass123!"},
            REMOTE_ADDR="198.51.100.10",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Слишком много попыток входа", status_code=403)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(settings.AXES_FAILURE_LIMIT, 5)
        self.assertEqual(settings.AXES_LOCKOUT_PARAMETERS, [["ip_address", "username"]])

    def test_21st_post_for_same_username_is_blocked(self):
        for index in range(20):
            self.client.post(
                self.url,
                {"username": "sprayuser", "password": "WrongPass123!"},
                REMOTE_ADDR=f"198.51.101.{index + 1}",
            )
        resp = self.client.post(
            self.url,
            {"username": "sprayuser", "password": "WrongPass123!"},
            REMOTE_ADDR="198.51.101.21",
        )
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "Слишком много попыток входа", status_code=403)


class RegistrationEmailPlaceholderTests(TestCase):
    """Пример e-mail в форме регистрации есть и на странице, и в модалке."""

    def test_form_field_has_placeholder(self):
        form = accounts_forms.RegistrationForm()
        self.assertEqual(form.fields["email"].widget.attrs["placeholder"], "you@example.com")

    def test_registration_page_shows_placeholder(self):
        # Основная форма и форма в модальном окне сайта: всего три поля email.
        resp = self.client.get(reverse("accounts:register"))
        self.assertContains(resp, 'placeholder="you@example.com"', count=3)

    def test_home_auth_modal_shows_both_email_placeholders(self):
        resp = self.client.get(reverse("core:home"))
        self.assertContains(resp, 'placeholder="you@example.com"', count=2)


class RegistrationRatelimitTests(TestCase):
    """
    django-ratelimit: регистрация ограничена пятью POST в час с одного IP
    (RATELIMIT_VIEW = 'register_view'). Тест использует отдельный locmem-кэш,
    поэтому не зависит ни от .env, ни от состояния боевой БД.
    """

    def setUp(self):
        cache.clear()
        self.url = reverse("accounts:register")
        self.payload = {
            "username": "newbie",
            "email": "newbie@test.local",
            "phone": "+375290000555",
            "password1": "S3cretPassw0rd!",
            "password2": "S3cretPassw0rd!",
        }

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_sixth_registration_post_is_blocked(self):
        for _ in range(5):
            resp = self.client.post(self.url, self.payload)
            self.assertEqual(resp.status_code, 200)
        blocked = self.client.post(self.url, self.payload)
        self.assertEqual(blocked.status_code, 403)

    def test_get_requests_are_not_counted(self):
        for _ in range(10):
            self.assertEqual(self.client.get(self.url).status_code, 200)
        resp = self.client.post(self.url, self.payload)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(User.objects.filter(email="newbie@test.local").exists())

    def test_authenticated_user_is_redirected_from_registration(self):
        user = User.objects.create_user(
            username="alice",
            email="alice@test.local",
            password="AlicePass123!",
            email_confirmed=True,
        )
        self.client.force_login(user)
        resp = self.client.get(self.url)
        self.assertRedirects(resp, reverse("core:home"))


class BanMiddlewareTests(TestCase):
    """
    BannedUserRestrictionMiddleware: при действующем бане доступны только
    главная, уведомления и профиль; при блокировке администрацией — те же
    правила, но с другим сообщением.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="banned",
            email="banned@test.local",
            password="BannedPass123!",
            email_confirmed=True,
        )

    ALLOWED = (
        "core:home",
        "notifications:list",
    )

    BLOCKED = (
        ("ads:list", None),
        ("ads:add", None),
        ("buyrequests:list", None),
        ("matching:list", None),
        ("accounts:settings", None),
    )

    def _banned_user(self):
        self.user.banned_until = timezone.now() + timedelta(days=2)
        self.user.save(update_fields=["banned_until"])
        self.client.force_login(self.user)

    def _blocked_user(self):
        self.user.is_blocked = True
        self.user.save(update_fields=["is_blocked"])
        self.client.force_login(self.user)

    def test_allowed_pages_work_while_banned(self):
        self._banned_user()
        for name in self.ALLOWED:
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertEqual(resp.status_code, 200)

    def test_other_pages_redirect_home_while_banned(self):
        self._banned_user()
        for name, args in self.BLOCKED:
            with self.subTest(page=name):
                resp = self.client.get(reverse(name, args=args) if args else reverse(name))
                self.assertRedirects(resp, reverse("core:home"))

    def test_blocked_user_is_restricted_too(self):
        self._blocked_user()
        self.assertEqual(self.client.get(reverse("core:home")).status_code, 200)
        resp = self.client.get(reverse("ads:list"))
        self.assertRedirects(resp, reverse("core:home"))

    def test_message_mentions_reason(self):
        self._banned_user()
        resp = self.client.get(reverse("ads:list"), follow=True)
        messages = [str(m) for m in resp.context["messages"]]
        self.assertTrue(any("временно заблокированы" in m for m in messages))

    def test_expired_ban_does_not_restrict(self):
        self.user.banned_until = timezone.now() - timedelta(hours=1)
        self.user.save(update_fields=["banned_until"])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("ads:list")).status_code, 200)

    def test_anonymous_requests_are_not_blocked(self):
        self.assertEqual(self.client.get(reverse("core:home")).status_code, 200)


class BannedContactPaginationTests(TestCase):
    """Чёрный список: постраничный вывод и выбор размера, как в других админ-списках."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="bans_admin", email="bans_admin@test.local", password="BansAdmin123!"
        )
        cls.regular = User.objects.create_user(
            username="bans_regular", email="bans_regular@test.local", password="BansPass123!"
        )
        for index in range(12):
            BannedContact.objects.create(
                email=f"banned{index}@test.local",
                reason=f"Причина {index}",
                banned_by=cls.admin,
            )
        cls.url = reverse("accounts:banned_contacts")

    def test_twelve_contacts_are_split_into_pages(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 10})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["is_paginated"])
        self.assertEqual(resp.context["page_obj"].paginator.count, 12)
        self.assertEqual(len(resp.context["contacts"]), 10)
        self.assertContains(resp, "Записей на странице:")
        self.assertContains(resp, "page=2")
        self.assertContains(resp, '<option value="10" selected>10</option>')

        second = self.client.get(self.url, {"page_size": 10, "page": 2})
        self.assertEqual(len(second.context["contacts"]), 2)
        # Сортировка по убыванию даты: на второй странице самые старые записи.
        self.assertContains(second, "banned0@test.local")
        self.assertContains(second, "banned1@test.local")

    def test_invalid_page_size_falls_back_to_ten(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 7})
        self.assertEqual(resp.context["page_obj"].paginator.per_page, 10)
        self.assertContains(resp, '<option value="10" selected>10</option>')

    def test_access_stays_admin_only(self):
        self.client.force_login(self.regular)
        self.assertIn(self.client.get(self.url).status_code, (302, 403))


class RoleAccessMatrixTests(TestCase):
    """
    Матрица прав: обычный участник торговли, администратор и анонимный
    посетитель получают разный доступ к торговым и административным
    разделам. Админ — не участник торговли, поэтому ads:add ему закрыт.
    """

    ADMIN_URLS = (
        "accounts:user_list",
        "accounts:banned_contacts",
        "ads:moderation",
        "buyrequests:moderation",
        "deals:reported_reviews",
        "core:admin_dashboard",
        "core:audit_log",
    )

    def setUp(self):
        self.admin = User.objects.create_user(
            username="helper",
            email="helper@test.local",
            password="HelperPass123!",
            email_confirmed=True,
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])
        self.trader = User.objects.create_user(
            username="trader",
            email="trader@test.local",
            password="TraderPass123!",
            email_confirmed=True,
            first_name="Трейдер",
        )
        self.casual = User.objects.create_user(
            username="casual",
            email="casual@test.local",
            password="CasualPass123!",
            email_confirmed=True,
            first_name="Обычный",
        )

    def test_regular_user_is_redirected_from_admin_sections(self):
        self.client.force_login(self.casual)
        for name in self.ADMIN_URLS:
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertIn(resp.status_code, (302, 403))
                if resp.status_code == 302:
                    self.assertEqual(resp["Location"], reverse("core:home"))

    def test_trader_is_redirected_from_admin_sections(self):
        self.client.force_login(self.trader)
        for name in self.ADMIN_URLS:
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertIn(resp.status_code, (302, 403))

    def test_admin_reaches_admin_sections(self):
        self.client.force_login(self.admin)
        for name in self.ADMIN_URLS:
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_anonymous_reaches_nothing(self):
        for name in self.ADMIN_URLS:
            with self.subTest(page=name):
                resp = self.client.get(reverse(name))
                self.assertIn(resp.status_code, (302, 403))
                if resp.status_code == 302:
                    self.assertIn(reverse("accounts:login"), resp["Location"])

    def test_trader_can_create_ads(self):
        self.client.force_login(self.trader)
        self.assertEqual(self.client.get(reverse("ads:add")).status_code, 200)

    def test_admin_role_does_not_allow_trading(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("ads:add"))
        self.assertEqual(resp.status_code, 403)

    def test_role_matrix(self):
        self.assertTrue(self.admin.is_admin_role)
        self.assertFalse(self.admin.can_trade)
        self.assertTrue(self.trader.can_trade)
        self.assertFalse(self.trader.is_admin_role)
        self.assertFalse(self.casual.is_admin_role)
        self.assertTrue(self.casual.can_trade)


class UserSessionTests(TestCase):
    """«Активные сессии»: учёт входов и выход со всех устройств."""

    def setUp(self):
        self.password = "AlicePass123!"
        self.alice = User.objects.create_user(
            username="alice@test.local",
            email="alice@test.local",
            password=self.password,
            email_confirmed=True,
        )
        self.bob = User.objects.create_user(
            username="bob@test.local",
            email="bob@test.local",
            password=self.password,
            email_confirmed=True,
        )
        self.login_url = reverse("accounts:login")
        self.sessions_url = reverse("accounts:sessions")
        self.logout_others_url = reverse("accounts:logout_other_sessions")

    def _login(self, client, user, ip="203.0.113.10", user_agent="Mozilla/5.0 (Windows NT 10.0)"):
        return client.post(
            self.login_url,
            {"username": user.username, "password": self.password},
            REMOTE_ADDR=ip,
            HTTP_USER_AGENT=user_agent,
        )

    def _protected_url(self):
        return reverse("accounts:settings")

    def test_login_is_tracked_with_ip_and_user_agent(self):
        self._login(self.client, self.alice, ip="198.51.100.7", user_agent="Firefox/140")
        row = UserSession.objects.get(user=self.alice)
        self.assertEqual(row.ip_address, "198.51.100.7")
        self.assertEqual(row.user_agent, "Firefox/140")

    def test_x_forwarded_for_wins_over_remote_addr(self):
        # За nginx реальный IP приходит в X-Forwarded-For.
        self.client.post(
            self.login_url,
            {"username": self.alice.username, "password": self.password},
            REMOTE_ADDR="10.0.0.1",
            HTTP_X_FORWARDED_FOR="198.51.100.9, 10.0.0.1",
        )
        self.assertEqual(UserSession.objects.get(user=self.alice).ip_address, "198.51.100.9")

    def test_session_row_links_to_the_django_session(self):
        self._login(self.client, self.alice)
        row = UserSession.objects.get(user=self.alice)
        # Ключ нужен, чтобы завершить сессию другого устройства, поэтому
        # хранится он так же, как в самой django.contrib.sessions.
        self.assertEqual(row.session_key, self.client.session.session_key)
        self.assertTrue(Session.objects.filter(session_key=row.session_key).exists())

    def test_two_clients_create_two_rows(self):
        self._login(self.client, self.alice)
        other = Client()
        self._login(other, self.alice, ip="198.51.100.55", user_agent="iPhone")
        self.assertEqual(UserSession.objects.filter(user=self.alice).count(), 2)

    def test_logout_removes_only_its_own_row(self):
        self._login(self.client, self.alice)
        other = Client()
        self._login(other, self.alice)
        current_key = self.client.session.session_key
        other_key = other.session.session_key

        self.client.post(reverse("accounts:logout"))

        keys = set(
            UserSession.objects.filter(user=self.alice).values_list("session_key", flat=True)
        )
        self.assertNotIn(current_key, keys)
        self.assertIn(other_key, keys)
        self.assertEqual(len(keys), 1)

    def test_sessions_page_requires_login(self):
        resp = self.client.get(self.sessions_url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn(self.login_url, resp["Location"])

    def test_sessions_page_lists_sessions_and_marks_current(self):
        self._login(self.client, self.alice, user_agent="Текущий браузер")
        other = Client()
        self._login(other, self.alice, ip="198.51.100.55", user_agent="Другой телефон")

        resp = self.client.get(self.sessions_url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Текущий браузер")
        self.assertContains(resp, "Другой телефон")
        self.assertContains(resp, "198.51.100.55")
        self.assertContains(resp, "Текущая")
        # Ключ сессии в HTML не попадает.
        self.assertNotContains(resp, other.session.session_key)
        self.assertNotContains(resp, self.client.session.session_key)

    def test_sessions_page_available_to_regular_users(self):
        self._login(self.client, self.alice)
        self.assertFalse(self.alice.is_admin_role)
        self.assertEqual(self.client.get(self.sessions_url).status_code, 200)

    def test_logout_others_requires_post(self):
        self._login(self.client, self.alice)
        resp = self.client.get(self.logout_others_url)
        self.assertEqual(resp.status_code, 405)

    def test_logout_others_kills_other_sessions_but_keeps_current(self):
        self._login(self.client, self.alice)
        other = Client()
        self._login(other, self.alice)

        resp = self.client.post(self.logout_others_url)

        self.assertEqual(resp.status_code, 302)
        # Текущая сессия жива.
        self.assertEqual(self.client.get(self.sessions_url).status_code, 200)
        # Сессия другого устройства больше не авторизует.
        self.assertEqual(other.get(self._protected_url()).status_code, 302)
        self.assertNotIn("_auth_user_id", other.session)
        # И исчезла из списка.
        self.assertEqual(UserSession.objects.filter(user=self.alice).count(), 1)

    def test_logout_others_is_written_to_audit_log(self):
        self._login(self.client, self.alice)
        other = Client()
        self._login(other, self.alice)

        self.client.post(self.logout_others_url)

        entry = AuditLog.objects.filter(action="account.logout_other_sessions").latest("created_at")
        self.assertEqual(entry.actor, self.alice)
        self.assertEqual(entry.details.get("sessions_terminated"), 1)

    def test_logout_everywhere_including_current_device(self):
        self._login(self.client, self.alice)
        other = Client()
        self._login(other, self.alice)

        resp = self.client.post(self.logout_others_url, {"logout_key": "current"})

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(UserSession.objects.filter(user=self.alice).count(), 0)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertNotIn("_auth_user_id", other.session)

    def test_cannot_kill_sessions_of_other_user(self):
        self._login(self.client, self.alice)
        bob_client = Client()
        self._login(bob_client, self.bob)
        bob_key = bob_client.session.session_key
        self.assertTrue(Session.objects.filter(session_key=bob_key).exists())

        self.client.post(self.logout_others_url)

        self.assertTrue(Session.objects.filter(session_key=bob_key).exists())
        self.assertEqual(UserSession.objects.filter(user=self.bob).count(), 1)
        self.assertEqual(bob_client.get(self._protected_url()).status_code, 200)

    def test_stale_row_is_purged_from_the_list(self):
        # Запись о сессии, которой уже нет в django.contrib.sessions
        # (например, база почищена вручную или сессия истекла), не должна
        # висеть в списке как живая.
        UserSession.objects.create(
            user=self.alice,
            session_key="S" * 40,
            ip_address="198.51.100.1",
        )
        self._login(self.client, self.alice)

        self.client.get(self.sessions_url)

        keys = list(
            UserSession.objects.filter(user=self.alice).values_list("session_key", flat=True)
        )
        self.assertNotIn("S" * 40, keys)

    def test_no_message_when_nothing_to_terminate(self):
        self._login(self.client, self.alice)
        resp = self.client.post(self.logout_others_url, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["messages"]), 0)


class TurnstileEnabledMixin:
    """Включает капчу в тестах.

    accounts.captcha выключает проверку, если в sys.argv есть "test",
    поэтому для этих тестов аргументы подменяются, а ключи задаются
    через override_settings. Боевое окружение так изменить нельзя.
    """

    def enable_captcha(self, site_key="0x4site", secret_key="0x4secret"):
        import sys

        argv_patch = mock.patch.object(sys, "argv", ["manage.py", "runserver"])
        argv_patch.start()
        self.addCleanup(argv_patch.stop)
        return override_settings(
            DEBUG=False,
            TURNSTILE_ENABLED=True,
            TURNSTILE_SITE_KEY=site_key,
            TURNSTILE_SECRET_KEY=secret_key,
        )


class CaptchaSettingsTests(TestCase):
    """Капча включается только при заданном секрете и вне DEBUG."""

    def test_disabled_in_tests(self):
        # Обычный режим автотестов: внешний сервис не нужен.
        self.assertFalse(captcha.captcha_enabled())

    def test_disabled_without_secret(self):
        with override_settings(DEBUG=False, TURNSTILE_ENABLED=True, TURNSTILE_SECRET_KEY=""):
            self.assertFalse(captcha.captcha_enabled())

    def test_disabled_when_switched_off(self):
        with override_settings(DEBUG=False, TURNSTILE_ENABLED=False, TURNSTILE_SECRET_KEY="s"):
            self.assertFalse(captcha.captcha_enabled())

    def test_disabled_in_debug(self):
        with override_settings(DEBUG=True, TURNSTILE_ENABLED=True, TURNSTILE_SECRET_KEY="s"):
            self.assertFalse(captcha.captcha_enabled())


class CaptchaVerificationTests(TurnstileEnabledMixin, TestCase):
    """Серверная проверка токена Turnstile."""

    def setUp(self):
        self.captcha_ctx = self.enable_captcha()
        self.captcha_ctx.enable()
        self.addCleanup(self.captcha_ctx.disable)

    def _response(self, payload):
        return mock.MagicMock(
            __enter__=lambda self: self,
            __exit__=lambda *args: None,
            read=lambda: json.dumps(payload).encode("utf-8"),
        )

    def test_success_response_passes(self):
        with mock.patch("accounts.captcha.urlopen", return_value=self._response({"success": True})):
            self.assertTrue(captcha.verify_turnstile("token"))

    def test_failure_response_is_rejected(self):
        with mock.patch(
            "accounts.captcha.urlopen",
            return_value=self._response({"success": False, "error-codes": ["invalid-input"]}),
        ):
            self.assertFalse(captcha.verify_turnstile("token"))

    def test_empty_token_is_rejected_without_network_call(self):
        with mock.patch("accounts.captcha.urlopen") as urlopen:
            self.assertFalse(captcha.verify_turnstile(""))
            urlopen.assert_not_called()

    def test_secret_and_ip_are_sent(self):
        request = mock.Mock(
            META={"HTTP_X_FORWARDED_FOR": "203.0.113.7, 10.0.0.1", "REMOTE_ADDR": "10.0.0.1"}
        )
        with mock.patch(
            "accounts.captcha.urlopen", return_value=self._response({"success": True})
        ) as urlopen:
            self.assertTrue(captcha.verify_turnstile("token", request))
        sent = urlopen.call_args.args[0].data.decode("utf-8")
        self.assertIn("secret=0x4secret", sent)
        self.assertIn("response=token", sent)
        self.assertIn("remoteip=203.0.113.7", sent)

    def test_verify_url_is_official_turnstile_endpoint(self):
        self.assertEqual(
            captcha.VERIFY_URL,
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        )

    def test_network_failure_fails_closed(self):
        # Недоступность Cloudflare не должна превращаться в обход капчи.
        with mock.patch("accounts.captcha.urlopen", side_effect=URLError("no network")):
            self.assertFalse(captcha.verify_turnstile("token"))

    def test_malformed_response_fails_closed(self):
        broken = mock.MagicMock(
            __enter__=lambda self: self,
            __exit__=lambda *args: None,
            read=lambda: b"not json",
        )
        with mock.patch("accounts.captcha.urlopen", return_value=broken):
            self.assertFalse(captcha.verify_turnstile("token"))


class CaptchaFormIntegrationTests(TurnstileEnabledMixin, TestCase):
    """Регистрация и сброс пароля требуют капчу, когда она включена."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.register_url = reverse("accounts:register")
        self.reset_url = reverse("accounts:password_reset")
        self.payload = {
            "username": "captchauser",
            "email": "captcha@test.local",
            "phone": "+375290000123",
            "password1": "S3cretPassw0rd!",
            "password2": "S3cretPassw0rd!",
        }

    def test_register_page_renders_widget_and_script(self):
        with self.enable_captcha():
            response = self.client.get(self.register_url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("cf-turnstile", html)
        self.assertIn('data-sitekey="0x4site"', html)
        self.assertIn("https://challenges.cloudflare.com/turnstile/v0/api.js", html)

    def test_registration_blocked_without_token(self):
        with self.enable_captcha(), mock.patch.object(accounts_forms, "verify_turnstile") as verify:
            response = self.client.post(self.register_url, self.payload)
        verify.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertIn("captcha", _form_errors(response))
        self.assertFalse(User.objects.filter(username="captchauser").exists())

    def test_registration_blocked_when_verification_fails(self):
        with (
            self.enable_captcha(),
            mock.patch.object(accounts_forms, "verify_turnstile", return_value=False) as verify,
        ):
            response = self.client.post(
                self.register_url, {**self.payload, "cf-turnstile-response": "bad"}
            )
        verify.assert_called_once()
        self.assertIn("captcha", _form_errors(response))
        self.assertFalse(User.objects.filter(username="captchauser").exists())

    def test_registration_succeeds_with_valid_token(self):
        with (
            self.enable_captcha(),
            mock.patch.object(accounts_forms, "verify_turnstile", return_value=True) as verify,
        ):
            response = self.client.post(
                self.register_url, {**self.payload, "cf-turnstile-response": "good"}
            )
        verify.assert_called_once()
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "accounts/check_email.html")
        self.assertTrue(User.objects.filter(username="captchauser").exists())

    def test_password_reset_page_renders_widget(self):
        with self.enable_captcha():
            html = self.client.get(self.reset_url).content.decode("utf-8")
        self.assertIn("cf-turnstile", html)

    def test_password_reset_blocked_without_token(self):
        user = User.objects.create_user(
            username="resetme", email="resetme@test.local", password="Passw0rd123!"
        )
        with self.enable_captcha(), mock.patch.object(captcha, "verify_turnstile") as verify:
            response = self.client.post(self.reset_url, {"email": user.email})
        verify.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertIn("captcha", _form_errors(response))
        self.assertEqual(len(mail.outbox), 0)

    def test_password_reset_sends_letter_with_valid_token(self):
        user = User.objects.create_user(
            username="resetme", email="resetme@test.local", password="Passw0rd123!"
        )
        with (
            self.enable_captcha(),
            mock.patch.object(accounts_forms, "verify_turnstile", return_value=True),
        ):
            response = self.client.post(
                self.reset_url, {"email": user.email, "cf-turnstile-response": "good"}
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)

    def test_widget_absent_when_captcha_disabled(self):
        # Без секрета проверка выключена — лишнего виджета и скрипта нет.
        html = self.client.get(self.register_url).content.decode("utf-8")
        self.assertNotIn("cf-turnstile", html)
        self.assertNotIn("challenges.cloudflare.com", html)

    def test_forms_work_without_captcha_in_tests(self):
        # Обычный сценарий автотестов: капча выключена, регистрация идёт.
        response = self.client.post(self.register_url, self.payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(User.objects.filter(username="captchauser").exists())


class CaptchaContentSecurityPolicyTests(TestCase):
    """CSP ослаблен только для challenges.cloudflare.com."""

    def setUp(self):
        self.directives = settings.CONTENT_SECURITY_POLICY["DIRECTIVES"]

    def test_turnstile_allowed_in_script_and_frame(self):
        origin = settings.TURNSTILE_ORIGIN
        self.assertIn(origin, self.directives["script-src"])
        self.assertIn(origin, self.directives["frame-src"])

    def test_other_directives_not_weakened(self):
        # Остальные директивы остались ровно такими же, как были до капчи.
        self.assertEqual(self.directives["default-src"], ("'self'",))
        self.assertEqual(self.directives["object-src"], ("'none'",))
        self.assertEqual(self.directives["frame-ancestors"], ("'none'",))
        self.assertEqual(self.directives["form-action"], ("'self'",))
        self.assertEqual(self.directives["base-uri"], ("'self'",))
        self.assertEqual(self.directives["style-src"], ("'self'", "cdn.jsdelivr.net"))
        self.assertEqual(self.directives["img-src"], ("'self'", "data:"))
        self.assertEqual(self.directives["connect-src"], ("'self'", "cdn.jsdelivr.net"))
        self.assertEqual(self.directives["font-src"], ("'self'", "cdn.jsdelivr.net"))

    def test_wildcards_not_introduced(self):
        # '*' и 'unsafe-inline' в капча-зависимых директивах не появлялись.
        for directive in ("script-src", "frame-src", "connect-src"):
            for value in self.directives[directive]:
                self.assertNotEqual(value, "*")
                self.assertNotIn("unsafe-inline", value)


class SettingsNavTests(TestCase):
    """Сайдбар настроек: один на все страницы раздела, активный пункт подсвечен."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="nav_admin", email="nav_admin@test.local", password="NavAdmin123!"
        )
        self.trader = User.objects.create_user(
            username="nav_trader", email="nav_trader@test.local", password="NavTrader123!"
        )

    def _nav(self, url):
        html = self.client.get(url).content.decode()
        return html.count("list-group-item list-group-item-action"), html.count(
            "list-group-item-action active"
        )

    def test_admin_sees_full_nav_and_one_active_item_on_every_page(self):
        self.client.force_login(self.admin)
        for name in (
            "accounts:settings",
            "accounts:settings_password",
            "accounts:sessions",
        ):
            with self.subTest(page=name):
                links, active = self._nav(reverse(name))
                self.assertEqual(links, 3)
                self.assertEqual(active, 1)

    def test_trader_sees_nav_without_admin_items(self):
        self.client.force_login(self.trader)
        for name in ("accounts:settings", "accounts:settings_password", "accounts:sessions"):
            with self.subTest(page=name):
                links, active = self._nav(reverse(name))
                self.assertEqual(links, 3)
                self.assertEqual(active, 1)

    def test_sessions_page_has_the_sidebar(self):
        # Страницу открывают из сайдбара, но раньше на самой странице его не было.
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:sessions"))
        self.assertContains(resp, reverse("accounts:settings"))
        self.assertContains(resp, reverse("accounts:settings_password"))


class ProfileStatsTests(TestCase):
    """Блок показателей профиля общий для настроек и публичного профиля."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="stats_user", email="stats_user@test.local", password="StatsPass123!"
        )
        self.other = User.objects.create_user(
            username="stats_other", email="stats_other@test.local", password="StatsPass123!"
        )
        for owner in (self.user, self.other):
            owner.seller_profile.rating = 4.35
            owner.seller_profile.save(update_fields=["rating"])

    def _assert_stats(self, resp):
        self.assertContains(resp, "Рейтинг")
        self.assertContains(resp, "Предложений")
        self.assertContains(resp, "Запросов")
        self.assertContains(resp, "Отзывов")
        # Рейтинг рисуется как в остальном интерфейсе: одна цифра после запятой.
        self.assertContains(resp, "4,4")

    def test_settings_page_shows_stats_block(self):
        self.client.force_login(self.user)
        self._assert_stats(self.client.get(reverse("accounts:settings")))

    def test_public_profile_shows_stats_block(self):
        self.client.force_login(self.user)
        self._assert_stats(
            self.client.get(reverse("accounts:public_profile", args=[self.other.pk]))
        )


class PasswordResetFieldRenderingTests(TestCase):
    """Поле формы сброса пароля идёт через общий partials/form_field.html."""

    def test_label_is_associated_with_input(self):
        resp = self.client.get(reverse("accounts:password_reset"))
        self.assertContains(resp, 'for="id_email"')
        self.assertContains(resp, 'id="id_email"')

    def test_field_errors_render_in_danger_text(self):
        resp = self.client.post(reverse("accounts:password_reset"), {"email": ""})
        self.assertContains(resp, "text-danger small")


class UserAdminActionsTemplateTests(TestCase):
    """Кнопки управления пользователем идут из одного партиала
    partials/user_admin_actions.html и на профиле, и в списке."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper", email="helper@test.local", password="HelperPass123!"
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])
        self.target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )

    def test_admin_sees_actions_on_profile(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.target.pk]))
        self.assertContains(resp, reverse("accounts:user_block", args=[self.target.pk]))
        self.assertContains(resp, reverse("accounts:user_ban", args=[self.target.pk]))
        self.assertContains(resp, reverse("accounts:user_delete", args=[self.target.pk]))
        self.assertContains(resp, "Бан + удаление")
        self.assertNotContains(resp, reverse("accounts:user_promote", args=[self.target.pk]))

    def test_superuser_sees_promote_on_profile(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.target.pk]))
        self.assertContains(resp, reverse("accounts:user_promote", args=[self.target.pk]))
        self.assertContains(resp, "Сделать админом")

    def test_superuser_target_is_protected_from_ordinary_admin(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.superuser.pk]))
        self.assertContains(resp, "управление недоступно")
        self.assertNotContains(resp, reverse("accounts:user_ban", args=[self.superuser.pk]))

    def test_user_list_reuses_same_action_set(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("accounts:user_list"), {"page_size": 50})
        self.assertContains(resp, "Бан + удаление")
        self.assertContains(resp, reverse("accounts:user_promote", args=[self.target.pk]))


class AdminHierarchyTests(TestCase):
    """Обычный администратор не управляет другими администраторами.

    Состояние цели не меняется, а пользователь видит сообщение о том, что
    управлять администраторами может только главный администратор.
    """

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="master", email="master@test.local", password="MasterPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper",
            email="helper@test.local",
            password="HelperPass123!",
            role=User.Role.ADMIN,
        )
        self.other_admin = User.objects.create_user(
            username="helper2",
            email="helper2@test.local",
            password="HelperPass123!",
            role=User.Role.ADMIN,
        )
        self.user = User.objects.create_user(
            username="plain", email="plain@test.local", password="PlainPass123!"
        )

    def _post(self, name, target, data=None):
        return self.client.post(reverse(name, args=[target.pk]), data or {}, follow=True)

    def test_ordinary_admin_cannot_block_another_admin(self):
        self.client.force_login(self.admin)
        resp = self._post("accounts:user_block", self.other_admin)
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.assertContains(resp, "главный администратор")
        self.other_admin.refresh_from_db()
        self.assertFalse(self.other_admin.is_blocked)

    def test_ordinary_admin_cannot_ban_another_admin(self):
        self.client.force_login(self.admin)
        resp = self._post("accounts:user_ban", self.other_admin, {"days": 3})
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.assertContains(resp, "главный администратор")
        self.other_admin.refresh_from_db()
        self.assertIsNone(self.other_admin.banned_until)

    def test_ordinary_admin_cannot_unban_another_admin(self):
        self.other_admin.banned_until = timezone.now() + timedelta(days=1)
        self.other_admin.save(update_fields=["banned_until"])
        self.client.force_login(self.admin)

        resp = self._post("accounts:user_quick_unban", self.other_admin)
        self.assertContains(resp, "главный администратор")
        self.other_admin.refresh_from_db()
        self.assertIsNotNone(self.other_admin.banned_until)

        resp = self._post("accounts:user_ban", self.other_admin, {"unban": "1"})
        self.assertContains(resp, "главный администратор")
        self.other_admin.refresh_from_db()
        self.assertIsNotNone(self.other_admin.banned_until)

    def test_ordinary_admin_cannot_delete_another_admin(self):
        self.client.force_login(self.admin)
        resp = self.client.get(
            reverse("accounts:user_delete", args=[self.other_admin.pk]), follow=True
        )
        self.assertContains(resp, "главный администратор")

        resp = self._post("accounts:user_delete", self.other_admin)
        self.assertContains(resp, "главный администратор")
        self.assertTrue(User.objects.filter(pk=self.other_admin.pk).exists())

    def test_ordinary_admin_cannot_ban_and_delete_another_admin(self):
        self.client.force_login(self.admin)
        resp = self._post("accounts:user_ban_delete", self.other_admin, {"reason": "спам"})
        self.assertContains(resp, "главный администратор")
        self.assertTrue(User.objects.filter(pk=self.other_admin.pk).exists())
        self.assertFalse(BannedContact.objects.filter(email=self.other_admin.email).exists())

    def test_ordinary_admin_can_manage_regular_user(self):
        self.client.force_login(self.admin)
        resp = self._post("accounts:user_block", self.user)
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_blocked)

    def test_superuser_can_manage_another_admin(self):
        self.client.force_login(self.superuser)

        resp = self._post("accounts:user_block", self.other_admin)
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.other_admin.refresh_from_db()
        self.assertTrue(self.other_admin.is_blocked)

        resp = self._post("accounts:user_ban", self.other_admin, {"days": 2})
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.other_admin.refresh_from_db()
        self.assertTrue(self.other_admin.is_currently_banned)

        resp = self._post("accounts:user_quick_unban", self.other_admin)
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.other_admin.refresh_from_db()
        self.assertIsNone(self.other_admin.banned_until)

        resp = self._post("accounts:user_delete", self.other_admin)
        self.assertRedirects(resp, reverse("accounts:user_list"))
        self.assertFalse(User.objects.filter(pk=self.other_admin.pk).exists())

    def test_ordinary_admin_sees_unavailable_actions_for_another_admin(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.other_admin.pk]))
        self.assertContains(resp, "управление недоступно")
        self.assertNotContains(resp, reverse("accounts:user_ban", args=[self.other_admin.pk]))

    def test_superuser_sees_actions_for_another_admin(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.other_admin.pk]))
        self.assertNotContains(resp, "управление недоступно")
        self.assertContains(resp, reverse("accounts:user_ban", args=[self.other_admin.pk]))

    def test_user_list_hides_actions_for_another_admin(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_list"), {"page_size": 50})
        self.assertContains(resp, "управление недоступно")
        self.assertNotContains(resp, reverse("accounts:user_delete", args=[self.other_admin.pk]))


@override_settings(OWNER_EMAIL="owner@test.local")
class BannedContactUnbanPermissionTests(TestCase):
    """Снимать блокировку владельца может только владелец, суперпользователя — суперпользователь."""

    def setUp(self):
        self.owner = User.objects.create_superuser(
            username="owner", email="owner@test.local", password="OwnerPass123!"
        )
        self.superuser = User.objects.create_superuser(
            username="root2", email="root2@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper",
            email="helper@test.local",
            password="HelperPass123!",
            role=User.Role.ADMIN,
        )

    def _contact(self, banned_by):
        return BannedContact.objects.create(
            email="banned@test.local", banned_by=banned_by, reason="Тест"
        )

    def _unban(self, actor, contact):
        self.client.force_login(actor)
        return self.client.post(
            reverse("accounts:banned_contact_unban", args=[contact.pk]), follow=True
        )

    def test_owner_can_unban_contact_added_by_owner(self):
        contact = self._contact(self.owner)
        self._unban(self.owner, contact)
        self.assertFalse(BannedContact.objects.filter(pk=contact.pk).exists())

    def test_admin_cannot_unban_contact_added_by_owner(self):
        contact = self._contact(self.owner)
        resp = self._unban(self.admin, contact)
        self.assertContains(
            resp, "Снять блокировку, внесённую владельцем (суперпользователем), может только он"
        )
        self.assertTrue(BannedContact.objects.filter(pk=contact.pk).exists())

    def test_superuser_can_unban_contact_added_by_superuser(self):
        contact = self._contact(self.superuser)
        self._unban(self.superuser, contact)
        self.assertFalse(BannedContact.objects.filter(pk=contact.pk).exists())

    def test_admin_cannot_unban_contact_added_by_superuser(self):
        contact = self._contact(self.superuser)
        resp = self._unban(self.admin, contact)
        self.assertContains(
            resp, "Снять блокировку, внесённую владельцем (суперпользователем), может только он"
        )
        self.assertTrue(BannedContact.objects.filter(pk=contact.pk).exists())


@override_settings(OWNER_EMAIL="owner@test.local")
class OwnerManagementTests(TestCase):
    """Владелец сервиса управляет всеми, включая суперпользователей."""

    def setUp(self):
        self.owner = User.objects.create_superuser(
            username="owner", email="owner@test.local", password="OwnerPass123!"
        )
        self.superuser2 = User.objects.create_superuser(
            username="root2", email="root2@test.local", password="RootPass123!"
        )
        self.superuser3 = User.objects.create_superuser(
            username="root3", email="root3@test.local", password="RootPass123!"
        )
        self.admin = User.objects.create_user(
            username="helper",
            email="helper@test.local",
            password="HelperPass123!",
            role=User.Role.ADMIN,
        )
        self.other_admin = User.objects.create_user(
            username="helper2",
            email="helper2@test.local",
            password="HelperPass123!",
            role=User.Role.ADMIN,
        )
        self.plain = User.objects.create_user(
            username="plain", email="plain@test.local", password="PlainPass123!"
        )
        self.list_url = reverse("accounts:user_list")

    def _post(self, name, target, data=None):
        return self.client.post(reverse(name, args=[target.pk]), data or {}, follow=True)

    def test_is_owner_depends_on_setting(self):
        self.assertTrue(self.owner.is_owner)
        self.assertFalse(self.superuser2.is_owner)
        self.assertFalse(self.admin.is_owner)
        self.assertFalse(self.plain.is_owner)

    def test_can_manage_matrix(self):
        self.assertTrue(can_manage_user(self.owner, self.superuser2))
        self.assertTrue(can_manage_user(self.owner, self.admin))
        self.assertTrue(can_manage_user(self.owner, self.plain))
        self.assertFalse(can_manage_user(self.owner, self.owner))
        self.assertFalse(can_manage_user(self.superuser2, self.owner))
        self.assertFalse(can_manage_user(self.superuser2, self.superuser3))
        self.assertFalse(can_manage_user(self.admin, self.other_admin))
        self.assertFalse(can_manage_user(self.admin, self.superuser2))
        self.assertFalse(can_manage_user(self.admin, self.owner))
        self.assertTrue(can_manage_user(self.admin, self.plain))

    def test_owner_blocks_other_superuser_and_action_is_audited(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_block", self.superuser2)
        self.assertRedirects(resp, self.list_url)
        self.superuser2.refresh_from_db()
        self.assertTrue(self.superuser2.is_blocked)
        entry = AuditLog.objects.filter(
            action="user.block", target_type="accounts.user", target_id=self.superuser2.pk
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.owner)

    def test_owner_bans_and_unbans_other_superuser(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_ban", self.superuser2, {"days": 3})
        self.assertRedirects(resp, self.list_url)
        self.superuser2.refresh_from_db()
        self.assertTrue(self.superuser2.is_currently_banned)

        resp = self._post("accounts:user_ban", self.superuser2, {"unban": "1"})
        self.assertRedirects(resp, self.list_url)
        self.superuser2.refresh_from_db()
        self.assertIsNone(self.superuser2.banned_until)

    def test_owner_quick_unbans_other_superuser(self):
        self.superuser2.banned_until = timezone.now() + timedelta(days=2)
        self.superuser2.save(update_fields=["banned_until"])
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_quick_unban", self.superuser2)
        self.assertRedirects(resp, self.list_url)
        self.superuser2.refresh_from_db()
        self.assertIsNone(self.superuser2.banned_until)

    def test_owner_deletes_other_superuser(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_delete", self.superuser2)
        self.assertRedirects(resp, self.list_url)
        self.assertFalse(User.objects.filter(pk=self.superuser2.pk).exists())

    def test_owner_ban_deletes_other_superuser(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_ban_delete", self.superuser2, {"reason": "спам"})
        self.assertRedirects(resp, self.list_url)
        self.assertFalse(User.objects.filter(pk=self.superuser2.pk).exists())
        self.assertTrue(BannedContact.objects.filter(email=self.superuser2.email).exists())

    def test_owner_manages_admin(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_block", self.admin)
        self.assertRedirects(resp, self.list_url)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_blocked)

    def test_owner_cannot_manage_self(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_block", self.owner)
        self.assertRedirects(resp, self.list_url)
        self.assertContains(resp, "самого себя")
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_blocked)

    def test_other_superuser_cannot_manage_owner(self):
        self.client.force_login(self.superuser2)
        resp = self._post("accounts:user_block", self.owner)
        self.assertRedirects(resp, self.list_url)
        self.assertContains(resp, "Владельцем сервиса управлять нельзя.")
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_blocked)

    def test_other_superuser_cannot_manage_other_superuser(self):
        self.client.force_login(self.superuser2)
        resp = self._post("accounts:user_block", self.superuser3)
        self.assertRedirects(resp, self.list_url)
        self.assertContains(resp, "Управлять суперпользователем может только владелец сервиса.")
        self.superuser3.refresh_from_db()
        self.assertFalse(self.superuser3.is_blocked)

    def test_ordinary_admin_cannot_manage_protected_targets(self):
        self.client.force_login(self.admin)
        cases = (
            (self.other_admin, "Управлять администраторами может только главный администратор."),
            (self.superuser2, "Управлять суперпользователем может только владелец сервиса."),
            (self.owner, "Владельцем сервиса управлять нельзя."),
        )
        for target, message in cases:
            with self.subTest(target=target.username):
                resp = self._post("accounts:user_block", target)
                self.assertRedirects(resp, self.list_url)
                self.assertContains(resp, message)
                target.refresh_from_db()
                self.assertFalse(target.is_blocked)

    def test_owner_sees_actions_for_superuser_but_not_for_self(self):
        self.client.force_login(self.owner)
        resp = self.client.get(reverse("accounts:public_profile", args=[self.superuser2.pk]))
        self.assertContains(resp, reverse("accounts:user_block", args=[self.superuser2.pk]))
        self.assertContains(resp, reverse("accounts:user_ban_delete", args=[self.superuser2.pk]))
        self.assertNotContains(resp, "управление недоступно")

        resp = self.client.get(reverse("accounts:public_profile", args=[self.owner.pk]))
        self.assertNotContains(resp, reverse("accounts:user_block", args=[self.owner.pk]))

    def test_promote_superuser_target_is_rejected(self):
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_promote", self.superuser2)
        self.assertRedirects(resp, self.list_url)
        self.assertContains(resp, "Роль суперпользователя изменить нельзя.")
        self.superuser2.refresh_from_db()
        self.assertEqual(self.superuser2.role, User.Role.ADMIN)

    @override_settings(OWNER_EMAIL="")
    def test_empty_owner_email_keeps_old_behavior(self):
        self.assertFalse(self.owner.is_owner)
        self.client.force_login(self.owner)
        resp = self._post("accounts:user_block", self.superuser2)
        self.assertRedirects(resp, self.list_url)
        self.assertContains(resp, "Управлять суперпользователем может только владелец сервиса.")
        self.superuser2.refresh_from_db()
        self.assertFalse(self.superuser2.is_blocked)


class CenteredCardLayoutTests(TestCase):
    """Страницы входа и сброса пароля используют общий каркас
    partials/centered_card.html вместо копии row/col/card."""

    def test_login_uses_shared_layout(self):
        resp = self.client.get(reverse("accounts:login"))
        self.assertTemplateUsed(resp, "partials/centered_card.html")
        self.assertContains(resp, "Вход в систему")

    def test_register_uses_shared_layout(self):
        resp = self.client.get(reverse("accounts:register"))
        self.assertTemplateUsed(resp, "partials/centered_card.html")

    def test_password_reset_done_uses_shared_layout(self):
        resp = self.client.get(reverse("accounts:password_reset_done"))
        self.assertTemplateUsed(resp, "partials/centered_card.html")

    def test_password_reset_complete_uses_shared_layout(self):
        resp = self.client.get(reverse("accounts:password_reset_complete"))
        self.assertTemplateUsed(resp, "partials/centered_card.html")

    def test_public_profile_uses_shared_layout(self):
        user = User.objects.create_user(
            username="card_layout_user",
            email="centered_card@test.local",
            password="CclPass123!",
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("accounts:public_profile", args=[user.pk]))
        self.assertTemplateUsed(resp, "partials/centered_card.html")
        self.assertContains(resp, "На платформе с")


class InfoCardLayoutTests(TestCase):
    """«Проверьте почту» и «ссылка недействительна» используют общий каркас
    partials/info_card.html."""

    def test_check_email_uses_shared_layout(self):
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "username": "infocard_user",
                "email": "infocard_user@test.local",
                "phone": "+375290000125",
                "password1": "S3cretPassw0rd!",
                "password2": "S3cretPassw0rd!",
            },
        )
        self.assertTemplateUsed(resp, "partials/info_card.html")
        self.assertTemplateUsed(resp, "partials/centered_card.html")
        self.assertContains(resp, "Проверьте почту")

    def test_check_email_hero_uses_shared_partial(self):
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "username": "infohero_user",
                "email": "infohero_user@test.local",
                "phone": "+375290000126",
                "password1": "S3cretPassw0rd!",
                "password2": "S3cretPassw0rd!",
            },
        )
        self.assertTemplateUsed(resp, "partials/info_hero.html")
        self.assertContains(resp, "bi bi-check-circle text-success hero-icon")

    def test_invalid_link_uses_shared_layout(self):
        payload = urlsafe_base64_encode(force_bytes("not-a-valid-token"))
        resp = self.client.get(
            reverse("accounts:confirm_contact_change", kwargs={"payload": payload})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "partials/info_card.html")
        self.assertContains(resp, "Ссылка недействительна или устарела")

    def test_password_reset_done_uses_info_card_with_icon(self):
        resp = self.client.get(reverse("accounts:password_reset_done"))
        self.assertTemplateUsed(resp, "partials/info_card.html")
        self.assertTemplateUsed(resp, "partials/info_hero.html")
        self.assertContains(resp, "Проверьте почту")
        self.assertContains(resp, "bi-envelope")
        self.assertContains(resp, "bootstrap-icons")


class SettingsPageLayoutTests(TestCase):
    """Все страницы раздела «Настройки» используют общий каркас
    partials/settings_page.html с сайдбаром."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="layout_user",
            email="layout_user@test.local",
            password="UserPass123!",
        )
        cls.admin = User.objects.create_user(
            username="layout_admin",
            email="layout_admin@test.local",
            password="AdminPass123!",
        )
        cls.admin.role = User.Role.ADMIN
        cls.admin.save(update_fields=["role"])

    def test_profile_settings_uses_shared_layout(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("accounts:settings"))
        self.assertTemplateUsed(resp, "partials/settings_page.html")

    def test_password_settings_uses_shared_layout(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("accounts:settings_password"))
        self.assertTemplateUsed(resp, "partials/settings_page.html")

    def test_sessions_uses_shared_layout(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("accounts:sessions"))
        self.assertTemplateUsed(resp, "partials/settings_page.html")

    def test_settings_headings_render_from_partial(self):
        # Заголовок каждой страницы раздела задаётся блоком settings_title,
        # а не отдельным <h1> в каждом шаблоне.
        self.client.force_login(self.admin)
        cases = [
            ("accounts:settings", "Настройки профиля"),
            ("accounts:settings_password", "Смена пароля"),
            ("accounts:sessions", "Активные сессии"),
        ]
        for name, heading in cases:
            with self.subTest(name=name):
                resp = self.client.get(reverse(name))
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, heading)


class EmailLayoutTests(TestCase):
    """HTML-письма используют общий каркас accounts/email/email_base.html."""

    def _render(self, name, context):
        return render_to_string(f"accounts/email/{name}.html", context)

    def test_all_emails_declare_charset(self):
        cases = [
            ("registration_confirmation", {"username": "u", "confirm_url": "https://x/c"}),
            (
                "email_change_confirmation",
                {
                    "username": "u",
                    "current_email": "a@t.local",
                    "new_email": "b@t.local",
                    "confirm_url": "https://x/c",
                },
            ),
            ("email_changed", {"old_email": "a@t.local", "new_email": "b@t.local"}),
            (
                "notification",
                {
                    "username": "u",
                    "notification_text": "t",
                    "notification_type": "info",
                    "notifications_url": "https://x/n",
                },
            ),
            ("already_registered", {"login_url": "https://x/l"}),
            (
                "password_reset_email",
                {
                    "user": SimpleNamespace(username="u"),
                    "protocol": "https",
                    "domain": "example.test",
                    "uid": "abc",
                    "token": "tok",
                },
            ),
        ]
        for name, context in cases:
            with self.subTest(name=name):
                self.assertIn('<meta charset="UTF-8">', self._render(name, context))

    def test_footer_note_only_where_expected(self):
        note = "Это письмо отправлено автоматически"
        with_note = self._render(
            "registration_confirmation", {"username": "u", "confirm_url": "https://x/c"}
        )
        self.assertIn(note, with_note)
        without_note = self._render("already_registered", {"login_url": "https://x/l"})
        self.assertNotIn(note, without_note)


class EmailPartialsTests(TestCase):
    """Заголовок и кнопка письма выводятся общими partials."""

    BUTTON_STYLE = "display:inline-block; padding:10px 20px; background:#333;"
    HEADING = '<h2 style="color: #555;">'

    def _render(self, name, context):
        return render_to_string(f"accounts/email/{name}.html", context)

    def test_all_emails_use_shared_heading(self):
        cases = [
            ("registration_confirmation", {"username": "u", "confirm_url": "https://x/c"}),
            (
                "email_change_confirmation",
                {
                    "username": "u",
                    "current_email": "a@t.local",
                    "new_email": "b@t.local",
                    "confirm_url": "https://x/c",
                },
            ),
            ("email_changed", {"old_email": "a@t.local", "new_email": "b@t.local"}),
            (
                "notification",
                {
                    "username": "u",
                    "notification_text": "t",
                    "notification_type": "info",
                    "notifications_url": "https://x/n",
                },
            ),
            ("already_registered", {"login_url": "https://x/l"}),
            (
                "password_reset_email",
                {
                    "user": SimpleNamespace(username="u"),
                    "protocol": "https",
                    "domain": "example.test",
                    "uid": "abc",
                    "token": "tok",
                },
            ),
        ]
        for name, context in cases:
            with self.subTest(name=name):
                self.assertIn(self.HEADING, self._render(name, context))

    def test_all_emails_use_shared_button_style(self):
        cases = [
            ("registration_confirmation", {"username": "u", "confirm_url": "https://x/c"}),
            (
                "email_change_confirmation",
                {
                    "username": "u",
                    "current_email": "a@t.local",
                    "new_email": "b@t.local",
                    "confirm_url": "https://x/c",
                },
            ),
            (
                "notification",
                {
                    "username": "u",
                    "notification_text": "t",
                    "notification_type": "info",
                    "notifications_url": "https://x/n",
                },
            ),
            ("already_registered", {"login_url": "https://x/l"}),
            (
                "password_reset_email",
                {
                    "user": SimpleNamespace(username="u"),
                    "protocol": "https",
                    "domain": "example.test",
                    "uid": "abc",
                    "token": "tok",
                },
            ),
        ]
        for name, context in cases:
            with self.subTest(name=name):
                self.assertIn(self.BUTTON_STYLE, self._render(name, context))

    def test_password_reset_button_link_is_built(self):
        html = self._render(
            "password_reset_email",
            {
                "user": SimpleNamespace(username="u"),
                "protocol": "https",
                "domain": "example.test",
                "uid": "abc",
                "token": "tok",
            },
        )
        self.assertIn("Задать новый пароль", html)
        self.assertIn("https://example.test", html)

    def test_all_emails_use_shared_note_style(self):
        cases = [
            ("registration_confirmation", {"username": "u", "confirm_url": "https://x/c"}),
            (
                "email_change_confirmation",
                {
                    "username": "u",
                    "current_email": "a@t.local",
                    "new_email": "b@t.local",
                    "confirm_url": "https://x/c",
                },
            ),
            ("email_changed", {"old_email": "a@t.local", "new_email": "b@t.local"}),
            (
                "notification",
                {
                    "username": "u",
                    "notification_text": "t",
                    "notification_type": "info",
                    "notifications_url": "https://x/n",
                },
            ),
            ("already_registered", {"login_url": "https://x/l"}),
            (
                "password_reset_email",
                {
                    "user": SimpleNamespace(username="u"),
                    "protocol": "https",
                    "domain": "example.test",
                    "uid": "abc",
                    "token": "tok",
                },
            ),
        ]
        for name, context in cases:
            with self.subTest(name=name):
                self.assertIn('style="color:#888; font-size:0.9em;"', self._render(name, context))

    def test_emails_use_shared_greeting(self):
        cases = [
            ("registration_confirmation", {"username": "u", "confirm_url": "https://x/c"}),
            (
                "email_change_confirmation",
                {
                    "username": "u",
                    "current_email": "a@t.local",
                    "new_email": "b@t.local",
                    "confirm_url": "https://x/c",
                },
            ),
            (
                "notification",
                {
                    "username": "u",
                    "notification_text": "t",
                    "notification_type": "info",
                    "notifications_url": "https://x/n",
                },
            ),
            (
                "password_reset_email",
                {
                    "user": SimpleNamespace(username="u"),
                    "protocol": "https",
                    "domain": "example.test",
                    "uid": "abc",
                    "token": "tok",
                },
            ),
        ]
        for name, context in cases:
            with self.subTest(name=name):
                self.assertIn("<p>Здравствуйте, u!</p>", self._render(name, context))

    def test_notification_note_keeps_type_prefix(self):
        rendered = self._render(
            "notification",
            {
                "username": "u",
                "notification_text": "t",
                "notification_type": "info",
                "notifications_url": "https://x/n",
            },
        )
        self.assertIn("Тип уведомления: info", rendered)


class PasswordResetHintTests(TestCase):
    """Ссылка «Забыли пароль?» выводится общим partials/password_reset_hint.html."""

    def test_login_page_uses_shared_hint(self):
        resp = self.client.get(reverse("accounts:login"))
        self.assertTemplateUsed(resp, "partials/password_reset_hint.html")
        self.assertContains(resp, f'href="{reverse("accounts:password_reset")}"')
        self.assertContains(resp, "Забыли пароль?")


class FormFieldsPartialTests(TestCase):
    """Поля формы выводятся через общий partials/form_fields.html."""

    def test_login_form_uses_partial(self):
        resp = self.client.get(reverse("accounts:login"))
        self.assertTemplateUsed(resp, "partials/form_fields.html")
        self.assertContains(resp, 'name="csrfmiddlewaretoken"')

    def test_register_form_uses_partial(self):
        resp = self.client.get(reverse("accounts:register"))
        self.assertTemplateUsed(resp, "partials/form_fields.html")
        self.assertContains(resp, 'name="csrfmiddlewaretoken"')

    def test_settings_forms_use_partial(self):
        user = User.objects.create_user(
            username="ff_user",
            email="ff_user@test.local",
            password="UserPass123!",
            first_name="Имя",
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("accounts:settings"))
        self.assertTemplateUsed(resp, "partials/form_fields.html")

    def test_password_settings_form_uses_partial(self):
        user = User.objects.create_user(
            username="ff_pw_user",
            email="ff_pw_user@test.local",
            password="UserPass123!",
            first_name="Имя",
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("accounts:settings_password"))
        self.assertTemplateUsed(resp, "partials/form_fields.html")

    def test_login_uses_shared_form(self):
        resp = self.client.get(reverse("accounts:login"))
        self.assertTemplateUsed(resp, "partials/login_form.html")
        self.assertContains(resp, "Войти")

    def test_register_uses_shared_form(self):
        resp = self.client.get(reverse("accounts:register"))
        self.assertTemplateUsed(resp, "partials/register_form.html")
        self.assertContains(resp, "Зарегистрироваться")

    def test_auth_modal_uses_shared_forms(self):
        resp = self.client.get(reverse("core:home"))
        self.assertTemplateUsed(resp, "partials/login_form.html")
        self.assertTemplateUsed(resp, "partials/register_form.html")


class ManualFieldPartialTests(TestCase):
    """Ручные поля форм выводятся через общий partials/manual_field.html."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="mf_root", email="mf_root@test.local", password="RootPass123!"
        )
        self.target = User.objects.create_user(
            username="mf_target", email="mf_target@test.local", password="TargetPass123!"
        )

    def test_settings_password_field_uses_partial(self):
        user = User.objects.create_user(
            username="mf_user", email="mf_user@test.local", password="UserPass123!"
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("accounts:settings"))
        self.assertTemplateUsed(resp, "partials/manual_field.html")
        self.assertContains(resp, 'id="id_password"')
        self.assertContains(resp, 'autocomplete="current-password"')

    def test_user_ban_field_uses_partial(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_ban", args=[self.target.pk]))
        self.assertTemplateUsed(resp, "partials/manual_field.html")
        self.assertContains(resp, 'name="days"')
        self.assertContains(resp, 'min="1"')
        self.assertContains(resp, 'max="36500"')

    def test_profile_delete_uses_partial(self):
        user = User.objects.create_user(
            username="mf_del", email="mf_del@test.local", password="UserPass123!"
        )
        self.client.force_login(user)
        resp = self.client.get(reverse("accounts:profile_delete"))
        self.assertTemplateUsed(resp, "partials/manual_field.html")
        self.assertContains(resp, 'name="password"')

    def test_user_ban_delete_uses_textarea(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("accounts:user_ban_delete", args=[self.target.pk]))
        self.assertTemplateUsed(resp, "partials/manual_field.html")
        self.assertContains(resp, "<textarea")
        self.assertContains(resp, 'name="reason"')


class ContactChangeTakenEmailTests(TestCase):
    """Адрес заняли между запросом смены и переходом по ссылке."""

    def test_confirm_when_email_taken_meanwhile(self):
        user = User.objects.create_user(
            username="alice",
            email="alice@old.local",
            password="AlicePass123!",
            first_name="Алиса",
            phone="+375290000001",
            email_confirmed=True,
        )
        self.client.force_login(user)
        self.client.post(
            reverse("accounts:settings"),
            {
                "first_name": "Алиса",
                "email": "alice@new.local",
                "phone": "+375290000001",
                "password": "AlicePass123!",
            },
        )
        url = _extract_confirm_url(mail.outbox[0])
        User.objects.create_user(username="bob", email="alice@new.local", password="BobPass123!")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Ссылка недействительна или устарела")
        user.refresh_from_db()
        self.assertEqual(user.email, "alice@old.local")
