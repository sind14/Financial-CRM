from django.db import migrations

RECORDS = ("Payment", "PaymentService", "MonthlyExpense", "Master", "Client")


def forwards(apps, schema_editor):
    """Give every user a salon and move their records to it."""
    Salon = apps.get_model("finance", "Salon")
    SalonMember = apps.get_model("finance", "SalonMember")
    for user in apps.get_model("auth", "User").objects.order_by("pk"):
        salon = Salon.objects.create()
        SalonMember.objects.create(salon=salon, user=user, role="owner")
        for name in RECORDS:
            apps.get_model("finance", name).objects.filter(owner=user).update(
                salon=salon
            )


class Migration(migrations.Migration):
    """Going back is safe: `owner` is untouched."""

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("finance", "0015_salon"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
