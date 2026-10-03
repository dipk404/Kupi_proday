from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from .models import Review


class ReviewAdminPostOnlyTests(TestCase):
    """Удаление отзывов и снятие жалоб — только POST."""

    def setUp(self):
        self.author = User.objects.create_user(
            username="author", email="author@test.local", password="AuthorPass123!"
        )
        self.target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )
        self.superuser = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        self.review = Review.objects.create(
            author=self.author, target=self.target, rating=5, comment="Отличная работа"
        )

    def test_get_delete_own_returns_405(self):
        self.client.force_login(self.author)
        resp = self.client.get(
            reverse("deals:review_delete_own", args=[self.review.pk])
        )
        self.assertEqual(resp.status_code, 405)
        self.assertTrue(Review.objects.filter(pk=self.review.pk).exists())

    def test_post_delete_own_deletes(self):
        self.client.force_login(self.author)
        resp = self.client.post(
            reverse("deals:review_delete_own", args=[self.review.pk])
        )
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.target.pk]))
        self.assertFalse(Review.objects.filter(pk=self.review.pk).exists())

    def test_get_admin_delete_returns_405(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("deals:review_delete", args=[self.review.pk]))
        self.assertEqual(resp.status_code, 405)
        self.assertTrue(Review.objects.filter(pk=self.review.pk).exists())

    def test_post_admin_delete_deletes(self):
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("deals:review_delete", args=[self.review.pk]))
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.target.pk]))
        self.assertFalse(Review.objects.filter(pk=self.review.pk).exists())

    def test_get_dismiss_report_returns_405(self):
        self.review.reported = True
        self.review.report_reason = "Спам"
        self.review.save(update_fields=["reported", "report_reason"])
        self.client.force_login(self.superuser)
        resp = self.client.get(
            reverse("deals:review_dismiss_report", args=[self.review.pk])
        )
        self.assertEqual(resp.status_code, 405)
        self.review.refresh_from_db()
        self.assertTrue(self.review.reported)

    def test_post_dismiss_report_clears_flags(self):
        self.review.reported = True
        self.review.report_reason = "Спам"
        self.review.save(update_fields=["reported", "report_reason"])
        self.client.force_login(self.superuser)
        resp = self.client.post(
            reverse("deals:review_dismiss_report", args=[self.review.pk])
        )
        self.assertRedirects(resp, reverse("deals:reported_reviews"))
        self.review.refresh_from_db()
        self.assertFalse(self.review.reported)
        self.assertEqual(self.review.report_reason, "")

    def test_regular_user_cannot_admin_delete(self):
        casual = User.objects.create_user(
            username="casual", email="casual@test.local", password="CasualPass123!"
        )
        self.client.force_login(casual)
        resp = self.client.post(reverse("deals:review_delete", args=[self.review.pk]))
        self.assertRedirects(resp, reverse("core:home"))
        self.assertTrue(Review.objects.filter(pk=self.review.pk).exists())