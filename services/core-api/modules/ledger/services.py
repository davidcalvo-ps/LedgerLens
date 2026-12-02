"""Posting rules for the ledger.

Everything that writes journal entries goes through this module so the
invariants hold in one place:

* an entry has at least two lines, each debiting or crediting a positive
  integer amount to exactly one bank account or category;
* total debits equal total credits, in the entry's single currency;
* every target belongs to the entry's organization, and a bank account's
  currency matches the entry's (no implicit FX);
* the entry and all its lines are written in one database transaction, so a
  failure part-way leaves nothing behind;
* posted entries are corrected by reversal, never by update, and each entry can
  be reversed at most once.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, Sum

from modules.accounts.models import Organization

from .models import BankAccount, Category, JournalEntry, JournalLine, Transaction
from .money import Money, MoneyError, check_minor, minor_unit_exponent


class PostingError(ValueError):
    """The journal entry breaks a ledger rule; nothing was written."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class LineSpec:
    """One requested journal line. Give either `debit_minor` or `credit_minor`."""

    bank_account: BankAccount | None = None
    category: Category | None = None
    debit_minor: int = 0
    credit_minor: int = 0
    description: str = ""

    @classmethod
    def debit(cls, target: BankAccount | Category, amount_minor: int, description: str = ""):
        return cls(**_target(target), debit_minor=amount_minor, description=description)

    @classmethod
    def credit(cls, target: BankAccount | Category, amount_minor: int, description: str = ""):
        return cls(**_target(target), credit_minor=amount_minor, description=description)


def _target(target: BankAccount | Category) -> dict:
    if isinstance(target, BankAccount):
        return {"bank_account": target}
    if isinstance(target, Category):
        return {"category": target}
    raise TypeError(f"journal lines target a BankAccount or Category, not {type(target).__name__}")


def _validate(organization: Organization, currency: str, lines: list[LineSpec]) -> None:
    try:
        minor_unit_exponent(currency)
    except MoneyError as exc:
        raise PostingError("unsupported_currency", str(exc)) from None
    if len(lines) < 2:
        raise PostingError("too_few_lines", "a journal entry needs at least two lines")

    debits = credits = 0
    for number, line in enumerate(lines, start=1):
        try:
            debit = check_minor(line.debit_minor)
            credit = check_minor(line.credit_minor)
        except MoneyError as exc:
            raise PostingError("invalid_amount", f"line {number}: {exc}") from None
        if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
            raise PostingError(
                "invalid_amount", f"line {number}: exactly one positive debit or credit is required"
            )
        if (line.bank_account is None) == (line.category is None):
            raise PostingError(
                "invalid_target", f"line {number}: target exactly one bank account or category"
            )
        target = line.bank_account or line.category
        if target.organization_id != organization.pk:
            # Same message as an unknown id: do not confirm another tenant's records exist.
            raise PostingError("invalid_target", f"line {number}: unknown account or category")
        if target.is_archived:
            raise PostingError("archived_target", f"line {number}: {target} is archived")
        if line.bank_account is not None and line.bank_account.currency != currency:
            raise PostingError(
                "currency_mismatch",
                f"line {number}: {line.bank_account.currency} account in a {currency} entry",
            )
        debits += debit
        credits += credit

    if debits != credits:
        raise PostingError(
            "unbalanced",
            f"debits ({Money(debits, currency)}) do not equal credits ({Money(credits, currency)})",
        )


@transaction.atomic
def post_journal_entry(
    organization: Organization,
    *,
    entry_date: date,
    currency: str,
    lines: Iterable[LineSpec],
    memo: str = "",
    created_by=None,
    reverses: JournalEntry | None = None,
) -> JournalEntry:
    lines = list(lines)
    _validate(organization, currency, lines)
    entry = JournalEntry.objects.create(
        organization=organization,
        entry_date=entry_date,
        currency=currency,
        memo=memo,
        created_by=created_by,
        reverses=reverses,
    )
    JournalLine.objects.bulk_create(
        JournalLine(
            entry=entry,
            bank_account=line.bank_account,
            category=line.category,
            debit_minor=line.debit_minor,
            credit_minor=line.credit_minor,
            description=line.description,
        )
        for line in lines
    )
    return entry


def reverse_journal_entry(
    entry: JournalEntry, *, entry_date: date, memo: str = "", created_by=None
) -> JournalEntry:
    """Post the mirror image of `entry` (debits ↔ credits) and link the two."""
    if entry.reverses_id is not None:
        raise PostingError("reversal_of_reversal", "a reversal cannot itself be reversed")
    if entry_date < entry.entry_date:
        raise PostingError("reversal_before_entry", "a reversal cannot predate the original entry")
    mirrored = [
        LineSpec(
            bank_account=line.bank_account,
            category=line.category,
            debit_minor=line.credit_minor,
            credit_minor=line.debit_minor,
            description=line.description,
        )
        for line in entry.lines.select_related("bank_account", "category")
    ]
    try:
        with transaction.atomic():
            # Lock the original so concurrent reversals queue up behind each other.
            JournalEntry.objects.select_for_update().get(pk=entry.pk)
            if JournalEntry.objects.filter(reverses=entry).exists():
                raise PostingError("already_reversed", "this entry has already been reversed")
            return post_journal_entry(
                entry.organization,
                entry_date=entry_date,
                currency=entry.currency,
                lines=mirrored,
                memo=memo or f"Reversal of {entry.memo or entry.pk}",
                created_by=created_by,
                reverses=entry,
            )
    except IntegrityError:
        # Lost a race with a concurrent reversal; the unique link decided.
        raise PostingError("already_reversed", "this entry has already been reversed") from None


@transaction.atomic
def post_transaction(txn: Transaction, *, created_by=None) -> JournalEntry:
    """Turn a categorized bank transaction into its balanced journal entry.

    Money in debits the bank account and credits the category; money out does
    the opposite.
    """
    txn = (
        # Lock only the transaction row: PostgreSQL refuses FOR UPDATE on the
        # nullable side of the outer join to `category`.
        Transaction.objects.select_for_update(of=("self",))
        .select_related("bank_account", "category")
        .get(pk=txn.pk)
    )
    if txn.journal_entry_id is not None:
        raise PostingError("already_posted", "this transaction already has a journal entry")
    if txn.category is None:
        raise PostingError("uncategorized", "categorize the transaction before posting it")
    if txn.currency != txn.bank_account.currency:
        raise PostingError("currency_mismatch", "transaction and account currencies differ")
    amount = abs(txn.amount_minor)
    if txn.amount_minor > 0:
        lines = [LineSpec.debit(txn.bank_account, amount), LineSpec.credit(txn.category, amount)]
    else:
        lines = [LineSpec.debit(txn.category, amount), LineSpec.credit(txn.bank_account, amount)]
    entry = post_journal_entry(
        txn.organization,
        entry_date=txn.posted_on,
        currency=txn.currency,
        lines=lines,
        memo=txn.description,
        created_by=created_by,
    )
    txn.journal_entry = entry
    txn.save(update_fields=["journal_entry"])
    return entry


def bank_account_balance(account: BankAccount, *, as_of: date | None = None) -> Money:
    """Posted balance: debits minus credits on the account's journal lines."""
    lines = JournalLine.objects.filter(bank_account=account)
    if as_of is not None:
        lines = lines.filter(entry__entry_date__lte=as_of)
    totals = lines.aggregate(debits=Sum("debit_minor"), credits=Sum("credit_minor"))
    return Money((totals["debits"] or 0) - (totals["credits"] or 0), account.currency)


@dataclass(frozen=True)
class InvariantViolation:
    """One broken ledger rule found by `check_ledger_invariants`."""

    code: str
    ref: str
    message: str


def check_ledger_invariants(organization: Organization) -> list[InvariantViolation]:
    """Re-check the posting rules against what is actually stored.

    The posting service enforces these on the way in; this audit reads them back
    so a bad migration, a manual SQL fix or a bug elsewhere shows up instead of
    silently skewing balances. Returns an empty list when the ledger is sound.
    """
    problems: list[InvariantViolation] = []
    entries = (
        JournalEntry.objects.filter(organization=organization)
        .annotate(
            debits=Sum("lines__debit_minor"),
            credits=Sum("lines__credit_minor"),
            line_count=Count("lines"),
        )
        .order_by("entry_date", "posted_at", "id")
    )
    for entry in entries:
        if entry.line_count < 2:
            problems.append(
                InvariantViolation("too_few_lines", str(entry.pk), f"{entry.line_count} line(s)")
            )
        if (entry.debits or 0) != (entry.credits or 0):
            problems.append(
                InvariantViolation(
                    "unbalanced",
                    str(entry.pk),
                    f"debits {entry.debits or 0} != credits {entry.credits or 0}",
                )
            )

    foreign_lines = (
        JournalLine.objects.filter(entry__organization=organization)
        .filter(
            ~Q(bank_account__organization=organization) & Q(bank_account__isnull=False)
            | ~Q(category__organization=organization) & Q(category__isnull=False)
        )
        .values_list("entry_id", flat=True)
    )
    for entry_id in sorted({str(pk) for pk in foreign_lines}):
        problems.append(
            InvariantViolation("cross_tenant_line", entry_id, "line targets another organization")
        )

    currency_lines = (
        JournalLine.objects.filter(entry__organization=organization, bank_account__isnull=False)
        .exclude(bank_account__currency=F("entry__currency"))
        .values_list("entry_id", flat=True)
    )
    for entry_id in sorted({str(pk) for pk in currency_lines}):
        problems.append(
            InvariantViolation("currency_mismatch", entry_id, "bank line in another currency")
        )

    posted = Transaction.objects.filter(
        organization=organization, journal_entry__isnull=False
    ).select_related("journal_entry")
    for txn in posted.order_by("posted_on", "id"):
        on_account = JournalLine.objects.filter(
            entry_id=txn.journal_entry_id, bank_account_id=txn.bank_account_id
        ).aggregate(debits=Sum("debit_minor"), credits=Sum("credit_minor"))
        net = (on_account["debits"] or 0) - (on_account["credits"] or 0)
        if net != txn.amount_minor:
            problems.append(
                InvariantViolation(
                    "transaction_mismatch",
                    str(txn.pk),
                    f"entry moves the account by {net}, transaction says {txn.amount_minor}",
                )
            )
        if txn.journal_entry.entry_date != txn.posted_on:
            problems.append(
                InvariantViolation("transaction_date_mismatch", str(txn.pk), "entry date differs")
            )

    reversals = JournalEntry.objects.filter(
        organization=organization, reverses__isnull=False
    ).select_related("reverses")
    for entry in reversals.order_by("entry_date", "id"):
        if entry.reverses.reverses_id is not None:
            problems.append(
                InvariantViolation("reversal_of_reversal", str(entry.pk), "reverses a reversal")
            )
        if entry.entry_date < entry.reverses.entry_date:
            problems.append(
                InvariantViolation(
                    "reversal_before_entry", str(entry.pk), "dated before the entry it reverses"
                )
            )
    return problems
