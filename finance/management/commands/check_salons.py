from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q, Sum

from finance.models import (
    Client,
    Master,
    MonthlyExpense,
    Payment,
    PaymentService,
    SalonMember,
)

RECORDS = (Payment, PaymentService, MonthlyExpense, Master, Client)


class Command(BaseCommand):
    help = (
        "Attaches records saved by the previous release to their owner's salon, "
        "then compares each owner's records with those of the salon. Prints ids "
        "and totals only."
    )

    def handle(self, *args, **options):
        for model in RECORDS:
            name = model.__name__
            late = model.objects.filter(salon=None).exclude(owner=None)
            attached = 0
            for record in late:
                record.save()
                attached += 1
            orphans = model.objects.filter(salon=None).count()
            self.stdout.write(f"{name}: attached {attached}, without owner {orphans}")

        mismatched = False
        for member in SalonMember.objects.filter(role="owner").order_by("user_id"):
            by_owner = self.totals(owner=member.user_id)
            by_salon = self.totals(salon=member.salon_id)
            same = by_owner == by_salon
            mismatched |= not same
            self.stdout.write(
                f"user {member.user_id}, salon {member.salon_id}: "
                f"{by_salon} {'OK' if same else f'DIFFERS, by owner: {by_owner}'}"
            )
        if mismatched:
            raise CommandError("Some totals differ.")

    def totals(self, **scope):
        result = {m.__name__: m.objects.filter(**scope).count() for m in RECORDS}
        money = Payment.objects.filter(**scope).aggregate(
            income=Sum("amount", filter=Q(payment_type="income")),
            expense=Sum("amount", filter=Q(payment_type="expense")),
        )
        return {**result, **{key: str(value or 0) for key, value in money.items()}}
