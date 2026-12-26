"""Email sign-in, password reset and email change.

The links are signed and stateless. Each is tied to the account's current
password and email, so using one (or changing either in another way) cancels
the rest. They live for settings.PASSWORD_RESET_TIMEOUT.
"""

from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import signing
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.translation import gettext as _
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from finance.mail import send_email

User = get_user_model()

SEND_INTERVAL_SECONDS = 60
EMAIL_CHANGE_SALT = "finance.accounts.email_change"

password_token_generator = PasswordResetTokenGenerator()


class EmailTaken(Exception):
    pass


class SentRecently(Exception):
    pass


class InvalidLink(Exception):
    pass


def find_by_email(email):
    email = email.strip()
    return User.objects.filter(email__iexact=email).first() if email else None


def is_taken(email, exclude_pk=None):
    return User.objects.filter(email__iexact=email).exclude(pk=exclude_pk).exists()


class EmailBackend(ModelBackend):
    """Signs in by email. Django's own forms (/admin/) pass it as "username"."""

    def authenticate(self, request, username=None, password=None, email=None, **kwargs):
        email = email or username
        if email is None or password is None:
            return None
        user = find_by_email(email)
        if user is None:
            # Take as long as for an existing user.
            User().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None


# Password


def send_password_link(email):
    """Email a link for a new password. Does nothing for unknown addresses."""
    user = find_by_email(email)
    if user is None or not user.is_active:
        return
    try:
        _check_send_interval("password", user)
    except SentRecently:
        return
    link = _link(
        "reset-password",
        uid=urlsafe_base64_encode(force_bytes(user.pk)),
        token=password_token_generator.make_token(user),
    )
    _send(
        "password",
        user,
        user.email,
        _("Change your password"),
        _(
            "Hello!\n\n"
            "To set a new password, open this link:\n"
            "%(link)s\n\n"
            "The link works for %(days)s days. If you did not ask for this, "
            "ignore this email: your password stays the same."
        ),
        link,
    )


def get_user_for_password_link(uid, token):
    try:
        pk = int(force_str(urlsafe_base64_decode(uid)))
    except (TypeError, ValueError, OverflowError) as error:
        raise InvalidLink from error
    user = User.objects.select_for_update().filter(pk=pk, is_active=True).first()
    if user is None or not password_token_generator.check_token(user, token):
        raise InvalidLink
    return user


def set_password(user, password):
    """Save the password and sign the user out everywhere."""
    user.set_password(password)
    user.save(update_fields=["password"])
    BlacklistedToken.objects.bulk_create(
        [
            BlacklistedToken(token=token)
            for token in OutstandingToken.objects.filter(
                user=user, blacklistedtoken__isnull=True
            )
        ],
        ignore_conflicts=True,
    )


# Email
#
# Two links, one after the other: the first goes to the current address and
# proves who is asking, the second goes to the new one and proves it works.


def request_email_change(user, new_email):
    """Email the first link and return the address it went to."""
    new_email = new_email.lower()
    if new_email == user.email.lower() or is_taken(new_email, exclude_pk=user.pk):
        raise EmailTaken
    _check_send_interval("email", user)
    if not user.email:  # Created in the admin: there is no address to ask.
        _send_new_address_link(user, new_email)
        return new_email
    _send(
        "email",
        user,
        user.email,
        _("Confirm the change of email"),
        _(
            "Hello!\n\n"
            "Someone asked to change the email of your account to %(email)s.\n"
            "If it was you, open this link:\n"
            "%(link)s\n\n"
            "Then we will send one more link to the new address. The link works "
            "for %(days)s days. If it was not you, ignore this email and change "
            "your password."
        ),
        _email_change_link(user, new_email, "current"),
        email=new_email,
    )
    return user.email


def confirm_email_change(token):
    """Handle either link. Returns (new email, whether it is already in use)."""
    try:
        data = signing.loads(
            token, salt=EMAIL_CHANGE_SALT, max_age=settings.PASSWORD_RESET_TIMEOUT
        )
    except signing.BadSignature as error:
        raise InvalidLink from error

    with transaction.atomic():
        user = (
            User.objects.select_for_update()
            .filter(pk=data["user"], is_active=True)
            .first()
        )
        if user is None or not constant_time_compare(data["state"], _state(user)):
            raise InvalidLink
        new_email = data["email"]
        if is_taken(new_email, exclude_pk=user.pk):
            raise EmailTaken

        if data["step"] == "current":
            _check_send_interval("new-email", user)
            _send_new_address_link(user, new_email)
            return new_email, False

        user.email = new_email
        try:
            with transaction.atomic():
                user.save(update_fields=["email"])
        except IntegrityError as error:  # Taken in parallel.
            raise EmailTaken from error
        return new_email, True


def _send_new_address_link(user, new_email):
    _send(
        "new-email",
        user,
        new_email,
        _("Confirm your new email"),
        _(
            "Hello!\n\n"
            "To use this address for signing in, open this link:\n"
            "%(link)s\n\n"
            "The link works for %(days)s days. If you did not ask for this, "
            "ignore this email."
        ),
        _email_change_link(user, new_email, "new"),
    )


def _state(user):
    return salted_hmac(EMAIL_CHANGE_SALT, f"{user.password}{user.email}").hexdigest()


def _email_change_link(user, new_email, step):
    token = signing.dumps(
        {"user": user.pk, "email": new_email, "step": step, "state": _state(user)},
        salt=EMAIL_CHANGE_SALT,
    )
    return _link("change-email", token=token)


# Shared


def _link(page, **params):
    return f"{settings.FRONTEND_URL}/{page}?{urlencode(params)}"


def _interval_key(kind, user):
    return f"account-email:{kind}:{user.pk}"


def _check_send_interval(kind, user):
    if cache.get(_interval_key(kind, user)):
        raise SentRecently


def _send(kind, user, to, subject, body, link, **params):
    days = settings.PASSWORD_RESET_TIMEOUT // 86400
    send_email(to, subject, body % {"link": link, "days": days, **params})
    # Only after success, so a failed email can be retried at once.
    cache.set(_interval_key(kind, user), True, SEND_INTERVAL_SECONDS)
