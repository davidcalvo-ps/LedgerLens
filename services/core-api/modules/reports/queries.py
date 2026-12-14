"""Monthly report queries over the posted ledger.

Both reports read journal lines only, so they show what is posted: unposted
bank transactions are counted in `notes` but never move a figure. Each report
covers one currency (no FX) and a range of whole calendar months.

* Net cash: per month, money in (credits to categories), money out (debits to
  categories), net and the running closing balance of the currency's bank
  accounts. The category side and the bank side of the ledger are summed
  separately and compared month by month; the closing balance is also checked
  against `bank_account_balance`, the same figure the account list shows.
* Category trends: per category and month, the cash effect (credits − debits:
  positive brought money in, negative took it out). The per-month sum over all
  categories equals the net-cash report's net for that month.

Moves between two of the organization's own bank accounts have no category
line, so they are neither money in nor money out. A reversal shows as the
opposite flow in its own month (gross figures; the net is unaffected).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Sum
from django.db.models.functions import TruncMonth

from modules.accounts.models import Organization
from modules.ledger.models import BankAccount, Category, CategoryKind, JournalLine, Transaction
from modules.ledger.money import MoneyError, minor_unit_exponent
from modules.ledger.serializers import decimal_string
from modules.ledger.services import bank_account_balance

MAX_MONTHS = 24
DEFAULT_MONTHS = 12
MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
KIND_ORDER = [CategoryKind.INCOME, CategoryKind.EXPENSE, CategoryKind.TRANSFER, CategoryKind.EQUITY]


class ReportRefused(ValueError):
    """The request cannot be answered as asked; nothing was read."""

    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class MonthRange:
    first: date  # first day of the first month
    last: date  # first day of the last month

    @property
    def end(self) -> date:
        """Last day of the last month."""
        return month_end(self.last)

    def months(self) -> list[date]:
        out, month = [], self.first
        while month <= self.last:
            out.append(month)
            month = add_months(month, 1)
        return out


def add_months(month: date, n: int) -> date:
    index = month.year * 12 + month.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def month_end(month: date) -> date:
    return add_months(month, 1) - timedelta(days=1)


def month_key(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def _parse_month(field: str, value: str) -> date:
    match = MONTH_RE.match(value)
    if not match or int(match.group(1)) < 1900:
        raise ReportRefused(
            "invalid_month", f"{field} must be a month written as YYYY-MM.", {"field": field}
        )
    return date(int(match.group(1)), int(match.group(2)), 1)


def month_range(raw_from: str | None, raw_to: str | None, today: date) -> MonthRange:
    """Whole months, at most `MAX_MONTHS`, none after the current month.

    Defaults: `to` is the current month, `from` is `DEFAULT_MONTHS` − 1 months
    before `to`.
    """
    current = today.replace(day=1)
    last = _parse_month("to", raw_to) if raw_to else current
    first = _parse_month("from", raw_from) if raw_from else add_months(last, 1 - DEFAULT_MONTHS)
    if last > current:
        raise ReportRefused(
            "future_month",
            "to cannot be after the current month: the ledger has no future postings.",
            {"field": "to", "current_month": month_key(current)},
        )
    if first > last:
        raise ReportRefused("invalid_range", "from must be on or before to.", {"field": "from"})
    count = (last.year - first.year) * 12 + last.month - first.month + 1
    if count > MAX_MONTHS:
        raise ReportRefused(
            "range_too_long",
            f"A report covers at most {MAX_MONTHS} months; this asks for {count}.",
            {"max_months": MAX_MONTHS, "months": count},
        )
    return MonthRange(first=first, last=last)


def report_currency(organization: Organization, raw: str | None) -> str:
    """The asked currency, else the organization's base currency."""
    if not raw:
        return organization.base_currency
    try:
        minor_unit_exponent(raw)
    except MoneyError:
        raise ReportRefused(
            "unsupported_currency",
            "currency must be a supported upper-case ISO 4217 code.",
            {"field": "currency"},
        ) from None
    return raw


def account_currencies(organization: Organization) -> list[str]:
    return sorted(
        set(
            BankAccount.objects.filter(organization=organization).values_list("currency", flat=True)
        )
    )


def _money(amount_minor: int, currency: str, name: str) -> dict:
    return {f"{name}_minor": amount_minor, name: decimal_string(amount_minor, currency)}


def _monthly(lines, months: MonthRange) -> dict[date, tuple[int, int]]:
    rows = (
        lines.filter(entry__entry_date__gte=months.first, entry__entry_date__lte=months.end)
        .annotate(month=TruncMonth("entry__entry_date"))
        .values("month")
        .annotate(debits=Sum("debit_minor"), credits=Sum("credit_minor"))
        .order_by()
    )
    out: dict[date, tuple[int, int]] = {}
    for row in rows:
        month = row["month"]
        month = date(month.year, month.month, 1)
        out[month] = (row["debits"] or 0, row["credits"] or 0)
    return out


def _notes(organization: Organization, currency: str, months: MonthRange) -> list[dict]:
    notes = []
    unposted = Transaction.objects.filter(
        organization=organization,
        currency=currency,
        posted_on__gte=months.first,
        posted_on__lte=months.end,
        journal_entry__isnull=True,
    ).count()
    if unposted:
        notes.append(
            {
                "code": "unposted_transactions",
                "count": unposted,
                "detail": "Bank transactions in this range that are not posted yet; "
                "they are not in any figure.",
            }
        )
    return notes


def _header(organization, currency, months, today) -> dict:
    return {
        "currency": currency,
        "from": month_key(months.first),
        "to": month_key(months.last),
        "period_start": months.first.isoformat(),
        "period_end": months.end.isoformat(),
        "other_currencies": [c for c in account_currencies(organization) if c != currency],
        "notes": _notes(organization, currency, months),
    }


def net_cash(organization: Organization, currency: str, months: MonthRange, today: date) -> dict:
    org_lines = JournalLine.objects.filter(entry__organization=organization)
    category_lines = org_lines.filter(category__isnull=False, entry__currency=currency)
    bank_lines = org_lines.filter(bank_account__isnull=False, bank_account__currency=currency)

    opening_totals = bank_lines.filter(entry__entry_date__lt=months.first).aggregate(
        debits=Sum("debit_minor"), credits=Sum("credit_minor")
    )
    opening = (opening_totals["debits"] or 0) - (opening_totals["credits"] or 0)
    by_category = _monthly(category_lines, months)
    by_bank = _monthly(bank_lines, months)

    rows, mismatched, balance = [], [], opening
    total_in = total_out = 0
    for month in months.months():
        cat_debits, cat_credits = by_category.get(month, (0, 0))
        bank_debits, bank_credits = by_bank.get(month, (0, 0))
        net = cat_credits - cat_debits
        if net != bank_debits - bank_credits:
            mismatched.append(month_key(month))
        month_opening, balance = balance, balance + net
        total_in += cat_credits
        total_out += cat_debits
        rows.append(
            {
                "month": month_key(month),
                # The current month is still filling up.
                "partial": month == today.replace(day=1) and today < month_end(month),
                **_money(month_opening, currency, "opening"),
                **_money(cat_credits, currency, "money_in"),
                **_money(cat_debits, currency, "money_out"),
                **_money(net, currency, "net"),
                **_money(balance, currency, "closing"),
            }
        )

    ledger_closing = sum(
        (
            bank_account_balance(account, as_of=months.end).amount_minor
            for account in BankAccount.objects.filter(organization=organization, currency=currency)
        ),
        0,
    )
    return {
        **_header(organization, currency, months, today),
        "months": rows,
        "totals": {
            **_money(opening, currency, "opening"),
            **_money(total_in, currency, "money_in"),
            **_money(total_out, currency, "money_out"),
            **_money(total_in - total_out, currency, "net"),
            **_money(balance, currency, "closing"),
        },
        "reconciliation": {
            "matches": not mismatched and ledger_closing == balance,
            **_money(ledger_closing, currency, "ledger_closing"),
            "mismatched_months": mismatched,
        },
    }


def category_trends(
    organization: Organization,
    currency: str,
    months: MonthRange,
    today: date,
    kind: str | None = None,
) -> dict:
    lines = JournalLine.objects.filter(
        entry__organization=organization,
        entry__currency=currency,
        category__isnull=False,
        entry__entry_date__gte=months.first,
        entry__entry_date__lte=months.end,
    )
    if kind:
        lines = lines.filter(category__kind=kind)
    rows = (
        lines.annotate(month=TruncMonth("entry__entry_date"))
        .values("category", "month")
        .annotate(debits=Sum("debit_minor"), credits=Sum("credit_minor"))
        .order_by()
    )
    effects: dict = {}
    for row in rows:
        month = date(row["month"].year, row["month"].month, 1)
        per_month = effects.setdefault(row["category"], {})
        per_month[month] = (row["credits"] or 0) - (row["debits"] or 0)

    categories = Category.objects.filter(organization=organization, pk__in=effects.keys())
    all_months = months.months()
    month_totals = dict.fromkeys(all_months, 0)
    items = []
    for category in categories:
        per_month = effects[category.id]
        series = []
        for month in all_months:
            amount = per_month.get(month, 0)
            month_totals[month] += amount
            series.append({"month": month_key(month), **_money(amount, currency, "amount")})
        total = sum(per_month.values())
        items.append(
            {
                "id": str(category.id),
                "name": category.name,
                "kind": category.kind,
                "is_archived": category.is_archived,
                **_money(total, currency, "total"),
                "months": series,
            }
        )
    items.sort(
        key=lambda item: (
            KIND_ORDER.index(item["kind"]),
            -abs(item["total_minor"]),
            item["name"],
            item["id"],
        )
    )
    return {
        **_header(organization, currency, months, today),
        "kind": kind,
        "categories": items,
        "net_by_month": [
            {"month": month_key(month), **_money(month_totals[month], currency, "net")}
            for month in all_months
        ],
    }
