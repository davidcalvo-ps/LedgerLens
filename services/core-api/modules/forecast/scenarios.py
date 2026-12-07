"""Scenario overlays: "what if" changes applied on top of a stored forecast.

A scenario never edits the ledger, billing records or the base snapshot. It
takes the snapshot's stored inputs, applies a list of changes to a copy and
runs the same engine (`engine.project`) again, so base and scenario follow
exactly the same formula. Like the engine, this module knows nothing about
Django and works in integer minor units only.

Policy `scenario-overlay-v1` (see `docs/forecast/cash-projection.md`):

* ``{"type": "delay", "target": "receivables" | "payables", "days": n}`` —
  every open item of that kind in the forecast currency is expected ``n``
  days later than the day it lands on in the base forecast. Overdue items land
  on the first projected day in the base, so they move to ``first day + n``;
  once moved they are an expectation, no longer flagged as overdue.
* ``{"type": "delay_item", "ref": "...", "days": n}`` — the same for one item
  of the base inputs. It takes precedence over a ``delay`` of its kind: the
  item moves by its own ``n``, the two are never added.
* ``{"type": "one_off", "id": "...", "kind": "receivable" | "payable",
  "amount_minor": a, "date": "YYYY-MM-DD", "label": "..."}`` — an extra
  inflow or cost in the forecast currency on a day after ``as_of``. Dates past
  the horizon are allowed and counted in ``beyond_horizon`` like any item.

Days are calendar days (1–92), so a delay crosses month ends and 29 February
exactly like any other day. Changes are an unordered set: the canonical form
is sorted, two lists with the same changes in another order are the same
scenario and hash the same.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta

from modules.ledger.money import MoneyError, check_minor

from . import engine

OVERLAY_POLICY = "scenario-overlay-v1"
MAX_CHANGES = 50
MIN_DELAY_DAYS = 1
MAX_DELAY_DAYS = 92
MAX_LABEL_LENGTH = 120
ONE_OFF_REF_PREFIX = "scenario:"
DELAY_TARGETS = {"receivables": engine.RECEIVABLE, "payables": engine.PAYABLE}
CHANGE_TYPES = ("delay", "delay_item", "one_off")
_ONE_OFF_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class ScenarioError(ValueError):
    """A change the overlay cannot apply; `index` points into the list."""

    def __init__(self, index: int | None, code: str, message: str) -> None:
        super().__init__(message)
        self.index = index
        self.code = code
        self.message = message

    def as_dict(self) -> dict:
        return {"index": self.index, "code": self.code, "message": self.message}


def _int(value, index: int, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ScenarioError(
            index, f"invalid_{name}", f"{name} must be a whole number {low}–{high}."
        )
    return value


def normalize_changes(changes, inputs: engine.ForecastInputs) -> list[dict]:
    """Validate raw changes against the base inputs; return them canonical.

    Raises `ScenarioError` for the first change that cannot be applied.
    """
    if not isinstance(changes, list):
        raise ScenarioError(None, "invalid_changes", "changes must be a list.")
    if len(changes) > MAX_CHANGES:
        raise ScenarioError(None, "too_many_changes", f"At most {MAX_CHANGES} changes.")
    item_refs = {i.ref: i for i in inputs.items if i.currency == inputs.currency}
    seen: set[tuple] = set()
    out: list[dict] = []
    for index, change in enumerate(changes):
        if not isinstance(change, dict) or change.get("type") not in CHANGE_TYPES:
            raise ScenarioError(
                index, "unknown_type", f"type must be one of {', '.join(CHANGE_TYPES)}."
            )
        kind = change["type"]
        if kind == "delay":
            allowed = {"type", "target", "days"}
            target = change.get("target")
            if target not in DELAY_TARGETS:
                raise ScenarioError(
                    index, "invalid_target", "target must be receivables or payables."
                )
            days = _int(change.get("days"), index, "days", MIN_DELAY_DAYS, MAX_DELAY_DAYS)
            key = ("delay", target)
            normalized = {"type": "delay", "target": target, "days": days}
        elif kind == "delay_item":
            allowed = {"type", "ref", "days"}
            ref = change.get("ref")
            if not isinstance(ref, str) or ref not in item_refs:
                raise ScenarioError(
                    index,
                    "unknown_ref",
                    "ref must be an open item of the base forecast in its currency.",
                )
            days = _int(change.get("days"), index, "days", MIN_DELAY_DAYS, MAX_DELAY_DAYS)
            key = ("delay_item", ref)
            normalized = {"type": "delay_item", "ref": ref, "days": days}
        else:
            allowed = {"type", "id", "kind", "amount_minor", "date", "label"}
            one_off_id = change.get("id")
            if not isinstance(one_off_id, str) or not _ONE_OFF_ID.match(one_off_id):
                raise ScenarioError(
                    index, "invalid_id", "id must be 1–40 lowercase letters, digits, - or _."
                )
            if change.get("kind") not in engine.ITEM_KINDS:
                raise ScenarioError(index, "invalid_kind", "kind must be receivable or payable.")
            amount = change.get("amount_minor")
            try:
                if isinstance(amount, bool) or check_minor(amount) <= 0:
                    raise MoneyError
            except MoneyError:
                raise ScenarioError(
                    index, "invalid_amount", "amount must be a positive exact amount."
                ) from None
            raw_date = change.get("date")
            try:
                on = date.fromisoformat(raw_date) if isinstance(raw_date, str) else None
            except ValueError:
                on = None
            if on is None or len(raw_date) != 10:
                raise ScenarioError(index, "invalid_date", "date must be YYYY-MM-DD.")
            if on <= inputs.as_of:
                raise ScenarioError(
                    index, "date_not_after_as_of", "A one-off must be after the forecast's as_of."
                )
            label = change.get("label", "")
            if not isinstance(label, str) or len(label.strip()) > MAX_LABEL_LENGTH:
                raise ScenarioError(
                    index, "invalid_label", f"label is text up to {MAX_LABEL_LENGTH} characters."
                )
            key = ("one_off", one_off_id)
            normalized = {
                "type": "one_off",
                "id": one_off_id,
                "kind": change["kind"],
                "amount_minor": amount,
                "date": on.isoformat(),
                "label": label.strip(),
            }
        extra = set(change) - allowed
        if extra:
            raise ScenarioError(index, "unknown_field", f"Unknown field {sorted(extra)[0]!r}.")
        if key in seen:
            raise ScenarioError(index, "duplicate_change", "The same change is listed twice.")
        seen.add(key)
        out.append(normalized)
    return sorted(out, key=engine.canonical_json)


def apply_changes(inputs: engine.ForecastInputs, changes: list[dict]) -> engine.ForecastInputs:
    """Return new inputs with normalized `changes` applied (inputs untouched)."""
    first_day = inputs.as_of + timedelta(days=1)
    group = {DELAY_TARGETS[c["target"]]: c["days"] for c in changes if c["type"] == "delay"}
    single = {c["ref"]: c["days"] for c in changes if c["type"] == "delay_item"}
    items: list[engine.ScheduledItem] = []
    for item in inputs.items:
        days = (
            single.get(item.ref, group.get(item.kind)) if item.currency == inputs.currency else None
        )
        if days:
            lands_on = max(item.due_date, first_day)
            item = replace(item, due_date=lands_on + timedelta(days=days))
        items.append(item)
    for change in changes:
        if change["type"] == "one_off":
            items.append(
                engine.ScheduledItem(
                    ref=f"{ONE_OFF_REF_PREFIX}{change['id']}",
                    kind=change["kind"],
                    currency=inputs.currency,
                    amount_minor=change["amount_minor"],
                    due_date=date.fromisoformat(change["date"]),
                    label=change["label"],
                )
            )
    return replace(inputs, items=tuple(items))


def run(inputs: engine.ForecastInputs, raw_changes) -> tuple[list[dict], dict]:
    """Normalize and apply changes; returns `(changes, scenario projection)`."""
    changes = normalize_changes(raw_changes, inputs)
    return changes, engine.project(apply_changes(inputs, changes))


def changes_sha256(changes: list[dict]) -> str:
    return engine.sha256_of({"policy": OVERLAY_POLICY, "changes": changes})


def compare(base: dict, scenario: dict) -> dict:
    """Day-by-day base vs scenario closing balances plus headline differences."""
    if (base["first_day"], base["last_day"], base["currency"]) != (
        scenario["first_day"],
        scenario["last_day"],
        scenario["currency"],
    ):
        raise ValueError("base and scenario must cover the same days in one currency")
    days = [
        {
            "date": b["date"],
            "base_closing_minor": b["closing_minor"],
            "scenario_closing_minor": s["closing_minor"],
            "difference_minor": s["closing_minor"] - b["closing_minor"],
        }
        for b, s in zip(base["days"], scenario["days"], strict=True)
    ]
    largest_gap = min(days, key=lambda d: (d["difference_minor"], d["date"]), default=None)
    return {
        "currency": base["currency"],
        "low_cash_threshold_minor": base["low_cash_threshold_minor"],
        "base": _headline(base),
        "scenario": _headline(scenario),
        "closing_difference_minor": scenario["closing_minor"] - base["closing_minor"],
        "lowest_difference_minor": scenario["lowest_balance_minor"] - base["lowest_balance_minor"],
        "largest_shortfall": (
            largest_gap if largest_gap and largest_gap["difference_minor"] < 0 else None
        ),
        "days": days,
    }


def _headline(result: dict) -> dict:
    return {
        "closing_minor": result["closing_minor"],
        "lowest_balance_minor": result["lowest_balance_minor"],
        "lowest_balance_date": result["lowest_balance_date"],
        "low_cash_date": result["low_cash_date"],
        "beyond_horizon": result["beyond_horizon"],
    }
