from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from finance import services
from finance.models import (
    Client,
    Master,
    MonthlyExpense,
    Payment,
    PaymentService,
    Salon,
)

POSITIVE_AMOUNT = {
    "min_value": Decimal("0.01"),
    "error_messages": {"min_value": _("Amount must be greater than zero.")},
}


class SalonPrimaryKeyRelatedField(serializers.PrimaryKeyRelatedField):
    """A FK field that only accepts objects of the requesting user's salon."""

    def __init__(self, get_queryset, **kwargs):
        self._get_salon_queryset = get_queryset
        super().__init__(**kwargs)

    def get_queryset(self):
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return self._get_salon_queryset(None).none()
        return self._get_salon_queryset(Salon.for_user(request.user))


class SalonSerializer(serializers.ModelSerializer):
    class Meta:
        model = Salon
        fields = ("id", "name")


class UserSerializer(serializers.ModelSerializer):
    salon = serializers.SerializerMethodField()

    class Meta:
        model = get_user_model()
        fields = ("id", "first_name", "last_name", "email", "salon")
        read_only_fields = fields

    def get_salon(self, user) -> SalonSerializer:
        return SalonSerializer(Salon.for_user(user)).data


def check_password_strength(password, user):
    try:
        validate_password(password, user)
    except DjangoValidationError as error:
        raise serializers.ValidationError({"password": error.messages}) from error


class RegisterSerializer(serializers.Serializer):
    salon_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    email = serializers.EmailField(max_length=150)
    password = serializers.CharField(
        max_length=128, write_only=True, trim_whitespace=False
    )

    def validate(self, attrs):
        email = attrs["email"]
        check_password_strength(attrs["password"], get_user_model()(email=email))
        return attrs


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=150)


class ResetPasswordSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=64)
    token = serializers.CharField(max_length=128)
    password = serializers.CharField(
        max_length=128, write_only=True, trim_whitespace=False
    )


class ConfirmEmailChangeSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=1024)


class ConfirmEmailSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=64)
    token = serializers.CharField(max_length=128)


class PaymentServiceSerializer(serializers.ModelSerializer):
    default_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, **POSITIVE_AMOUNT
    )

    class Meta:
        model = PaymentService
        fields = ("id", "name", "default_amount")


class MonthlyExpenseSerializer(serializers.ModelSerializer):
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, **POSITIVE_AMOUNT
    )

    class Meta:
        model = MonthlyExpense
        fields = ("id", "name", "amount", "created_at")
        read_only_fields = ("created_at",)

    def create(self, validated_data):
        return services.create_monthly_expense(
            MonthlyExpense(**validated_data),
            owner=self.context["request"].user,
        )

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        return services.update_monthly_expense(instance)


class MasterSerializer(serializers.ModelSerializer):
    class Meta:
        model = Master
        fields = ("id", "name", "phone", "is_active", "created_at")
        read_only_fields = ("created_at",)


class ClientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Client
        fields = ("id", "name", "surname", "phone", "created_at")
        read_only_fields = ("created_at",)


class ClientWithStatsSerializer(ClientSerializer):
    visits_count = serializers.IntegerField(read_only=True)
    last_visit = serializers.DateField(read_only=True, allow_null=True)
    total_spent = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True
    )

    class Meta(ClientSerializer.Meta):
        fields = (
            *ClientSerializer.Meta.fields,
            "visits_count",
            "last_visit",
            "total_spent",
        )
        read_only_fields = (
            *ClientSerializer.Meta.read_only_fields,
            "visits_count",
            "last_visit",
            "total_spent",
        )


class PaymentSerializer(serializers.ModelSerializer):
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, **POSITIVE_AMOUNT
    )
    client = SalonPrimaryKeyRelatedField(
        services.get_clients,
        allow_null=True,
        required=False,
    )
    service_option = SalonPrimaryKeyRelatedField(
        services.get_payment_services,
        allow_null=True,
        required=False,
    )
    master = SalonPrimaryKeyRelatedField(
        services.get_masters,
        allow_null=True,
        required=False,
    )
    client_name = serializers.SerializerMethodField()
    master_name = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = (
            "id",
            "amount",
            "payment_type",
            "date",
            "service_option",
            "service",
            "description",
            "client",
            "client_name",
            "master",
            "master_name",
            "monthly_expense",
            "created_at",
        )
        read_only_fields = ("service", "monthly_expense", "created_at")

    def get_client_name(self, payment) -> str | None:
        return str(payment.client) if payment.client else None

    def get_master_name(self, payment) -> str | None:
        return payment.master.name if payment.master else None

    def validate(self, attrs):
        client = attrs.get("client", getattr(self.instance, "client", None))
        master = attrs.get("master", getattr(self.instance, "master", None))
        payment_type = attrs.get(
            "payment_type", getattr(self.instance, "payment_type", None)
        )

        if client is not None and payment_type == Payment.PaymentType.EXPENSE:
            raise serializers.ValidationError(
                {"payment_type": _("Expenses cannot be assigned to a client.")}
            )

        if master is not None and payment_type == Payment.PaymentType.EXPENSE:
            raise serializers.ValidationError(
                {"payment_type": _("Expenses cannot be assigned to a master.")}
            )

        return attrs

    def create(self, validated_data):
        return services.save_payment(
            Payment(owner=self.context["request"].user, **validated_data)
        )

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        return services.save_payment(instance)


class StatisticsTotalSerializer(serializers.Serializer):
    income = serializers.DecimalField(max_digits=14, decimal_places=2)
    expense = serializers.DecimalField(max_digits=14, decimal_places=2)
    profit = serializers.DecimalField(max_digits=14, decimal_places=2)
    clients = serializers.IntegerField()
    procedures = serializers.IntegerField()


class StatisticsCurrentMonthSerializer(serializers.Serializer):
    income = serializers.DecimalField(max_digits=14, decimal_places=2)
    expense = serializers.DecimalField(max_digits=14, decimal_places=2)
    profit = serializers.DecimalField(max_digits=14, decimal_places=2)
    new_clients = serializers.IntegerField()
    returning_clients = serializers.IntegerField()


class StatisticsMonthSerializer(serializers.Serializer):
    year = serializers.IntegerField(source="month_date.year")
    month = serializers.IntegerField(source="month_date.month")
    income = serializers.DecimalField(max_digits=14, decimal_places=2)
    expense = serializers.DecimalField(max_digits=14, decimal_places=2)
    profit = serializers.DecimalField(max_digits=14, decimal_places=2)
    unique_clients = serializers.IntegerField()
    procedures_count = serializers.IntegerField()
    new_clients = serializers.IntegerField()
    returning_clients = serializers.IntegerField()


class StatisticsSerializer(serializers.Serializer):
    total = StatisticsTotalSerializer()
    current_month = StatisticsCurrentMonthSerializer()
    monthly = StatisticsMonthSerializer(many=True)
