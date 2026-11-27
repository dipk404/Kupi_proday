from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.models import AuditLog, Complaint
from matching.models import Match, MatchStatus
from notifications.models import Notification, NotificationType

from .models import Deal, Review


class ReviewComplaintTests(TestCase):
    """Жалоба на отзыв — только POST, повторные жалобы дописываются."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.author = User.objects.create_user(
            username="author", email="author@test.local", password="AuthorPass123!"
        )
        self.target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )
        self.admin = User.objects.create_user(
            username="admin", email="admin@test.local", password="AdminPass123!"
        )
        self.admin.role = User.Role.ADMIN
        self.admin.save(update_fields=["role"])
        self.review = Review.objects.create(
            author=self.author, target=self.target, rating=1, comment="Плохо"
        )
        self.url = reverse("deals:review_report", args=[self.review.pk])

    def test_get_returns_405(self):
        self.client.force_login(self.target)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    def test_non_target_cannot_report(self):
        self.client.force_login(self.author)
        resp = self.client.post(self.url, {"reason": "Неправда"})
        self.assertEqual(resp.status_code, 403)

    def test_repeated_report_appends_reason_and_creates_two_notifications(self):
        self.client.force_login(self.target)
        resp = self.client.post(self.url, {"reason": "Спам"})
        self.assertEqual(resp.status_code, 302)
        self.review.refresh_from_db()
        self.assertTrue(self.review.reported)
        self.assertEqual(self.review.report_reason, "Спам")

        moment = timezone.now() + timedelta(seconds=181)
        with patch("django.utils.timezone.now", return_value=moment):
            resp = self.client.post(self.url, {"reason": "Снова спам"})
        self.assertEqual(resp.status_code, 302)
        self.review.refresh_from_db()
        self.assertEqual(self.review.report_reason, "Спам\n— повторная жалоба: Снова спам")
        self.assertEqual(
            Complaint.objects.filter(user=self.target, object_id=self.review.pk).count(),
            2,
        )
        self.assertEqual(
            Notification.objects.filter(
                notif_type=NotificationType.REVIEW_COMPLAINT_RECEIVED
            ).count(),
            2,
        )

    def test_three_complaints_are_accepted_and_fourth_is_rejected(self):
        self.client.force_login(self.target)
        base = timezone.now() - timedelta(seconds=900)
        for index in range(3):
            moment = base + timedelta(seconds=index * 181)
            with patch("django.utils.timezone.now", return_value=moment):
                resp = self.client.post(self.url, {"reason": f"Жалоба {index}"})
            self.assertEqual(resp.status_code, 302)
        self.assertEqual(Complaint.objects.filter(object_id=self.review.pk).count(), 3)

        resp = self.client.post(self.url, {"reason": "Ещё одна"}, follow=True)
        self.assertContains(
            resp, "Вы уже отправили 3 жалобы на эту запись: больше отправлять нельзя"
        )
        self.assertEqual(Complaint.objects.filter(object_id=self.review.pk).count(), 3)

    def test_complaint_before_cooldown_is_rejected_with_wait_time(self):
        self.client.force_login(self.target)
        self.client.post(self.url, {"reason": "Спам"})
        with patch(
            "django.utils.timezone.now", return_value=timezone.now() + timedelta(seconds=60)
        ):
            resp = self.client.post(self.url, {"reason": "Опять"}, follow=True)
        self.assertContains(resp, "Следующую жалобу на эту запись можно отправить через 2 мин")
        self.assertEqual(Complaint.objects.filter(object_id=self.review.pk).count(), 1)

    def test_complaint_after_cooldown_is_accepted(self):
        self.client.force_login(self.target)
        moment = timezone.now() - timedelta(seconds=300)
        with patch("django.utils.timezone.now", return_value=moment):
            self.client.post(self.url, {"reason": "Спам"})
        resp = self.client.post(self.url, {"reason": "Ещё через 5 минут"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Complaint.objects.filter(object_id=self.review.pk).count(), 2)


class ReportedReviewsPaginationTests(TestCase):
    """Отзывы с жалобами: постраничный вывод и выбор размера для администратора."""

    @classmethod
    def setUpTestData(cls):
        cls.author = User.objects.create_user(
            username="reports_author", email="reports_author@test.local", password="ReportsPass123!"
        )
        cls.target = User.objects.create_user(
            username="reports_target", email="reports_target@test.local", password="ReportsPass123!"
        )
        cls.admin = User.objects.create_superuser(
            username="reports_admin",
            email="reports_admin@test.local",
            password="ReportsAdmin123!",
        )
        cls.regular = User.objects.create_user(
            username="reports_regular",
            email="reports_regular@test.local",
            password="ReportsPass123!",
        )
        for index in range(12):
            Review.objects.create(
                author=cls.author,
                target=cls.target,
                rating=1,
                comment=f"Жалоба {index}",
                report_reason=f"Причина {index}",
                reported=True,
            )
        cls.url = reverse("deals:reported_reviews")

    def test_twelve_reports_are_split_into_pages(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 10})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["is_paginated"])
        self.assertEqual(resp.context["page_obj"].paginator.count, 12)
        self.assertEqual(len(resp.context["reviews"]), 10)
        self.assertContains(resp, "Записей на странице:")
        self.assertContains(resp, "page=2")
        self.assertContains(resp, '<option value="10" selected>10</option>')

        second = self.client.get(self.url, {"page_size": 10, "page": 2})
        self.assertEqual(len(second.context["reviews"]), 2)

    def test_invalid_page_size_falls_back_to_ten(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url, {"page_size": 7})
        self.assertEqual(resp.context["page_obj"].paginator.per_page, 10)
        self.assertContains(resp, '<option value="10" selected>10</option>')

    def test_access_stays_admin_only(self):
        self.client.force_login(self.regular)
        self.assertIn(self.client.get(self.url).status_code, (302, 403))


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
        resp = self.client.get(reverse("deals:review_delete_own", args=[self.review.pk]))
        self.assertEqual(resp.status_code, 405)
        self.assertTrue(Review.objects.filter(pk=self.review.pk).exists())

    def test_post_delete_own_deletes(self):
        self.client.force_login(self.author)
        resp = self.client.post(reverse("deals:review_delete_own", args=[self.review.pk]))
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
        resp = self.client.get(reverse("deals:review_dismiss_report", args=[self.review.pk]))
        self.assertEqual(resp.status_code, 405)
        self.review.refresh_from_db()
        self.assertTrue(self.review.reported)

    def test_post_dismiss_report_clears_flags(self):
        self.review.reported = True
        self.review.report_reason = "Спам"
        self.review.save(update_fields=["reported", "report_reason"])
        self.client.force_login(self.superuser)
        resp = self.client.post(reverse("deals:review_dismiss_report", args=[self.review.pk]))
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

    def test_admin_delete_is_audited(self):
        self.client.force_login(self.superuser)
        review_pk, target_pk = self.review.pk, self.target.pk
        self.client.post(reverse("deals:review_delete", args=[review_pk]))
        entry = AuditLog.objects.filter(
            action="review.delete_by_admin",
            target_type="deals.review",
            target_id=review_pk,
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.superuser)
        self.assertEqual(entry.details["author"], self.author.username)
        self.assertEqual(entry.details["target_user_id"], target_pk)

    def test_dismiss_report_is_audited(self):
        self.review.reported = True
        self.review.report_reason = "Спам"
        self.review.save(update_fields=["reported", "report_reason"])
        self.client.force_login(self.superuser)
        self.client.post(reverse("deals:review_dismiss_report", args=[self.review.pk]))
        entry = AuditLog.objects.filter(
            action="review.complaint_dismissed", target_id=self.review.pk
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.details["report_reason"], "Спам")


def _make_confirmed_deal(seller, buyer):
    ad = Ad.objects.create(
        seller=seller,
        product_name="Яблоки сорт Фуджи",
        volume=100,
        unit="kg",
        price=50,
        payment_method="cash",
        contact="+375000000000",
        status=AdStatus.PUBLISHED,
    )
    req = BuyRequest.objects.create(
        buyer=buyer,
        product_name="Яблоки",
        volume=60,
        unit="kg",
        price_min=40,
        price_max=60,
        payment_method="cash",
        contact="+375000000001",
        status=RequestStatus.ACTIVE,
    )
    match = Match.objects.create(ad=ad, request=req, status=MatchStatus.CONFIRMED)
    return Deal.objects.create(match=match, amount=3000, volume=60, unit="kg")


class ProfileReviewLimitsTests(TestCase):
    """Отзыв на профиль: любой вошедший, но только один на пару и с задержкой."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.other = User.objects.create_user(
            username="other", email="other@test.local", password="OtherPass123!"
        )
        self.url = reverse("deals:profile_review_create", args=[self.buyer.pk])

    def test_get_returns_405(self):
        self.client.force_login(self.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    def test_any_authenticated_user_can_leave_profile_review(self):
        self.client.force_login(self.other)
        resp = self.client.post(self.url, {"rating": 5, "comment": "Отличный покупатель"})
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.buyer.pk]))
        review = Review.objects.get(author=self.other, target=self.buyer)
        self.assertIsNone(review.deal)

    def test_duplicate_review_is_rejected(self):
        self.client.force_login(self.seller)
        self.client.post(self.url, {"rating": 5, "comment": "Первый"})
        resp = self.client.post(self.url, {"rating": 1, "comment": "Второй"}, follow=True)
        self.assertContains(resp, "Вы уже оставили отзыв этому пользователю")
        self.assertEqual(Review.objects.filter(author=self.seller, target=self.buyer).count(), 1)

    def test_two_sequential_posts_create_only_one_review(self):
        self.client.force_login(self.seller)
        self.client.post(self.url, {"rating": 5, "comment": "Первый"})
        self.client.post(self.url, {"rating": 4, "comment": "Повтор"})
        self.assertEqual(Review.objects.filter(author=self.seller, target=self.buyer).count(), 1)

    def test_duplicate_and_cooldown_messages_are_exact(self):
        """Требование 12: обе защиты работают на одной паре автора/получателя."""
        self.client.force_login(self.seller)
        self.client.post(self.url, {"rating": 5, "comment": "Первый"})
        resp = self.client.post(self.url, {"rating": 4, "comment": "Повтор"}, follow=True)
        self.assertContains(
            resp, "Вы уже оставили отзыв этому пользователю. Измените или удалите его"
        )

        review = Review.objects.get(author=self.seller, target=self.buyer)
        self.client.post(reverse("deals:review_delete_own", args=[review.pk]))
        resp = self.client.post(self.url, {"rating": 4, "comment": "Сразу"}, follow=True)
        self.assertContains(resp, "Новый отзыв этому пользователю можно оставить через")
        self.assertEqual(Review.objects.filter(author=self.seller, target=self.buyer).count(), 0)

    def test_self_review_forbidden(self):
        self.client.force_login(self.seller)
        url = reverse("deals:profile_review_create", args=[self.seller.pk])
        resp = self.client.post(url, {"rating": 5, "comment": "Себе"}, follow=True)
        self.assertContains(resp, "Нельзя оставить отзыв самому себе")
        self.assertFalse(Review.objects.filter(author=self.seller, target=self.seller).exists())

    def test_invalid_rating_and_long_comment_are_rejected(self):
        self.client.force_login(self.seller)
        resp = self.client.post(self.url, {"rating": 9, "comment": "девять"}, follow=True)
        self.assertContains(resp, "В поле «Оценка»")
        resp = self.client.post(self.url, {"rating": 5, "comment": "x" * 1501}, follow=True)
        self.assertContains(resp, "Поле «Комментарий»")
        self.assertFalse(Review.objects.filter(target=self.buyer).exists())

    def test_blocked_and_inactive_targets_are_rejected(self):
        blocked = User.objects.create_user(
            username="blocked", email="blocked@test.local", password="BlockedPass123!"
        )
        blocked.is_blocked = True
        blocked.save(update_fields=["is_blocked"])
        inactive = User.objects.create_user(
            username="inactive",
            email="inactive@test.local",
            password="InactivePass123!",
            is_active=False,
        )
        self.client.force_login(self.seller)
        url = reverse("deals:profile_review_create", args=[blocked.pk])
        resp = self.client.post(url, {"rating": 5, "comment": "Отзыв"}, follow=True)
        self.assertContains(resp, "Нельзя оставить отзыв заблокированному")

        # Неактивный профиль виден только администратору, поэтому проверяем
        # отказ на этом профиле от лица администратора.
        admin = User.objects.create_superuser(
            username="rev_admin", email="rev_admin@test.local", password="AdminPass123!"
        )
        self.client.force_login(admin)
        url = reverse("deals:profile_review_create", args=[inactive.pk])
        resp = self.client.post(url, {"rating": 5, "comment": "Отзыв"}, follow=True)
        self.assertContains(resp, "Нельзя оставить отзыв заблокированному")
        self.assertFalse(Review.objects.filter(author=self.seller).exists())
        self.assertFalse(Review.objects.filter(author=admin).exists())

    def test_cooldown_after_delete_and_after_three_minutes(self):
        self.client.force_login(self.seller)
        self.client.post(self.url, {"rating": 5, "comment": "Первый"})
        review = Review.objects.get(author=self.seller, target=self.buyer)
        self.client.post(reverse("deals:review_delete_own", args=[review.pk]))

        resp = self.client.post(self.url, {"rating": 5, "comment": "Сразу"}, follow=True)
        self.assertContains(resp, "Новый отзыв этому пользователю можно оставить через")
        self.assertEqual(Review.objects.filter(author=self.seller, target=self.buyer).count(), 0)

        future = timezone.now() + timedelta(seconds=181)
        with patch("django.utils.timezone.now", return_value=future):
            resp = self.client.post(self.url, {"rating": 4, "comment": "Через 3 минуты"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Review.objects.filter(author=self.seller, target=self.buyer).count(), 1)


class ReviewUniqueIndexTests(TestCase):
    """Старые данные не трогаются: БД по-прежнему ограничивает отзывы по сделке."""

    def test_duplicate_review_for_same_deal_rejected(self):
        seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        deal = _make_confirmed_deal(seller, buyer)
        Review.objects.create(deal=deal, author=seller, target=buyer, rating=5, comment="Хорошо")
        with self.assertRaises(IntegrityError):
            Review.objects.create(
                deal=deal, author=seller, target=buyer, rating=1, comment="Повтор"
            )

    def test_old_duplicate_profile_reviews_are_kept(self):
        author = User.objects.create_user(
            username="author", email="author@test.local", password="AuthorPass123!"
        )
        target = User.objects.create_user(
            username="target", email="target@test.local", password="TargetPass123!"
        )
        Review.objects.create(author=author, target=target, rating=4, comment="Первый")
        Review.objects.create(author=author, target=target, rating=3, comment="Второй")
        self.assertEqual(Review.objects.filter(author=author, target=target).count(), 2)


class ReviewOwnershipTests(TestCase):
    """
    Чужой отзыв нельзя править, удалять или жаловаться на него; удаление
    администратором доступно только по POST; отзыв на профиль может оставить
    любой вошедший пользователь, кроме владельца профиля.
    """

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="rev_seller",
            email="rev_seller@test.local",
            password="SellerPass123!",
            first_name="Продавец",
        )
        cls.buyer = User.objects.create_user(
            username="rev_buyer",
            email="rev_buyer@test.local",
            password="BuyerPass123!",
            first_name="Покупатель",
        )
        cls.stranger = User.objects.create_user(
            username="rev_stranger",
            email="rev_stranger@test.local",
            password="StrangerPass123!",
            first_name="Посторонний",
        )
        cls.admin = User.objects.create_user(
            username="rev_admin",
            email="rev_admin@test.local",
            password="AdminPass123!",
        )
        cls.admin.role = User.Role.ADMIN
        cls.admin.save(update_fields=["role"])

        cls.ad = Ad.objects.create(
            seller=cls.seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=100,
            shipping_conditions="Самовывоз",
            payment_method="cash",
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
            status=RequestStatus.ACTIVE,
        )
        cls.match = Match.objects.create(
            ad=cls.ad,
            request=cls.req,
            status=MatchStatus.CONFIRMED,
            seller_confirmed=True,
            buyer_confirmed=True,
        )
        cls.deal = Deal.objects.create(
            match=cls.match, amount=Decimal("100.00"), volume=Decimal("100"), unit="kg"
        )

    def _review(self):
        return Review.objects.create(
            author=self.buyer, target=self.seller, rating=5, comment="Отлично"
        )

    def test_reviewer_updates_own_review(self):
        review = self._review()
        self.client.force_login(self.buyer)
        resp = self.client.post(
            reverse("deals:review_update", args=[review.pk]),
            {
                "rating": 4,
                "comment": "Хорошо",
            },
        )
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.seller.pk]))
        review.refresh_from_db()
        self.assertEqual(review.rating, 4)
        self.assertEqual(review.comment, "Хорошо")

    def test_stranger_cannot_update_foreign_review(self):
        review = self._review()
        self.client.force_login(self.stranger)
        resp = self.client.post(
            reverse("deals:review_update", args=[review.pk]),
            {
                "rating": 1,
                "comment": "Взлом",
            },
        )
        self.assertEqual(resp.status_code, 403)
        review.refresh_from_db()
        self.assertEqual(review.rating, 5)

    def test_stranger_cannot_delete_foreign_review(self):
        review = self._review()
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("deals:review_delete_own", args=[review.pk]))
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Review.objects.filter(pk=review.pk).exists())

    def test_author_deletes_own_review_by_post_only(self):
        review = self._review()
        self.client.force_login(self.buyer)
        get_resp = self.client.get(reverse("deals:review_delete_own", args=[review.pk]))
        self.assertEqual(get_resp.status_code, 405)
        self.assertTrue(Review.objects.filter(pk=review.pk).exists())
        post_resp = self.client.post(reverse("deals:review_delete_own", args=[review.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.assertFalse(Review.objects.filter(pk=review.pk).exists())

    def test_admin_delete_requires_post_and_is_logged(self):
        review = self._review()
        self.client.force_login(self.admin)
        get_resp = self.client.get(reverse("deals:review_delete", args=[review.pk]))
        self.assertEqual(get_resp.status_code, 405)
        post_resp = self.client.post(reverse("deals:review_delete", args=[review.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.assertFalse(Review.objects.filter(pk=review.pk).exists())
        entry = AuditLog.objects.filter(
            action="review.delete_by_admin", target_id=review.pk
        ).first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.actor, self.admin)

    def test_regular_user_cannot_admin_delete_review(self):
        review = self._review()
        self.client.force_login(self.stranger)
        resp = self.client.post(reverse("deals:review_delete", args=[review.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("core:home"))
        self.assertTrue(Review.objects.filter(pk=review.pk).exists())

    def test_only_review_target_may_report(self):
        review = self._review()
        self.client.force_login(self.stranger)
        resp = self.client.post(
            reverse("deals:review_report", args=[review.pk]), {"reason": "спам"}
        )
        self.assertEqual(resp.status_code, 403)
        review.refresh_from_db()
        self.assertFalse(review.reported)

    def test_target_reports_review_and_admin_is_notified(self):
        review = self._review()
        self.client.force_login(self.seller)
        resp = self.client.post(
            reverse("deals:review_report", args=[review.pk]), {"reason": "оскорбление"}
        )
        self.assertEqual(resp.status_code, 302)
        review.refresh_from_db()
        self.assertTrue(review.reported)
        self.assertEqual(review.report_reason, "оскорбление")
        self.assertTrue(Complaint.objects.filter(object_id=review.pk).exists())

    def test_anonymous_cannot_create_profile_review(self):
        resp = self.client.post(
            reverse("deals:profile_review_create", args=[self.seller.pk]),
            {"rating": 5, "comment": "аноним"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])

    def test_user_without_deal_can_leave_review(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(
            reverse("deals:profile_review_create", args=[self.seller.pk]),
            {"rating": 1, "comment": "без сделки"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Review.objects.filter(author=self.stranger, target=self.seller).exists())

    def test_other_user_can_leave_review(self):
        self.client.force_login(self.seller)
        resp = self.client.post(
            reverse("deals:profile_review_create", args=[self.buyer.pk]),
            {"rating": 5, "comment": "Приятный покупатель"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Review.objects.filter(author=self.seller, target=self.buyer).exists())

    def test_reported_reviews_list_is_admin_only(self):
        review = self._review()
        review.reported = True
        review.save(update_fields=["reported"])
        self.client.force_login(self.seller)
        self.assertEqual(self.client.get(reverse("deals:reported_reviews")).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("deals:reported_reviews")).status_code, 200)


class ReviewActionsTemplateTests(TestCase):
    """Общее меню «⋮» и звёзды отзыва (partials/review_actions.html,
    partials/stars.html): набор пунктов зависит от роли зрителя, а оценка
    выводится одним и тем же span во всех списках."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="ra_seller",
            email="ra_seller@test.local",
            password="SellerPass123!",
            first_name="Продавец",
        )
        cls.buyer = User.objects.create_user(
            username="ra_buyer",
            email="ra_buyer@test.local",
            password="BuyerPass123!",
            first_name="Покупатель",
        )
        cls.stranger = User.objects.create_user(
            username="ra_stranger",
            email="ra_stranger@test.local",
            password="StrangerPass123!",
            first_name="Посторонний",
        )
        cls.admin = User.objects.create_user(
            username="ra_admin",
            email="ra_admin@test.local",
            password="AdminPass123!",
        )
        cls.admin.role = User.Role.ADMIN
        cls.admin.save(update_fields=["role"])
        cls.review = Review.objects.create(
            author=cls.buyer, target=cls.seller, rating=4, comment="Нормально"
        )
        cls.profile_url = reverse("accounts:public_profile", args=[cls.seller.pk])

    def test_author_menu_offers_edit_and_delete(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(self.profile_url)
        self.assertContains(resp, f"editReviewModal{self.review.pk}")
        self.assertContains(resp, reverse("deals:review_delete_own", args=[self.review.pk]))
        self.assertNotContains(resp, f"reportReviewModal{self.review.pk}")
        self.assertTemplateUsed(resp, "partials/modal.html")
        self.assertTemplateUsed(resp, "partials/modal_review_edit.html")

    def test_target_menu_offers_report(self):
        self.client.force_login(self.seller)
        resp = self.client.get(self.profile_url)
        self.assertContains(resp, f"reportReviewModal{self.review.pk}")
        self.assertContains(resp, reverse("deals:review_report", args=[self.review.pk]))
        self.assertNotContains(resp, f"editReviewModal{self.review.pk}")
        self.assertTemplateUsed(resp, "partials/modal.html")
        self.assertTemplateUsed(resp, "partials/modal_reason.html")

    def test_admin_menu_offers_admin_delete(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.profile_url)
        self.assertContains(resp, reverse("deals:review_delete", args=[self.review.pk]))

    def test_stranger_sees_no_menu(self):
        self.client.force_login(self.stranger)
        resp = self.client.get(self.profile_url)
        self.assertNotContains(resp, f"editReviewModal{self.review.pk}")
        self.assertNotContains(resp, f"reportReviewModal{self.review.pk}")
        self.assertNotContains(resp, "⋮")

    def test_stars_share_warning_colour(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(self.profile_url)
        self.assertContains(resp, '<span class="text-warning text-nowrap">★★★★☆</span>')

    def test_star_input_shared_by_profile_form_and_edit_modal(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(self.profile_url)
        self.assertContains(resp, 'id="star1"')
        self.assertContains(resp, f'id="editStar{self.review.pk}1"')
        self.assertEqual(resp.content.decode().count('name="rating"'), 10)
