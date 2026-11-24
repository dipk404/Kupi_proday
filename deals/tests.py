from decimal import Decimal
from importlib import import_module

from django.apps import apps as global_apps
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from buyrequests.models import BuyRequest, RequestStatus
from core.formatting import money
from core.models import AuditLog, Complaint
from matching.models import Match, MatchStatus

from .models import Deal, Review

backfill_deal_volume = import_module(
    "deals.migrations.0007_deal_unit_deal_volume"
).backfill_deal_volume


class DealVolumeTests(TestCase):
    """Сделка хранит объём и единицу; объём/единицы берутся у объявления."""

    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="vol_seller",
            email="vol_seller@test.local",
            password="SellerPass123!",
        )
        cls.buyer = User.objects.create_user(
            username="vol_buyer",
            email="vol_buyer@test.local",
            password="BuyerPass123!",
        )

    def _pair(self, ad_volume=100, ad_unit="kg", req_volume=60, req_unit="kg"):
        ad = Ad.objects.create(
            seller=self.seller,
            product_name="Пшеница",
            volume=ad_volume,
            unit=ad_unit,
            price=50,
            payment_method="cash",
            contact="+375000000000",
            status=AdStatus.PUBLISHED,
        )
        req = BuyRequest.objects.create(
            buyer=self.buyer,
            product_name="Пшеница",
            volume=req_volume,
            unit=req_unit,
            price_min=40,
            price_max=60,
            payment_method="cash",
            contact="+375000000001",
            status=RequestStatus.ACTIVE,
        )
        match = Match.objects.create(ad=ad, request=req, status=MatchStatus.CONFIRMED)
        return ad, req, match

    def test_deal_has_no_archive_method(self):
        # Архивирование теперь выполняется по правилам частичной сделки.
        self.assertFalse(hasattr(Deal, "archive"))

    def test_deal_str_contains_volume_unit_and_amount(self):
        ad, req, match = self._pair()
        deal = Deal.objects.create(match=match, amount=3000, volume=60, unit="kg")
        self.assertIn("60", str(deal))
        self.assertIn("кг", str(deal))
        self.assertIn("3000", str(deal))

    def test_volume_and_unit_are_required(self):
        ad, req, match = self._pair()
        deal = Deal(match=match, amount=3000)
        with self.assertRaises(IntegrityError):
            deal.save()

    def test_backfill_fills_min_volume_and_ad_unit(self):
        ad, req, match = self._pair()
        deal = Deal.objects.create(match=match, amount=3000, volume=0, unit="kg")
        Deal.objects.filter(pk=deal.pk).update(volume=0, unit="kg")

        backfill_deal_volume(global_apps, None)

        deal.refresh_from_db()
        self.assertEqual(deal.volume, 60)
        self.assertEqual(deal.unit, "kg")

    def test_backfill_keeps_amount_unchanged(self):
        ad, req, match = self._pair()
        deal = Deal.objects.create(match=match, amount=1234.56, volume=0, unit="kg")

        backfill_deal_volume(global_apps, None)

        deal.refresh_from_db()
        self.assertEqual(deal.amount, Decimal("1234.56"))

    def test_archive_page_shows_volume_and_unit(self):
        ad, req, match = self._pair()
        Deal.objects.create(match=match, amount=3000, volume=60, unit="kg")
        self.client.force_login(self.seller)
        resp = self.client.get(reverse("core:archive"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "60")


class DealReviewsAccessTests(TestCase):
    """Отзывы сделки видны только участникам и администраторам."""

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
        cls.admin = User.objects.create_superuser(
            username="root", email="root@test.local", password="RootPass123!"
        )
        ad = Ad.objects.create(
            seller=cls.seller,
            product_name="Яблоки сорт Фуджи",
            volume=100,
            unit="kg",
            price=50,
            payment_method="cash",
            contact="+375000000000",
            status=AdStatus.PUBLISHED,
        )
        req = BuyRequest.objects.create(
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
        match = Match.objects.create(ad=ad, request=req, status=MatchStatus.CONFIRMED)
        cls.deal = Deal.objects.create(match=match, amount=3000, volume=60, unit="kg")
        cls.url = reverse("deals:deal_reviews", args=[cls.deal.pk])

    def test_participant_can_view(self):
        self.client.force_login(self.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

    def test_other_participant_can_view(self):
        self.client.force_login(self.buyer)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

    def test_admin_can_view(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

    def test_amount_is_formatted_locally(self):
        self.client.force_login(self.seller)
        resp = self.client.get(self.url)
        self.assertContains(resp, money(self.deal.amount))
        self.assertNotContains(resp, "3000.00 руб.")

    def test_outsider_gets_403(self):
        self.client.force_login(self.outsider)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 403)

    def test_outsider_cannot_create_review(self):
        self.client.force_login(self.outsider)
        resp = self.client.post(self.url, {"rating": 5, "comment": "ok"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(Review.objects.count(), 0)

    def test_participant_can_create_review(self):
        self.client.force_login(self.seller)
        resp = self.client.post(self.url, {"rating": 5, "comment": "Всё отлично"})
        self.assertRedirects(resp, self.url)
        review = Review.objects.get(deal=self.deal)
        self.assertEqual(review.author, self.seller)
        self.assertEqual(review.target, self.buyer)


class ReviewComplaintTests(TestCase):
    """Жалоба на отзыв — только POST, одна на пользователя, не повторяется."""

    def setUp(self):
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

    def test_report_once_then_blocked(self):
        self.client.force_login(self.target)
        resp = self.client.post(self.url, {"reason": "Спам"})
        self.assertEqual(resp.status_code, 302)
        self.review.refresh_from_db()
        self.assertTrue(self.review.reported)
        self.assertTrue(
            Complaint.objects.filter(user=self.target, object_id=self.review.pk).exists()
        )

        resp = self.client.post(self.url, {"reason": "Снова спам"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            Complaint.objects.filter(user=self.target, object_id=self.review.pk).count(),
            1,
        )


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


class ProfileReviewParticipantTests(TestCase):
    """Отзыв на профиль — только участникам подтверждённой сделки, только POST."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="seller", email="seller@test.local", password="SellerPass123!"
        )
        self.buyer = User.objects.create_user(
            username="buyer", email="buyer@test.local", password="BuyerPass123!"
        )
        self.other = User.objects.create_user(
            username="other", email="other@test.local", password="OtherPass123!"
        )
        _make_confirmed_deal(self.seller, self.buyer)
        self.url = reverse("deals:profile_review_create", args=[self.buyer.pk])

    def tearDown(self):
        from django.core.cache import cache

        cache.clear()

    def test_get_returns_405(self):
        self.client.force_login(self.seller)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    def test_participant_can_leave_profile_review(self):
        self.client.force_login(self.seller)
        resp = self.client.post(self.url, {"rating": 5, "comment": "Отличный покупатель"})
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.buyer.pk]))
        review = Review.objects.get(author=self.seller, target=self.buyer)
        self.assertIsNone(review.deal)

    def test_non_participant_cannot_leave_profile_review(self):
        self.client.force_login(self.other)
        resp = self.client.post(self.url, {"rating": 5, "comment": "Кто это?"})
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.buyer.pk]))
        self.assertFalse(Review.objects.filter(target=self.buyer).exists())

    def test_self_review_forbidden(self):
        self.client.force_login(self.seller)
        url = reverse("deals:profile_review_create", args=[self.seller.pk])
        resp = self.client.post(url, {"rating": 5, "comment": "Себе"})
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.seller.pk]))
        self.assertFalse(Review.objects.filter(author=self.seller, target=self.seller).exists())

    def test_invalid_rating_rejected(self):
        self.client.force_login(self.seller)
        resp = self.client.post(self.url, {"rating": 9, "comment": "девять"})
        self.assertRedirects(resp, reverse("accounts:public_profile", args=[self.buyer.pk]))
        self.assertFalse(Review.objects.filter(target=self.buyer).exists())


class ReviewUniqueIndexTests(TestCase):
    """Одна сделка — не более одного отзыва от автора; отзывы без сделки — сколько угодно."""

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

    def test_multiple_profile_reviews_without_deal_allowed(self):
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
    администратором доступно только по POST; отзыв на профиль доступен
    только участнику подтверждённой сделки.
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

    def test_user_without_deal_cannot_leave_review(self):
        self.client.force_login(self.stranger)
        resp = self.client.post(
            reverse("deals:profile_review_create", args=[self.seller.pk]),
            {"rating": 1, "comment": "не по сделке"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Review.objects.filter(author=self.stranger).exists())

    def test_deal_participants_can_leave_review(self):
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
