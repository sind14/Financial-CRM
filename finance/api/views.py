from django.db.models import ProtectedError
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from finance import services
from finance.api.serializers import (
    ClientSerializer,
    ClientWithStatsSerializer,
    MasterSerializer,
    MonthlyExpenseSerializer,
    PaymentSerializer,
    PaymentServiceSerializer,
    SalonSerializer,
    StatisticsSerializer,
)
from finance.models import (
    Client,
    Master,
    MonthlyExpense,
    Payment,
    PaymentService,
    Salon,
)


class SalonModelViewSet(viewsets.ModelViewSet):
    """CRUD limited to the records of the requesting user's salon.

    Records of other salons are reported as 404, never 403, so their existence
    is not revealed.
    """

    @property
    def salon(self):
        return Salon.for_user(self.request.user)

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


@extend_schema(
    parameters=[
        OpenApiParameter("payment_type", enum=Payment.PaymentType.values),
        OpenApiParameter("date_from", type=str, description="YYYY-MM-DD, inclusive"),
        OpenApiParameter("date_to", type=str, description="YYYY-MM-DD, inclusive"),
        OpenApiParameter("client", type=int),
        OpenApiParameter("master", type=int),
    ]
)
class PaymentViewSet(SalonModelViewSet):
    # Model hint for schema generation; real data comes from get_queryset().
    queryset = Payment.objects.none()
    serializer_class = PaymentSerializer

    def get_queryset(self):
        payments = services.get_payments(self.salon)

        if self.action != "list":
            return payments

        params = self.request.query_params

        payment_type = params.get("payment_type")
        if payment_type:
            if payment_type not in Payment.PaymentType.values:
                raise ValidationError({"payment_type": "Invalid payment type."})
            payments = payments.filter(payment_type=payment_type)

        for param, lookup in (("date_from", "date__gte"), ("date_to", "date__lte")):
            value = params.get(param)
            if value:
                parsed = parse_date(value)
                if parsed is None:
                    raise ValidationError({param: "Use the YYYY-MM-DD format."})
                payments = payments.filter(**{lookup: parsed})

        for param in ("client", "master"):
            value = params.get(param)
            if value:
                if not value.isdigit():
                    raise ValidationError({param: "Must be an integer id."})
                payments = payments.filter(**{f"{param}_id": int(value)})

        return payments

    def perform_create(self, serializer):
        # The serializer sets the owner and keeps `service` in sync.
        serializer.save()


class PaymentServiceViewSet(SalonModelViewSet):
    # Model hint for schema generation; real data comes from get_queryset().
    queryset = PaymentService.objects.none()
    serializer_class = PaymentServiceSerializer

    def get_queryset(self):
        return services.get_payment_services(self.salon)


class MonthlyExpenseViewSet(SalonModelViewSet):
    # Model hint for schema generation; real data comes from get_queryset().
    queryset = MonthlyExpense.objects.none()
    serializer_class = MonthlyExpenseSerializer

    def get_queryset(self):
        return services.get_monthly_expenses(self.salon)

    def perform_create(self, serializer):
        # The serializer sets the owner and creates this month's payment.
        serializer.save()


class MasterViewSet(SalonModelViewSet):
    # Model hint for schema generation; real data comes from get_queryset().
    queryset = Master.objects.none()
    serializer_class = MasterSerializer

    def get_queryset(self):
        return services.get_masters(self.salon)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError as error:
            raise ValidationError(
                {"detail": _("This master has visits. Archive them instead.")}
            ) from error


class ClientViewSet(SalonModelViewSet):
    # Model hint for schema generation; real data comes from get_queryset().
    queryset = Client.objects.none()

    def get_queryset(self):
        if self.action in ("list", "retrieve"):
            return services.get_clients_with_stats(self.salon)
        return services.get_clients(self.salon)

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return ClientWithStatsSerializer
        if self.action == "payments":
            return PaymentSerializer
        return ClientSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "q",
                type=str,
                required=True,
                description="Words matched against name, surname and phone.",
            )
        ],
        responses=ClientSerializer(many=True),
    )
    @action(detail=False, methods=["get"], pagination_class=None)
    def search(self, request):
        clients = services.search_clients(
            self.salon, request.query_params.get("q", "").strip()
        )
        return Response(ClientSerializer(clients, many=True).data)

    @extend_schema(responses=PaymentSerializer(many=True))
    @action(detail=True, methods=["get"])
    def payments(self, request, pk=None):
        client = self.get_object()
        payments = services.get_client_income_payments(
            self.salon, client
        ).select_related("client", "service_option", "master")
        page = self.paginate_queryset(payments)
        serializer = PaymentSerializer(page, many=True, context={"request": request})
        return self.get_paginated_response(serializer.data)


class StatisticsView(APIView):
    @extend_schema(responses=StatisticsSerializer)
    def get(self, request):
        return Response(
            StatisticsSerializer(
                services.get_statistics(Salon.for_user(request.user))
            ).data
        )


class SalonView(APIView):
    @extend_schema(responses=SalonSerializer)
    def get(self, request):
        return Response(SalonSerializer(Salon.for_user(request.user)).data)

    @extend_schema(request=SalonSerializer, responses=SalonSerializer)
    def patch(self, request):
        salon = Salon.for_user(request.user)
        if not salon.members.filter(user=request.user, role="owner").exists():
            raise PermissionDenied
        serializer = SalonSerializer(salon, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
