"""JWT authentication endpoints.

Web client (``/api/v1/auth/login|refresh|logout/``): the access token is
returned in the response body and kept in memory by the frontend; the refresh
token lives only in an HttpOnly cookie scoped to ``/api/v1/auth/``.

Mobile client (``/api/v1/auth/token/...``): standard SimpleJWT views, both
tokens are sent in the response body.
"""

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import (
    APIException,
    AuthenticationFailed,
    PermissionDenied,
    ValidationError,
)
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import (
    TokenBlacklistView,
    TokenObtainPairView,
    TokenRefreshView,
)

from finance import accounts, registration
from finance.api.serializers import (
    ConfirmEmailChangeSerializer,
    ConfirmEmailSerializer,
    EmailSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
    UserSerializer,
    check_password_strength,
)
from finance.mail import EmailSendError


def _set_refresh_cookie(response, refresh_token):
    response.set_cookie(
        settings.JWT_REFRESH_COOKIE_NAME,
        refresh_token,
        max_age=int(jwt_settings.REFRESH_TOKEN_LIFETIME.total_seconds()),
        path=settings.JWT_REFRESH_COOKIE_PATH,
        secure=settings.JWT_REFRESH_COOKIE_SECURE,
        httponly=True,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )


def _delete_refresh_cookie(response):
    response.delete_cookie(
        settings.JWT_REFRESH_COOKIE_NAME,
        path=settings.JWT_REFRESH_COOKIE_PATH,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )


class AuthThrottleMixin:
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"


class CookieAuthView(AuthThrottleMixin, APIView):
    # Credentials come from the body or the refresh cookie, never the session,
    # so no session/CSRF authentication is applied here.
    authentication_classes = ()
    permission_classes = (AllowAny,)

    def get_authenticate_header(self, request):
        # Without authentication classes DRF would turn 401 into 403.
        return 'Bearer realm="api"'


access_response = inline_serializer(
    "AccessTokenResponse",
    {"access": serializers.CharField(), "user": UserSerializer()},
)


class LoginSerializer(TokenObtainPairSerializer):
    username_field = "email"

    def to_internal_value(self, data):
        # Clients released before email-only sign-in send the email as "username".
        if "email" not in data and "username" in data:
            data = {"email": data["username"], "password": data.get("password")}
        return super().to_internal_value(data)

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except AuthenticationFailed:
            # Only someone who knows the password learns about the account.
            user = accounts.find_by_email(attrs["email"])
            if (
                user is not None
                and registration.is_pending(user)
                and user.check_password(attrs["password"])
            ):
                raise PermissionDenied(
                    {
                        "detail": _("Confirm your email first."),
                        "code": "email_not_confirmed",
                    }
                ) from None
            raise


class WebLoginView(CookieAuthView):
    @extend_schema(request=LoginSerializer, responses=access_response)
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as error:
            raise InvalidToken(error.args[0]) from error

        response = Response(
            {
                "access": serializer.validated_data["access"],
                "user": UserSerializer(serializer.user).data,
            }
        )
        _set_refresh_cookie(response, serializer.validated_data["refresh"])
        return response


class WebRefreshView(CookieAuthView):
    @extend_schema(
        request=None,
        responses=inline_serializer(
            "AccessTokenOnlyResponse", {"access": serializers.CharField()}
        ),
    )
    def post(self, request):
        refresh = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME)
        if not refresh:
            raise InvalidToken("Refresh token cookie is missing.")

        serializer = TokenRefreshSerializer(data={"refresh": refresh})
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as error:
            response = Response(
                {"detail": str(error), "code": "token_not_valid"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            _delete_refresh_cookie(response)
            return response

        response = Response({"access": serializer.validated_data["access"]})
        if "refresh" in serializer.validated_data:
            _set_refresh_cookie(response, serializer.validated_data["refresh"])
        return response


class WebLogoutView(CookieAuthView):
    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        refresh = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME)
        if refresh:
            try:
                RefreshToken(refresh).blacklist()
            except TokenError:
                pass  # Already invalid or expired: nothing left to revoke.

        response = Response(status=status.HTTP_204_NO_CONTENT)
        _delete_refresh_cookie(response)
        return response


class MobileTokenObtainView(AuthThrottleMixin, TokenObtainPairView):
    serializer_class = LoginSerializer


class MobileTokenRefreshView(AuthThrottleMixin, TokenRefreshView):
    pass


class MobileTokenBlacklistView(AuthThrottleMixin, TokenBlacklistView):
    pass


class EmailUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class SendsEmailMixin:
    """For views that email a link: 503 when that is impossible or fails."""

    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "register"
    closed_message = gettext_lazy("The email could not be sent. Try again later.")

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not settings.EMAIL_ENABLED:
            raise EmailUnavailable(self.closed_message)

    def handle_exception(self, exc):
        if isinstance(exc, EmailSendError):
            exc = EmailUnavailable(_("The email could not be sent. Try again later."))
        return super().handle_exception(exc)


class PublicView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)


def _email_taken():
    return ValidationError({"email": [_("An account with this email already exists.")]})


def _sent_recently():
    return ValidationError(
        {"email": [_("We have just sent an email. Try again in a minute.")]}
    )


def _invalid_link():
    return ValidationError({"detail": _("The link is invalid or has expired.")})


class RegisterView(SendsEmailMixin, PublicView):
    closed_message = gettext_lazy("Registration is closed.")

    @extend_schema(request=RegisterSerializer, responses={204: None})
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            registration.register(**serializer.validated_data)
        except registration.EmailTaken as error:
            raise _email_taken() from error
        except registration.SentRecently as error:
            raise _sent_recently() from error
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResendConfirmationView(SendsEmailMixin, PublicView):
    closed_message = gettext_lazy("Registration is closed.")

    @extend_schema(
        request=EmailSerializer,
        responses={204: None},
        description="Always 204, so it does not reveal who is registered.",
    )
    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        registration.resend(serializer.validated_data["email"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ConfirmEmailView(AuthThrottleMixin, PublicView):
    @extend_schema(request=ConfirmEmailSerializer, responses={204: None})
    def post(self, request):
        serializer = ConfirmEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not registration.confirm(**serializer.validated_data):
            raise _invalid_link()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordLinkView(SendsEmailMixin, PublicView):
    @extend_schema(
        request=EmailSerializer,
        responses={204: None},
        description="Always 204, so it does not reveal who is registered.",
    )
    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        accounts.send_password_link(serializer.validated_data["email"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResetPasswordView(AuthThrottleMixin, PublicView):
    @extend_schema(
        request=ResetPasswordSerializer,
        responses={204: None},
        description="Sets the password and revokes the user's refresh tokens.",
    )
    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            try:
                user = accounts.get_user_for_password_link(data["uid"], data["token"])
            except accounts.InvalidLink as error:
                raise _invalid_link() from error
            check_password_strength(data["password"], user)
            accounts.set_password(user, data["password"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class EmailChangeView(SendsEmailMixin, APIView):
    @extend_schema(
        request=EmailSerializer,
        responses=inline_serializer(
            "EmailChangeResponse", {"sent_to": serializers.EmailField()}
        ),
        description="Emails a link to the current address, see email/confirm/.",
    )
    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            sent_to = accounts.request_email_change(
                request.user, serializer.validated_data["email"]
            )
        except accounts.EmailTaken as error:
            raise _email_taken() from error
        except accounts.SentRecently as error:
            raise _sent_recently() from error
        return Response({"sent_to": sent_to})


class ConfirmEmailChangeView(SendsEmailMixin, PublicView):
    @extend_schema(
        request=ConfirmEmailChangeSerializer,
        responses=inline_serializer(
            "ConfirmEmailChangeResponse",
            {"email": serializers.EmailField(), "changed": serializers.BooleanField()},
        ),
        description=(
            "Takes the link from the current address (then emails one to the new "
            "address, changed=false) and the link from the new one (changed=true)."
        ),
    )
    def post(self, request):
        serializer = ConfirmEmailChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            email, changed = accounts.confirm_email_change(
                serializer.validated_data["token"]
            )
        except accounts.InvalidLink as error:
            raise _invalid_link() from error
        except accounts.EmailTaken as error:
            raise _email_taken() from error
        except accounts.SentRecently as error:
            raise _sent_recently() from error
        return Response({"email": email, "changed": changed})


class MeView(APIView):
    @extend_schema(responses=UserSerializer)
    def get(self, request):
        return Response(UserSerializer(request.user).data)
