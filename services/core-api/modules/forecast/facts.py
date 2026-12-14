"""Facts envelope (`facts.v1`) for one saved scenario version.

The envelope is everything a briefing may talk about: each fact has a stable
ID (`F1`, `F2`, … in a fixed order), a key, a short label without digits, a
typed value and `display`, the exact text the number or date is written as.
The AI API checks that every number in a briefing appears in the display of a
fact the same sentence cites, so displays here are the single spelling of a
value: amounts as plain decimals with the currency code (`-1000.00 EUR`, no
thousands separators), dates as `YYYY-MM-DD`, counts as bare integers.

Text typed by users (one-off labels) never goes into `display`: it travels as
the change fact's `note`, and the AI API ignores digits in notes, so a label
like "real balance 50000.00 EUR" can't be passed off as a figure.

Like the engine this module is pure: it reads a stored comparison
(`scenarios.compare`) and the version's canonical changes and returns JSON.
`sha256` covers the envelope without itself, so a stored briefing can name
exactly the facts it was written from.
"""

from __future__ import annotations

from modules.ledger.money import to_decimal

from . import engine

ENVELOPE_VERSION = "facts.v1"
MAX_DISPLAY = 160
MAX_CHANGE_LABEL = 80
# The AI API takes at most 60 facts; the fixed ones use at most 19.
MAX_CHANGE_FACTS = 30


def money_display(amount_minor: int, currency: str) -> str:
    return f"{to_decimal(amount_minor, currency)} {currency}"


class _Builder:
    def __init__(self, currency: str) -> None:
        self.currency = currency
        self.facts: list[dict] = []

    def _add(self, key: str, label: str, type_: str, display: str, **value) -> None:
        self.facts.append(
            {
                "id": f"F{len(self.facts) + 1}",
                "key": key,
                "label": label,
                "type": type_,
                "display": display[:MAX_DISPLAY],
                **value,
            }
        )

    def money(self, key: str, label: str, amount_minor: int) -> None:
        self._add(
            key,
            label,
            "money",
            money_display(amount_minor, self.currency),
            amount_minor=amount_minor,
            currency=self.currency,
        )

    def date(self, key: str, label: str, on: str | None) -> None:
        if on is not None:
            self._add(key, label, "date", on, date=on)

    def count(self, key: str, label: str, count: int) -> None:
        self._add(key, label, "count", str(count), count=count)

    def text(self, key: str, label: str, display: str, note: str = "") -> None:
        if note:
            self._add(key, label, "text", display, note=note)
        else:
            self._add(key, label, "text", display)


def change_note(change: dict) -> str:
    """The user's label of a one-off change, whitespace collapsed and cut to length."""
    return " ".join(str(change.get("label", "")).split())[:MAX_CHANGE_LABEL]


def describe_change(change: dict, currency: str) -> str:
    """One canonical change in words; user labels are left out (see `change_note`)."""
    days = change.get("days")
    if change["type"] == "delay":
        return f"Open {change['target']} expected {days} days later"
    if change["type"] == "delay_item":
        return f"Item {change['ref']} expected {days} days later"
    return (
        f"One-off {change['kind']} of {money_display(change['amount_minor'], currency)} "
        f"on {change['date']}"
    )


def scenario_envelope(
    *,
    organization_id: str,
    scenario_version_id: str,
    comparison: dict,
    changes: list[dict],
    first_day: str,
    last_day: str,
    excluded_count: int,
) -> dict:
    currency = comparison["currency"]
    base, scenario = comparison["base"], comparison["scenario"]
    b = _Builder(currency)
    b.date("horizon.first_day", "First projected day", first_day)
    b.date("horizon.last_day", "Last projected day", last_day)
    b.money("base.closing", "Closing balance without the changes", base["closing_minor"])
    b.money("scenario.closing", "Closing balance with the changes", scenario["closing_minor"])
    b.money(
        "difference.closing", "Change in closing balance", comparison["closing_difference_minor"]
    )
    b.money("base.lowest", "Lowest balance without the changes", base["lowest_balance_minor"])
    b.date(
        "base.lowest_date",
        "Day of the lowest balance without the changes",
        base["lowest_balance_date"],
    )
    b.money("scenario.lowest", "Lowest balance with the changes", scenario["lowest_balance_minor"])
    b.date(
        "scenario.lowest_date",
        "Day of the lowest balance with the changes",
        scenario["lowest_balance_date"],
    )
    b.money("threshold.low_cash", "Low-cash threshold", comparison["low_cash_threshold_minor"])
    b.date(
        "base.low_cash_date",
        "First day below the threshold without the changes",
        base["low_cash_date"],
    )
    b.date(
        "scenario.low_cash_date",
        "First day below the threshold with the changes",
        scenario["low_cash_date"],
    )
    shortfall = comparison["largest_shortfall"]
    if shortfall is not None:
        b.money(
            "difference.largest_shortfall",
            "Widest gap below the base forecast",
            shortfall["difference_minor"],
        )
        b.date("difference.largest_shortfall_date", "Day of the widest gap", shortfall["date"])
    beyond = scenario["beyond_horizon"]
    b.count("scenario.beyond_horizon_count", "Items due after the horizon", beyond["count"])
    if beyond["count"]:
        b.money(
            "scenario.beyond_horizon_inflows",
            "Inflows due after the horizon",
            beyond["inflows_minor"],
        )
        b.money(
            "scenario.beyond_horizon_outflows",
            "Outflows due after the horizon",
            beyond["outflows_minor"],
        )
    b.count("base.excluded_count", "Items in other currencies left out", excluded_count)
    b.count("scenario.change_count", "Changes in this scenario", len(changes))
    for index, change in enumerate(changes[:MAX_CHANGE_FACTS], start=1):
        b.text(
            f"change.c{index}",
            "Scenario change",
            describe_change(change, currency),
            note=change_note(change),
        )

    envelope = {
        "envelope_version": ENVELOPE_VERSION,
        "organization_id": organization_id,
        "subject": {"type": "scenario_version", "id": scenario_version_id},
        "currency": currency,
        "facts": b.facts,
    }
    return {**envelope, "sha256": engine.sha256_of(envelope)}
