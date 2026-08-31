from django import template

register = template.Library()

# Django message tags → Bootstrap 5 alert classes
MESSAGE_TAG_MAP = {
    "debug": "secondary",
    "info": "info",
    "success": "success",
    "warning": "warning",
    "error": "danger",
}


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
