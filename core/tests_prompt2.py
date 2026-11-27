"""
core/tests_prompt2.py

Проверки Промта 2 Части 6: единые лимиты, понятные ошибки, телефон,
запрет цифр и поиск по подстроке без SELECT при неверном запросе.
"""

from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.messages import get_messages
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.forms import RegistrationForm, UserProfileForm
from accounts.models import User
from ads.forms import AdFilterForm, AdForm
from ads.models import Ad, AdStatus
from api.serializers import BuyRequestWriteSerializer
from buyrequests.forms import BuyRequestForm
from buyrequests.models import BuyRequest, RequestStatus
from core.forms import RussianErrorMessagesMixin, validate_name_symbols
from core.limits import (
    FIRST_NAME_MAX,
    PASSWORD_MAX,
    PRODUCT_NAME_MAX,
    TEXT_MAX,
    build_error_messages,
    check_text,
    too_long_message,
    validate_search,
)
from core.normalize import normalize_email, normalize_phone
from core.search import product_search

HOST = "localhost"


def _selects_on(context, table):
    return [
        query["sql"]
        for query in context.captured_queries
        if query["sql"].upper().startswith("SELECT") and table in query["sql"]
    ]


class LimitsUnitTests(SimpleTestCase):
    def test_build_error_messages_mention_field_and_reason(self):
        messages = build_error_messages("Название", max_length=100, email=True)
        self.assertEqual(messages["required"], "Заполните поле «Название»")
        self.assertIn("%(limit_value)s символов", messages["max_length"])
        self.assertIn("you@example.com", messages["invalid"])

    def test_too_long_message_has_field_limit_and_actual_length(self):
        self.assertEqual(
            too_long_message("Причина", TEXT_MAX, TEXT_MAX + 1),
            "Поле «Причина» слишком длинное: максимум 1500 символов (введено 1501)",
        )

    def test_validate_search_boundaries(self):
        self.assertEqual(validate_search("арб"), "")
        self.assertIn("минимум 2 символа", validate_search("а"))
        self.assertIn("максимум 100 символов (введено 101)", validate_search("а" * 101))
        self.assertIn("не более 8 слов", validate_search(" ".join(["яблоки"] * 9)))

    def test_name_symbols_error_lists_digits_and_bad_symbol(self):
        with self.assertRaisesMessage(ValidationError, "найдены: 1, 5"):
            validate_name_symbols("Масло 15", "Название")
        with self.assertRaisesMessage(ValidationError, "недопустим символ «#»"):
            validate_name_symbols("Масло#", "Название")

    def test_manual_text_fields_check_limit_without_silent_truncation(self):
        self.assertEqual(
            check_text("А" * TEXT_MAX, "Комментарий", TEXT_MAX, required_message=""), ""
        )
        self.assertIn(
            "максимум 1500 символов (введено 1501)",
            check_text("А" * (TEXT_MAX + 1), "Комментарий", TEXT_MAX, required_message=""),
        )

    def test_all_forms_use_russian_error_mixin(self):
        for form_class in (AdForm, AdFilterForm, BuyRequestForm, RegistrationForm, UserProfileForm):
            with self.subTest(form=form_class.__name__):
                self.assertTrue(issubclass(form_class, RussianErrorMessagesMixin))


class PhoneNormalizationTests(SimpleTestCase):
    def test_known_belarus_numbers_are_canonical(self):
        cases = {
            "+375291112233": "+375291112233",
            "375291112233": "+375291112233",
            "80291112233": "+375291112233",
            "8 029 111-22-33": "+375291112233",
            "+375 (29) 111.22.33": "+375291112233",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone(raw), expected)

    def test_other_countries_only_get_a_plus(self):
        self.assertEqual(normalize_phone("4915123456789"), "+4915123456789")

    def test_invalid_symbols_and_length(self):
        for raw, message in (
            ("+375 29 111-22-33a", "только цифры и знак «+»"),
            ("3752911", "от 8 до 15 цифр (введено 7)"),
            ("3752911122334567", "от 8 до 15 цифр (введено 16)"),
            ("375+291112233", "только цифры и знак «+»"),
        ):
            with self.subTest(raw=raw):
                with self.assertRaisesMessage(ValueError, message):
                    normalize_phone(raw)

    def test_email_tag_is_ignored_for_blacklist_comparison(self):
        self.assertEqual(normalize_email("Victim+spam@Example.com"), "victim@example.com")
        self.assertEqual(normalize_email("v.i.c.t.i.m@gmail.com"), "victim@gmail.com")


class FormLimitsTests(SimpleTestCase):
    def test_product_name_accepts_limit_and_rejects_more(self):
        field = AdForm().fields["product_name"]
        field.clean("А" * PRODUCT_NAME_MAX)
        with self.assertRaisesMessage(ValidationError, "максимум 100 символов (введено 101)"):
            field.clean("А" * (PRODUCT_NAME_MAX + 1))
        with self.assertRaisesMessage(ValidationError, "найдены: 1, 5"):
            field.clean("Яйца С15")

    def test_first_name_rejects_digits_and_too_long_value(self):
        field = UserProfileForm().fields["first_name"]
        with self.assertRaisesMessage(ValidationError, "найдены: 2"):
            field.clean("Иван2")
        with self.assertRaisesMessage(ValidationError, f"максимум {FIRST_NAME_MAX} символов"):
            field.clean("А" * (FIRST_NAME_MAX + 1))

    def test_registration_username_is_ascii_only(self):
        field = RegistrationForm().fields["username"]
        field.clean("user.name+1")
        with self.assertRaisesMessage(ValidationError, "допустимы только латинские буквы"):
            field.clean("пользователь")

    def test_password_limit_is_128(self):
        field = RegistrationForm().fields["password1"]
        field.clean("A" * PASSWORD_MAX)
        with self.assertRaisesMessage(ValidationError, "максимум 128 символов (введено 129)"):
            field.clean("A" * (PASSWORD_MAX + 1))

    def test_html_attributes_come_from_the_shared_limits(self):
        ad_widget = str(AdForm()["product_name"])
        self.assertIn('maxlength="100"', ad_widget)
        self.assertIn('minlength="3"', ad_widget)
        self.assertIn('data-no-digits="true"', ad_widget)
        phone_widget = str(UserProfileForm()["phone"])
        self.assertIn('type="tel"', phone_widget)
        self.assertIn('inputmode="tel"', phone_widget)
        self.assertIn('maxlength="16"', phone_widget)
        self.assertIn('placeholder="+375291234567"', phone_widget)
        self.assertIn('maxlength="100"', str(AdFilterForm()["product"]))

    def test_assets_for_counters_and_input_masks_exist_and_are_connected(self):
        base = (settings.BASE_DIR / "templates" / "base.html").read_text(encoding="utf-8")
        for name in ("char-counter.js", "phone-input.js", "no-digits.js"):
            with self.subTest(js=name):
                self.assertIsNotNone(finders.find(f"js/{name}"))
                self.assertIn(f"js/{name}", base)
        css = Path(finders.find("css/site.css")).read_text(encoding="utf-8")
        self.assertIn(".char-counter", css)


class ProductSubstringSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.seller = User.objects.create_user(
            username="search_p2_seller",
            email="search_p2_seller@test.local",
            password="SearchPass123!",
        )
        cls.watermelons = [
            Ad.objects.create(
                seller=cls.seller,
                product_name="Арбуз Гладкий",
                volume=10,
                unit="kg",
                price=Decimal("10.00"),
                payment_method="cash",
                contact="+375291112233",
                status=AdStatus.PUBLISHED,
            ),
            Ad.objects.create(
                seller=cls.seller,
                product_name="Арбузы Сочные",
                volume=10,
                unit="kg",
                price=Decimal("10.00"),
                payment_method="cash",
                contact="+375291112233",
                status=AdStatus.PUBLISHED,
            ),
        ]
        BuyRequest.objects.create(
            buyer=cls.seller,
            product_name="Арбуз Гладкий",
            volume=10,
            unit="kg",
            price_min=Decimal("10.00"),
            price_max=Decimal("20.00"),
            payment_method="cash",
            contact="+375291112233",
            status=RequestStatus.ACTIVE,
        )

    def test_substring_in_middle_and_case_are_equivalent(self):
        for query in ("арб", "АРБ", "рбуз", "арбуз", "Арбуз", "арбузы"):
            with self.subTest(query=query):
                self.assertEqual(product_search(Ad.objects.all(), query).count(), 2)
                self.assertEqual(product_search(BuyRequest.objects.all(), query).count(), 1)

    def test_like_symbols_are_literal(self):
        self.assertEqual(product_search(Ad.objects.all(), "%").count(), 0)
        self.assertEqual(product_search(Ad.objects.all(), "_").count(), 0)

    def test_invalid_web_search_does_not_touch_ad_table(self):
        url = reverse("ads:list")
        with CaptureQueriesContext(connection) as context:
            resp = self.client.get(url, {"product": "а" * 101}, HTTP_HOST=HOST)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(_selects_on(context, "ads_ad"), [])
        self.assertContains(resp, "максимум 100 символов")

    def test_invalid_web_search_does_not_touch_request_table(self):
        url = reverse("buyrequests:list")
        with CaptureQueriesContext(connection) as context:
            resp = self.client.get(url, {"product": "а" * 101}, HTTP_HOST=HOST)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(_selects_on(context, "buyrequests_buyrequest"), [])
        self.assertContains(resp, "максимум 100 символов")

    def test_short_search_on_home_shows_error_without_redirect(self):
        with CaptureQueriesContext(connection) as context:
            resp = self.client.get(
                reverse("core:home"),
                {"product": "а", "q_submit": "1"},
                HTTP_HOST=HOST,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Введите минимум 2 символа для поиска")
        self.assertEqual(_selects_on(context, "ads_ad"), [])

    def test_api_invalid_search_is_400_with_field_error(self):
        for url in (reverse("api:ad-list"), reverse("api:request-list")):
            with self.subTest(url=url):
                resp = self.client.get(url, {"search": "а" * 101}, HTTP_HOST=HOST)
                self.assertEqual(resp.status_code, 400)
                self.assertIn("максимум 100 символов", resp.data["errors"]["search"][0])

    def test_api_invalid_page_size_is_400_with_field_error(self):
        resp = self.client.get(reverse("api:ad-list"), {"page_size": "500"}, HTTP_HOST=HOST)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.data["errors"]["page_size"][0],
            "Допустимые значения страницы: 10, 20, 50",
        )


class ApiWriteLimitTests(TestCase):
    def _payload(self, **kwargs):
        payload = {
            "product_name": "Яблоки свежие",
            "volume": "10.000",
            "unit": "kg",
            "price_min": "10.00",
            "price_max": "20.00",
            "payment_method": "cash",
            "contact": "+375291112233",
        }
        payload.update(kwargs)
        return payload

    def test_api_rejects_digits_in_product_name(self):
        serializer = BuyRequestWriteSerializer(data=self._payload(product_name="Яйца С1"))
        self.assertFalse(serializer.is_valid())
        self.assertIn("найдены: 1", serializer.errors["product_name"][0])

    def test_api_rejects_too_long_product_name(self):
        serializer = BuyRequestWriteSerializer(data=self._payload(product_name="А" * 101))
        self.assertFalse(serializer.is_valid())
        self.assertIn("максимум 100 символов", serializer.errors["product_name"][0])

    def test_api_accepts_product_name_at_the_limit(self):
        serializer = BuyRequestWriteSerializer(data=self._payload(product_name="А" * 100))
        self.assertTrue(serializer.is_valid(), serializer.errors)


class ManualFieldViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="manual_fields",
            email="manual_fields@test.local",
            password="AlicePass123!",
        )
        cls.owner = User.objects.create_user(
            username="manual_owner",
            email="manual_owner@test.local",
            password="AlicePass123!",
        )
        cls.ad = Ad.objects.create(
            seller=cls.owner,
            product_name="Яблоки свежие",
            volume=10,
            unit="kg",
            price=Decimal("10.00"),
            payment_method="cash",
            contact="+375291112233",
            status=AdStatus.PUBLISHED,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_long_complaint_reason_is_rejected_with_field_name_and_count(self):
        resp = self.client.post(
            reverse("ads:complain", args=[self.ad.pk]),
            {"reason": "А" * (TEXT_MAX + 1)},
            HTTP_HOST=HOST,
        )
        self.assertEqual(resp.status_code, 302)
        texts = [str(item) for item in get_messages(resp.wsgi_request)]
        self.assertTrue(
            any("Поле «Причина» слишком длинное: максимум 1500 символов" in text for text in texts),
            texts,
        )

    def test_long_password_on_profile_deletion_is_rejected(self):
        resp = self.client.post(
            reverse("accounts:profile_delete"),
            {"password": "A" * (PASSWORD_MAX + 1)},
            HTTP_HOST=HOST,
        )
        self.assertContains(resp, "Поле «Пароль» слишком длинное: максимум 128 символов")
