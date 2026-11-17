"""
accounts/templatetags/accounts_extras.py

Общее правило управления учётными записями для шаблонов: кнопки действий
не должны повторять иерархию прав из accounts/permissions.py.
"""

from django import template

from accounts.permissions import can_manage_user

register = template.Library()


@register.simple_tag
def can_manage(actor, target):
    """Может ли actor управлять target (та же логика, что и во view)."""
    return can_manage_user(actor, target)
