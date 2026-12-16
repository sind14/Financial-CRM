"""Sign-up with email confirmation.

A new user is inactive and has an EmailConfirmation row until the emailed link
is confirmed. The row is what separates "never confirmed" from "deactivated by
an admin": without it an account can be neither confirmed nor re-registered.
"""

import logging
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.translation import gettext as _

from finance.models import EmailConfirmation

logger = logging.getLogger(__name__)
User = get_user_model()

RESEND_INTERVAL = timedelta(minutes=1)


class EmailTaken(Exception):
    pass


class SentRecently(Exception):
    pass


class ConfirmationEmailFailed(Exception):
    pass


class EmailConfirmationTokenGenerator(PasswordResetTokenGenerator):
    # The inherited hash covers the password and email, so changing either
    # cancels earlier links. Links live for settings.PASSWORD_RESET_TIMEOUT.
    key_salt = "finance.registration.EmailConfirmationTokenGenerator"


token_generator = EmailConfirmationTokenGenerator()


def is_pending(user):
    return (
        not user.is_active
        and user.last_login is None
        and EmailConfirmation.objects.filter(user=user).exists()
    )


def register(email, password):
    """Create an unconfirmed user and email the link.

    Repeating it for an unconfirmed address replaces the password, so a typo
    or someone else's attempt does not block the address.
    """
    email = email.lower()
    with transaction.atomic():
        user = (
            User.objects.select_for_update()
            .filter(Q(username__iexact=email) | Q(email__iexact=email))
            .first()
        )
        if user is None:
            try:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=email, email=email, password=password, is_active=False
                    )
            except IntegrityError as error:  # Registered in parallel.
                raise EmailTaken from error
            EmailConfirmation.objects.create(user=user)
        elif is_pending(user):
            _check_resend_interval(user)
            user.set_password(password)
            user.save(update_fields=["password"])
        else:
            raise EmailTaken
        # Inside the transaction: if the email fails, nothing is saved.
        _send_link(user)


def resend(email):
    """Email a fresh link. Does nothing for addresses that are not waiting."""
    with transaction.atomic():
        user = User.objects.select_for_update().filter(username__iexact=email).first()
        if user is None or not is_pending(user):
            return
        try:
            _check_resend_interval(user)
        except SentRecently:
            return
        _send_link(user)


def confirm(uid, token):
    """Activate the account. Returns False if the link is not valid."""
    try:
        pk = int(force_str(urlsafe_base64_decode(uid)))
    except (TypeError, ValueError, OverflowError):
        return False

    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=pk).first()
        if (
            user is None
            or not is_pending(user)
            or not token_generator.check_token(user, token)
        ):
            return False
        user.is_active = True
        user.save(update_fields=["is_active"])
        EmailConfirmation.objects.filter(user=user).delete()
    return True


def _check_resend_interval(user):
    sent_at = user.email_confirmation.sent_at
    if sent_at and timezone.now() - sent_at < RESEND_INTERVAL:
        raise SentRecently


def _send_link(user):
    query = urlencode(
        {
            "uid": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": token_generator.make_token(user),
        }
    )
    link = f"{settings.FRONTEND_URL}/confirm-email?{query}"
    try:
        send_mail(
            _("Confirm your email"),
            _(
                "Hello!\n\n"
                "To finish signing up, open this link and confirm your email:\n"
                "%(link)s\n\n"
                "The link works for %(days)s days. If you did not sign up, "
                "ignore this email."
            )
            % {"link": link, "days": settings.PASSWORD_RESET_TIMEOUT // 86400},
            None,
            [user.email],
        )
    except Exception as error:  # SMTP and HTTP backends raise different types.
        logger.exception("Confirmation email was not sent")
        raise ConfirmationEmailFailed from error
    EmailConfirmation.objects.filter(user=user).update(sent_at=timezone.now())
