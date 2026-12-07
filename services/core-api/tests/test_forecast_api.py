"""Forecast snapshots built from the ledger and billing records."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from modules.billing.models import Customer, Vendor
from modules.forecast import services
from modules.forecast.models import AppendOnlyError, ForecastSnapshot
from modules.ledger.models import BankAccount, Category, CategoryKind, Transaction
from modules.ledger.services import post_transaction

TODAY = timezone.localdate()


def base(org) -> str:
    return f"/api/v1/orgs/{org.id}"


@pytest.fixture
def owner(as_user, people):
    return as_user(people["owner"])


@pytest.fixture
def books(org_a):
    checking = BankAccount.objects.create(
        organization=org_a, display_name="Checking", currency="EUR"
    )
    usd = BankAccount.objects.create(organization=org_a, display_name="USD", currency="USD")
    sales = Category.objects.create(organization=org_a, name="Sales", kind=CategoryKind.INCOME)
    for account, amount, days_ago in [(checking, 500_000, 10), (usd, 70_000, 10)]:
        txn = Transaction.objects.create(
            organization=org_a,
            bank_account=account,
            posted_on=TODAY - timedelta(days=days_ago),
            description="Opening deposit",
            amount_minor=amount,
            currency=account.currency,
            category=sales,
        )
        post_transaction(txn)
    return {
        "checking": checking,
        "usd": usd,
        "sales": sales,
        "customer": Customer.objects.create(organization=org_a, name="Acme"),
        "vendor": Vendor.objects.create(organization=org_a, name="Landlord"),
    }


def invoice(client, org, customer, *, total="1000.00", due_in=5, currency="EUR", send=True):
    body = {
        "customer": str(customer.id),
        "currency": currency,
        "issue_date": (TODAY - timedelta(days=20)).isoformat(),
        "due_date": (TODAY + timedelta(days=due_in)).isoformat(),
        "lines": [{"description": "Work", "quantity": 1, "unit_price": total}],
    }
    response = client.post(f"{base(org)}/invoices", body, format="json")
    assert response.status_code == 201, response.json()
    doc = response.json()
    if send:
        response = client.post(
            f"{base(org)}/invoices/{doc['id']}/send", {"version": doc["version"]}, format="json"
        )
        assert response.status_code == 200, response.json()
        doc = response.json()
    return doc


def bill(client, org, vendor, *, total="2500.00", due_in=3, reference="", approve=True):
    body = {
        "vendor": str(vendor.id),
        "reference": reference,
        "description": "Rent",
        "currency": "EUR",
        "bill_date": (TODAY - timedelta(days=20)).isoformat(),
        "due_date": (TODAY + timedelta(days=due_in)).isoformat(),
        "total": total,
    }
    response = client.post(f"{base(org)}/bills", body, format="json")
    assert response.status_code == 201, response.json()
    doc = response.json()
    if approve:
        response = client.post(
            f"{base(org)}/bills/{doc['id']}/approve", {"version": doc["version"]}, format="json"
        )
        assert response.status_code == 200, response.json()
        doc = response.json()
    return doc


def forecast(client, org, **body):
    return client.post(f"{base(org)}/forecasts", {"horizon_days": 14, **body}, format="json")


def test_snapshot_combines_balances_invoices_and_bills(owner, org_a, books) -> None:
    inv = invoice(owner, org_a, books["customer"], total="1000.00", due_in=5)
    rent = bill(owner, org_a, books["vendor"], total="6000.00", due_in=3)
    invoice(owner, org_a, books["customer"], total="99.00", send=False)  # draft: not a plan

    response = forecast(owner, org_a, currency="EUR", low_cash_threshold="100.00")
    assert response.status_code == 201, response.json()
    body = response.json()

    assert body["version"] == 1 and body["reused"] is False
    assert body["opening"] == {"minor": 500_000, "amount": "5000.00"}
    assert body["closing"]["amount"] == "0.00"
    assert body["lowest_balance"] == {"minor": -100_000, "amount": "-1000.00"}
    day3 = (TODAY + timedelta(days=3)).isoformat()
    assert body["lowest_balance_date"] == day3
    assert body["low_cash_date"] == day3
    assert body["inflows_minor"] == 100_000 and body["outflows_minor"] == 600_000
    by_day = {d["date"]: d for d in body["days"]}
    assert [i["ref"] for i in by_day[day3]["items"]] == [f"bill:{rent['id']}"]
    day5 = by_day[(TODAY + timedelta(days=5)).isoformat()]
    assert day5["items"][0]["label"] == inv["number"]
    # The USD account is shown as excluded, never added to EUR.
    assert body["excluded"] == [
        {
            "ref": f"bank_account:{books['usd'].id}",
            "reason": "other_currency",
            "currency": "USD",
            "amount_minor": 70_000,
        }
    ]
    snapshot = ForecastSnapshot.objects.get(pk=body["id"])
    assert services.verify_snapshot(snapshot)


def test_currency_defaults_to_the_organization_base_currency(owner, org_a, books) -> None:
    body = forecast(owner, org_a).json()
    assert body["currency"] == org_a.base_currency == "EUR"
    assert len(body["days"]) == 14


def test_usd_forecast_uses_only_usd_facts(owner, org_a, books) -> None:
    invoice(owner, org_a, books["customer"], total="10.00", currency="USD")
    body = forecast(owner, org_a, currency="USD").json()
    assert body["opening"]["minor"] == 70_000
    assert body["closing"]["minor"] == 71_000
    assert {e["ref"] for e in body["excluded"]} == {f"bank_account:{books['checking'].id}"}


def test_identical_request_reuses_the_snapshot(owner, org_a, books) -> None:
    first = forecast(owner, org_a)
    second = forecast(owner, org_a)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["id"] == first.json()["id"] and second.json()["reused"] is True
    assert ForecastSnapshot.objects.filter(organization=org_a).count() == 1


def test_new_facts_make_a_new_version_and_keep_the_old_one(owner, org_a, books) -> None:
    first = forecast(owner, org_a).json()
    bill(owner, org_a, books["vendor"], total="10.00", due_in=2)
    second = forecast(owner, org_a).json()
    assert second["version"] == 2 and second["id"] != first["id"]
    assert second["closing"]["minor"] == first["closing"]["minor"] - 1_000
    old = owner.get(f"{base(org_a)}/forecasts/{first['id']}").json()
    assert old["closing"] == first["closing"] and old["days"] == first["days"]


def test_payments_are_applied_by_date(owner, org_a, books) -> None:
    inv = invoice(owner, org_a, books["customer"], total="1000.00", due_in=5)
    paid = owner.post(
        f"{base(org_a)}/invoices/{inv['id']}/payments",
        {"amount": "400.00", "paid_on": TODAY.isoformat()},
        format="json",
        HTTP_IDEMPOTENCY_KEY="forecast-pay-1",
    )
    assert paid.status_code == 201, paid.json()
    today = forecast(owner, org_a).json()
    yesterday = forecast(owner, org_a, as_of=(TODAY - timedelta(days=1)).isoformat()).json()
    assert today["inflows_minor"] == 60_000
    assert yesterday["inflows_minor"] == 100_000


def test_overdue_and_void_documents(owner, org_a, books) -> None:
    late = bill(owner, org_a, books["vendor"], total="50.00", due_in=-3, reference="LATE-1")
    voided = bill(owner, org_a, books["vendor"], total="70.00", due_in=1, reference="VOID-1")
    response = owner.post(
        f"{base(org_a)}/bills/{voided['id']}/void",
        {"version": voided["version"], "reason": "Duplicate"},
        format="json",
    )
    assert response.status_code == 200
    body = forecast(owner, org_a).json()
    first = body["days"][0]
    assert [(i["ref"], i["overdue"]) for i in first["items"]] == [(f"bill:{late['id']}", True)]
    assert body["overdue"] == {"count": 1, "inflows_minor": 0, "outflows_minor": 5_000}
    assert body["outflows_minor"] == 5_000


def test_unposted_rows_and_archived_balances_are_noted_not_counted(owner, org_a, books) -> None:
    Transaction.objects.create(
        organization=org_a,
        bank_account=books["checking"],
        posted_on=TODAY - timedelta(days=1),
        description="Imported, not posted",
        amount_minor=-12_345,
        currency="EUR",
    )
    BankAccount.objects.filter(pk=books["usd"].pk).update(is_archived=True)
    body = forecast(owner, org_a).json()
    assert body["opening"]["minor"] == 500_000
    assert {
        "code": "unposted_transactions",
        "currency": "EUR",
        "count": 1,
        "amount_minor": -12_345,
    } in body["notes"]
    assert {
        "code": "archived_account_balance",
        "ref": f"bank_account:{books['usd'].id}",
        "currency": "USD",
        "amount_minor": 70_000,
    } in body["notes"]
    assert body["excluded"] == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"horizon_days": 0}, "horizon_days"),
        ({"horizon_days": 93}, "horizon_days"),
        ({"currency": "eur"}, "currency"),
        ({"currency": "XXX"}, "currency"),
        ({"low_cash_threshold": "10.001"}, "low_cash_threshold"),
        ({"low_cash_threshold": 100}, "low_cash_threshold"),
        ({"as_of": "2026-02-30"}, "as_of"),
    ],
)
def test_invalid_requests(owner, org_a, books, body, field) -> None:
    response = forecast(owner, org_a, **body)
    assert response.status_code == 400
    assert field in response.json()


def test_as_of_cannot_be_in_the_future(owner, org_a, books) -> None:
    response = forecast(owner, org_a, as_of=(TODAY + timedelta(days=1)).isoformat())
    assert response.status_code == 422
    assert response.json()["code"] == "as_of_in_future"
    assert not ForecastSnapshot.objects.exists()


def test_negative_threshold_is_allowed(owner, org_a, books) -> None:
    body = forecast(owner, org_a, low_cash_threshold="-50.00").json()
    assert body["low_cash_threshold"] == {"minor": -5_000, "amount": "-50.00"}


def test_roles_and_tenancy(as_user, people, org_a, org_b, books) -> None:
    analyst = as_user(people["analyst"])
    accountant = as_user(people["accountant"])
    outsider = as_user(people["outsider"])
    assert forecast(analyst, org_a).status_code == 403
    created = forecast(accountant, org_a)
    assert created.status_code == 201
    snapshot_id = created.json()["id"]
    listing = analyst.get(f"{base(org_a)}/forecasts")
    assert listing.status_code == 200
    assert [s["id"] for s in listing.json()["results"]] == [snapshot_id]
    assert "days" not in listing.json()["results"][0]
    assert analyst.get(f"{base(org_a)}/forecasts/{snapshot_id}").status_code == 200
    assert outsider.get(f"{base(org_a)}/forecasts").status_code == 404
    assert outsider.get(f"{base(org_b)}/forecasts/{snapshot_id}").status_code == 404
    for method in ("patch", "put", "delete"):
        response = getattr(accountant, method)(f"{base(org_a)}/forecasts/{snapshot_id}")
        assert response.status_code in (403, 405)


def test_versions_are_per_organization(as_user, people, org_a, org_b, books) -> None:
    forecast(as_user(people["owner"]), org_a)
    other = forecast(as_user(people["outsider"]), org_b).json()
    assert other["version"] == 1
    assert other["opening"]["minor"] == 0


def test_snapshots_are_immutable(owner, org_a, books) -> None:
    snapshot = ForecastSnapshot.objects.get(pk=forecast(owner, org_a).json()["id"])
    snapshot.closing_minor = 1
    with pytest.raises(AppendOnlyError):
        snapshot.save()
    with pytest.raises(AppendOnlyError):
        snapshot.delete()
    if connection.vendor == "postgresql":
        for statement in (
            "UPDATE forecast_snapshots SET closing_minor = 1",
            "DELETE FROM forecast_snapshots",
        ):
            with pytest.raises(Exception, match="immutable"), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(statement)
    assert ForecastSnapshot.objects.get(pk=snapshot.pk).closing_minor != 1


def test_database_refuses_duplicate_versions_and_bad_hashes(owner, org_a, books) -> None:
    snapshot = ForecastSnapshot.objects.get(pk=forecast(owner, org_a).json()["id"])
    fields = {
        f.name: getattr(snapshot, f.name)
        for f in ForecastSnapshot._meta.concrete_fields
        if f.name not in {"id", "created_at"}
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        ForecastSnapshot.objects.create(**{**fields, "inputs_sha256": "a" * 64})
    with pytest.raises(IntegrityError), transaction.atomic():
        ForecastSnapshot.objects.create(**{**fields, "version": 2, "inputs_sha256": "XYZ"})
    with pytest.raises(IntegrityError), transaction.atomic():
        ForecastSnapshot.objects.create(
            **{**fields, "version": 2, "inputs_sha256": "b" * 64, "horizon_days": 93}
        )
