"""
core/normalize.py — приведение контактов к каноническому виду.

Значения пользователя не перезаписываются: функции нужны для сравнения
(уникальность, чёрный список) и для возврата канонического номера из формы.
Ошибки raising ValueError с готовым текстом для поля формы.
"""

import re
import unicodedata
from decimal import Decimal

from .limits import NUMERIC_CLEANED_MAX_LENGTH, NUMERIC_INPUT_MAX_LENGTH

PHONE_STRIP_RE = re.compile(r"[\s()\-.]")
PHONE_SYMBOLS_MESSAGE = "В номере телефона допустимы только цифры и знак «+» в начале"

_WHITESPACE_RUN = re.compile(r"\s+")
_THOUSANDS_WHOLE = re.compile(r"^\d{1,3}(?: \d{3})+$")
_DIGITS_ONLY = re.compile(r"^\d+$")


def normalize_phone(value):
    """«8 029 111-22-33» → «+375291112233»; неверный ввод → ValueError."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    cleaned = PHONE_STRIP_RE.sub("", raw).replace("+", "")
    if any(not digit.isdigit() for digit in cleaned) or "+" in raw[1:]:
        raise ValueError(PHONE_SYMBOLS_MESSAGE)
    digits = cleaned
    if not 8 <= len(digits) <= 15:
        raise ValueError(f"Номер телефона должен содержать от 8 до 15 цифр (введено {len(digits)})")
    # Беларусь: и «8029…», и «37529…» означают один и тот же номер.
    if len(digits) == 11 and digits.startswith("80"):
        digits = "375" + digits[2:]
    return f"+{digits}"


def normalize_email(value):
    """Нижний регистр без «+тега»; для gmail ещё и без точек в локальной части."""
    email = str(value or "").strip().lower()
    if "@" not in email:
        return email
    local, domain = email.rsplit("@", 1)
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def normalize_decimal_text(value):
    """Привести число к строке «12500.5» или вернуть None, если это не число.

    Допускаются пробелы (в том числе неразрывные) по краям и внутри как
    разделители тысяч («12 500»), запятая или точка как десятичный разделитель,
    ведущий «+» и «-» (отрицательные значения отклонят сами поля). Научная
    запись, буквы, единицы измерения, NaN и Infinity возвращают None.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        text = format(value, "f")
    else:
        text = str(value)
    raw = unicodedata.normalize("NFC", text)
    # Ограничение длины считается до разбора и включает пробелы.
    if len(raw) > NUMERIC_INPUT_MAX_LENGTH:
        return None
    text = raw.strip()
    if not text or not any(char.isdigit() for char in text):
        return None
    # Внутренние пробельные символы (включая \u00a0, \u2009, \u202f) — в один пробел.
    text = _WHITESPACE_RUN.sub(" ", text)

    sign = ""
    if text.startswith("+"):
        text = text[1:]
    elif text.startswith("-"):
        sign = "-"
        text = text[1:]
    if not text:
        return None

    # Десятичный разделитель — запятая или точка, не более одного.
    if text.count(",") + text.count(".") > 1:
        return None
    if "," in text:
        whole, fraction = text.split(",", 1)
    elif "." in text:
        whole, fraction = text.split(".", 1)
    else:
        whole, fraction = text, None

    if whole == "":
        whole_digits = ""
    elif " " in whole:
        if not _THOUSANDS_WHOLE.match(whole):
            return None
        whole_digits = whole.replace(" ", "")
    elif _DIGITS_ONLY.match(whole):
        whole_digits = whole
    else:
        return None

    if fraction is not None and fraction != "" and not _DIGITS_ONLY.match(fraction):
        return None
    if whole_digits == "":
        # «,5» и «.5» — это 0.5, а «.» и «,» числом не являются.
        if not fraction:
            return None
        whole_digits = "0"

    cleaned = f"{sign}{whole_digits}"
    if fraction:
        cleaned = f"{cleaned}.{fraction}"
    if len(cleaned) > NUMERIC_CLEANED_MAX_LENGTH:
        return None
    return cleaned
