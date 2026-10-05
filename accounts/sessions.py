"""
accounts/sessions.py

Общие помощники для учёта активных сессий пользователя.

Учёт ведётся в accounts.UserSession, где рядом с ключом сессии хранится IP
и User-Agent. Ключ нужен, чтобы действительно завершить сессию: запись из
django.contrib.sessions по нему удаляется, и браузер перестаёт
авторизовываться.
"""

from django.contrib.sessions.models import Session
from django.utils import timezone


def current_session_key(request):
    """Ключ текущей сессии или пустая строка."""
    session = getattr(request, "session", None)
    return getattr(session, "session_key", "") or ""


def live_session_keys(keys):
    """Оставляет только ключи, чьи сессии ещё живы в django.contrib.sessions."""
    keys = list(keys)
    if not keys:
        return []
    return list(
        Session.objects.filter(session_key__in=keys, expire_date__gt=timezone.now()).values_list(
            "session_key", flat=True
        )
    )


def drop_sessions(user, session_keys):
    """Удаляет сессии из django.contrib.sessions и из учёта.

    Сначала django_session (это ломает авторизацию), затем записи
    accounts.UserSession (чтобы они не остались в списке как живые).
    """
    session_keys = list(session_keys)
    if not session_keys:
        return 0
    Session.objects.filter(session_key__in=session_keys).delete()
    return user.filter(session_key__in=session_keys).delete()[0] if user is not None else 0


def prune_dead_sessions(user):
    """Убирает из списка записи, чьи сессии уже истекли или удалены.

    Вызывается при показе страницы сессий: истёкшие сессии удаляются из
    django_session по расписанию, и без этого список постепенно врал бы.
    """
    keys = list(user.values_list("session_key", flat=True))
    alive = set(live_session_keys(keys))
    stale = [key for key in keys if key not in alive]
    if stale:
        user.filter(session_key__in=stale).delete()
    return len(stale)
