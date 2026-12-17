"""`reset_demo` and the public demo switch for the demo seeds.

The reset runs every night in the public demo; these tests pin down that it
refuses before deleting anything, and that a reset brings back exactly the
documented demo data however much visitors changed.
"""

from datetime import date
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from modules.accounts.models import Membership, Organization, Role
from modules.billing.models import BillingEvent, Customer
from modules.billing.services import LineInput, create_invoice
from modules.ledger.demo import EXPECTED_BALANCES_MINOR
from modules.ledger.models import BankAccount, Transaction
from modules.ledger.services import bank_account_balance

pytestmark = pytest.mark.django_db

PASSWORD = "public-demo-password-2026"


@pytest.fixture
def public_demo(settings):
    settings.DEBUG = False
    settings.PUBLIC_DEMO = True
    return settings


def seed(password: str = PASSWORD) -> None:
    call_command("seed_demo_orgs", password=password, stdout=StringIO())
    call_command("seed_demo_ledger", stdout=StringIO())


def balances() -> dict[tuple[str, str], int]:
    return {
        (account.organization.slug, account.display_name): bank_account_balance(
            account
        ).amount_minor
        for account in BankAccount.objects.select_related("organization")
    }


def snapshot() -> tuple:
    return (
        Organization.objects.count(),
        get_user_model().objects.count(),
        Membership.objects.count(),
        Transaction.objects.count(),
        BillingEvent.objects.count(),
    )


def test_public_demo_allows_the_seeds_without_debug(public_demo) -> None:
    seed()
    assert Organization.objects.count() == 2
    assert Transaction.objects.filter(journal_entry__isnull=False).exists()


def test_seeds_still_refuse_outside_debug_and_public_demo(settings) -> None:
    settings.DEBUG = False
    settings.PUBLIC_DEMO = False
    with pytest.raises(CommandError, match="LEDGERLENS_PUBLIC_DEMO"):
        call_command("seed_demo_orgs", password=PASSWORD)
    with pytest.raises(CommandError, match="LEDGERLENS_PUBLIC_DEMO"):
        call_command("seed_demo_ledger")
    with pytest.raises(CommandError, match="LEDGERLENS_PUBLIC_DEMO"):
        call_command("reset_demo", yes=True, password=PASSWORD)


def test_public_demo_seed_needs_a_long_password(public_demo) -> None:
    with pytest.raises(CommandError, match="16 characters"):
        call_command("seed_demo_orgs", password="Short-pass-9")
    assert Organization.objects.count() == 0


def test_reset_restores_the_documented_demo_after_visitor_changes(public_demo) -> None:
    seed()
    expected_counts = snapshot()
    lumen = Organization.objects.get(slug="lumen-studio")
    # Visitors rename the workspace, add a member, post a row and create billing history.
    lumen.name = "Renamed by a visitor"
    lumen.save()
    visitor = get_user_model().objects.create_user("v@visitor.example", "v@visitor.example", "x")
    Membership.objects.create(organization=lumen, user=visitor, role=Role.ANALYST)
    account = BankAccount.objects.filter(organization=lumen).first()
    Transaction.objects.create(
        organization=lumen,
        bank_account=account,
        posted_on="2026-12-01",
        description="Visitor row",
        amount_minor=-1234,
        currency=account.currency,
    )
    customer = Customer.objects.create(organization=lumen, name="Visitor customer")
    create_invoice(
        lumen,
        visitor,
        customer=customer,
        currency="EUR",
        issue_date=date(2026, 12, 1),
        due_date=date(2026, 12, 31),
        lines=[LineInput("Visitor work", 1, 5000)],
    )
    assert BillingEvent.objects.count() == 1

    out = StringIO()
    call_command("reset_demo", yes=True, password=PASSWORD, stdout=out)

    assert "Demo reset complete." in out.getvalue()
    assert snapshot() == expected_counts
    assert Organization.objects.get(slug="lumen-studio").name == "Lumen Design Studio"
    assert not get_user_model().objects.filter(email="v@visitor.example").exists()
    assert sorted(balances().values()) == sorted(EXPECTED_BALANCES_MINOR.values())


def test_reset_is_repeatable_and_the_password_works(public_demo) -> None:
    call_command("reset_demo", yes=True, password=PASSWORD, stdout=StringIO())
    first = (snapshot(), balances())
    call_command("reset_demo", yes=True, password=PASSWORD, stdout=StringIO())
    assert (snapshot(), balances()) == first

    client = APIClient()
    response = client.post(
        "/api/v1/auth/login",
        {"email": "lucia@lumen.example", "password": PASSWORD},
        format="json",
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"password": PASSWORD}, "--yes"),
        ({"yes": True, "password": "Short-pass-9"}, "16 characters"),
        ({"yes": True, "password": "1234567890123456"}, "numeric"),
    ],
)
def test_reset_refusals_delete_nothing(public_demo, monkeypatch, options, message) -> None:
    seed()
    before = snapshot()
    monkeypatch.delenv("LEDGERLENS_DEMO_PASSWORD", raising=False)
    with pytest.raises(CommandError, match=message):
        call_command("reset_demo", **options)
    assert snapshot() == before


def test_reset_needs_a_password(public_demo, monkeypatch) -> None:
    monkeypatch.delenv("LEDGERLENS_DEMO_PASSWORD", raising=False)
    with pytest.raises(CommandError, match="LEDGERLENS_DEMO_PASSWORD"):
        call_command("reset_demo", yes=True)


def test_reset_reads_the_password_from_the_environment(public_demo, monkeypatch) -> None:
    monkeypatch.setenv("LEDGERLENS_DEMO_PASSWORD", PASSWORD)
    call_command("reset_demo", yes=True, stdout=StringIO())
    assert Organization.objects.count() == 2


def test_reset_refuses_a_database_with_real_organizations(public_demo) -> None:
    seed()
    Organization.objects.create(name="Real Customer Ltd", slug="real-customer")
    before = snapshot()
    with pytest.raises(CommandError, match="1 non-demo organization"):
        call_command("reset_demo", yes=True, password=PASSWORD)
    assert snapshot() == before
    assert Organization.objects.filter(slug="real-customer").exists()


def test_reset_output_masks_the_demo_addresses(public_demo) -> None:
    out = StringIO()
    call_command("reset_demo", yes=True, password=PASSWORD, stdout=out)
    assert "lucia@lumen.example" not in out.getvalue()
    assert "l***@lumen.example" in out.getvalue()
    assert PASSWORD not in out.getvalue()
