from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from unittest import mock

import pytest
from django.db import IntegrityError, transaction

from modules.ledger.models import (
    BankAccount,
    Category,
    CategoryKind,
    JournalEntry,
    JournalLine,
    Transaction,
)
from modules.ledger.money import MAX_MINOR, InexactAmount, Money, to_minor
from modules.ledger.services import (
    LineSpec,
    PostingError,
    bank_account_balance,
    post_journal_entry,
    post_transaction,
    reverse_journal_entry,
)

D = date(2026, 3, 2)


@pytest.fixture
def ledger(org_a, org_b):
    return {
        "checking": BankAccount.objects.create(
            organization=org_a, display_name="Main checking", currency="EUR", last4="4821"
        ),
        "usd": BankAccount.objects.create(
            organization=org_a, display_name="USD account", currency="USD"
        ),
        "sales": Category.objects.create(
            organization=org_a, name="Client work", kind=CategoryKind.INCOME
        ),
        "rent": Category.objects.create(organization=org_a, name="Rent", kind=CategoryKind.EXPENSE),
        "other_org_account": BankAccount.objects.create(
            organization=org_b, display_name="B checking", currency="EUR"
        ),
    }


def post(org, lines, *, currency="EUR", **kwargs):
    return post_journal_entry(org, entry_date=D, currency=currency, lines=lines, **kwargs)


def test_balanced_entry_is_posted_with_all_lines(org_a, ledger, people) -> None:
    entry = post(
        org_a,
        [LineSpec.debit(ledger["checking"], 150_000), LineSpec.credit(ledger["sales"], 150_000)],
        memo="Invoice 1001 paid",
        created_by=people["accountant"],
    )

    assert entry.lines.count() == 2
    assert entry.created_by == people["accountant"]
    assert bank_account_balance(ledger["checking"]) == Money(150_000, "EUR")


def test_split_entry_balances_across_several_lines(org_a, ledger) -> None:
    post(
        org_a,
        [
            LineSpec.debit(ledger["rent"], 120_000),
            LineSpec.debit(ledger["sales"], 1),
            LineSpec.credit(ledger["checking"], 120_001),
        ],
    )
    assert bank_account_balance(ledger["checking"]) == Money(-120_001, "EUR")


@pytest.mark.parametrize("credit", [149_999, 150_001])
def test_unbalanced_entries_are_rejected_and_nothing_is_written(org_a, ledger, credit) -> None:
    with pytest.raises(PostingError) as exc:
        post(
            org_a,
            [LineSpec.debit(ledger["checking"], 150_000), LineSpec.credit(ledger["sales"], credit)],
        )
    assert exc.value.code == "unbalanced"
    assert JournalEntry.objects.count() == 0


def test_a_single_line_is_not_an_entry(org_a, ledger) -> None:
    with pytest.raises(PostingError) as exc:
        post(org_a, [LineSpec.debit(ledger["checking"], 1)])
    assert exc.value.code == "too_few_lines"


@pytest.mark.parametrize(
    ("debit", "credit"),
    [(0, 0), (-5, 0), (5, 5), (1.5, 0)],
    ids=["zero", "negative", "both-sides", "float"],
)
def test_line_amounts_must_be_one_positive_integer_side(org_a, ledger, debit, credit) -> None:
    bad = LineSpec(bank_account=ledger["checking"], debit_minor=debit, credit_minor=credit)
    with pytest.raises(PostingError) as exc:
        post(org_a, [bad, LineSpec.credit(ledger["sales"], 5)])
    assert exc.value.code == "invalid_amount"


def test_line_needs_exactly_one_target(org_a, ledger) -> None:
    both = LineSpec(bank_account=ledger["checking"], category=ledger["sales"], debit_minor=5)
    with pytest.raises(PostingError) as exc:
        post(org_a, [both, LineSpec.credit(ledger["sales"], 5)])
    assert exc.value.code == "invalid_target"


def test_other_tenants_accounts_cannot_be_posted_to(org_a, ledger) -> None:
    with pytest.raises(PostingError) as exc:
        post(
            org_a,
            [LineSpec.debit(ledger["other_org_account"], 5), LineSpec.credit(ledger["sales"], 5)],
        )
    assert exc.value.code == "invalid_target"
    assert "B checking" not in str(exc.value)
    assert JournalLine.objects.count() == 0


def test_bank_account_currency_must_match_the_entry(org_a, ledger) -> None:
    with pytest.raises(PostingError) as exc:
        post(org_a, [LineSpec.debit(ledger["usd"], 5), LineSpec.credit(ledger["sales"], 5)])
    assert exc.value.code == "currency_mismatch"


def test_unsupported_entry_currency_is_rejected(org_a, ledger) -> None:
    with pytest.raises(PostingError) as exc:
        post(
            org_a,
            [LineSpec.debit(ledger["rent"], 5), LineSpec.credit(ledger["sales"], 5)],
            currency="eur",
        )
    assert exc.value.code == "unsupported_currency"


def test_archived_targets_are_rejected(org_a, ledger) -> None:
    ledger["rent"].is_archived = True
    ledger["rent"].save()
    with pytest.raises(PostingError) as exc:
        post(org_a, [LineSpec.debit(ledger["rent"], 5), LineSpec.credit(ledger["checking"], 5)])
    assert exc.value.code == "archived_target"


def test_failure_while_writing_lines_rolls_back_the_entry(org_a, ledger) -> None:
    lines = [LineSpec.debit(ledger["checking"], 5), LineSpec.credit(ledger["sales"], 5)]
    with (
        mock.patch.object(JournalLine.objects, "bulk_create", side_effect=IntegrityError("boom")),
        pytest.raises(IntegrityError),
    ):
        post(org_a, lines)
    assert JournalEntry.objects.count() == 0


def test_reversal_mirrors_the_entry_and_restores_the_balance(org_a, ledger, people) -> None:
    entry = post(
        org_a, [LineSpec.debit(ledger["rent"], 99_999), LineSpec.credit(ledger["checking"], 99_999)]
    )
    reversal = reverse_journal_entry(
        entry, entry_date=date(2026, 3, 5), created_by=people["accountant"]
    )

    assert reversal.reverses == entry
    assert entry.reversed_by == reversal
    assert sorted(reversal.lines.values_list("debit_minor", "credit_minor")) == [
        (0, 99_999),
        (99_999, 0),
    ]
    assert bank_account_balance(ledger["checking"]) == Money.zero("EUR")
    assert bank_account_balance(ledger["checking"], as_of=date(2026, 3, 4)) == Money(-99_999, "EUR")


def test_entries_are_reversed_at_most_once(org_a, ledger) -> None:
    entry = post(org_a, [LineSpec.debit(ledger["rent"], 5), LineSpec.credit(ledger["checking"], 5)])
    reversal = reverse_journal_entry(entry, entry_date=D)

    with pytest.raises(PostingError) as exc:
        reverse_journal_entry(entry, entry_date=D)
    assert exc.value.code == "already_reversed"
    with pytest.raises(PostingError) as exc:
        reverse_journal_entry(reversal, entry_date=D)
    assert exc.value.code == "reversal_of_reversal"
    assert JournalEntry.objects.count() == 2


def test_reversal_cannot_predate_the_original(org_a, ledger) -> None:
    entry = post(org_a, [LineSpec.debit(ledger["rent"], 5), LineSpec.credit(ledger["checking"], 5)])
    with pytest.raises(PostingError) as exc:
        reverse_journal_entry(entry, entry_date=date(2026, 3, 1))
    assert exc.value.code == "reversal_before_entry"


def make_txn(org, account, amount_minor, category=None, **extra):
    return Transaction.objects.create(
        organization=org,
        bank_account=account,
        posted_on=D,
        description="Card payment",
        amount_minor=amount_minor,
        currency=account.currency,
        category=category,
        **extra,
    )


def test_money_in_debits_the_bank_and_money_out_credits_it(org_a, ledger) -> None:
    incoming = make_txn(org_a, ledger["checking"], 250_000, ledger["sales"])
    outgoing = make_txn(org_a, ledger["checking"], -80_050, ledger["rent"])

    entry_in = post_transaction(incoming)
    post_transaction(outgoing)

    incoming.refresh_from_db()
    assert incoming.journal_entry == entry_in
    assert entry_in.lines.get(bank_account=ledger["checking"]).debit_minor == 250_000
    assert entry_in.lines.get(category=ledger["sales"]).credit_minor == 250_000
    assert bank_account_balance(ledger["checking"]) == Money.of("1699.50", "EUR")


def test_transactions_post_once_and_only_when_categorized(org_a, ledger) -> None:
    txn = make_txn(org_a, ledger["checking"], 100)
    with pytest.raises(PostingError) as exc:
        post_transaction(txn)
    assert exc.value.code == "uncategorized"

    txn.category = ledger["sales"]
    txn.save()
    post_transaction(txn)
    with pytest.raises(PostingError) as exc:
        post_transaction(txn)
    assert exc.value.code == "already_posted"
    assert JournalEntry.objects.count() == 1


def test_transaction_currency_must_match_its_account(org_a, ledger) -> None:
    txn = make_txn(org_a, ledger["checking"], 100, ledger["sales"])
    Transaction.objects.filter(pk=txn.pk).update(currency="USD")
    with pytest.raises(PostingError) as exc:
        post_transaction(txn)
    assert exc.value.code == "currency_mismatch"


# Database constraints: the last line of defence if a write bypasses services.py.


def test_database_rejects_lines_with_two_sides_or_two_targets(org_a, ledger) -> None:
    entry = JournalEntry.objects.create(organization=org_a, entry_date=D, currency="EUR")
    with pytest.raises(IntegrityError), transaction.atomic():
        JournalLine.objects.create(
            entry=entry, bank_account=ledger["checking"], debit_minor=5, credit_minor=5
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        JournalLine.objects.create(
            entry=entry, bank_account=ledger["checking"], category=ledger["rent"], debit_minor=5
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        JournalLine.objects.create(entry=entry, debit_minor=5)


@pytest.mark.parametrize(
    "fields",
    [{"currency": "eur"}, {"last4": "48a1"}, {"last4": "123"}, {"kind": "loan"}],
)
def test_database_rejects_invalid_bank_accounts(org_a, fields) -> None:
    values = {"organization": org_a, "display_name": "X", "currency": "EUR"} | fields
    with pytest.raises(IntegrityError), transaction.atomic():
        BankAccount.objects.create(**values)


def test_database_rejects_zero_transactions_and_duplicate_import_rows(org_a, ledger) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        make_txn(org_a, ledger["checking"], 0)

    make_txn(org_a, ledger["checking"], 5, source_row_hash="a" * 64)
    with pytest.raises(IntegrityError), transaction.atomic():
        make_txn(org_a, ledger["checking"], 5, source_row_hash="a" * 64)
    # Rows without a hash (manual entries) are never considered duplicates.
    make_txn(org_a, ledger["checking"], 5)
    make_txn(org_a, ledger["checking"], 5)


def test_names_are_unique_per_organization_only(org_a, org_b) -> None:
    Category.objects.create(organization=org_a, name="Rent", kind=CategoryKind.EXPENSE)
    Category.objects.create(organization=org_b, name="Rent", kind=CategoryKind.EXPENSE)
    with pytest.raises(IntegrityError), transaction.atomic():
        Category.objects.create(organization=org_a, name="Rent", kind=CategoryKind.EXPENSE)


# --- boundaries ------------------------------------------------------------


@pytest.mark.parametrize("off_by", [1, -1])
def test_one_minor_unit_off_is_unbalanced(org_a, ledger, off_by) -> None:
    with pytest.raises(PostingError) as exc:
        post(
            org_a,
            [
                LineSpec.debit(ledger["checking"], 10_000),
                LineSpec.credit(ledger["sales"], 6_000),
                LineSpec.credit(ledger["rent"], 4_000 + off_by),
            ],
        )

    assert exc.value.code == "unbalanced"
    assert "100.00 EUR" in str(exc.value)
    assert JournalEntry.objects.count() == 0


def test_largest_storable_amount_posts_exactly(org_a, ledger) -> None:
    entry = post(
        org_a,
        [
            LineSpec.debit(ledger["checking"], MAX_MINOR),
            LineSpec.credit(ledger["sales"], MAX_MINOR),
        ],
    )

    line = entry.lines.get(bank_account=ledger["checking"])
    assert line.debit_minor == 9_223_372_036_854_775_807
    assert bank_account_balance(ledger["checking"]) == Money(MAX_MINOR, "EUR")


def test_one_past_the_bigint_limit_is_rejected(org_a, ledger) -> None:
    with pytest.raises(PostingError) as exc:
        post(
            org_a,
            [
                LineSpec.debit(ledger["checking"], MAX_MINOR + 1),
                LineSpec.credit(ledger["sales"], MAX_MINOR + 1),
            ],
        )

    assert exc.value.code == "invalid_amount"
    assert JournalEntry.objects.count() == 0


@pytest.mark.parametrize(
    "amount", [Decimal("1.00"), 1.0, "100", True], ids=["decimal", "float", "str", "bool"]
)
def test_line_amounts_must_be_integers_not_decimals(org_a, ledger, amount) -> None:
    with pytest.raises(PostingError) as exc:
        post(
            org_a,
            [LineSpec.debit(ledger["checking"], amount), LineSpec.credit(ledger["sales"], 100)],
        )

    assert exc.value.code == "invalid_amount"


@pytest.mark.parametrize(
    ("currency", "major", "minor"),
    [("EUR", "0.01", 1), ("JPY", "1", 1), ("KWD", "0.001", 1), ("KWD", "1234.567", 1_234_567)],
)
def test_smallest_unit_per_currency_posts_and_balances(
    org_a, ledger, currency, major, minor
) -> None:
    account = BankAccount.objects.create(
        organization=org_a, display_name=f"{currency} till", currency=currency
    )

    post(
        org_a,
        [
            LineSpec.debit(account, to_minor(major, currency)),
            LineSpec.credit(ledger["sales"], minor),
        ],
        currency=currency,
    )

    assert bank_account_balance(account).amount == Decimal(major)


def test_sub_minor_amounts_never_reach_the_ledger(org_a, ledger) -> None:
    # 0.005 EUR cannot be represented; conversion fails before posting is attempted.
    with pytest.raises(InexactAmount):
        to_minor("0.005", "EUR")
    assert to_minor("0.005", "EUR", rounding=ROUND_HALF_EVEN) == 0
    assert to_minor("0.015", "EUR", rounding=ROUND_HALF_EVEN) == 2
