"""
deals/review_limits.py — задержка между отзывами одного автора одному получателю.

После удаления отзыва пользователь не может сразу поставить новый: срок
хранится в кэше под ключом review_cooldown:<author_id>:<target_id>. Значение —
момент времени, когда новый отзыв снова станет доступен.
"""

from django.core.cache import cache
from django.utils import timezone

from core.limits import REVIEW_COOLDOWN_SECONDS, format_wait


def cache_key(author_id, target_id):
    return f"review_cooldown:{author_id}:{target_id}"


def remember_review(author_id, target_id):
    """Запомнить момент, когда автору можно будет оставить новый отзыв."""
    deadline = timezone.now().timestamp() + REVIEW_COOLDOWN_SECONDS
    cache.set(cache_key(author_id, target_id), deadline, REVIEW_COOLDOWN_SECONDS)


def cooldown_error(author_id, target_id):
    """Сообщение о задержке или пустая строка, если отзыв можно оставить."""
    deadline = cache.get(cache_key(author_id, target_id))
    if deadline is None:
        return ""
    remaining = deadline - timezone.now().timestamp()
    if remaining <= 0:
        cache.delete(cache_key(author_id, target_id))
        return ""
    return f"Новый отзыв этому пользователю можно оставить через {format_wait(remaining)}"


def clear_cooldown(author_id, target_id):
    """Сбросить задержку (используется в тестах)."""
    cache.delete(cache_key(author_id, target_id))
