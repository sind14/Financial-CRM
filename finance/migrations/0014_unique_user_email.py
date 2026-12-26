from django.db import migrations


class Migration(migrations.Migration):
    """One account per email, whatever its case. Separate from the data change,
    because PostgreSQL cannot always alter a table it has just updated."""

    dependencies = [("finance", "0013_random_usernames")]

    operations = [
        migrations.RunSQL(
            "CREATE UNIQUE INDEX finance_user_email_unique "
            "ON auth_user (UPPER(email)) WHERE email <> ''",
            "DROP INDEX finance_user_email_unique",
        )
    ]
