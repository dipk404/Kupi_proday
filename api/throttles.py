"""
api/throttles.py

Ограничение частоты запросов к API:

- анонимные гости — чтобы нельзя было выкачать каталог без пауз;
- аутентифицированные — свой, более щедрый лимит;
- изменяющие запросы (POST/PUT/PATCH/DELETE) — отдельный, более жёсткий
  лимит, потому что именно они создают нагрузку на модерацию и письма.

Счётчики живут в CACHES (в Docker это Redis), поэтому лимиты общие для всех
воркеров. Сами лимиты заданы в settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"].
"""

from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

__all__ = ["AnonRateThrottle", "UserRateThrottle", "WriteRateThrottle"]

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


class WriteRateThrottle(UserRateThrottle):
    """Лимит на изменяющие запросы; ключ считается по пользователю.

    Чтение этот лимит не затрагивает: у каталога и страницы «мои объекты»
    своя частота (user/anon), а лимит на запись нужен там, где бот мог бы
    плодить записи и письма.
    """

    scope = "write"

    def allow_request(self, request, view):
        if request.method.upper() not in WRITE_METHODS:
            return True
        return super().allow_request(request, view)
