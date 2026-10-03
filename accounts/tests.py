from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import AdminProfile, User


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
        AdminProfile.objects.get_or_create(user=self.admin)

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
        resp = self.client.post(
            reverse("accounts:user_ban", args=[self.target.pk]), {"days": 3}
        )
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