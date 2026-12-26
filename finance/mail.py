"""Email over HTTPS.

Railway blocks outbound SMTP below its Pro plan, so production mail goes
through Brevo's HTTP API instead.
"""

import json
import logging
from email.utils import parseaddr
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.mail import send_mail
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
TIMEOUT_SECONDS = 10


class EmailSendError(Exception):
    pass


def send_email(to, subject, body):
    """Send one message; any failure is logged and raised as EmailSendError."""
    try:
        send_mail(subject, body, None, [to])
    except Exception as error:  # SMTP and HTTP backends raise different types.
        logger.exception("An email was not sent")
        raise EmailSendError from error


class BrevoEmailBackend(BaseEmailBackend):
    """Sends plain-text messages; attachments and cc/bcc are not supported."""

    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages:
            try:
                self._send(message)
                sent += 1
            except EmailSendError:
                if not self.fail_silently:
                    raise
        return sent

    def _send(self, message):
        name, address = parseaddr(message.from_email)
        sender = {"email": address}
        if name:
            sender["name"] = name
        request = Request(
            BREVO_URL,
            data=json.dumps(
                {
                    "sender": sender,
                    "to": [{"email": recipient} for recipient in message.to],
                    "subject": message.subject,
                    "textContent": message.body,
                }
            ).encode(),
            headers={
                "api-key": settings.BREVO_API_KEY,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=TIMEOUT_SECONDS):
                pass
        except HTTPError as error:
            logger.error("Brevo refused an email: HTTP %s", error.code)
            raise EmailSendError(f"Brevo returned HTTP {error.code}") from error
        except (URLError, TimeoutError, OSError) as error:
            logger.error("Brevo is unreachable: %s", error)
            raise EmailSendError("Brevo is unreachable") from error
