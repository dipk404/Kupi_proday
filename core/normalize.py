"""
core/normalize.py — приведение контактов к каноническому виду.

Значения пользователя не перезаписываются: функции нужны для сравнения
(уникальность, чёрный список) и для возврата канонического номера из формы.
Ошибки raising ValueError с готовым текстом для поля формы.
"""

import re

PHONE_STRIP_RE = re.compile(r"[\s()\-.]")
PHONE_SYMBOLS_MESSAGE = "В номере телефона допустимы только цифры и знак «+» в начале"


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
