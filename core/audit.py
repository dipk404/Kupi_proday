"""
core/audit.py

Журнал административных действий.

Каждое действие администратора (бан, блокировка, удаление, смена роли,
модерация объявлений/запросов/отзывов) записывается в core.AuditLog и
одновременно остаётся в текстовом логе приложения — так ничего не теряется
ни при просмотре истории в интерфейсе, ни при разборе логов.

Использование:

    log_action(request, "user.block", target, previous_status="active")

Записи только читаются: исправления в журнале не предусмотрены.
"""

import logging
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import validate_ipv46_address
from django.db.models import Model

from .models import AuditLog

logger = logging.getLogger("audit")


def _client_ip(request) -> str | None:
    """IP-адрес клиента; некорректное значение не ломает сохранение записи."""
    meta = getattr(request, "META", None) or {}
    ip = meta.get("REMOTE_ADDR") or ""
    if not ip:
        return None
    try:
        validate_ipv46_address(ip)
    except ValidationError:
        return None
    return ip


def _json_safe(value):
    """Привести значение к тому, что JSONField умеет хранить."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Model):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return str(value)


def log_action(
    request,
    action: str,
    target: Model | None = None,
    *,
    target_type: str | None = None,
    target_id: int | None = None,
    **details,
) -> AuditLog | None:
    """
    Записать административное действие в журнал.

    request    — текущий HttpRequest (источник актора и IP-адреса);
    action     — краткое имя действия, например "user.block";
    target     — объект над которым выполнено действие (необязателен);
    target_type / target_id — указываются явно, если объект уже удалён;
    details    — произвольные детали (строки, числа, списки — JSON).

    Ошибка записи не должна ломать само действие администратора, поэтому
    исключения логируются, а не пробрасываются.
    """
    actor = getattr(request, "user", None)
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None

    if target is not None:
        target_type = target._meta.label_lower
        target_id = target.pk

    entry = AuditLog(
        actor=actor,
        action=action[:64],
        target_type=(target_type or "")[:64],
        target_id=target_id,
        details={key: _json_safe(value) for key, value in details.items()},
        ip=_client_ip(request),
    )
    try:
        entry.save()
    except Exception:
        logger.exception("Не удалось записать действие «%s» в журнал", action)
        return None

    logger.info(
        "Аудит: %s — %s%s%s (%s)",
        actor.username if actor else "система",
        action,
        f" {entry.target_type}#{entry.target_id}" if entry.target_id else "",
        f" {entry.details}" if entry.details else "",
        entry.ip or "ip неизвестен",
    )
    return entry
