from django.db import migrations


def forwards(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    SellerProfile = apps.get_model("accounts", "SellerProfile")
    BuyerProfile = apps.get_model("accounts", "BuyerProfile")
    for user in User.objects.exclude(role="admin"):
        user.role = "user"
        user.save(update_fields=["role"])
        SellerProfile.objects.get_or_create(user=user)
        BuyerProfile.objects.get_or_create(user=user)


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_alter_user_role"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
