"""
core/safety.py — безопасные редиректы.

Всякий раз, когда мы редиректим на значение из GET/POST (`next`) или
HTTP_REFERER, его нужно проверять через url_has_allowed_host_and_scheme,
иначе злоумышленник может подсунуть внешний URL (открытый редирект).
"""

from urllib.parse import parse_qs, urlparse

from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

MY_LIST_SESSION_KEYS = ("last_my_list:ads", "last_my_list:requests")
_MY_LIST_ROUTES = {
    "ads": ("ads:my_ads", "ads:list"),
    "requests": ("buyrequests:my_requests", "buyrequests:list"),
}


def is_my_list_path(path, section):
    """Проверить, что путь — страница «Мои» своего раздела (ads/requests).

    Принимаются /ads/my/… и /requests/my/… с любыми параметрами, а также
    /ads/?mine=1… и /requests/?mine=1… Внешние адреса и чужие разделы
    отклоняются: это правило используют и запись в сессию, и чтение из неё.
    """
    routes = _MY_LIST_ROUTES.get(section)
    if not routes or not isinstance(path, str) or not path.startswith("/"):
        return False
    parsed = urlparse(path)
    if parsed.scheme or parsed.netloc:
        return False
    my_url, list_url = (reverse(name) for name in routes)
    if parsed.path == my_url:
        return True
    if parsed.path != list_url:
        return False
    return parse_qs(parsed.query).get("mine") == ["1"]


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
