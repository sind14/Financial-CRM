import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from finance.mail import BrevoEmailBackend, EmailSendError
from finance.models import EmailConfirmation

User = get_user_model()
EMAIL = "salon@example.com"
PASSWORD = "Krasa-2026-salon"


@override_settings(
    REGISTRATION_ENABLED=True,
    FRONTEND_URL="https://crm.example.com",
    DEFAULT_FROM_EMAIL="CRM <noreply@example.com>",
)
class RegistrationTests(APITestCase):
    def setUp(self):
        cache.clear()

    def post(self, path, data, **extra):
        return self.client.post(f"/api/v1/auth/{path}", data, format="json", **extra)

    def register(self, email=EMAIL, password=PASSWORD, **extra):
        return self.post("register/", {"email": email, "password": password}, **extra)

    def login(self, username=EMAIL, password=PASSWORD, path="login/"):
        return self.post(path, {"username": username, "password": password})

    def link(self, index=-1):
        url = urlparse(re.search(r"https://\S+", mail.outbox[index].body).group())
        self.assertEqual(url.path, "/confirm-email")
        return {key: value[0] for key, value in parse_qs(url.query).items()}

    def let_interval_pass(self):
        EmailConfirmation.objects.update(sent_at=timezone.now() - timedelta(minutes=2))

    def test_register_confirm_login(self):
        self.assertEqual(self.register().status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        self.assertFalse(User.objects.get().is_active)

        for path in ("login/", "token/"):
            blocked = self.login(path=path)
            self.assertEqual(blocked.status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(blocked.data["code"], "email_not_confirmed")

        link = self.link()
        self.assertEqual(
            self.post("register/confirm/", link).status_code,
            status.HTTP_204_NO_CONTENT,
        )
        self.assertEqual(self.login().status_code, status.HTTP_200_OK)
        # One use only.
        self.assertEqual(self.post("register/confirm/", link).status_code, 400)

    def test_email_case_does_not_matter(self):
        self.register(email="Salon@Example.com")
        self.post("register/confirm/", self.link())

        self.assertEqual(self.login("SALON@example.com").status_code, 200)
        self.assertIn("email", self.register(email="sAlon@example.com").data)

    def test_unconfirmed_login_with_wrong_password_reveals_nothing(self):
        self.register()
        self.assertEqual(self.login(password="wrong").status_code, 401)

    def test_weak_password_and_bad_email_are_rejected(self):
        self.assertIn("password", self.register(password="12345678").data)
        self.assertIn("password", self.register(password=EMAIL).data)
        self.assertIn("email", self.register(email="nope").data)
        self.assertFalse(User.objects.exists())

    def test_existing_email_is_rejected(self):
        User.objects.create_user("owner", email=EMAIL.upper(), password=PASSWORD)
        response = self.register()
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)
        self.assertEqual(mail.outbox, [])

    def test_registering_again_replaces_password_and_old_link(self):
        self.register()
        self.assertEqual(self.register(password="Another-2026-pw").status_code, 400)
        self.let_interval_pass()
        self.assertEqual(self.register(password="Another-2026-pw").status_code, 204)

        self.assertEqual(self.post("register/confirm/", self.link(0)).status_code, 400)
        self.assertEqual(self.post("register/confirm/", self.link(1)).status_code, 204)
        self.assertEqual(self.login(password="Another-2026-pw").status_code, 200)

    def test_resend(self):
        self.register()
        self.post("register/resend/", {"email": EMAIL})
        self.assertEqual(len(mail.outbox), 1)  # too soon
        self.let_interval_pass()
        self.post("register/resend/", {"email": EMAIL})
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.post("register/confirm/", self.link()).status_code, 204)

        response = self.post("register/resend/", {"email": "nobody@example.com"})
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(len(mail.outbox), 2)

    def test_deactivated_user_cannot_come_back(self):
        self.register()
        link = self.link()
        self.post("register/confirm/", link)
        User.objects.update(is_active=False)

        self.assertEqual(self.post("register/confirm/", link).status_code, 400)
        self.assertEqual(self.register().status_code, 400)
        self.post("register/resend/", {"email": EMAIL})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.login().status_code, 401)

    def test_expired_and_forged_links(self):
        self.register()
        link = self.link()
        self.assertEqual(
            self.post("register/confirm/", {**link, "token": "x-y"}).status_code, 400
        )
        self.assertEqual(
            self.post("register/confirm/", {**link, "uid": "%%%"}).status_code, 400
        )
        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            self.assertEqual(self.post("register/confirm/", link).status_code, 400)

    def test_failed_email_leaves_no_account(self):
        with (
            patch("finance.registration.send_mail", side_effect=EmailSendError),
            self.assertLogs("finance.registration", "ERROR"),
        ):
            response = self.register()
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertFalse(User.objects.exists())

    @override_settings(REGISTRATION_ENABLED=False)
    def test_closed_registration(self):
        self.assertEqual(self.register().status_code, 503)
        self.assertFalse(User.objects.exists())

    def test_register_is_throttled(self):
        for _ in range(10):
            self.register(email="nope")
        self.assertEqual(self.register().status_code, 429)

    def test_email_follows_request_language(self):
        self.register(headers={"accept-language": "uk"})
        self.assertEqual(mail.outbox[0].subject, "Підтвердіть пошту")
        self.assertIn("https://crm.example.com/confirm-email?", mail.outbox[0].body)


@override_settings(BREVO_API_KEY="test-key")
class BrevoBackendTests(APITestCase):
    def message(self):
        return mail.EmailMessage("Hi", "Text", "CRM <a@example.com>", ["b@example.com"])

    @patch("finance.mail.urlopen")
    def test_request(self, urlopen):
        self.assertEqual(BrevoEmailBackend().send_messages([self.message()]), 1)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Api-key"), "test-key")
        self.assertJSONEqual(
            request.data,
            {
                "sender": {"email": "a@example.com", "name": "CRM"},
                "to": [{"email": "b@example.com"}],
                "subject": "Hi",
                "textContent": "Text",
            },
        )

    @patch("finance.mail.urlopen", side_effect=TimeoutError)
    def test_failure_is_raised(self, urlopen):
        with (
            self.assertLogs("finance.mail", "ERROR"),
            self.assertRaises(EmailSendError),
        ):
            BrevoEmailBackend().send_messages([self.message()])
