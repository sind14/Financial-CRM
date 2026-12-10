import io
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from finance.models import MonthlyExpense, Payment, PaymentService

User = get_user_model()


class ModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            password="testpassword123",
        )

    def test_payment_service_creation_and_str(self):
        service = PaymentService.objects.create(
            name="Консультація",
            default_amount=Decimal("150.00"),
            owner=self.user,
        )
        self.assertEqual(str(service), "Консультація - 150.00")
        self.assertEqual(self.user.payment_services.count(), 1)
        self.assertEqual(self.user.payment_services.first(), service)

    def test_payment_with_service_str(self):
        service = PaymentService.objects.create(
            name="Масаж",
            default_amount=Decimal("200.00"),
            owner=self.user,
        )
        payment = Payment.objects.create(
            amount=Decimal("200.00"),
            payment_type=Payment.PaymentType.INCOME,
            date=timezone.localdate(),
            service="Масаж",
            service_option=service,
            owner=self.user,
        )
        self.assertIn("Масаж", str(payment))
        self.assertEqual(payment.service_option, service)


class GenerateMonthlyExpensesCommandTests(TestCase):
    def test_creates_payment_for_monthly_expense(self):
        user = User.objects.create_user(username="testuser", password="x" * 12)
        expense = MonthlyExpense.objects.create(
            name="Оренда офісу",
            amount=Decimal("10000.00"),
            owner=user,
        )
        call_command("generate_monthly_expenses", stdout=io.StringIO())
        payment = Payment.objects.filter(monthly_expense=expense, owner=user).first()
        self.assertIsNotNone(payment)
        self.assertEqual(payment.service, "Оренда офісу")
