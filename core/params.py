"""
core/params.py — безопасное чтение целых чисел из GET/POST.

Параметры адреса приходят от пользователя строками произвольной длины.
Прямой int(value) на огромной строке может быть медленным или привести к
OverflowError при работе с базой. parse_int() ограничивает длину строки,
ловит все ошибки разбора и возвращает default, если значение вне границ.
"""

from .limits import INT_PARAM_MAX_LENGTH


def parse_int(value, default=None, minimum=None, maximum=None):
    """Целое из параметра или default без исключений.

    Строки длиннее INT_PARAM_MAX_LENGTH отклоняются до разбора. Значения
    вне [minimum, maximum] тоже дают default: вызывающий код сам решает,
    показать ошибку или подставить безопасное значение.
    """
    if value is None or isinstance(value, bool):
        return default
    text = str(value).strip()
    if not text or len(text) > INT_PARAM_MAX_LENGTH:
        return default
    try:
        number = int(text)
    except (TypeError, ValueError, OverflowError):
        return default
    if minimum is not None and number < minimum:
        return default
    if maximum is not None and number > maximum:
        return default
    return number
