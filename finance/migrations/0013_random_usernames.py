from uuid import uuid4

from django.db import migrations


def forwards(apps, schema_editor):
    """The email becomes the only name of a user; the username is a random code."""
    User = apps.get_model("auth", "User")
    for user in User.objects.all():
        username = user.username.strip().lower()
        if (
            not user.email
            and "@" in username
            and not User.objects.filter(email__iexact=username).exists()
        ):
            user.email = username
        if not user.email:
            continue  # Nothing else to call this user by, so keep the username.
        user.username = uuid4().hex
        user.save(update_fields=["username", "email"])


def backwards(apps, schema_editor):
    """The previous release signs users in by username, so put the email there."""
    User = apps.get_model("auth", "User")
    for user in User.objects.exclude(email=""):
        user.username = user.email
        user.save(update_fields=["username"])


class Migration(migrations.Migration):
    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("finance", "0012_emailconfirmation"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
