"""
core/tests_security.py

Проверки защиты ввода и вывода: статический аудит опасных SQL/HTML/JS
конструкций, динамические SQL- и XSS-нагрузки, заголовки безопасности,
загрузка изображений, а также границы чисел, «Примечание» без одних цифр
и общая проверка обычного текста.
"""

import re
import time
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve, reverse
from rest_framework.exceptions import ValidationError as DrfValidationError

from accounts.forms import RegistrationForm, UserProfileForm
from accounts.models import SellerProfile, User
from ads.forms import AdFilterForm, AdForm
from ads.models import Ad, AdStatus, FavoriteAd, process_image
from api.serializers import AdWriteSerializer, BuyRequestWriteSerializer, price_field, volume_field
from buyrequests.forms import BuyRequestFilterForm, BuyRequestForm
from buyrequests.models import BuyRequest, FavoriteRequest, RequestStatus
from core.limits import MAX_PRICE, MAX_VOLUME
from core.models import AuditLog, Complaint
from core.params import parse_int
from core.test_utils import make_test_image
from core.validators import validate_not_digits_only, validate_plain_text
from deals.models import Review
from matching.models import Match
from notifications.models import Notification

SKIP_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "media",
    "migrations",
    "node_modules",
    "scripts",
    "staticfiles",
}

SQL_PATTERNS = (
    ".raw(",
    ".extra(",
    "RawSQL(",
    "cursor.execute(",
    "connection.cursor(",
)
SQL_WHITELIST = set()

JS_PATTERNS = (
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "eval(",
    "new Function",
)
JS_EVENT_ATTRIBUTE_RE = re.compile(r"setAttribute\(\s*['\"]on", re.IGNORECASE)

HTML_PATTERNS = (
    "|safe",
    "autoescape off",
    "mark_safe(",
    "format_html(",
)
SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
EVENT_RE = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
STYLE_RE = re.compile(r"\sstyle\s*=", re.IGNORECASE)
JS_URL_RE = re.compile(r"javascript:", re.IGNORECASE)

XSS = "<script>alert(1)</script>"
XSS_ESCAPED = "&lt;script&gt;alert(1)&lt;/script&gt;"

SQL_PAYLOADS = (
    "' OR '1'='1",
    '" OR ""="',
    "'; DROP TABLE ads_ad; --",
    "1; SELECT SLEEP(5)",
    "%",
    "_",
    "\\",
    "%' OR 1=1 --",
    "' UNION SELECT NULL,NULL --",
    "Robert'); DROP TABLE users;--",
)

XSS_PAYLOADS = (
    "<script>alert(1)</script>",
    '"><img src=x onerror=alert(1)>',
    "'-alert(1)-'",
    "<svg/onload=alert(1)>",
    "javascript:alert(1)",
    "{{7*7}}",
    "{% debug %}",
)
XSS_RAW = (
    "<script>alert(1)</script>",
    '"><img src=x onerror=alert(1)>',
    "<svg/onload=alert(1)>",
)


def project_files(suffix, *, below=None):
    """Файлы проекта с нужным расширением без служебных каталогов."""
    root = Path(below or settings.BASE_DIR)
    for path in root.rglob(f"*{suffix}"):
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.parts):
            continue
        yield path


def is_test_module(path):
    """Тестовые модули намеренно содержат строки-нагрузки."""
    return path.name.startswith("test")


def is_email_template(path):
    return "email" in path.name.lower() or path.parent.name.lower() == "email"


def web_templates():
    """HTML-шаблоны сайта: письма не подчиняются CSP и стилям страницы."""
    for path in project_files(".html"):
        if is_email_template(path):
            continue
        yield path


def valid_ad_data(**overrides):
    data = {
        "product_name": "Яблоки свежие",
        "volume": "500",
        "unit": "kg",
        "price": "80",
        "shipping_conditions": "",
        "payment_method": ["cash"],
        "contact": "+375000000000",
        "note": "",
    }
    data.update(overrides)
    return data


def valid_request_data(**overrides):
    data = {
        "product_name": "Яблоки",
        "volume": "300",
        "unit": "kg",
        "price_min": "70",
        "price_max": "90",
        "payment_method": ["card"],
        "contact": "+375000000001",
        "note": "",
    }
    data.update(overrides)
    return data


class StaticSafetyAuditTests(SimpleTestCase):
    """Исходники не должны содержать опасных SQL/HTML/JS-конструкций."""

    def test_no_raw_sql_outside_whitelist(self):
        offenders = []
        for path in project_files(".py"):
            if is_test_module(path) or path.name in SQL_WHITELIST:
                continue
            text = path.read_text(encoding="utf-8")
            for pattern in SQL_PATTERNS:
                if pattern in text:
                    offenders.append(f"{path.relative_to(settings.BASE_DIR)}: {pattern}")
        self.assertEqual(offenders, [])

    def test_templates_escape_data(self):
        offenders = []
        for path in web_templates():
            text = path.read_text(encoding="utf-8")
            for pattern in HTML_PATTERNS:
                if pattern in text:
                    offenders.append(f"{path.relative_to(settings.BASE_DIR)}: {pattern}")
        self.assertEqual(offenders, [])

    def test_all_templates_including_email_have_no_manual_unescaping(self):
        offenders = []
        for path in project_files(".html"):
            text = path.read_text(encoding="utf-8")
            for pattern in (
                "|safe",
                "|safeseq",
                "autoescape off",
                "autoescape false",
                "javascript:",
            ):
                if pattern in text:
                    offenders.append(f"{path.relative_to(settings.BASE_DIR)}: {pattern}")
        self.assertEqual(offenders, [])

    def test_mark_safe_and_format_html_only_in_reviewed_module(self):
        offenders = []
        for path in project_files(".py"):
            if is_test_module(path):
                continue
            text = path.read_text(encoding="utf-8")
            if "mark_safe(" in text or "format_html(" in text:
                relative = path.relative_to(settings.BASE_DIR).as_posix()
                if relative != "core/forms.py":
                    offenders.append(relative)
        self.assertEqual(offenders, [])

    def test_no_unsafe_js_html_sinks(self):
        offenders = []
        js_root = Path(settings.BASE_DIR) / "static" / "js"
        for path in js_root.rglob("*.js"):
            text = path.read_text(encoding="utf-8")
            for pattern in JS_PATTERNS:
                if pattern in text:
                    offenders.append(f"{path.name}: {pattern}")
            if JS_EVENT_ATTRIBUTE_RE.search(text):
                offenders.append(f"{path.name}: setAttribute on*")
        self.assertEqual(offenders, [])

    def test_web_templates_have_no_inline_scripts_or_styles(self):
        offenders = []
        for path in web_templates():
            text = path.read_text(encoding="utf-8")
            if SCRIPT_RE.search(text):
                offenders.append(f"{path.relative_to(settings.BASE_DIR)}: inline script")
            if EVENT_RE.search(text):
                offenders.append(f"{path.relative_to(settings.BASE_DIR)}: inline handler")
            if STYLE_RE.search(text):
                offenders.append(f"{path.relative_to(settings.BASE_DIR)}: inline style")
            if JS_URL_RE.search(text):
                offenders.append(f"{path.relative_to(settings.BASE_DIR)}: javascript: URL")
        self.assertEqual(offenders, [])


class SafeIntegerParsingTests(SimpleTestCase):
    """parse_int и конвертер адресов отсекают мусор и огромные числа."""

    def test_parse_int_rejects_garbage_and_long_values(self):
        self.assertIsNone(parse_int(None))
        self.assertIsNone(parse_int(""))
        self.assertIsNone(parse_int("abc"))
        self.assertIsNone(parse_int("9" * 30))
        self.assertIsNone(parse_int("0", minimum=1))
        self.assertIsNone(parse_int("11", maximum=10))
        self.assertEqual(parse_int("10", minimum=1, maximum=10), 10)

    def test_route_converter_limits_ids_to_eighteen_digits(self):
        self.assertEqual(resolve("/ads/123456789012345678/").kwargs["pk"], 123456789012345678)
        with self.assertRaises(Resolver404):
            resolve("/ads/" + "9" * 30 + "/")

    def test_huge_id_in_url_returns_404(self):
        huge = "9" * 30
        paths = [
            f"/ads/{huge}/",
            f"/requests/{huge}/",
            f"/accounts/users/{huge}/profile/",
            f"/matches/{huge}/",
            f"/notifications/{huge}/read/",
            f"/api/ads/{huge}/",
            f"/api/requests/{huge}/",
        ]
        for path in paths:
            with self.subTest(path=path[:40]):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)

    def test_huge_id_in_post_actions_returns_404(self):
        user = User.objects.create_user(
            username="huge_id_user", email="huge_id@test.local", password="SellerPass123!"
        )
        user.is_active = True
        user.email_confirmed = True
        user.save(update_fields=["is_active", "email_confirmed"])
        self.client.force_login(user)
        huge = "9" * 30
        actions = [
            f"/ads/{huge}/delete/",
            f"/ads/{huge}/archive/",
            f"/ads/{huge}/favorite/",
            f"/ads/{huge}/complain/",
            f"/ads/moderation/{huge}/approve/",
            f"/ads/moderation/{huge}/reject/",
            f"/ads/{huge}/admin-delete/",
            f"/requests/{huge}/delete/",
            f"/requests/{huge}/archive/",
            f"/requests/{huge}/favorite/",
            f"/requests/{huge}/complain/",
            f"/requests/moderation/{huge}/approve/",
            f"/requests/moderation/{huge}/reject/",
            f"/requests/{huge}/admin-delete/",
        ]
        for path in actions:
            with self.subTest(path=path[:50]):
                response = self.client.post(path, {"reason": "test"})
                self.assertIn(response.status_code, (302, 404))


class NumericBoundaryTests(TestCase):
    """Границы цены и объёма одинаковы в формах и API."""

    def test_filter_price_bounds_and_field_errors(self):
        for value in ("-1", "10000001", "9" * 1000):
            with self.subTest(value=value[:12]):
                form = AdFilterForm({"price_from": value})
                self.assertFalse(form.is_valid())
                self.assertIn("price_from", form.errors)
                self.assertTrue(any("Цена от" in message for message in form.errors["price_from"]))
                form = BuyRequestFilterForm({"price_to": value})
                self.assertFalse(form.is_valid())
                self.assertIn("price_to", form.errors)

    def test_filter_price_zero_and_max_are_allowed(self):
        for value in ("0", str(MAX_PRICE)):
            with self.subTest(value=value):
                form = AdFilterForm({"price_from": value, "price_to": value})
                self.assertNotIn("price_from", form.errors)
                self.assertNotIn("price_to", form.errors)

    def test_ad_form_volume_and_price_bounds(self):
        form = AdForm(
            data=valid_ad_data(volume="0.001", price="0"),
            files={"image": make_test_image()},
        )
        self.assertTrue(form.is_valid(), form.errors)
        form_max = AdForm(
            data=valid_ad_data(volume=str(MAX_VOLUME), price=str(MAX_PRICE)),
            files={"image": make_test_image()},
        )
        self.assertTrue(form_max.is_valid(), form_max.errors)
        for field, value in (
            ("volume", "100001"),
            ("volume", "100000.001"),
            ("volume", "0"),
            ("volume", "0.0009"),
            ("volume", "1e5"),
            ("volume", "NaN"),
            ("volume", "9" * 1000),
            ("price", "10000000.01"),
            ("price", "-1"),
            ("price", "1e999"),
            ("price", "9" * 1000),
        ):
            with self.subTest(field=field, value=value[:12]):
                form = AdForm(
                    data=valid_ad_data(**{field: value}),
                    files={"image": make_test_image()},
                )
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_buyrequest_form_numeric_boundaries(self):
        form = BuyRequestForm(
            data=valid_request_data(volume="0.001", price_min="0", price_max=str(MAX_PRICE))
        )
        self.assertTrue(form.is_valid(), form.errors)
        for field, value in (
            ("volume", "100001"),
            ("volume", "100000.001"),
            ("volume", "0"),
            ("price_min", "-1"),
            ("price_min", "10000000.01"),
            ("price_max", "-1"),
            ("price_max", "10000000.01"),
        ):
            with self.subTest(field=field, value=value):
                data = valid_request_data()
                data[field] = value
                form = BuyRequestForm(data=data)
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_api_decimal_fields_reject_overflow_and_non_finite(self):
        prices = price_field()
        volumes = volume_field()
        self.assertEqual(prices.run_validation(str(MAX_PRICE)), Decimal(MAX_PRICE))
        self.assertEqual(volumes.run_validation(str(MAX_VOLUME)), Decimal(MAX_VOLUME))
        for field, value in (
            (prices, "9" * 1000),
            (prices, "NaN"),
            (prices, "Infinity"),
            (prices, "-Infinity"),
            (prices, "1e999999"),
            (volumes, "100000.001"),
            (volumes, "0"),
            (volumes, "9" * 1000),
        ):
            with self.subTest(value=value[:12]):
                with self.assertRaises(DrfValidationError):
                    field.run_validation(value)

    def test_api_json_numeric_overflow_is_400(self):
        seller = User.objects.create_user(
            username="num_seller", email="num_seller@test.local", password="SellerPass123!"
        )
        self.client.force_login(seller)
        payload = {
            "product_name": "Яблоки",
            "volume": "5",
            "unit": "kg",
            "price": "10",
            "payment_method": "cash",
            "contact": "+375291112233",
        }
        bad_values = (
            {"volume": "9" * 1000},
            {"volume": "NaN"},
            {"volume": "1e999999"},
            {"volume": "100000.001"},
            {"price": "NaN"},
            {"price": "Infinity"},
            {"price": "1e999999"},
            {"price": "10000000.01"},
            {"price": 10**40},
            {"volume": 10**40},
        )
        url = reverse("api:my-ad-list")
        for bad in bad_values:
            with self.subTest(field=next(iter(bad)), value=str(next(iter(bad.values())))[:12]):
                response = self.client.post(
                    url,
                    {**payload, **bad, "image": make_test_image()},
                    format="multipart",
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("errors", response.data)
                self.assertFalse(Ad.objects.filter(seller=seller, product_name="Яблоки").exists())

    def test_invalid_page_and_page_size_do_not_crash(self):
        for value in ("abc", "-1", "99999999999999999999", "9" * 40):
            with self.subTest(param="page", value=value[:12]):
                response = self.client.get(reverse("ads:list"), {"page": value})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Некорректный номер страницы")
                self.assertEqual(response.context["page_obj"].number, 1)
            with self.subTest(param="page", value=value[:12]):
                response = self.client.get(reverse("api:ad-list"), {"page": value})
                self.assertIn(response.status_code, (400, 404))
        response = self.client.get(reverse("ads:list"), {"page": "1000"})
        self.assertEqual(response.status_code, 404)
        for value in ("abc", "1000", "9" * 40):
            with self.subTest(param="page_size", value=value[:12]):
                response = self.client.get(reverse("ads:list"), {"page_size": value})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Допустимые значения страницы")
            with self.subTest(param="page_size", value=value[:12]):
                response = self.client.get(reverse("api:ad-list"), {"page_size": value})
                self.assertEqual(response.status_code, 400)

    def test_ad_and_request_id_params_ignore_garbage(self):
        user = User.objects.create_user(
            username="param_user", email="param_user@test.local", password="ParamPass123!"
        )
        self.client.force_login(user)
        for value in ("abc", "999999999999999999999999"):
            with self.subTest(value=value[:12]):
                response = self.client.get(reverse("matching:list"), {"ad": value})
                self.assertEqual(response.status_code, 200)
                response = self.client.get(reverse("matching:list"), {"request": value})
                self.assertEqual(response.status_code, 200)


NOTE_DIGITS_ERROR = "Примечание не может состоять только из цифр и знаков"
NOTE_INVALID = ("12345", "123 456", "000", "1.5", "+375291112233", "12-34")
NOTE_VALID = ("Звоните после 18:00", "Партия 2024", "А1", "Я", "")


class NoteDigitsTests(TestCase):
    """«Примечание» не может состоять только из цифр и знаков."""

    def test_validator_message(self):
        message = f"{NOTE_DIGITS_ERROR}. Добавьте пояснение словами"
        for value in NOTE_INVALID:
            with self.subTest(value=value):
                with self.assertRaisesMessage(ValidationError, message):
                    validate_not_digits_only(value, "Примечание")
        for value in NOTE_VALID:
            with self.subTest(value=value):
                self.assertEqual(validate_not_digits_only(value, "Примечание"), value)

    def test_ad_and_request_forms_reject_digits_only_note(self):
        for value in NOTE_INVALID:
            with self.subTest(form="ad", value=value):
                form = AdForm(
                    data=valid_ad_data(note=value),
                    files={"image": make_test_image()},
                )
                self.assertFalse(form.is_valid())
                self.assertTrue(any(NOTE_DIGITS_ERROR in item for item in form.errors["note"]))
            with self.subTest(form="request", value=value):
                form = BuyRequestForm(data=valid_request_data(note=value))
                self.assertFalse(form.is_valid())
                self.assertTrue(any(NOTE_DIGITS_ERROR in item for item in form.errors["note"]))

    def test_forms_accept_note_with_words(self):
        for value in NOTE_VALID:
            with self.subTest(form="ad", value=value):
                form = AdForm(
                    data=valid_ad_data(note=value),
                    files={"image": make_test_image()},
                )
                self.assertTrue(form.is_valid(), form.errors)
            with self.subTest(form="request", value=value):
                form = BuyRequestForm(data=valid_request_data(note=value))
                self.assertTrue(form.is_valid(), form.errors)

    def test_api_note_rejects_digits_only(self):
        for serializer_class in (AdWriteSerializer, BuyRequestWriteSerializer):
            for value in NOTE_INVALID:
                with self.subTest(serializer=serializer_class.__name__, value=value):
                    field = serializer_class().fields["note"]
                    with self.assertRaises(DrfValidationError) as caught:
                        field.run_validation(value)
                    self.assertIn(NOTE_DIGITS_ERROR, str(caught.exception))
            for value in NOTE_VALID:
                with self.subTest(serializer=serializer_class.__name__, value=value):
                    field = serializer_class().fields["note"]
                    self.assertEqual(field.run_validation(value), value)

    def test_note_help_text_mentions_digits_rule(self):
        self.assertIn("одни цифры нельзя", AdForm().fields["note"].help_text.lower())
        self.assertIn("одни цифры нельзя", BuyRequestForm().fields["note"].help_text.lower())

    def test_note_hint_rendered_in_forms(self):
        seller = User.objects.create_user(
            username="note_hint_user",
            email="note_hint@test.local",
            password="SellerPass123!",
        )
        seller.is_active = True
        seller.email_confirmed = True
        seller.role = User.Role.SELLER
        seller.save(update_fields=["is_active", "email_confirmed", "role"])
        self.client.force_login(seller)

        ad_response = self.client.get(reverse("ads:add"))
        self.assertEqual(ad_response.status_code, 200)
        self.assertContains(ad_response, "одни цифры нельзя")

        buy_response = self.client.get(reverse("buyrequests:add"))
        self.assertEqual(buy_response.status_code, 200)
        self.assertContains(buy_response, "одни цифры нельзя")


class PlainTextValidationTests(TestCase):
    """Обычный текст: без HTML-тегов и скрытых символов, с нормализацией."""

    def test_html_tags_are_rejected(self):
        with self.assertRaisesMessage(ValidationError, "нельзя использовать символы < и >"):
            validate_plain_text("<b>Яблоки</b>", "Название")

    def test_hidden_characters_are_rejected(self):
        for hidden in ("\u200b", "\u202e", "\ufeff", "\u00ad"):
            with self.subTest(code=hex(ord(hidden))):
                with self.assertRaisesMessage(
                    ValidationError, "содержит скрытые управляющие символы"
                ):
                    validate_plain_text(f"Яблоки{hidden}", "Название")

    def test_text_is_normalized_and_common_symbols_allowed(self):
        self.assertEqual(
            validate_plain_text("  Яблоки   Гладкие  ", "Название"),
            "Яблоки Гладкие",
        )
        self.assertEqual(validate_plain_text("e\u0301", "Имя"), "\u00e9")
        allowed = "ООО «Ромашка», скидка 10% & доставка: +375 (29) 1-2-3!"
        self.assertEqual(validate_plain_text(allowed, "Условия"), allowed)

    def test_multiline_keeps_line_breaks(self):
        text = "Первая строка\n\nВторая строка"
        self.assertEqual(validate_plain_text(text, "Примечание", multiline=True), text)

    def test_forms_reject_html_and_hidden_characters(self):
        form = AdForm(
            data=valid_ad_data(product_name="<b>Яблоки</b>"),
            files={"image": make_test_image()},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("product_name", form.errors)
        form = AdForm(
            data=valid_ad_data(note="Привет\u200b"),
            files={"image": make_test_image()},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("note", form.errors)
        form = BuyRequestForm(data=valid_request_data(contact="<script>alert(1)</script>"))
        self.assertFalse(form.is_valid())
        self.assertIn("contact", form.errors)

    def test_profile_name_rejects_html(self):
        form = UserProfileForm(
            data={
                "first_name": "<b>Иван</b>",
                "email": "new-profile@test.local",
                "phone": "+375291234567",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("first_name", form.errors)

    def test_api_text_rejects_html_and_hidden_characters(self):
        product = AdWriteSerializer().fields["product_name"]
        with self.assertRaises(DrfValidationError):
            product.run_validation("<script>alert(1)</script>")
        note = AdWriteSerializer().fields["note"]
        with self.assertRaises(DrfValidationError):
            note.run_validation("Привет\u200b")
        self.assertEqual(
            note.run_validation("ООО «Ромашка» 10% & доставка"),
            "ООО «Ромашка» 10% & доставка",
        )
        self.assertEqual(
            validate_plain_text("ООО «Ромашка» O'Брайен & Ко 100%", "Условия"),
            "ООО «Ромашка» O'Брайен & Ко 100%",
        )


class SqlPayloadTests(TestCase):
    """SQL-нагрузки остаются текстом: ORM параметризован, LIKE экранирован."""

    def setUp(self):
        self.seller = User.objects.create_user(
            username="sql_seller", email="sql_seller@test.local", password="SellerPass123!"
        )
        self.buyer = User.objects.create_user(
            username="sql_buyer", email="sql_buyer@test.local", password="BuyerPass123!"
        )
        self.secret = self._ad("Секретное предложение")
        self.plain = self._ad("Обычные яблоки")

    def _ad(self, name):
        return Ad.objects.create(
            seller=self.seller,
            product_name=name,
            volume=100,
            unit="kg",
            price=10,
            shipping_conditions="Самовывоз",
            payment_method="cash",
            contact="+375000000000",
            status=AdStatus.PUBLISHED,
        )

    def test_search_payload_does_not_leak_or_modify_data(self):
        response = self.client.get(reverse("ads:list"), {"product": "' OR 1=1 --"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Ad.objects.count(), 2)
        self.assertNotContains(response, self.secret.product_name)
        self.assertNotContains(response, self.plain.product_name)

    def test_percent_and_underscore_are_literal_in_search(self):
        percent = self._ad("Скидка 100% на всё")
        almost = self._ad("Скидка 1000 на всё")
        response = self.client.get(reverse("ads:list"), {"product": "100%"})
        self.assertIn(percent, response.context["ads"])
        self.assertNotIn(almost, response.context["ads"])

        underscore = self._ad("A_C товар")
        other = self._ad("AXC товар")
        response = self.client.get(reverse("ads:list"), {"product": "A_C"})
        self.assertIn(underscore, response.context["ads"])
        self.assertNotIn(other, response.context["ads"])

    def test_sql_text_is_escaped_in_html(self):
        ad = self._ad("<script>alert(1)</script> ' OR '1'='1")
        response = self.client.get(reverse("ads:detail", args=[ad.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(XSS, response.content.decode("utf-8"))
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", response.content.decode("utf-8"))

    def test_payloads_in_public_search_do_not_break_pages(self):
        ad_count = Ad.objects.count()
        for payload in SQL_PAYLOADS:
            for name in ("ads:list", "buyrequests:list"):
                with self.subTest(payload=payload, page=name):
                    started = time.monotonic()
                    response = self.client.get(reverse(name), {"product": payload})
                    elapsed = time.monotonic() - started
                    self.assertIn(response.status_code, (200, 400))
                    self.assertLess(elapsed, 2.0)
                    self.assertEqual(Ad.objects.count(), ad_count)

    def test_payloads_in_api_search_do_not_break_pages(self):
        for payload in SQL_PAYLOADS:
            with self.subTest(payload=payload, endpoint="ad-list"):
                started = time.monotonic()
                response = self.client.get(reverse("api:ad-list"), {"search": payload})
                elapsed = time.monotonic() - started
                self.assertIn(response.status_code, (200, 400))
                self.assertLess(elapsed, 2.0)
            with self.subTest(payload=payload, endpoint="request-list"):
                started = time.monotonic()
                response = self.client.get(reverse("api:request-list"), {"search": payload})
                elapsed = time.monotonic() - started
                self.assertIn(response.status_code, (200, 400))
                self.assertLess(elapsed, 2.0)

    def test_payloads_in_admin_filters_do_not_break_pages(self):
        admin = User.objects.create_superuser(
            username="sql_admin",
            email="sql_admin@test.local",
            password="AdminPass123!",
        )
        self.client.force_login(admin)
        for payload in SQL_PAYLOADS:
            requests = (
                (reverse("accounts:user_list"), {"q": payload}),
                (reverse("core:audit_log"), {"actor": payload}),
                (reverse("core:audit_log"), {"target": payload}),
                (reverse("core:audit_log"), {"action": payload}),
            )
            for url, params in requests:
                with self.subTest(payload=payload, url=url, params=params):
                    started = time.monotonic()
                    response = self.client.get(url, params)
                    elapsed = time.monotonic() - started
                    self.assertIn(response.status_code, (200, 400))
                    self.assertLess(elapsed, 2.0)
        self.assertEqual(User.objects.count(), 3)

    def test_payloads_in_login_and_registration_fields_are_rejected(self):
        registration = RegistrationForm()
        for payload in SQL_PAYLOADS:
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    registration.fields["username"].clean(payload)
                response = self.client.post(
                    reverse("accounts:login"),
                    {"username": payload, "password": payload},
                )
                self.assertIn(response.status_code, (200, 400))
        self.assertEqual(User.objects.count(), 2)

    def test_payloads_in_allowed_text_fields_are_plain_text(self):
        for payload in SQL_PAYLOADS:
            with self.subTest(payload=payload):
                form = AdForm(
                    data=valid_ad_data(contact=payload, note=f"Пояснение {payload}"),
                    files={"image": make_test_image()},
                )
                form.is_valid()
                self.assertNotIn("contact", form.errors)
                self.assertNotIn("note", form.errors)
        self.assertEqual(Ad.objects.count(), 2)


def make_ad(seller, name, *, status=AdStatus.PUBLISHED, **kwargs):
    return Ad.objects.create(
        seller=seller,
        product_name=name,
        volume=100,
        unit="kg",
        price=10,
        shipping_conditions=kwargs.pop("shipping_conditions", ""),
        payment_method="cash",
        contact=kwargs.pop("contact", "+375000000000"),
        note=kwargs.pop("note", ""),
        status=status,
        **kwargs,
    )


def make_request(buyer, name, *, status=RequestStatus.ACTIVE, **kwargs):
    return BuyRequest.objects.create(
        buyer=buyer,
        product_name=name,
        volume=100,
        unit="kg",
        price_min=10,
        price_max=20,
        payment_method="cash",
        contact=kwargs.pop("contact", "+375000000001"),
        note=kwargs.pop("note", ""),
        status=status,
        **kwargs,
    )


class XssEscapingTests(TestCase):
    """Данные из ORM экранируются на всех страницах, где они выводятся."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="xss_admin",
            email="xss_admin@test.local",
            password="AdminPass123!",
            first_name=XSS_PAYLOADS[1],
        )
        self.seller = User.objects.create_user(
            username="xss_seller",
            email="xss_seller@test.local",
            password="SellerPass123!",
            first_name=XSS_PAYLOADS[5],
        )
        self.buyer = User.objects.create_user(
            username="xss_buyer",
            email="xss_buyer@test.local",
            password="BuyerPass123!",
        )
        SellerProfile.objects.update_or_create(
            user=self.seller, defaults={"company": XSS_PAYLOADS[5]}
        )
        note = " ".join(XSS_PAYLOADS[3:])
        self.ad = make_ad(
            self.admin,
            XSS_PAYLOADS[0],
            shipping_conditions=XSS_PAYLOADS[1],
            contact=XSS_PAYLOADS[2],
            note=note,
        )
        self.request_obj = make_request(
            self.buyer,
            XSS_PAYLOADS[0],
            contact=XSS_PAYLOADS[2],
            note=note,
        )
        self.mod_ad = make_ad(self.admin, XSS_PAYLOADS[0], status=AdStatus.MODERATION)
        self.mod_request = make_request(
            self.admin, XSS_PAYLOADS[0], status=RequestStatus.MODERATION
        )
        self.arch_ad = make_ad(self.admin, XSS_PAYLOADS[0], status=AdStatus.ARCHIVED)
        self.arch_request = make_request(self.admin, XSS_PAYLOADS[0], status=RequestStatus.ARCHIVED)
        self.match = Match.objects.create(ad=self.ad, request=self.request_obj)
        FavoriteAd.objects.create(user=self.admin, ad=self.ad)
        FavoriteRequest.objects.create(user=self.admin, request=self.request_obj)
        self.review = Review.objects.create(
            author=self.buyer,
            target=self.seller,
            rating=5,
            comment=XSS_PAYLOADS[3],
            reported=True,
            report_reason=XSS_PAYLOADS[2],
        )
        Notification.objects.create(
            user=self.admin,
            text=XSS_PAYLOADS[0],
            notif_type="system",
        )
        AuditLog.objects.create(
            actor=self.admin,
            action=XSS_PAYLOADS[1],
            target_type="ad",
            target_id=self.ad.pk,
            details={"note": XSS_PAYLOADS[0]},
        )
        Complaint.objects.create(
            user=self.buyer,
            content_type=ContentType.objects.get_for_model(Ad),
            object_id=self.mod_ad.pk,
            reason=XSS_PAYLOADS[3],
        )
        self.mod_ad.has_pending_complaint = True
        self.mod_ad.save(update_fields=["has_pending_complaint"])
        self.client.force_login(self.admin)

    def assert_safe(self, response):
        """Ни одна опасная нагрузка не выводится сырой, а имя в шапке экранировано."""
        content = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        for payload in XSS_RAW:
            self.assertNotIn(payload, content)
        lower = content.lower()
        self.assertNotIn("<script", lower)
        self.assertNotIn("<img", lower)
        self.assertNotIn("<svg", lower)
        self.assertNotIn('href="javascript:', lower)
        self.assertNotIn('src="javascript:', lower)
        self.assertNotIn(" onerror=", lower)
        self.assertNotIn(" onload=", lower)
        self.assertIn("&lt;img", content)

    def test_all_pages_escape_stored_payloads(self):
        pages = (
            ("core:home", None),
            ("ads:list", None),
            ("ads:my_ads", None),
            ("ads:detail", (self.ad.pk,)),
            ("buyrequests:list", None),
            ("buyrequests:my_requests", None),
            ("buyrequests:detail", (self.request_obj.pk,)),
            ("core:favorites", None),
            ("core:archive", None),
            ("accounts:public_profile", (self.seller.pk,)),
            ("accounts:settings", None),
            ("notifications:list", None),
            ("matching:list", None),
            ("matching:detail", (self.match.pk,)),
            ("ads:moderation", None),
            ("buyrequests:moderation", None),
            ("deals:reported_reviews", None),
            ("core:audit_log", None),
            ("accounts:user_list", None),
            ("core:admin_dashboard", None),
        )
        for name, args in pages:
            with self.subTest(page=name):
                url = reverse(name, args=args) if args else reverse(name)
                self.assert_safe(self.client.get(url))

    def test_template_markup_is_displayed_as_text(self):
        response = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        content = response.content.decode("utf-8")
        self.assertIn("{{7*7}}", content)
        self.assertIn("{% debug %}", content)

    def test_static_image_url_is_not_a_script_url(self):
        response = self.client.get(reverse("ads:detail", args=[self.ad.pk]))
        content = response.content.decode("utf-8")
        self.assertNotIn('src="javascript:', content.lower())
        self.assertNotIn('href="javascript:', content.lower())

    def test_notification_email_escapes_stored_payloads(self):
        from django.template.loader import render_to_string

        context = {
            "username": XSS_PAYLOADS[0],
            "notification_text": XSS_PAYLOADS[1],
            "notification_type": XSS_PAYLOADS[3],
            "notifications_url": "/accounts/notifications/",
        }
        html = render_to_string("accounts/email/notification.html", context)
        self.assertNotIn("<script", html.lower())
        self.assertNotIn("<img", html.lower())
        self.assertIn("&lt;script&gt;", html)
        text = render_to_string("accounts/email/notification.txt", context)
        self.assertIn("&lt;script&gt;", text)
        self.assertNotIn("<script", text.lower())
        self.assertNotIn("javascript:", html)


@override_settings(DEBUG=True, SECURE_SSL_REDIRECT=False)
class SecurityHeaderTests(TestCase):
    """CSP и стандартные заголовки не ослаблены."""

    def setUp(self):
        self.response = self.client.get(reverse("core:home"))

    def test_standard_headers(self):
        self.assertEqual(self.response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(self.response.headers.get("Referrer-Policy"), "no-referrer")
        self.assertIn(
            self.response.headers.get("X-Frame-Options"),
            ("DENY", "SAMEORIGIN"),
        )

    def test_content_security_policy(self):
        header = self.response.headers.get("Content-Security-Policy", "")
        self.assertTrue(header)
        directives = {}
        for part in header.split(";"):
            part = part.strip()
            if not part:
                continue
            name, _, values = part.partition(" ")
            directives[name.lower()] = values.split()
        script = directives.get("script-src", [])
        style = directives.get("style-src", [])
        self.assertEqual(style, ["'self'", "cdn.jsdelivr.net"])
        self.assertIn("'self'", script)
        self.assertIn("cdn.jsdelivr.net", script)
        self.assertNotIn("'unsafe-inline'", script)
        self.assertNotIn("*", script)
        self.assertNotIn("'unsafe-inline'", style)
        self.assertNotIn("*", style)
        allowed_script = {"'self'", "cdn.jsdelivr.net", settings.TURNSTILE_ORIGIN}
        self.assertTrue(set(script) <= allowed_script)
        self.assertEqual(directives.get("frame-ancestors"), ["'none'"])
        self.assertEqual(directives.get("object-src"), ["'none'"])
        self.assertEqual(directives.get("base-uri"), ["'self'"])


class ImageUploadHardeningTests(TestCase):
    """Поддельное изображение (SVG под именем .png) не проходит Pillow."""

    def test_svg_named_png_is_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            b"<script>alert(1)</script></svg>"
        )
        upload = SimpleUploadedFile("evil.png", svg, content_type="image/png")
        with self.assertRaisesMessage(ValidationError, "Файл не является корректным изображением"):
            process_image(upload)

    def test_valid_png_is_accepted(self):
        result = process_image(make_test_image())
        self.assertTrue(result.name.endswith(".png"))
