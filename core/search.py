"""
core/search.py — нормализация и поиск по названию товара.

Логика поиска осознанно не по слову, а по первым буквам слова, т. к.
точное совпадение было неочевидным для части пользователей (например,
«сыр» не находило «сырок»), но целое слово обязано быть в запросе хотя
бы по префиксу (4-5 символов или слово целиком). Поиск работает по AND
всем словам запроса. Нормализация привязана к Lower()/Replace(),
поэтому совместима как с collation MySQL. __contains генерирует
обычный LIKE («%…%», «_»), но точные слова обязательны к наличию.
"""

import re
import unicodedata

from django.db.models import Q, Value
from django.db.models.functions import Lower, Replace

# «%» и «_» попадают в __contains как обычные символы LIKE, а не мета.
_PUNCTUATION = re.compile(r"[^\w%]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
# Осмысленный символ — буква или цифра; «_» и «%» сюда не относятся.
_MEANINGFUL_RE = re.compile(r"[^\W_]", re.UNICODE)

SEARCH_TOO_LONG_MESSAGE = (
    "Слишком длинный запрос: максимум {max_length} символов (введено {actual}). "
    "Поиск не выполнялся"
)
SEARCH_TOO_MANY_WORDS_MESSAGE = (
    "Слишком длинный запрос: не более {max_words} слов. Поиск не выполнялся"
)
SEARCH_MEANINGLESS_MESSAGE = (
    "Введите минимум 2 буквы или цифры для поиска (пробелы и знаки не считаются)"
)


def normalize_search_input(text):
    """NFC, все пробелы → обычный, повторные схлопнуть, обрезать по краям."""
    value = unicodedata.normalize("NFC", str(text or ""))
    return _WHITESPACE_RE.sub(" ", value).strip()


def normalize(text):
    """Нижний регистр, «ё» → «е», пробелы/знаки схлопнуты для поиска."""
    value = normalize_search_input(text).casefold().replace("ё", "е")
    return " ".join(_PUNCTUATION.sub(" ", value).split())


def search_tokens(text):
    """Осмысленные слова запроса (длина — в числе букв/цифр)."""
    return normalize(text).split()


def stem(token):
    """Грубый префикс слова: -2 буквы для длинных, -1 от 5 букв."""
    token = normalize(token)
    if len(token) >= 6:
        return token[:-2]
    if len(token) >= 5:
        return token[:-1]
    return token


def validate_search_query(raw, *, max_length=100, min_meaningful=2, max_words=8):
    """Проверить строку поиска и вернуть (clean_text, error_message).

    Пустая строка «"» (без пробелов) — допустимый «поиск не задан» без ошибки.
    Любая непустая строка, в которой меньше min_meaningful букв/цифр, считается
    бессмысленной: возвращается ошибка и пустой clean_text (поиск не выполняется).
    """
    raw_text = str(raw or "")
    if raw_text == "":
        return "", ""

    # Длину считаем по исходной строке, включая все пробелы и знаки.
    if len(raw_text) > max_length:
        return "", SEARCH_TOO_LONG_MESSAGE.format(
            max_length=max_length, actual=len(raw_text)
        )

    normalized_raw = normalize_search_input(raw_text)
    tokens = search_tokens(normalized_raw)
    meaningful_count = sum(len(_MEANINGFUL_RE.findall(token)) for token in tokens)
    if meaningful_count < min_meaningful:
        return "", SEARCH_MEANINGLESS_MESSAGE

    if len(tokens) > max_words:
        return "", SEARCH_TOO_MANY_WORDS_MESSAGE.format(max_words=max_words)

    return " ".join(tokens), ""


def validate_search_filter(raw, *, max_length=100):
    """Проверка для полей, где фильтр — подстрока (email, логин, телефон).

    Возвращает (text, error_message). В отличие от поиска по товару здесь
    сохраняются знаки вроде «@», «.», «+»: они нужны для поиска по e-mail.
    Пустая строка — «фильтр не задан», без ошибки.
    """
    raw_text = str(raw or "")
    if raw_text == "":
        return "", ""
    _clean, error = validate_search_query(raw_text, max_length=max_length)
    if error:
        return "", error
    return normalize_search_input(raw_text), ""


def product_search(queryset, text, field="product_name"):
    """Найти объекты, где каждый токен есть как префикс/слово."""
    tokens = search_tokens(text)
    if not tokens:
        return queryset
    annotation = f"_search_{field}"
    normalized = Replace(Lower(field), Value("ё"), Value("е"))
    queryset = queryset.annotate(**{annotation: normalized})
    for token in tokens:
        condition = Q(**{f"{annotation}__contains": token})
        if len(token) >= 5:
            condition |= Q(**{f"{annotation}__contains": stem(token)})
        queryset = queryset.filter(condition)
    return queryset
