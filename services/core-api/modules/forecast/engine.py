"""Daily cash projection: a pure function from dated facts to a daily series.

The engine knows nothing about Django. `services.py` collects the facts
(posted bank balances, open invoices and bills) and hands them over as
`ForecastInputs`; the same inputs always give the same `Projection`, which is
what the golden fixtures in `tests/fixtures/forecast/` pin down.

Policy `cash-daily-v1` (see `docs/forecast/cash-projection.md`):

1. **Day 0 is `as_of`.** Opening cash is the sum of the posted balances handed
   in for the forecast currency. The series covers `as_of + 1` through
   `as_of + horizon_days`, one row per calendar day (weekends and holidays
   are not skipped or shifted).
2. **Each open item lands on its due date.** A receivable adds its outstanding
   amount, a payable subtracts it. Items due on or before `as_of` are
   *overdue*: they land on the first projected day and are flagged, so they
   are never silently dropped and never back-dated into the opening balance.
3. **Items due after the horizon** are left out of the series and counted in
   `beyond_horizon`.
4. **One currency per forecast.** Balances and items in any other currency are
   listed in `excluded` and never added: there is no FX conversion. Totals go
   through `Money`, which raises `CurrencyMismatch` if that rule is broken.
5. `closing = opening + inflows − outflows` for every day; the low point is
   the smallest closing balance (earliest date on a tie, day 0 included) and
   `low_cash_date` is the first projected day whose closing balance is below
   `low_cash_threshold_minor` (default 0).

Everything is integer minor units; nothing is rounded.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from modules.ledger.money import Money, check_minor, minor_unit_exponent

POLICY_VERSION = "cash-daily-v1"
MIN_HORIZON_DAYS = 1
MAX_HORIZON_DAYS = 92

RECEIVABLE = "receivable"
PAYABLE = "payable"
ITEM_KINDS = (RECEIVABLE, PAYABLE)


class ForecastInputError(ValueError):
    """Inputs the engine refuses to project (a caller bug, not a user error)."""


@dataclass(frozen=True, slots=True)
class OpeningBalance:
    ref: str
    currency: str
    amount_minor: int


@dataclass(frozen=True, slots=True)
class ScheduledItem:
    ref: str
    kind: str
    currency: str
    amount_minor: int
    due_date: date
    label: str = ""


@dataclass(frozen=True, slots=True)
class ForecastInputs:
    as_of: date
    horizon_days: int
    currency: str
    balances: tuple[OpeningBalance, ...] = ()
    items: tuple[ScheduledItem, ...] = ()
    low_cash_threshold_minor: int = 0
    # Facts the service noticed but the formula does not use (e.g. unposted
    # bank rows); kept with the inputs so they are part of the snapshot.
    notes: tuple[dict, ...] = field(default_factory=tuple)

    def validate(self) -> None:
        minor_unit_exponent(self.currency)
        if isinstance(self.horizon_days, bool) or not isinstance(self.horizon_days, int):
            raise ForecastInputError("horizon_days must be an integer")
        if not MIN_HORIZON_DAYS <= self.horizon_days <= MAX_HORIZON_DAYS:
            raise ForecastInputError(
                f"horizon_days must be between {MIN_HORIZON_DAYS} and {MAX_HORIZON_DAYS}"
            )
        check_minor(self.low_cash_threshold_minor)
        refs: set[str] = set()
        for balance in self.balances:
            minor_unit_exponent(balance.currency)
            check_minor(balance.amount_minor)
            if balance.ref in refs:
                raise ForecastInputError(f"duplicate ref {balance.ref}")
            refs.add(balance.ref)
        for item in self.items:
            minor_unit_exponent(item.currency)
            if item.kind not in ITEM_KINDS:
                raise ForecastInputError(f"{item.ref}: unknown kind {item.kind!r}")
            if check_minor(item.amount_minor) <= 0:
                raise ForecastInputError(f"{item.ref}: amounts must be positive")
            if item.ref in refs:
                raise ForecastInputError(f"duplicate ref {item.ref}")
            refs.add(item.ref)

    def canonical(self) -> dict:
        """JSON-ready form with a fixed order; the basis of `inputs_sha256`."""
        return {
            "policy": POLICY_VERSION,
            "as_of": self.as_of.isoformat(),
            "horizon_days": self.horizon_days,
            "currency": self.currency,
            "low_cash_threshold_minor": self.low_cash_threshold_minor,
            "balances": [
                {"ref": b.ref, "currency": b.currency, "amount_minor": b.amount_minor}
                for b in sorted(self.balances, key=lambda b: b.ref)
            ],
            "items": [
                {
                    "ref": i.ref,
                    "kind": i.kind,
                    "currency": i.currency,
                    "amount_minor": i.amount_minor,
                    "due_date": i.due_date.isoformat(),
                    "label": i.label,
                }
                for i in sorted(self.items, key=lambda i: i.ref)
            ],
            "notes": sorted(self.notes, key=canonical_json),
        }

    @classmethod
    def from_canonical(cls, data: dict) -> ForecastInputs:
        if data.get("policy") != POLICY_VERSION:
            raise ForecastInputError(f"unsupported policy {data.get('policy')!r}")
        return cls(
            as_of=date.fromisoformat(data["as_of"]),
            horizon_days=data["horizon_days"],
            currency=data["currency"],
            low_cash_threshold_minor=data.get("low_cash_threshold_minor", 0),
            balances=tuple(OpeningBalance(**b) for b in data.get("balances", [])),
            items=tuple(
                ScheduledItem(**{**i, "due_date": date.fromisoformat(i["due_date"])})
                for i in data.get("items", [])
            ),
            notes=tuple(data.get("notes", [])),
        )


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_of(value) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def project(inputs: ForecastInputs) -> dict:
    """Project daily closing cash. Returns a JSON-ready dict (see module doc)."""
    inputs.validate()
    currency = inputs.currency
    first_day = inputs.as_of + timedelta(days=1)
    last_day = inputs.as_of + timedelta(days=inputs.horizon_days)

    excluded: list[dict] = []
    opening = Money.zero(currency)
    for balance in sorted(inputs.balances, key=lambda b: b.ref):
        if balance.currency != currency:
            excluded.append(_excluded(balance.ref, balance.currency, balance.amount_minor))
            continue
        opening = opening + Money(balance.amount_minor, currency)

    by_day: dict[date, list[dict]] = {}
    beyond = {"count": 0, "inflows_minor": 0, "outflows_minor": 0}
    for item in sorted(inputs.items, key=lambda i: (i.due_date, i.kind, i.ref)):
        if item.currency != currency:
            excluded.append(_excluded(item.ref, item.currency, item.amount_minor))
            continue
        if item.due_date > last_day:
            beyond["count"] += 1
            beyond["inflows_minor" if item.kind == RECEIVABLE else "outflows_minor"] += (
                item.amount_minor
            )
            continue
        overdue = item.due_date <= inputs.as_of
        lands_on = first_day if overdue else item.due_date
        by_day.setdefault(lands_on, []).append(
            {
                "ref": item.ref,
                "kind": item.kind,
                "label": item.label,
                "amount_minor": item.amount_minor,
                "due_date": item.due_date.isoformat(),
                "overdue": overdue,
            }
        )

    days: list[dict] = []
    balance = opening
    lowest = (opening.amount_minor, inputs.as_of)
    low_cash_date: date | None = None
    total_in = Money.zero(currency)
    total_out = Money.zero(currency)
    day = first_day
    while day <= last_day:
        entries = by_day.get(day, [])
        inflows = Money(
            sum(e["amount_minor"] for e in entries if e["kind"] == RECEIVABLE), currency
        )
        outflows = Money(sum(e["amount_minor"] for e in entries if e["kind"] == PAYABLE), currency)
        day_opening = balance
        balance = balance + inflows - outflows
        total_in = total_in + inflows
        total_out = total_out + outflows
        if balance.amount_minor < lowest[0]:
            lowest = (balance.amount_minor, day)
        if low_cash_date is None and balance.amount_minor < inputs.low_cash_threshold_minor:
            low_cash_date = day
        days.append(
            {
                "date": day.isoformat(),
                "opening_minor": day_opening.amount_minor,
                "inflows_minor": inflows.amount_minor,
                "outflows_minor": outflows.amount_minor,
                "closing_minor": balance.amount_minor,
                "items": entries,
            }
        )
        day += timedelta(days=1)

    overdue_items = [e for d in days for e in d["items"] if e["overdue"]]
    return {
        "policy": POLICY_VERSION,
        "currency": currency,
        "as_of": inputs.as_of.isoformat(),
        "horizon_days": inputs.horizon_days,
        "first_day": first_day.isoformat(),
        "last_day": last_day.isoformat(),
        "opening_minor": opening.amount_minor,
        "closing_minor": balance.amount_minor,
        "inflows_minor": total_in.amount_minor,
        "outflows_minor": total_out.amount_minor,
        "lowest_balance_minor": lowest[0],
        "lowest_balance_date": lowest[1].isoformat(),
        "low_cash_threshold_minor": inputs.low_cash_threshold_minor,
        "low_cash_date": low_cash_date.isoformat() if low_cash_date else None,
        "overdue": {
            "count": len(overdue_items),
            "inflows_minor": sum(
                e["amount_minor"] for e in overdue_items if e["kind"] == RECEIVABLE
            ),
            "outflows_minor": sum(e["amount_minor"] for e in overdue_items if e["kind"] == PAYABLE),
        },
        "beyond_horizon": beyond,
        "excluded": excluded,
        "days": days,
    }


def _excluded(ref: str, currency: str, amount_minor: int) -> dict:
    return {
        "ref": ref,
        "reason": "other_currency",
        "currency": currency,
        "amount_minor": amount_minor,
    }
