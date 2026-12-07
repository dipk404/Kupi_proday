"""Тесты_req7: несколько способов оплаты в формах, фильтрах, API и сопоставлении."""

from decimal import Decimal
from importlib import import_module
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import User
from ads.models import Ad, AdStatus
from api.serializers import BuyRequestWriteSerializer
from buyrequests.forms import BuyRequestForm
from buyrequests.models import BuyRequest
from core.choices import (
    PaymentMethod,
    join_payment,
    payment_labels,
    payments_intersect,
    split_payment,
)
from matching.services import compare


class PaymentHelpersTests(SimpleTestCase):
    def test_canonical_values(self):
        self.assertEqual(
            list(PaymentMethod), [PaymentMethod.CASH, PaymentMethod.CARD, PaymentMethod.CASH_CARD]
        )
        self.assertEqual(PaymentMethod.CASH_CARD.value, "cash,card")
        self.assertEqual(PaymentMethod.CASH_CARD.label, "Наличные и карта")

    def test_split_join_and_labels(self):
        self.assertEqual(split_payment("cash"), ["cash"])
        self.assertEqual(split_payment("card"), ["card"])
        self.assertEqual(split_payment("card,cash"), ["cash", "card"])
        self.assertEqual(split_payment("cash,card"), ["cash", "card"])
        self.assertEqual(join_payment(["card", "cash"]), "cash,card")
        self.assertEqual(join_payment(["cash"]), "cash")
        self.assertEqual(payment_labels("cash,card"), "Наличные и карта")
        with self.assertRaises(ValueError):
            join_payment([])

    def test_intersection(self):
        self.assertTrue(payments_intersect("cash,card", "card"))
        self.assertTrue(payments_intersect("cash", "cash,card"))
        self.assertFalse(payments_intersect("cash", "card"))


class PaymentFormTests(TestCase):
    def form_data(self, **kwargs):
        data = {
            "product_name": "Яблоки",
            "volume": "100",
            "unit": "kg",
            "price_min": "80",
            "price_max": "120",
            "contact": "+375000000001",
            "note": "",
        }
        data.update(kwargs)
        return data

    def test_one_checkbox(self):
        form = BuyRequestForm(data=self.form_data(payment_method=["cash"]))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["payment_method"], "cash")

    def test_two_checkboxes_are_saved_as_canonical_string(self):
        form = BuyRequestForm(data=self.form_data(payment_method=["card", "cash"]))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["payment_method"], "cash,card")

    def test_no_checkbox_shows_error_with_field_name(self):
        form = BuyRequestForm(data=self.form_data())
        self.assertFalse(form.is_valid())
        self.assertIn("payment_method", form.errors)
        self.assertIn("Выберите хотя бы одну форму оплаты", str(form.errors["payment_method"]))

    def test_existing_combined_value_checks_both_boxes(self):
        from buyrequests.models import BuyRequest

        obj = BuyRequest(payment_method="cash,card")
        form = BuyRequestForm(instance=obj)
        self.assertEqual(form["payment_method"].value(), ["cash", "card"])

    def test_rendered_form_uses_bootstrap_checkboxes(self):
        form = BuyRequestForm()
        html = str(form["payment_method"])
        self.assertIn("form-check-input", html)
        self.assertIn("form-check-label", html)
        self.assertNotIn("Комбинированная", html)


class PaymentFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="pay_seller", email="pay_seller@test.local", password="SellerPass123!"
        )
        cls.both = Ad.objects.create(
            seller=cls.seller,
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=80,
            payment_method="cash,card",
            status=AdStatus.PUBLISHED,
        )
        cls.cash = Ad.objects.create(
            seller=cls.seller,
            product_name="Груши",
            volume=100,
            unit="kg",
            price=80,
            payment_method="cash",
            status=AdStatus.PUBLISHED,
        )

    def test_card_filter_finds_combined_value(self):
        resp = self.client.get(reverse("ads:list"), {"payment_method": "card"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual({obj.pk for obj in resp.context["ads"]}, {self.both.pk})

    def test_cash_filter_finds_combined_and_cash(self):
        resp = self.client.get(reverse("ads:list"), {"payment_method": "cash"})
        self.assertEqual({obj.pk for obj in resp.context["ads"]}, {self.both.pk, self.cash.pk})

    def test_filter_form_has_no_combined_choice(self):
        from ads.forms import AdFilterForm

        choices = dict(AdFilterForm().fields["payment_method"].choices)
        self.assertNotIn("combined", choices)
        self.assertNotIn("cash,card", choices)


class PaymentComparisonTests(SimpleTestCase):
    def make_objects(self, ad_payment, request_payment):
        ad = Ad(
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price=Decimal("80"),
            payment_method=ad_payment,
        )
        buy_request = BuyRequest(
            product_name="Яблоки",
            volume=100,
            unit="kg",
            price_min=Decimal("70"),
            price_max=Decimal("90"),
            payment_method=request_payment,
        )
        return ad, buy_request

    def test_shared_method_counts_as_match(self):
        ad, buy_request = self.make_objects("cash,card", "card")
        percentage, mismatches = compare(ad, buy_request)
        self.assertEqual(percentage, 100)
        self.assertNotIn("payment_method", mismatches)

    def test_disjoint_methods_are_reported_with_labels(self):
        ad, buy_request = self.make_objects("cash", "card")
        _, mismatches = compare(ad, buy_request)
        self.assertEqual(mismatches["payment_method"], {"buyer": "Карта", "seller": "Наличные"})

    def test_combined_label_in_comparison_row(self):
        from matching.views import _comparison_rows

        ad, buy_request = self.make_objects("cash,card", "card")
        fake_match = type("Match", (), {"ad": ad, "request": buy_request, "mismatches": {}})()
        rows = _comparison_rows(fake_match, {})
        payment_row = next(row for row in rows if row["name"] == "payment_method")
        self.assertEqual(payment_row["buyer"], "Карта")
        self.assertEqual(payment_row["seller"], "Наличные и карта")


class PaymentApiTests(SimpleTestCase):
    def payload(self, payment_method):
        return {
            "product_name": "Яблоки",
            "volume": "100",
            "unit": "kg",
            "price_min": "70",
            "price_max": "90",
            "payment_method": payment_method,
            "contact": "+375000000001",
        }

    def test_list_is_canonicalized(self):
        serializer = BuyRequestWriteSerializer(data=self.payload(["card", "cash"]))
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["payment_method"], "cash,card")

    def test_string_is_canonicalized(self):
        serializer = BuyRequestWriteSerializer(data=self.payload("card,cash"))
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["payment_method"], "cash,card")

    def test_combined_is_rejected(self):
        serializer = BuyRequestWriteSerializer(data=self.payload("combined"))
        self.assertFalse(serializer.is_valid())
        self.assertIn("payment_method", serializer.errors)
        self.assertIn("combined", str(serializer.errors["payment_method"]))


class PaymentMigrationTests(SimpleTestCase):
    def _migration(self, app, name):
        return import_module(f"{app}.migrations.{name}")

    def test_ads_migration_backfills_combined(self):
        migration = self._migration("ads", "0012_alter_ad_payment_method")
        model = mock.Mock()
        apps = mock.Mock()
        apps.get_model.return_value = model
        migration.convert_combined_payment_methods(apps, None)
        apps.get_model.assert_called_once_with("ads", "Ad")
        model.objects.filter.assert_any_call(payment_method="combined")
        model.objects.filter.return_value.update.assert_any_call(payment_method="cash,card")

    def test_buyrequests_migration_backfills_combined(self):
        migration = self._migration("buyrequests", "0014_alter_buyrequest_payment_method")
        model = mock.Mock()
        apps = mock.Mock()
        apps.get_model.return_value = model
        migration.convert_combined_payment_methods(apps, None)
        apps.get_model.assert_called_once_with("buyrequests", "BuyRequest")
        model.objects.filter.assert_any_call(payment_method="combined")
        model.objects.filter.return_value.update.assert_any_call(payment_method="cash,card")
