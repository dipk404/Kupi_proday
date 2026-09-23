from django.db import migrations


def forwards(apps, schema_editor):
    BuyRequest = apps.get_model("buyrequests", "BuyRequest")
    BuyRequest.objects.filter(payment_method="cashless").update(payment_method="card")


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("buyrequests", "0005_alter_buyrequest_payment_method"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
