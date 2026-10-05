"""
api/permissions.py

Права API — те же, что на сайте:

- читать опубликованные объявления и активные запросы может кто угодно,
  но контактные данные в ответе показываются только владельцу и
  администратору (это делает сериализатор);
- создавать, править и удалять свои объекты может только владелец;
- заблокированный администрацией или временно забаненный пользователь не
  имеет доступа к API вовсе — на сайте ему доступны только главная,
  уведомления и профиль;
- новое объявление или запрос всегда уходит на модерацию, мимо неё
  статус из тела запроса не принимается.
"""

from rest_framework import permissions

BANNED_MESSAGE = "Аккаунт заблокирован: доступ к API недоступен."
TRADER_MESSAGE = "Создавать объявления и запросы может только участник торговли."


def is_banned(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and (getattr(user, "is_currently_banned", False) or getattr(user, "is_blocked", False))
    )


def can_trade(user) -> bool:
    return bool(user.is_superuser or user.can_trade)


class NotBanned(permissions.BasePermission):
    """Забаненный и заблокированный пользователь не работает через API.

    Анонимным разрешено (для них условие не выполняется), поэтому класс
    можно ставить в паре с AllowAny.
    """

    def has_permission(self, request, view):
        if is_banned(request.user):
            self.message = BANNED_MESSAGE
            return False
        return True


class PublicReadOnly(NotBanned, permissions.AllowAny):
    """Публичное чтение без учёта роли, но не для забаненных."""


class OwnerWriteAccess(NotBanned, permissions.IsAuthenticated):
    """Запись: только аутентифицированный участник торговли без бана.

    Само владение объектом проверяется во вьюхе фильтром по владельцу:
    чужой объект не находится вовсе (404), поэтому перебором id ничего
    не узнать.
    """

    def has_permission(self, request, view):
        # IsAuthenticated проверяем явно: у AnonymousUser нет свойства
        # can_trade, обращаться к нему раньше проверки нельзя.
        if not permissions.IsAuthenticated().has_permission(request, view):
            self.message = "Требуется вход в аккаунт."
            return False
        if not NotBanned.has_permission(self, request, view):
            return False
        if not can_trade(request.user):
            self.message = TRADER_MESSAGE
            return False
        return True
