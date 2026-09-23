from django.db import migrations


def forwards(apps, schema_editor):
    Ad = apps.get_model("ads", "Ad")
    Ad.objects.filter(payment_method="cashless").update(payment_method="card")


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("ads", "0005_alter_ad_payment_method"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
