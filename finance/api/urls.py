from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from finance.api import auth
from finance.api.views import (
    ClientViewSet,
    MasterViewSet,
    MonthlyExpenseViewSet,
    PaymentServiceViewSet,
    PaymentViewSet,
    SalonView,
    StatisticsView,
)

app_name = "api"

router = DefaultRouter()
router.register("payments", PaymentViewSet, basename="payment")
router.register("payment-services", PaymentServiceViewSet, basename="payment-service")
router.register("monthly-expenses", MonthlyExpenseViewSet, basename="monthly-expense")
router.register("clients", ClientViewSet, basename="client")
router.register("masters", MasterViewSet, basename="master")

auth_urlpatterns = [
    path("login/", auth.WebLoginView.as_view(), name="login"),
    path("refresh/", auth.WebRefreshView.as_view(), name="refresh"),
    path("logout/", auth.WebLogoutView.as_view(), name="logout"),
    path("token/", auth.MobileTokenObtainView.as_view(), name="token"),
    path(
        "token/refresh/",
        auth.MobileTokenRefreshView.as_view(),
        name="token-refresh",
    ),
    path(
        "token/blacklist/",
        auth.MobileTokenBlacklistView.as_view(),
        name="token-blacklist",
    ),
    path("register/", auth.RegisterView.as_view(), name="register"),
    path(
        "register/resend/",
        auth.ResendConfirmationView.as_view(),
        name="register-resend",
    ),
    path(
        "register/confirm/",
        auth.ConfirmEmailView.as_view(),
        name="register-confirm",
    ),
    path("password/link/", auth.PasswordLinkView.as_view(), name="password-link"),
    path("password/reset/", auth.ResetPasswordView.as_view(), name="password-reset"),
    path("email/change/", auth.EmailChangeView.as_view(), name="email-change"),
    path(
        "email/confirm/",
        auth.ConfirmEmailChangeView.as_view(),
        name="email-confirm",
    ),
    path("me/", auth.MeView.as_view(), name="me"),
]

urlpatterns = [
    path("auth/", include((auth_urlpatterns, "auth"))),
    path("salon/", SalonView.as_view(), name="salon"),
    path("statistics/", StatisticsView.as_view(), name="statistics"),
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api:schema"), name="docs"),
    path("", include(router.urls)),
]
