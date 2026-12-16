from django.conf import settings
from django.db import models


class Payment(models.Model):
    class PaymentType(models.TextChoices):
        INCOME = "income"
        EXPENSE = "expense"

    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_type = models.CharField(max_length=7, choices=PaymentType.choices)
    date = models.DateField()
    service = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    monthly_expense = models.ForeignKey(
        "MonthlyExpense",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payments",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="payments",
        null=True,
        blank=True,
    )
    client = models.ForeignKey(
        "Client",
        on_delete=models.SET_NULL,
        related_name="payments",
        null=True,
        blank=True,
    )
    service_option = models.ForeignKey(
        "PaymentService",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payments",
    )
    # PROTECT keeps the visit history: archive a master instead of deleting.
    master = models.ForeignKey(
        "Master",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )

    def __str__(self):
        return f"{self.get_payment_type_display()}: {self.amount} — {self.service}"


class PaymentService(models.Model):
    name = models.CharField(max_length=100)
    default_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="payment_services",
        null=True,
        blank=True,
    )

    def __str__(self):
        return f"{self.name} - {self.default_amount}"


class MonthlyExpense(models.Model):
    name = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="monthly_expenses",
        null=True,
        blank=True,
    )

    def __str__(self):
        return f"{self.name} — {self.amount}"


class Master(models.Model):
    """A salon employee who performs visits."""

    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="masters",
    )

    def __str__(self):
        return self.name


class Client(models.Model):
    name = models.CharField(max_length=100)
    surname = models.CharField(max_length=100)
    phone = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="clients",
        null=True,
        blank=True,
    )

    def __str__(self):
        return f"{self.name} {self.surname}"


class EmailConfirmation(models.Model):
    """Exists while a self-registered user has not confirmed their email."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="email_confirmation",
    )
    sent_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return str(self.user)
