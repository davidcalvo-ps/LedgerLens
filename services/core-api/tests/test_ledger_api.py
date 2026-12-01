"""Ledger list/create endpoints: pagination, filters, sorting and money output."""

from datetime import date

import pytest

from modules.ledger.models import BankAccount, Category, CategoryKind, Transaction
from modules.ledger.money import MAX_MINOR
from modules.ledger.services import (
    LineSpec,
    post_journal_entry,
    post_transaction,
    reverse_journal_entry,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def books(org_a, org_b):
    checking = BankAccount.objects.create(
        organization=org_a, display_name="Main checking", currency="EUR", last4="4821"
    )
    savings = BankAccount.objects.create(
        organization=org_a, display_name="Reserve", kind="savings", currency="EUR"
    )
    sales = Category.objects.create(
        organization=org_a, name="Client work", kind=CategoryKind.INCOME
    )
    rent = Category.objects.create(organization=org_a, name="Rent", kind=CategoryKind.EXPENSE)
    old = Category.objects.create(
        organization=org_a, name="Old fees", kind=CategoryKind.EXPENSE, is_archived=True
    )
    b_account = BankAccount.objects.create(
        organization=org_b, display_name="B checking", currency="EUR"
    )
    b_category = Category.objects.create(organization=org_b, name="B sales", kind="income")

    def txn(account, day, description, amount, category=None, org=org_a):
        return Transaction.objects.create(
            organization=org,
            bank_account=account,
            posted_on=date(2026, 3, day),
            description=description,
            amount_minor=amount,
            currency="EUR",
            category=category,
        )

    t = {
        "invoice": txn(checking, 2, "Invoice 1001 paid", 150_000, sales),
        "rent": txn(checking, 3, "March rent", -95_050, rent),
        "coffee": txn(checking, 3, "Coffee beans", -1_999),
        "transfer": txn(savings, 5, "Top up reserve", 20_000),
        "foreign": txn(b_account, 4, "B invoice", 5_000, b_category, org=org_b),
    }
    post_transaction(t["invoice"])
    post_transaction(t["rent"])
    return {
        "checking": checking,
        "savings": savings,
        "sales": sales,
        "rent": rent,
        "old": old,
        "b_account": b_account,
        "b_category": b_category,
        "txn": t,
    }


def url(org, name: str) -> str:
    return f"/api/v1/orgs/{org.id}/{name}"


# --- bank accounts -------------------------------------------------------


def test_bank_accounts_list_posted_balances_and_counts(as_user, people, org_a, books) -> None:
    body = as_user(people["analyst"]).get(url(org_a, "bank-accounts")).json()

    assert body["count"] == 2
    checking, reserve = body["results"]
    assert checking["display_name"] == "Main checking"
    # Only posted transactions move the balance: 1500.00 − 950.50; coffee is unposted.
    assert checking["balance_minor"] == 54_950
    assert checking["balance"] == "549.50"
    assert checking["transaction_count"] == 3
    assert checking["last4"] == "4821"
    assert reserve["balance_minor"] == 0
    assert reserve["balance"] == "0.00"
    assert reserve["transaction_count"] == 1


def test_bank_account_balance_includes_reversals(as_user, people, org_a, books) -> None:
    invoice = books["txn"]["invoice"]
    invoice.refresh_from_db()
    entry = invoice.journal_entry
    reverse_journal_entry(entry, entry_date=date(2026, 3, 9))

    body = as_user(people["owner"]).get(url(org_a, "bank-accounts")).json()

    assert body["results"][0]["balance_minor"] == -95_050
    assert body["results"][0]["balance"] == "-950.50"


def test_create_bank_account(as_user, people, org_a) -> None:
    response = as_user(people["accountant"]).post(
        url(org_a, "bank-accounts"),
        {"display_name": "Card", "kind": "credit_card", "currency": "USD", "last4": "0042"},
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["balance"] == "0.00"
    account = BankAccount.objects.get(pk=response.json()["id"])
    assert account.organization == org_a
    assert (account.kind, account.currency, account.last4) == ("credit_card", "USD", "0042")


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"display_name": "X", "currency": "eur"}, "currency"),
        ({"display_name": "X", "currency": "XYZ"}, "currency"),
        ({"display_name": "X", "currency": "EUR", "last4": "12a4"}, "last4"),
        ({"display_name": "X", "currency": "EUR", "last4": "12345"}, "last4"),
        ({"display_name": "X", "currency": "EUR", "kind": "crypto"}, "kind"),
        ({"display_name": "main CHECKING", "currency": "EUR"}, "display_name"),
        ({"currency": "EUR"}, "display_name"),
    ],
)
def test_create_bank_account_rejects_bad_input(
    as_user, people, org_a, books, payload, field
) -> None:
    response = as_user(people["owner"]).post(url(org_a, "bank-accounts"), payload, format="json")

    assert response.status_code == 400
    assert field in response.json()


def test_account_names_only_clash_within_one_organization(as_user, people, org_b, books) -> None:
    response = as_user(people["outsider"]).post(
        url(org_b, "bank-accounts"),
        {"display_name": "Main checking", "currency": "EUR"},
        format="json",
    )

    assert response.status_code == 201


def test_organization_cannot_be_chosen_in_the_body(as_user, people, org_a, org_b) -> None:
    response = as_user(people["owner"]).post(
        url(org_a, "bank-accounts"),
        {"display_name": "Sneaky", "currency": "EUR", "organization": str(org_b.id)},
        format="json",
    )

    assert response.status_code == 201
    assert BankAccount.objects.get(display_name="Sneaky").organization == org_a


# --- categories ----------------------------------------------------------


def test_categories_hide_archived_by_default_and_filter_by_kind(
    as_user, people, org_a, books
) -> None:
    client = as_user(people["analyst"])

    names = [c["name"] for c in client.get(url(org_a, "categories")).json()["results"]]
    assert names == ["Rent", "Client work"]  # ordered by kind, then name

    expense = client.get(url(org_a, "categories"), {"kind": "expense", "include_archived": "true"})
    assert [c["name"] for c in expense.json()["results"]] == ["Old fees", "Rent"]

    bad = client.get(url(org_a, "categories"), {"kind": "salary"})
    assert bad.status_code == 400
    assert "kind" in bad.json()


def test_create_category(as_user, people, org_a, books) -> None:
    client = as_user(people["owner"])

    created = client.post(
        url(org_a, "categories"), {"name": "Software", "kind": "expense"}, format="json"
    )
    duplicate = client.post(
        url(org_a, "categories"), {"name": "rent", "kind": "expense"}, format="json"
    )

    assert created.status_code == 201
    assert created.json()["kind"] == "expense"
    assert duplicate.status_code == 400
    assert "name" in duplicate.json()


# --- transactions --------------------------------------------------------


def descriptions(response) -> list[str]:
    assert response.status_code == 200, response.content
    return [t["description"] for t in response.json()["results"]]


def test_transactions_newest_first_by_default_and_only_own_org(
    as_user, people, org_a, books
) -> None:
    response = as_user(people["analyst"]).get(url(org_a, "transactions"))

    got = descriptions(response)
    assert got[0] == "Top up reserve" and got[-1] == "Invoice 1001 paid"
    assert set(got[1:3]) == {"Coffee beans", "March rent"}  # same date
    by_description = {t["description"]: t for t in response.json()["results"]}
    rent = by_description["March rent"]
    assert rent["amount_minor"] == -95_050
    assert rent["amount"] == "-950.50"
    assert rent["category"]["name"] == "Rent"
    assert rent["bank_account"]["display_name"] == "Main checking"
    assert rent["is_posted"] is True
    assert by_description["Coffee beans"]["category"] is None


@pytest.mark.parametrize(
    ("ordering", "expected"),
    [
        ("amount_minor", ["March rent", "Coffee beans", "Top up reserve", "Invoice 1001 paid"]),
        ("-amount_minor", ["Invoice 1001 paid", "Top up reserve", "Coffee beans", "March rent"]),
        ("description", ["Coffee beans", "Invoice 1001 paid", "March rent", "Top up reserve"]),
        ("posted_on", ["Invoice 1001 paid", "March rent", "Coffee beans", "Top up reserve"]),
    ],
)
def test_transactions_sorting(as_user, people, org_a, books, ordering, expected) -> None:
    response = as_user(people["owner"]).get(url(org_a, "transactions"), {"ordering": ordering})

    if ordering == "posted_on":
        # Rent and coffee share a date; the id tie-breaker decides, so compare as a set there.
        got = descriptions(response)
        assert got[0] == expected[0] and got[-1] == expected[-1]
        assert set(got[1:3]) == set(expected[1:3])
    else:
        assert descriptions(response) == expected


def test_transactions_filters(as_user, people, org_a, books) -> None:
    client = as_user(people["accountant"])
    get = lambda **q: descriptions(client.get(url(org_a, "transactions"), q))  # noqa: E731

    assert get(bank_account=str(books["savings"].id)) == ["Top up reserve"]
    assert get(category=str(books["rent"].id)) == ["March rent"]
    assert get(category="none", ordering="description") == ["Coffee beans", "Top up reserve"]
    assert get(posted="true", ordering="posted_on") == ["Invoice 1001 paid", "March rent"]
    assert get(posted="false", ordering="description") == ["Coffee beans", "Top up reserve"]
    assert get(date_from="2026-03-03", date_to="2026-03-03", ordering="description") == [
        "Coffee beans",
        "March rent",
    ]
    assert get(search="INVOICE") == ["Invoice 1001 paid"]


def test_foreign_ids_in_filters_match_nothing(as_user, people, org_a, books) -> None:
    client = as_user(people["owner"])

    by_account = client.get(url(org_a, "transactions"), {"bank_account": books["b_account"].id})
    by_category = client.get(url(org_a, "transactions"), {"category": books["b_category"].id})

    assert by_account.json()["count"] == 0
    assert by_category.json()["count"] == 0


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ({"ordering": "id"}, "ordering"),
        ({"ordering": "organization"}, "ordering"),
        ({"bank_account": "not-a-uuid"}, "bank_account"),
        ({"category": "nothing"}, "category"),
        ({"posted": "maybe"}, "posted"),
        ({"date_from": "2026-02-30"}, "date_from"),
        ({"date_from": "2026-03-05", "date_to": "2026-03-01"}, "date_to"),
        ({"search": "x" * 101}, "search"),
        ({"page_size": "0"}, "page_size"),
        ({"page_size": "201"}, "page_size"),
        ({"page_size": "ten"}, "page_size"),
        ({"page": "0"}, "page"),
        ({"page": "-1"}, "page"),
    ],
)
def test_transactions_reject_bad_query(as_user, people, org_a, books, query, field) -> None:
    response = as_user(people["owner"]).get(url(org_a, "transactions"), query)

    assert response.status_code == 400
    assert field in response.json()


def test_transactions_pagination_is_complete_and_stable(as_user, people, org_a, books) -> None:
    # 7 more rows on one date so the id tie-breaker has to keep pages disjoint.
    for n in range(7):
        Transaction.objects.create(
            organization=org_a,
            bank_account=books["checking"],
            posted_on=date(2026, 3, 1),
            description=f"Fee {n}",
            amount_minor=-100,
            currency="EUR",
        )
    client = as_user(people["owner"])

    seen: list[str] = []
    page = 1
    while True:
        body = client.get(url(org_a, "transactions"), {"page_size": 3, "page": page}).json()
        assert body["count"] == 11
        assert body["num_pages"] == 4
        assert body["page"] == page
        seen += [t["id"] for t in body["results"]]
        if body["next"] is None:
            break
        page += 1

    assert len(seen) == len(set(seen)) == 11
    assert client.get(url(org_a, "transactions"), {"page_size": 3, "page": 5}).status_code == 404


def test_transactions_keep_filters_in_next_link(as_user, people, org_a, books) -> None:
    body = (
        as_user(people["owner"])
        .get(url(org_a, "transactions"), {"page_size": 1, "ordering": "description"})
        .json()
    )

    assert "ordering=description" in body["next"]
    assert "page=2" in body["next"]
    assert body["previous"] is None


def test_transaction_amounts_are_exact_at_the_bigint_limit(as_user, people, org_a, books) -> None:
    Transaction.objects.create(
        organization=org_a,
        bank_account=books["savings"],
        posted_on=date(2026, 4, 1),
        description="Largest storable amount",
        amount_minor=MAX_MINOR,
        currency="EUR",
    )

    row = as_user(people["owner"]).get(url(org_a, "transactions")).json()["results"][0]

    assert row["amount_minor"] == 9_223_372_036_854_775_807
    assert row["amount"] == "92233720368547758.07"


# --- journal entries -----------------------------------------------------


def test_journal_entries_list_lines_and_totals(as_user, people, org_a, books) -> None:
    body = as_user(people["analyst"]).get(url(org_a, "journal-entries")).json()

    assert body["count"] == 2
    rent, invoice = body["results"]  # newest entry date first
    assert rent["memo"] == "March rent"
    assert rent["total_minor"] == 95_050
    assert rent["total"] == "950.50"
    assert [
        (line["target"]["type"], line["target"]["name"], line["debit"], line["credit"])
        for line in rent["lines"]
    ] == [
        ("category", "Rent", "950.50", "0.00"),
        ("bank_account", "Main checking", "0.00", "950.50"),
    ]
    assert invoice["reverses_id"] is None


def test_journal_entries_filters(as_user, people, org_a, books) -> None:
    post_journal_entry(
        org_a,
        entry_date=date(2026, 3, 10),
        currency="EUR",
        lines=[LineSpec.debit(books["savings"], 500), LineSpec.credit(books["sales"], 500)],
        memo="Interest",
    )
    client = as_user(people["owner"])

    savings_only = client.get(url(org_a, "journal-entries"), {"bank_account": books["savings"].id})
    early = client.get(url(org_a, "journal-entries"), {"date_to": "2026-03-02"})
    backwards = client.get(
        url(org_a, "journal-entries"), {"date_from": "2026-03-10", "date_to": "2026-03-01"}
    )

    assert [e["memo"] for e in savings_only.json()["results"]] == ["Interest"]
    assert [e["memo"] for e in early.json()["results"]] == ["Invoice 1001 paid"]
    assert backwards.status_code == 400


def test_journal_entries_of_other_org_are_invisible(as_user, people, org_b, books) -> None:
    body = as_user(people["outsider"]).get(url(org_b, "journal-entries")).json()

    assert body["count"] == 0
