"""Monthly net cash and category trend reports: figures, reconciliation, limits."""

from datetime import date

import pytest
from django.utils import timezone

from modules.ledger.models import BankAccount, Category, CategoryKind, Transaction
from modules.ledger.services import (
    LineSpec,
    bank_account_balance,
    post_journal_entry,
    post_transaction,
    reverse_journal_entry,
)
from modules.reports import queries

pytestmark = pytest.mark.django_db

TODAY = date(2026, 3, 15)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: TODAY)


@pytest.fixture
def books(org_a, org_b):
    checking = BankAccount.objects.create(
        organization=org_a, display_name="Main checking", currency="EUR"
    )
    reserve = BankAccount.objects.create(
        organization=org_a, display_name="Reserve", kind="savings", currency="EUR"
    )
    sales = Category.objects.create(organization=org_a, name="Client work", kind="income")
    rent = Category.objects.create(organization=org_a, name="Rent", kind="expense")
    tools = Category.objects.create(organization=org_a, name="Tools", kind="expense")
    b_account = BankAccount.objects.create(
        organization=org_b, display_name="B checking", currency="EUR"
    )
    b_sales = Category.objects.create(organization=org_b, name="B sales", kind="income")

    def txn(account, day, amount, category=None, org=org_a, post=True):
        t = Transaction.objects.create(
            organization=org,
            bank_account=account,
            posted_on=day,
            description=f"t {day} {amount}",
            amount_minor=amount,
            currency="EUR",
            category=category,
        )
        if post:
            post_transaction(t)
            t.refresh_from_db()
        return t

    # December 2025: opening history before the report range.
    txn(checking, date(2025, 12, 10), 100_000, sales)
    # January 2026.
    txn(checking, date(2026, 1, 5), 250_000, sales)
    txn(checking, date(2026, 1, 31), -95_050, rent)
    # February: rent, tools, and a move between own accounts (no category).
    txn(checking, date(2026, 2, 1), -95_050, rent)
    txn(checking, date(2026, 2, 14), -12_345, tools)
    post_journal_entry(
        org_a,
        entry_date=date(2026, 2, 20),
        currency="EUR",
        lines=[LineSpec.debit(reserve, 50_000), LineSpec.credit(checking, 50_000)],
        memo="Top up reserve",
    )
    # March: an invoice paid and then reversed, plus an unposted transaction.
    paid = txn(checking, date(2026, 3, 2), 40_000, sales)
    reverse_journal_entry(paid.journal_entry, entry_date=date(2026, 3, 3))
    txn(checking, date(2026, 3, 9), -1_999, tools, post=False)
    # Another tenant's books must never appear.
    txn(b_account, date(2026, 2, 2), 777_777, b_sales, org=org_b)
    return {"checking": checking, "reserve": reserve, "sales": sales, "rent": rent, "tools": tools}


def get(client, org, report, **params):
    return client.get(f"/api/v1/orgs/{org.id}/reports/{report}", params)


# --- net cash -------------------------------------------------------------


def test_net_cash_months_in_out_and_running_balance(as_user, people, org_a, books) -> None:
    response = get(as_user(people["analyst"]), org_a, "net-cash", **{"from": "2026-01"})
    assert response.status_code == 200
    body = response.json()

    assert body["currency"] == "EUR"
    assert (body["from"], body["to"]) == ("2026-01", "2026-03")
    assert (body["period_start"], body["period_end"]) == ("2026-01-01", "2026-03-31")
    jan, feb, mar = body["months"]
    assert jan == {
        "month": "2026-01",
        "partial": False,
        "opening_minor": 100_000,
        "opening": "1000.00",
        "money_in_minor": 250_000,
        "money_in": "2500.00",
        "money_out_minor": 95_050,
        "money_out": "950.50",
        "net_minor": 154_950,
        "net": "1549.50",
        "closing_minor": 254_950,
        "closing": "2549.50",
    }
    # The transfer to the reserve is neither money in nor money out.
    assert (feb["money_in_minor"], feb["money_out_minor"]) == (0, 107_395)
    assert feb["closing_minor"] == 254_950 - 107_395
    # The reversed invoice shows both ways (gross), nets to zero; the month is not over.
    assert (mar["money_in_minor"], mar["money_out_minor"], mar["net_minor"]) == (
        40_000,
        40_000,
        0,
    )
    assert mar["partial"] is True
    assert body["totals"]["closing_minor"] == mar["closing_minor"]
    assert body["totals"]["net_minor"] == 154_950 - 107_395


def test_net_cash_reconciles_to_posted_account_balances(as_user, people, org_a, books) -> None:
    body = get(as_user(people["owner"]), org_a, "net-cash", **{"from": "2026-01"}).json()

    expected = sum(
        bank_account_balance(account, as_of=date(2026, 3, 31)).amount_minor
        for account in (books["checking"], books["reserve"])
    )
    assert body["reconciliation"] == {
        "matches": True,
        "ledger_closing_minor": expected,
        "ledger_closing": f"{expected / 100:.2f}",
        "mismatched_months": [],
    }
    assert body["totals"]["closing_minor"] == expected


def test_net_cash_reports_a_ledger_that_does_not_reconcile(org_a, books) -> None:
    # A bank-only entry in a currency no account holds cannot be posted, so
    # simulate a corrupted month: a bank line whose entry currency differs.
    from modules.ledger.models import JournalEntry, JournalLine

    usd = JournalEntry.objects.create(
        organization=org_a, entry_date=date(2026, 2, 5), currency="USD"
    )
    JournalLine.objects.create(entry=usd, bank_account=books["checking"], debit_minor=500)
    months = queries.month_range("2026-01", "2026-03", TODAY)

    body = queries.net_cash(org_a, "EUR", months, TODAY)

    assert body["reconciliation"]["matches"] is False
    assert body["reconciliation"]["mismatched_months"] == ["2026-02"]


def test_unposted_transactions_are_noted_not_counted(as_user, people, org_a, books) -> None:
    body = get(as_user(people["owner"]), org_a, "net-cash", **{"from": "2026-03"}).json()

    assert body["months"][0]["money_out_minor"] == 40_000  # the reversal only
    assert [note["code"] for note in body["notes"]] == ["unposted_transactions"]
    assert body["notes"][0]["count"] == 1


def test_default_range_is_twelve_months_up_to_now(as_user, people, org_a, books) -> None:
    body = get(as_user(people["owner"]), org_a, "net-cash").json()

    assert (body["from"], body["to"]) == ("2025-04", "2026-03")
    assert len(body["months"]) == 12
    assert body["months"][0]["opening_minor"] == 0
    assert body["months"][-1]["closing_minor"] == body["reconciliation"]["ledger_closing_minor"]


def test_other_tenants_books_are_invisible(as_user, people, org_a, org_b, books) -> None:
    body = get(as_user(people["owner"]), org_a, "net-cash", **{"from": "2026-02", "to": "2026-02"})
    assert body.json()["months"][0]["money_in_minor"] == 0

    outsider = get(as_user(people["outsider"]), org_a, "net-cash")
    assert outsider.status_code == 404


# --- category trends --------------------------------------------------------


def test_category_trends_cash_effect_per_month(as_user, people, org_a, books) -> None:
    body = get(as_user(people["analyst"]), org_a, "category-trends", **{"from": "2026-01"}).json()

    names = [item["name"] for item in body["categories"]]
    # Income first, then expenses by size; categories with no posted lines are left out.
    assert names == ["Client work", "Rent", "Tools"]
    sales, rent, tools = body["categories"]
    assert [m["amount_minor"] for m in sales["months"]] == [250_000, 0, 0]
    assert [m["amount_minor"] for m in rent["months"]] == [-95_050, -95_050, 0]
    assert rent["total"] == "-1901.00"
    assert tools["total_minor"] == -12_345  # the unposted March purchase is not here
    assert sales["kind"] == "income" and sales["id"] == str(books["sales"].id)


def test_category_trends_sum_to_net_cash(as_user, people, org_a, books) -> None:
    client = as_user(people["owner"])
    trends = get(client, org_a, "category-trends", **{"from": "2026-01"}).json()
    net = get(client, org_a, "net-cash", **{"from": "2026-01"}).json()

    assert [m["net_minor"] for m in trends["net_by_month"]] == [
        m["net_minor"] for m in net["months"]
    ]


def test_category_trends_kind_filter(as_user, people, org_a, books) -> None:
    body = get(
        as_user(people["owner"]), org_a, "category-trends", **{"from": "2026-01", "kind": "expense"}
    ).json()
    assert body["kind"] == "expense"
    assert {item["kind"] for item in body["categories"]} == {CategoryKind.EXPENSE}


# --- limits and refusals -----------------------------------------------------


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"from": "2026-1"}, "invalid_month"),
        ({"from": "2026-13"}, "invalid_month"),
        ({"to": "2026-03-01"}, "invalid_month"),
        ({"from": "1899-12"}, "invalid_month"),
        ({"to": "2026-04"}, "future_month"),
        ({"from": "2026-03", "to": "2026-01"}, "invalid_range"),
        ({"from": "2024-03", "to": "2026-03"}, "range_too_long"),
        ({"currency": "eur"}, "unsupported_currency"),
        ({"currency": "XYZ"}, "unsupported_currency"),
        ({"month": "2026-01"}, "unknown_parameter"),
    ],
)
def test_range_and_parameter_limits(as_user, people, org_a, books, params, code) -> None:
    response = get(as_user(people["owner"]), org_a, "net-cash", **params)
    assert response.status_code == 400
    assert response.json()["code"] == code


def test_twenty_four_months_is_the_limit(as_user, people, org_a, books) -> None:
    body = get(as_user(people["owner"]), org_a, "net-cash", **{"from": "2024-04"}).json()
    assert len(body["months"]) == queries.MAX_MONTHS


def test_repeated_parameter_is_refused(as_user, people, org_a, books) -> None:
    response = as_user(people["owner"]).get(
        f"/api/v1/orgs/{org_a.id}/reports/net-cash?from=2026-01&from=2026-02"
    )
    assert response.status_code == 400
    assert response.json()["code"] == "repeated_parameter"


def test_invalid_kind_is_refused(as_user, people, org_a, books) -> None:
    response = get(as_user(people["owner"]), org_a, "category-trends", kind="salary")
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_kind"


def test_currency_defaults_to_base_and_never_mixes(as_user, people, org_a, books) -> None:
    BankAccount.objects.create(organization=org_a, display_name="US account", currency="USD")
    client = as_user(people["owner"])

    default = get(client, org_a, "net-cash").json()
    assert default["currency"] == org_a.base_currency == "EUR"
    assert default["other_currencies"] == ["USD"]

    usd = get(client, org_a, "net-cash", currency="USD").json()
    assert usd["other_currencies"] == ["EUR"]
    assert usd["totals"]["closing_minor"] == 0
    assert usd["reconciliation"]["matches"] is True


def test_signed_out_is_401(org_a, books) -> None:
    from rest_framework.test import APIClient

    assert get(APIClient(), org_a, "net-cash").status_code == 401
