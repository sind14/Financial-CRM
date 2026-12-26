"""Sign-up with email confirmation.

A new user is inactive and has an EmailConfirmation row until the emailed link
is confirmed. The row is what separates "never confirmed" from "deactivated by
an admin": without it an account can be neither confirmed nor re-registered.
"""

from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.translation import gettext as _

from finance.mail import send_email
from finance.models import EmailConfirmation, Salon
from finance.users import random_username

User = get_user_model()

RESEND_INTERVAL = timedelta(minutes=1)


class EmailTaken(Exception):
    pass


class SentRecently(Exception):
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


def register(email, password, salon_name=""):
    """Create an unconfirmed user and email the link.

    Repeating it for an unconfirmed address replaces the password, so a typo
    or someone else's attempt does not block the address.
    """
    email = email.lower()
    with transaction.atomic():
        user = User.objects.select_for_update().filter(email__iexact=email).first()
        if user is None:
            try:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=random_username(),
                        email=email,
                        password=password,
                        is_active=False,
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
        if salon_name:
            salon = Salon.for_user(user)
            salon.name = salon_name
            salon.save(update_fields=["name"])
        # Inside the transaction: if the email fails, nothing is saved.
        _send_link(user)


def resend(email):
    """Email a fresh link. Does nothing for addresses that are not waiting."""
    with transaction.atomic():
        user = User.objects.select_for_update().filter(email__iexact=email).first()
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
    send_email(
        user.email,
        _("Confirm your email"),
        _(
            "Hello!\n\n"
            "To finish signing up, open this link and confirm your email:\n"
            "%(link)s\n\n"
            "The link works for %(days)s days. If you did not sign up, "
            "ignore this email."
        )
        % {"link": link, "days": settings.PASSWORD_RESET_TIMEOUT // 86400},
    )
    EmailConfirmation.objects.filter(user=user).update(sent_at=timezone.now())
