"""JWT authentication endpoints.

Web client (``/api/v1/auth/login|refresh|logout/``): the access token is
returned in the response body and kept in memory by the frontend; the refresh
token lives only in an HttpOnly cookie scoped to ``/api/v1/auth/``.

Mobile client (``/api/v1/auth/token/...``): standard SimpleJWT views, both
tokens are sent in the response body.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.translation import gettext as _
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

from finance import registration
from finance.api.serializers import (
    ConfirmEmailSerializer,
    RegisterSerializer,
    ResendConfirmationSerializer,
    UserSerializer,
)

User = get_user_model()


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
    def validate(self, attrs):
        # Self-registered users sign in with their email, saved in lower case;
        # phone keyboards like to capitalise the first letter.
        username = attrs[self.username_field]
        if "@" in username and not User.objects.filter(username=username).exists():
            attrs[self.username_field] = username.strip().lower()

        try:
            return super().validate(attrs)
        except AuthenticationFailed:
            # Only someone who knows the password learns about the account.
            user = User.objects.filter(username=attrs[self.username_field]).first()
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


class RegistrationUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class RegistrationView(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "register"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not settings.REGISTRATION_ENABLED:
            raise RegistrationUnavailable(_("Registration is closed."))


class RegisterView(RegistrationView):
    @extend_schema(request=RegisterSerializer, responses={204: None})
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            registration.register(**serializer.validated_data)
        except registration.EmailTaken as error:
            raise ValidationError(
                {"email": [_("An account with this email already exists.")]}
            ) from error
        except registration.SentRecently as error:
            raise ValidationError(
                {"email": [_("We have just sent an email. Try again in a minute.")]}
            ) from error
        except registration.ConfirmationEmailFailed as error:
            raise RegistrationUnavailable(
                _("The email could not be sent. Try again later.")
            ) from error
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResendConfirmationView(RegistrationView):
    @extend_schema(
        request=ResendConfirmationSerializer,
        responses={204: None},
        description="Always 204, so it does not reveal who is registered.",
    )
    def post(self, request):
        serializer = ResendConfirmationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            registration.resend(serializer.validated_data["email"])
        except registration.ConfirmationEmailFailed as error:
            raise RegistrationUnavailable(
                _("The email could not be sent. Try again later.")
            ) from error
        return Response(status=status.HTTP_204_NO_CONTENT)


class ConfirmEmailView(AuthThrottleMixin, APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)

    @extend_schema(request=ConfirmEmailSerializer, responses={204: None})
    def post(self, request):
        serializer = ConfirmEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not registration.confirm(**serializer.validated_data):
            raise ValidationError({"detail": _("The link is invalid or has expired.")})
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    @extend_schema(responses=UserSerializer)
    def get(self, request):
        return Response(UserSerializer(request.user).data)
