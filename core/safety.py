"""
core/safety.py — безопасные редиректы.

Всякий раз, когда мы редиректим на значение из GET/POST (`next`) или
HTTP_REFERER, его нужно проверять через url_has_allowed_host_and_scheme,
иначе злоумышленник может подсунуть внешний URL (открытый редирект).
"""

from django.utils.http import url_has_allowed_host_and_scheme


def safe_redirect_url(url, request, fallback):
    """Возвращает url только если это безопасный внутренний HTTP-адрес,
    иначе — fallback (строка-имя маршрута или путь)."""
    if url and url_has_allowed_host_and_scheme(
        url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return url
    return fallback


def safe_next(request, fallback):
    """Безопасный `next` из GET или POST-параметров."""
    next_url = request.GET.get("next") or request.POST.get("next")
    return safe_redirect_url(next_url, request, fallback)


def safe_referer(request, fallback):
    """Безопасный HTTP_REFERER (или fallback) для редиректов «назад»."""
    referer = request.META.get("HTTP_REFERER") or ""
    return safe_redirect_url(referer, request, fallback)
