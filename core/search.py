"""
core/search.py — поиск по названию товара без зависимости от collation MySQL.

Раньше веб-списки и API использовали product_name__icontains: подстрока не
находила «Арбуз Гладкий» по запросу «арбузы», а регистрация зависела от
collation колонки. Здесь запрос нормализуется, разбивается на токены и для
каждого токена берётся грубая основа слова. Поле базы тоже приводится к
нижнему регистру и к «е» вместо «ё» через выражение SQL, поэтому результат
одинаков и для *_bin collation.

Это эвристика, а не полноценная морфология: похожие корни могут давать
лишние совпадения (например, «арбу» найдёт и другие слова с таким же началом).
"""

import re

from django.db.models import Q, Value
from django.db.models.functions import Lower, Replace

_PUNCTUATION = re.compile(r"[^\w]+", re.UNICODE)


def normalize(text):
    """Нижний регистр, ё → е, знаки препинания в пробелы, схлопнутые пробелы."""
    value = str(text or "").lower().casefold().replace("ё", "е")
    return " ".join(_PUNCTUATION.sub(" ", value).split())


def search_tokens(text):
    """Нормализованные токены длиной не меньше двух символов."""
    return [token for token in normalize(text).split() if len(token) >= 2]


def stem(token):
    """Грубая основа русского слова: -2 буквы для длинных, -1 для 4–5 букв."""
    token = normalize(token)
    if len(token) >= 6:
        return token[:-2]
    if len(token) >= 4:
        return token[:-1]
    return token


def product_search(queryset, text, field="product_name"):
    """Найти объекты, чьё поле содержит основы всех токенов запроса (AND)."""
    tokens = search_tokens(text)
    if not tokens:
        # Одиночная буква («ё»/«е») не проходит фильтр search_tokens, но должна
        # находиться как начало слова; пустой запрос по-прежнему ничего не меняет.
        tokens = [token for token in normalize(text).split() if token]
    if not tokens:
        return queryset
    annotation = f"_search_{field}"
    normalized = Replace(Lower(field), Value("ё"), Value("е"))
    queryset = queryset.annotate(**{annotation: normalized})
    for token in tokens:
        base = stem(token)
        # Ищем основу только в начале слова: двухбуквенная основа «еж» иначе
        # находилась бы внутри «нежные», а «арбу» — в середине других слов.
        queryset = queryset.filter(
            Q(**{f"{annotation}__startswith": base}) | Q(**{f"{annotation}__contains": f" {base}"})
        )
    return queryset
