"""
core/validators.py — защита в глубину для текстовых полей.

Основная защита от SQL — параметризованные запросы Django ORM, от XSS —
автоэкранирование шаблонов и CSP. Здесь добавляется единая проверка ввода:
HTML-теги и скрытые управляющие символы отклоняются, текст нормализуется,
а «Примечание» не может состоять из одних цифр и знаков.

Валидатор намеренно не запрещает обычные кавычки, апострофы, амперсанд,
процент и слова вроде SELECT: это законный текст, а не признак инъекции.
"""

import unicodedata

from django.core.exceptions import ValidationError

# Диапазоны символов, которые не видны в интерфейсе, но могут менять
# направление текста или скрывать содержимое поля.
_HIDDEN_RANGES = (
    (0x200B, 0x200F),  # zero-width space/joiners, LRM/RLM
    (0x202A, 0x202E),  # LRE/RLE/PDF/LRO/RLO
    (0x2060, 0x2064),  # word joiner, invisible operators
    (0x2066, 0x2069),  # LRI/RLI/FSI/PDI
    (0xFEFF, 0xFEFF),  # BOM / zero-width no-break space
    (0x00AD, 0x00AD),  # soft hyphen
)

_ALLOWED_WHITESPACE = {"\n", "\r", "\t"}
_HTML_MESSAGE = "В поле «{label}» нельзя использовать символы < и > (HTML-теги)"
_HIDDEN_MESSAGE = "Поле «{label}» содержит скрытые управляющие символы"


def _is_hidden(char):
    code = ord(char)
    return any(start <= code <= end for start, end in _HIDDEN_RANGES)


def validate_plain_text(value, label, multiline=False):
    """Проверить и нормализовать обычное текстовое поле.

    Запрещает HTML-теги (<, >), управляющие и скрытые символы. В
    многострочных полях разрешены перевод строки и табуляция. Возвращает
    значение в Unicode NFC без лишних пробелов; для однострочных полей
    повторные пробелы схлопываются в один.
    """
    text = str(value or "")
    if "<" in text or ">" in text:
        raise ValidationError(_HTML_MESSAGE.format(label=label))

    for char in text:
        if _is_hidden(char):
            raise ValidationError(_HIDDEN_MESSAGE.format(label=label))
        if char in _ALLOWED_WHITESPACE and multiline:
            continue
        if unicodedata.category(char) == "Cc":
            raise ValidationError(_HIDDEN_MESSAGE.format(label=label))

    normalized = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.strip()
    if not multiline:
        normalized = " ".join(normalized.split())
    return normalized


def plain_text_error(value, label, multiline=False):
    """Текст ошибки для представлений, читающих request.POST напрямую."""
    try:
        validate_plain_text(value, label, multiline=multiline)
    except ValidationError as exc:
        return exc.messages[0]
    return ""


def validate_not_digits_only(value, label="Примечание"):
    """Необязательное поле не может состоять только из цифр и знаков."""
    text = str(value or "").strip()
    if text and not any(char.isalpha() for char in text):
        raise ValidationError(
            f"{label} не может состоять только из цифр и знаков. Добавьте пояснение словами"
        )
    return text
