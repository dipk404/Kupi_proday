"""
core/search.py — поиск по названию товара как по подстроке.

Раньше запрос разбивался на слова, для каждого слова бралась основа, и
основа должна была стоять в начале слова. Теперь полное слово или его основа
ищутся как подстрока (например, «арб» находит «Арбуз Гладкий»), а слова
по-прежнему объединяются по AND. Сравнение строится через Lower()/Replace(),
поэтому результат не зависит от collation MySQL. __contains экранирует
символы LIKE («%», «_»), они ищутся как обычные символы.
"""

import re

from django.db.models import Q, Value
from django.db.models.functions import Lower, Replace

# «%» и «_» должны дойти до __contains как обычные символы, а не стать
# пробелами или маской SQL.
_PUNCTUATION = re.compile(r"[^\w%]+", re.UNICODE)


def normalize(text):
    """Нижний регистр, ё → е, знаки препинания в пробелы, схлопнутые пробелы."""
    value = str(text or "").casefold().replace("ё", "е")
    return " ".join(_PUNCTUATION.sub(" ", value).split())


def search_tokens(text):
    """Все нормализованные слова запроса (главное — не терять «%» и «_»)."""
    return normalize(text).split()


def stem(token):
    """Грубая основа слова: -2 буквы для длинных, -1 для слов от 5 букв."""
    token = normalize(token)
    if len(token) >= 6:
        return token[:-2]
    if len(token) >= 5:
        return token[:-1]
    return token


def product_search(queryset, text, field="product_name"):
    """Найти объекты, поле которых содержит все слова или их основы."""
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
