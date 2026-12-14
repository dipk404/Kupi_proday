"""
core/limits.py — единые границы полей ввода и понятные сообщения об ошибках.

Лимиты задаются здесь, а не в models.py: менять модели ради длины строки
означало бы создавать миграции. Формы, сериализаторы и представления читают
одни и те же константы, поэтому сервер, HTML-атрибуты и API не расходятся.
"""

import math

BANNED_REASON_MAX = 255
COMPANY_MAX = 100
COMPLAINT_COOLDOWN_SECONDS = 180
COMPLAINT_MAX_PER_OBJECT = 3
CONTACT_MAX = 100
EMAIL_MAX = 254
FIRST_NAME_MIN = 2
FIRST_NAME_MAX = 50
NOTE_MAX = 300
PASSWORD_MAX = 128
PRODUCT_NAME_MIN = 3
PRODUCT_NAME_MAX = 100
REVIEW_COOLDOWN_SECONDS = 180
SEARCH_MAX_LENGTH = 100
SEARCH_MIN_LENGTH = 2
SEARCH_MAX_WORDS = 8
SEARCH_EMPTY_MESSAGE = (
    "Введите минимум 2 буквы или цифры для поиска (пробелы и знаки не считаются)"
)
SEARCH_OTHER_FILTERS = ("price_from", "price_to", "payment_method")
SHIPPING_MAX = 300
TEXT_MAX = 1500
USERNAME_MIN = 3
USERNAME_MAX = 30

BAN_DAYS_MIN = 1
BAN_DAYS_MAX = 36500
PAGE_SIZES = (10, 20, 50)

# Общие границы чисел. Значения совпадают с валидаторами моделей, но
# задаются здесь, чтобы фильтры, формы, API и HTML-атрибуты не расходились.
MAX_PRICE = 10_000_000
MAX_VOLUME = 100_000
# Длина исходной строки числа до разбора и длина после очистки (знаков).
NUMERIC_INPUT_MAX_LENGTH = 30
NUMERIC_CLEANED_MAX_LENGTH = 20
INT_PARAM_MAX_LENGTH = 10

AD_CREATE_RATE = "10/h"
AD_UPDATE_RATE = "20/h"
REQUEST_CREATE_RATE = "10/h"
REQUEST_UPDATE_RATE = "20/h"
LOGIN_IP_RATE = "30/10m"
LOGIN_USERNAME_RATE = "20/10m"

TOO_MANY_REQUESTS = "Слишком много запросов. Попробуйте позже."
TOO_MANY_LOGINS = "Слишком много попыток входа"


def build_error_messages(label, *, email=False, number=False, file=False, **limits):
    """Сообщения Django-поля с названием поля и причиной ошибки."""
    messages = {
        "required": f"Заполните поле «{label}»",
        "empty": f"Заполните поле «{label}»",
        "missing": f"Выберите файл в поле «{label}»",
        "invalid": f"Проверьте значение поля «{label}»",
        "max_length": (
            f"Поле «{label}» слишком длинное: максимум %(limit_value)s символов "
            "(введено %(show_value)s)"
        ),
        "min_length": f"Поле «{label}» слишком короткое: минимум %(limit_value)s символов",
        "max_value": f"Значение в поле «{label}» должно быть не больше %(limit_value)s",
        "min_value": f"Значение в поле «{label}» должно быть не меньше %(limit_value)s",
        "max_decimal_places": f"В поле «{label}» не более %(limit_value)s знаков после запятой",
        "max_digits": f"Слишком большое число в поле «{label}»",
        "max_whole_digits": f"Слишком большое число в поле «{label}»",
        "invalid_choice": f"Выберите в поле «{label}» значение из списка",
        "unique": f"Такое значение поля «{label}» уже занято",
        "invalid_image": "Файл не является изображением",
        "invalid_extension": "Допустимые форматы: JPEG, PNG, WEBP",
        "too_large": "Файл слишком большой: максимум 5 МБ",
        "image_too_large": "Размер изображения не больше 4000×4000 пикселей",
    }
    if email:
        messages["invalid"] = (
            f"Введите корректный e-mail в поле «{label}», например you@example.com"
        )
    elif number:
        messages["invalid"] = (
            f"В поле «{label}» введите число без единиц измерения, например 12,5"
        )
    elif file:
        messages["invalid"] = f"Выберите файл в поле «{label}»"
    return messages


def number_invalid_message(label):
    """Понятное сообщение для нечислового или слишком длинного числа."""
    return f"В поле «{label}» введите число без единиц измерения, например 12,5"


def format_wait(seconds):
    """«3 мин 5 с» — понятный остаток времени до следующей попытки."""
    left = max(1, math.ceil(seconds))
    return f"{left // 60} мин {left % 60} с"


def too_long_message(label, limit, actual):
    """«Поле «Причина» слишком длинное: максимум 1500 символов (введено 1501)»."""
    return f"Поле «{label}» слишком длинное: максимум {limit} символов (введено {actual})"


def too_short_message(label, minimum):
    return f"Поле «{label}» слишком короткое: минимум {minimum} символов"


def check_text(value, label, limit, *, required_message=None):
    """Проверка поля, обрабатываемого прямо в представлении (без формы)."""
    text = str(value or "").strip()
    if not text:
        if required_message is None:
            return f"Заполните поле «{label}»"
        return required_message
    if len(text) > limit:
        return too_long_message(label, limit, len(text))
    return ""


def other_filters_filled(data):
    """Есть ли среди цен и формы оплаты хотя бы одно непустое значение."""
    return any(str(data.get(name, "")).strip() for name in SEARCH_OTHER_FILTERS)


def validate_search(text):
    """Ошибка строки поиска или пустая строка, если поиск можно выполнять."""
    from core.search import validate_search_query

    _clean, error = validate_search_query(
        text,
        max_length=SEARCH_MAX_LENGTH,
        min_meaningful=SEARCH_MIN_LENGTH,
        max_words=SEARCH_MAX_WORDS,
    )
    return error
