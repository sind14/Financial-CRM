from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from finance.models import (
    Client,
    Master,
    MonthlyExpense,
    Payment,
    PaymentService,
    Salon,
    SalonMember,
)

User = get_user_model()
RECORDS = (Payment, PaymentService, MonthlyExpense, Master, Client)


def create_records(owner, amount="100.00", get=lambda model: model):
    """One record of each kind."""
    today = timezone.localdate()
    client = get(Client).objects.create(name="A", surname="B", owner=owner)
    get(Master).objects.create(name="M", owner=owner)
    get(PaymentService).objects.create(name="S", default_amount=1, owner=owner)
    get(MonthlyExpense).objects.create(name="E", amount=1, owner=owner)
    get(Payment).objects.create(
        amount=amount, payment_type="income", date=today, client=client, owner=owner
    )


class SalonTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("a", email="a@example.com")
        self.client.force_authenticate(self.user)

    def get(self, path):
        return self.client.get(f"/api/v1/{path}")

    def test_salon_is_created_once(self):
        first = self.get("salon/").data
        self.assertEqual(first["name"], "")
        self.assertEqual(self.get("salon/").data, first)
        self.assertEqual(self.get("auth/me/").data["salon"], first)
        self.assertEqual(Salon.objects.count(), 1)

    def test_rename(self):
        response = self.client.patch(
            "/api/v1/salon/", {"name": 'Salon "Ola"'}, format="json"
        )
        self.assertEqual(response.data["name"], 'Salon "Ola"')
        self.assertEqual(self.get("auth/me/").data["salon"]["name"], 'Salon "Ola"')

    def test_only_the_owner_renames(self):
        self.get("salon/")
        SalonMember.objects.update(role=SalonMember.Role.MASTER)
        response = self.client.patch("/api/v1/salon/", {"name": "X"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_salons_do_not_see_each_other(self):
        stranger = User.objects.create_user("b", email="b@example.com")
        create_records(stranger, "999.00")
        for path in (
            "payments",
            "payment-services",
            "monthly-expenses",
            "masters",
            "clients",
        ):
            self.assertEqual(self.get(f"{path}/").data["results"], [], path)
        for model, path in ((Client, "clients"), (Payment, "payments")):
            pk = model.objects.get().pk
            self.assertEqual(self.get(f"{path}/{pk}/").status_code, 404)
        self.assertEqual(self.get("clients/search/?q=A").data, [])
        total = self.get("statistics/").data["total"]
        self.assertEqual((total["income"], total["clients"]), ("0.00", 0))
        response = self.client.post(
            "/api/v1/payments/",
            {
                "amount": "1",
                "payment_type": "income",
                "date": "2026-01-01",
                "client": Client.objects.get().pk,
            },
            format="json",
        )
        self.assertIn("client", response.data)

    def test_api_writes_owner_and_salon(self):
        self.client.post("/api/v1/clients/", {"name": "A", "surname": "B"})
        self.client.post("/api/v1/monthly-expenses/", {"name": "Rent", "amount": "5"})
        salon = Salon.objects.get()
        for model in (Client, MonthlyExpense, Payment):
            record = model.objects.get()
            self.assertEqual((record.owner, record.salon), (self.user, salon))

    def test_check_command_attaches_late_records(self):
        create_records(self.user)
        for model in RECORDS:
            model.objects.update(salon=None)
        out = StringIO()
        call_command("check_salons", stdout=out)
        self.assertIn("Payment: attached 1, without owner 0", out.getvalue())
        self.assertNotIn("DIFFERS", out.getvalue())
        self.assertEqual(self.get("clients/").data["count"], 1)

    @override_settings(EMAIL_ENABLED=True, FRONTEND_URL="https://crm.example.com")
    def test_registration_with_salon_name(self):
        self.client.force_authenticate(None)
        for email, name in (("c@example.com", "Mell Studio"), ("d@example.com", "")):
            response = self.client.post(
                "/api/v1/auth/register/",
                {"email": email, "password": "Krasa-2026-salon", "salon_name": name},
                format="json",
            )
            self.assertEqual(response.status_code, 204)
            user = User.objects.get(email=email)
            self.assertEqual(Salon.for_user(user).name, name)
        self.assertEqual(len(mail.outbox), 2)


class FillSalonsMigrationTests(TransactionTestCase):
    def migrate(self, name):
        executor = MigrationExecutor(connection)
        executor.migrate([("finance", name)])
        return executor.loader.project_state([("finance", name)]).apps

    def test_every_record_moves_to_its_owners_salon(self):
        last = MigrationExecutor(connection).loader.graph.leaf_nodes("finance")[0][1]
        self.addCleanup(self.migrate, last)
        old = self.migrate("0014_unique_user_email")
        users = [
            old.get_model("auth", "User").objects.create(username=f"u{i}", email="")
            for i in range(3)
        ]
        for i, user in enumerate(users[:2], 1):
            create_records(
                user, Decimal(i * 100), lambda m: old.get_model("finance", m.__name__)
            )

        self.migrate("0016_fill_salons")
        self.assertEqual(SalonMember.objects.filter(role="owner").count(), 3)
        for model in RECORDS:
            self.assertEqual(model.objects.count(), 2)
            for record in model.objects.all():
                self.assertEqual(
                    record.salon.members.get().user_id, record.owner_id, model
                )
        call_command("check_salons", stdout=StringIO())
