"""Golden fixtures and rules of the pure daily cash projection (policy cash-daily-v1)."""

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from modules.forecast import engine
from modules.forecast.engine import (
    ForecastInputError,
    ForecastInputs,
    OpeningBalance,
    ScheduledItem,
    project,
    sha256_of,
)
from modules.ledger.money import CurrencyMismatch, Money, UnsupportedCurrency

FIXTURES = sorted((Path(__file__).parent / "fixtures" / "forecast").glob("*.json"))


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_there_are_golden_fixtures() -> None:
    assert len(FIXTURES) >= 6


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_golden_fixture(path: Path) -> None:
    case = load(path)
    inputs = ForecastInputs.from_canonical(case["inputs"])
    result = project(inputs)
    expected = case["expected"]

    for key in (
        "opening_minor",
        "closing_minor",
        "inflows_minor",
        "outflows_minor",
        "lowest_balance_minor",
        "lowest_balance_date",
        "low_cash_date",
        "overdue",
        "beyond_horizon",
    ):
        assert result[key] == expected[key], key
    assert [e["ref"] for e in result["excluded"]] == expected["excluded_refs"]
    assert [
        [d["date"], d["inflows_minor"], d["outflows_minor"], d["closing_minor"]]
        for d in result["days"]
    ] == expected["days"]
    assert {
        d["date"]: [i["ref"] for i in d["items"]] for d in result["days"] if d["items"]
    } == expected["items_by_day"]


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_fixture_series_is_internally_consistent(path: Path) -> None:
    result = project(ForecastInputs.from_canonical(load(path)["inputs"]))
    running = result["opening_minor"]
    for day in result["days"]:
        assert day["opening_minor"] == running
        running += day["inflows_minor"] - day["outflows_minor"]
        assert day["closing_minor"] == running
        assert day["inflows_minor"] == sum(
            i["amount_minor"] for i in day["items"] if i["kind"] == "receivable"
        )
    assert running == result["closing_minor"]
    assert result["closing_minor"] == (
        result["opening_minor"] + result["inflows_minor"] - result["outflows_minor"]
    )
    assert len(result["days"]) == result["horizon_days"]


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_canonical_form_round_trips(path: Path) -> None:
    inputs = ForecastInputs.from_canonical(load(path)["inputs"])
    again = ForecastInputs.from_canonical(json.loads(json.dumps(inputs.canonical())))
    assert again.canonical() == inputs.canonical()
    assert project(again) == project(inputs)


def _inputs(**overrides) -> ForecastInputs:
    base = ForecastInputs(
        as_of=date(2026, 12, 7),
        horizon_days=10,
        currency="EUR",
        balances=(OpeningBalance("bank_account:a", "EUR", 10_000),),
        items=(
            ScheduledItem("invoice:1", "receivable", "EUR", 500, date(2026, 12, 9)),
            ScheduledItem("bill:1", "payable", "EUR", 700, date(2026, 12, 9)),
            ScheduledItem("bill:2", "payable", "EUR", 300, date(2026, 12, 1)),
        ),
    )
    return replace(base, **overrides)


def test_input_order_changes_neither_result_nor_hash() -> None:
    inputs = _inputs()
    shuffled = replace(
        inputs, items=tuple(reversed(inputs.items)), balances=tuple(reversed(inputs.balances))
    )
    assert project(shuffled) == project(inputs)
    assert sha256_of(shuffled.canonical()) == sha256_of(inputs.canonical())


def test_any_changed_fact_changes_the_inputs_hash() -> None:
    inputs = _inputs()
    digest = sha256_of(inputs.canonical())
    variants = [
        replace(inputs, as_of=date(2026, 12, 6)),
        replace(inputs, horizon_days=11),
        replace(inputs, low_cash_threshold_minor=1),
        replace(inputs, items=(*inputs.items[:2], replace(inputs.items[2], amount_minor=301))),
        replace(inputs, notes=({"code": "unposted_transactions", "count": 1},)),
    ]
    assert len({sha256_of(v.canonical()) for v in variants} | {digest}) == len(variants) + 1


def test_same_day_inflow_and_outflow_are_both_shown() -> None:
    day = next(d for d in project(_inputs())["days"] if d["date"] == "2026-12-09")
    assert (day["inflows_minor"], day["outflows_minor"]) == (500, 700)


def test_overdue_items_are_flagged_on_the_first_day() -> None:
    result = project(_inputs())
    first = result["days"][0]
    assert first["date"] == "2026-12-08"
    assert first["items"] == [
        {
            "ref": "bill:2",
            "kind": "payable",
            "label": "",
            "amount_minor": 300,
            "due_date": "2026-12-01",
            "overdue": True,
        }
    ]


@pytest.mark.parametrize("horizon", [0, -1, 93, True, 30.0])
def test_horizon_bounds(horizon) -> None:
    with pytest.raises(ForecastInputError):
        project(_inputs(horizon_days=horizon))


def test_horizon_limits_are_inclusive() -> None:
    assert len(project(_inputs(horizon_days=1))["days"]) == 1
    assert len(project(_inputs(horizon_days=engine.MAX_HORIZON_DAYS))["days"]) == 92


@pytest.mark.parametrize("amount", [0, -5, 1.5, True])
def test_item_amounts_must_be_positive_integers(amount) -> None:
    item = ScheduledItem("bill:x", "payable", "EUR", amount, date(2026, 12, 9))
    with pytest.raises(ValueError):
        project(_inputs(items=(item,)))


def test_unknown_kind_and_duplicate_refs_are_refused() -> None:
    odd = ScheduledItem("x:1", "transfer", "EUR", 1, date(2026, 12, 9))
    with pytest.raises(ForecastInputError, match="unknown kind"):
        project(_inputs(items=(odd,)))
    twice = ScheduledItem("invoice:1", "receivable", "EUR", 1, date(2026, 12, 9))
    with pytest.raises(ForecastInputError, match="duplicate ref"):
        project(_inputs(items=(*_inputs().items, twice)))


def test_unsupported_currencies_are_refused() -> None:
    with pytest.raises(UnsupportedCurrency):
        project(_inputs(currency="eur"))
    with pytest.raises(UnsupportedCurrency):
        project(_inputs(balances=(OpeningBalance("bank_account:x", "XXX", 1),)))


def test_other_currency_amounts_never_reach_the_totals() -> None:
    usd = ScheduledItem("invoice:usd", "receivable", "USD", 10**12, date(2026, 12, 8))
    result = project(_inputs(items=(usd,)))
    assert result["inflows_minor"] == 0
    assert result["excluded"] == [
        {
            "ref": "invoice:usd",
            "reason": "other_currency",
            "currency": "USD",
            "amount_minor": 10**12,
        }
    ]


def test_money_refuses_to_mix_currencies() -> None:
    # The engine adds through Money; this is the guard it relies on.
    with pytest.raises(CurrencyMismatch):
        Money(1, "EUR") + Money(1, "USD")


def test_projection_overflow_is_an_error_not_a_wraparound() -> None:
    big = (2**63 - 1) // 2 + 1
    items = (
        ScheduledItem("invoice:a", "receivable", "EUR", big, date(2026, 12, 8)),
        ScheduledItem("invoice:b", "receivable", "EUR", big, date(2026, 12, 9)),
    )
    with pytest.raises(ValueError):
        project(_inputs(balances=(), items=items))


def test_unknown_policy_is_refused() -> None:
    data = _inputs().canonical() | {"policy": "cash-daily-v0"}
    with pytest.raises(ForecastInputError):
        ForecastInputs.from_canonical(data)
