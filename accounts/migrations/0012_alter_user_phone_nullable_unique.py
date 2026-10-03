import django.core.validators
from django.db import migrations, models


def blank_phone_to_null(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    User.objects.filter(phone="").update(phone=None)


def _phone_field(*, unique):
    return models.CharField(
        blank=True,
        max_length=32,
        null=True,
        unique=unique,
        validators=[
            django.core.validators.RegexValidator(
                regex=r"^\+?[1-9]\d{7,14}$",
                message="Введите номер в международном формате, например +375291234567",
            )
        ],
        verbose_name="Контактный телефон",
    )


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0011_backfill_email_confirmed"),
    ]

    operations = [
        # 1. Сначала разрешить NULL (пустые строки ещё нельзя перезаписать).
        migrations.AlterField(
            model_name="user", name="phone", field=_phone_field(unique=False)
        ),
        # 2. Затем «пустые» телефоны → NULL, чтобы NULL-значения не
        #    конфликтовали в UNIQUE-индексе.
        migrations.RunPython(blank_phone_to_null, migrations.RunPython.noop),
        # 3. Уникальность только для заполненных номеров: MySQL-вариант
        #    условного ограничения (NULL-значения в UNIQUE индексе не считаются).
        migrations.AlterField(
            model_name="user", name="phone", field=_phone_field(unique=True)
        ),
    ]