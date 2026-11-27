from django import template

register = template.Library()

# Django message tags → Bootstrap 5 alert classes (старые вызовы в шаблонах).
MESSAGE_TAG_MAP = {
    "debug": "secondary",
    "info": "info",
    "success": "success",
    "warning": "warning",
    "error": "danger",
}

# Уровни flash-сообщений, которые теперь выводятся общим partial-тостом.
MESSAGE_LEVELS = ("success", "info", "warning", "error")
TOAST_DELAYS_MS = {"success": 3000, "info": 3000, "warning": 5000, "error": 7000}


def _level(tags):
    """Уровень сообщения даже если к нему добавлен произвольный extra_tags."""
    for tag in str(tags or "").split():
        if tag in MESSAGE_LEVELS:
            return tag
    return "info"


@register.filter
def message_level(tags):
    return _level(tags)


@register.filter
def toast_delay(tags):
    return TOAST_DELAYS_MS[_level(tags)]


@register.filter
def toast_role(tags):
    return "alert" if _level(tags) == "error" else "status"


@register.filter
def toast_live(tags):
    return "assertive" if _level(tags) == "error" else "polite"


@register.filter
def bootstrap_alert(tag):
    """Map Django message tag to Bootstrap alert class."""
    return MESSAGE_TAG_MAP.get(tag, "info")


@register.filter
def fieldset_fields(form, fieldset_name):
    """Return form fields belonging to the given fieldset name.

    Requires form.fieldsets dict in Meta:
        fieldsets = {"group": ("Label", ["field1", "field2"])}
    """
    fieldsets = getattr(form, "fieldsets", None)
    if not fieldsets or fieldset_name not in fieldsets:
        return []
    _, field_names = fieldsets[fieldset_name]
    return [form[name] for name in field_names if name in form.fields]
