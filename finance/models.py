from django.conf import settings
from django.db import IntegrityError, models, transaction


class Salon(models.Model):
    """Every record belongs to a salon, and users reach it as its members."""

    name = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name or f"#{self.pk}"

    @classmethod
    def for_user(cls, user):
        """The user's salon. Users without one (added in the admin) get their own."""
        try:
            return user.salon_membership.salon
        except SalonMember.DoesNotExist:
            pass
        try:
            with transaction.atomic():
                salon = cls.objects.create()
                SalonMember.objects.create(
                    salon=salon, user=user, role=SalonMember.Role.OWNER
                )
        except IntegrityError:  # Created by a parallel request.
            return SalonMember.objects.get(user=user).salon
        return salon


class SalonMember(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner"
        MASTER = "master"

    salon = models.ForeignKey(Salon, on_delete=models.CASCADE, related_name="members")
    # One salon per person for now.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="salon_membership",
    )
    role = models.CharField(max_length=10, choices=Role.choices)

    def __str__(self):
        return f"{self.user} — {self.salon}"


class SalonRecord(models.Model):
    """A record of a salon.

    `owner` is what the previous release reads. It is still written so that the
    release can be rolled back, and `salon` always follows it. The next step is
    to make `salon` required and drop `owner`.
    """

    salon = models.ForeignKey(
        Salon, on_delete=models.PROTECT, related_name="+", null=True, editable=False
    )

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.owner_id is not None:
            self.salon = Salon.for_user(self.owner)
        super().save(*args, **kwargs)


class Payment(SalonRecord):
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


class PaymentService(SalonRecord):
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


class MonthlyExpense(SalonRecord):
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


class Master(SalonRecord):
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


class Client(SalonRecord):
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
