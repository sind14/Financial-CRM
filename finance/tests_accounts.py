import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient, APITestCase

from finance.mail import EmailSendError

User = get_user_model()
EMAIL = "salon@example.com"
NEW_EMAIL = "new@example.com"
PASSWORD = "Krasa-2026-salon"
NEW_PASSWORD = "Another-2026-pw"


@override_settings(EMAIL_ENABLED=True, FRONTEND_URL="https://crm.example.com")
class AccountTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            "MellStudio", email=EMAIL, password=PASSWORD
        )

    def post(self, path, data=None, client=None, **extra):
        return (client or self.client).post(
            f"/api/v1/auth/{path}", data or {}, format="json", **extra
        )

    def login(self, email=EMAIL, password=PASSWORD, client=None):
        return self.post("login/", {"email": email, "password": password}, client)

    def link(self, path, index=-1):
        url = urlparse(re.search(r"https://\S+", mail.outbox[index].body).group())
        self.assertEqual(url.path, path)
        return {key: value[0] for key, value in parse_qs(url.query).items()}


class EmailLoginTests(AccountTestCase):
    def test_email_works_and_username_does_not(self):
        self.assertEqual(self.login(" Salon@Example.com ").status_code, 200)
        self.assertEqual(self.login("MellStudio").status_code, 401)
        self.assertEqual(self.login("nobody@example.com").status_code, 401)
        self.assertEqual(self.login("").status_code, 400)

    def test_old_clients_send_the_email_as_username(self):
        data = {"username": EMAIL, "password": PASSWORD}
        self.assertEqual(self.post("login/", data).status_code, 200)
        self.assertEqual(self.post("token/", data).status_code, 200)

    def test_account_without_email_cannot_be_matched(self):
        User.objects.create_user("noemail", password=PASSWORD)
        self.assertEqual(self.login(" ").status_code, 400)
        self.assertEqual(self.login("noemail").status_code, 401)

    def test_inactive_user_is_rejected(self):
        User.objects.update(is_active=False)
        self.assertEqual(self.login().status_code, 401)


class PasswordTests(AccountTestCase):
    def reset(self, link, password=NEW_PASSWORD):
        return self.post("password/reset/", {**link, "password": password})

    def test_reset(self):
        device = APIClient()
        self.login(client=device)
        self.assertEqual(self.post("refresh/", client=device).status_code, 200)

        response = self.post("password/link/", {"email": EMAIL.upper()})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        link = self.link("/reset-password")

        self.assertIn("password", self.reset(link, "12345678").data)
        self.assertEqual(self.reset(link).status_code, 204)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login(password=NEW_PASSWORD).status_code, 200)
        # Other devices are signed out and the link works once.
        self.assertEqual(self.post("refresh/", client=device).status_code, 401)
        self.assertEqual(self.reset(link, PASSWORD).status_code, 400)

    def test_link_is_sent_once_a_minute_and_only_to_active_users(self):
        for email in (EMAIL, EMAIL, "nobody@example.com"):
            response = self.post("password/link/", {"email": email})
            self.assertEqual(response.status_code, 204)
        self.assertEqual(len(mail.outbox), 1)

        cache.clear()
        User.objects.update(is_active=False)
        self.post("password/link/", {"email": EMAIL})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.reset(self.link("/reset-password")).status_code, 400)

    def test_bad_links(self):
        self.post("password/link/", {"email": EMAIL})
        link = self.link("/reset-password")
        for bad in ({"token": "x-y"}, {"uid": "%%%"}):
            self.assertEqual(self.reset({**link, **bad}).status_code, 400)
        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            self.assertEqual(self.reset(link).status_code, 400)

    def test_failed_email_can_be_retried(self):
        with (
            patch("finance.mail.send_mail", side_effect=EmailSendError),
            self.assertLogs("finance.mail", "ERROR"),
        ):
            response = self.post("password/link/", {"email": EMAIL})
        self.assertEqual(response.status_code, 503)
        self.post("password/link/", {"email": EMAIL})
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(EMAIL_ENABLED=False)
    def test_closed_without_email(self):
        response = self.post("password/link/", {"email": EMAIL})
        self.assertEqual(response.status_code, 503)


class EmailChangeTests(AccountTestCase):
    def change(self, email=NEW_EMAIL, user=None, **extra):
        client = APIClient()
        client.force_authenticate(user or self.user)
        return self.post("email/change/", {"email": email}, client, **extra)

    def confirm(self, link):
        return self.post("email/confirm/", link)

    def test_both_addresses_are_confirmed(self):
        response = self.change("New@Example.com")
        self.assertEqual(response.data, {"sent_to": EMAIL})
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        self.assertIn(NEW_EMAIL, mail.outbox[0].body)

        first = self.link("/change-email")
        self.assertEqual(
            self.confirm(first).data, {"email": NEW_EMAIL, "changed": False}
        )
        self.assertEqual(mail.outbox[1].to, [NEW_EMAIL])
        self.assertEqual(self.login().status_code, 200)

        second = self.link("/change-email")
        self.assertEqual(
            self.confirm(second).data, {"email": NEW_EMAIL, "changed": True}
        )
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login(NEW_EMAIL).status_code, 200)
        cache.clear()
        for used in (first, second):
            self.assertEqual(self.confirm(used).status_code, 400)

    def test_taken_and_same_address_are_rejected(self):
        other = User.objects.create_user("other", email=NEW_EMAIL.upper())
        for email in (NEW_EMAIL, EMAIL, "nope"):
            response = self.change(email)
            self.assertEqual(response.status_code, 400)
            self.assertIn("email", response.data)
        self.assertEqual(mail.outbox, [])

        # Taken after the link was sent.
        other.delete()
        self.change()
        User.objects.create_user("other", email=NEW_EMAIL)
        response = self.confirm(self.link("/change-email"))
        self.assertIn("email", response.data)

    def test_password_change_cancels_links(self):
        self.change()
        self.user.set_password(NEW_PASSWORD)
        self.user.save()
        self.assertEqual(self.confirm(self.link("/change-email")).status_code, 400)

    def test_bad_and_expired_links(self):
        self.change()
        link = self.link("/change-email")
        self.assertEqual(self.confirm({"token": "x:y:z"}).status_code, 400)
        with override_settings(PASSWORD_RESET_TIMEOUT=timedelta(seconds=-1)):
            self.assertEqual(self.confirm(link).status_code, 400)

    def test_once_a_minute(self):
        self.change()
        self.assertEqual(self.change("third@example.com").status_code, 400)
        self.assertEqual(len(mail.outbox), 1)

    def test_account_without_email_confirms_only_the_new_one(self):
        user = User.objects.create_user("noemail", password=PASSWORD)
        self.assertEqual(self.change(user=user).data, {"sent_to": NEW_EMAIL})
        self.assertTrue(self.confirm(self.link("/change-email")).data["changed"])
        self.assertEqual(self.login(NEW_EMAIL).status_code, 200)

    def test_sign_in_is_required(self):
        response = self.post("email/change/", {"email": NEW_EMAIL})
        self.assertEqual(response.status_code, 401)

    def test_language(self):
        self.change(headers={"accept-language": "uk"})
        self.assertEqual(mail.outbox[0].subject, "Підтвердіть зміну пошти")
        self.assertIn("https://crm.example.com/change-email?", mail.outbox[0].body)


class AdminTests(AccountTestCase):
    def setUp(self):
        super().setUp()
        User.objects.update(is_staff=True, is_superuser=True)

    def sign_in(self, login=EMAIL):
        return self.client.post(
            "/admin/login/", {"username": login, "password": PASSWORD}
        )

    def test_sign_in_by_email(self):
        self.assertContains(self.client.get("/admin/login/"), 'type="email"')
        self.assertEqual(self.sign_in("MellStudio").status_code, 200)
        self.assertEqual(self.sign_in().status_code, 302)
        page = self.client.get("/admin/auth/user/")
        self.assertContains(page, EMAIL)
        self.assertNotContains(page, "MellStudio")

    def test_add_and_change_user(self):
        self.sign_in()
        data = {
            "email": "New@Example.com",
            "usable_password": "true",
            "password1": PASSWORD,
            "password2": PASSWORD,
        }
        self.assertContains(self.client.get("/admin/auth/user/add/"), "email")
        self.client.post("/admin/auth/user/add/", data)
        user = User.objects.get(email=NEW_EMAIL)
        self.assertNotIn("@", user.username)
        self.assertEqual(self.login(NEW_EMAIL).status_code, 200)

        url = f"/admin/auth/user/{user.pk}/change/"
        self.assertNotContains(self.client.get(url), user.username)
        dates = {
            "date_joined_0": "2026-01-01",
            "date_joined_1": "10:00:00",
            "is_active": "on",
        }
        for email in ("", EMAIL.upper()):
            self.client.post(url, {"email": email, **dates})
            user.refresh_from_db()
            self.assertEqual(user.email, NEW_EMAIL)
        self.client.post(url, {"email": "third@example.com", **dates})
        user.refresh_from_db()
        self.assertEqual(user.email, "third@example.com")


class UniqueEmailTests(AccountTestCase):
    def test_database_rejects_a_second_account(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user("other", email=EMAIL.upper())
        User.objects.create_user("one")
        User.objects.create_user("two")


class UsernameMigrationTests(TransactionTestCase):
    def migrate(self, name):
        executor = MigrationExecutor(connection)
        executor.migrate([("finance", name)])
        return executor.loader.project_state([("finance", name)]).apps.get_model(
            "auth", "User"
        )

    def test_usernames_become_codes(self):
        last = MigrationExecutor(connection).loader.graph.leaf_nodes("finance")[0][1]
        self.addCleanup(self.migrate, last)
        old = self.migrate("0012_emailconfirmation")
        both = old.objects.create(username=EMAIL, email=EMAIL)
        only_username = old.objects.create(username="Ola@Example.com")
        plain = old.objects.create(username="plain")

        new = self.migrate("0014_unique_user_email")
        self.assertEqual(new.objects.get(pk=both.pk).email, EMAIL)
        self.assertEqual(new.objects.get(pk=only_username.pk).email, "ola@example.com")
        for pk in (both.pk, only_username.pk):
            self.assertRegex(new.objects.get(pk=pk).username, r"^[0-9a-f]{32}$")
        self.assertEqual(new.objects.get(pk=plain.pk).username, "plain")

        back = self.migrate("0012_emailconfirmation")
        self.assertEqual(back.objects.get(pk=both.pk).username, EMAIL)
