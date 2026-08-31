from django import template

register = template.Library()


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
