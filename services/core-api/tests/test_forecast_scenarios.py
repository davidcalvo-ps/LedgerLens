"""Scenario overlay rules (policy scenario-overlay-v1) on hand-computed inputs."""

from datetime import date

import pytest

from modules.forecast import scenarios
from modules.forecast.engine import ForecastInputs, OpeningBalance, ScheduledItem, project
from modules.forecast.scenarios import ScenarioError, apply_changes, compare, normalize_changes


def inputs(as_of=date(2027, 1, 28), horizon=10, items=(), threshold=0, currency="EUR"):
    return ForecastInputs(
        as_of=as_of,
        horizon_days=horizon,
        currency=currency,
        balances=(OpeningBalance("bank:1", currency, 100_000),),
        items=tuple(items),
        low_cash_threshold_minor=threshold,
    )


def receivable(ref, due, amount, currency="EUR"):
    return ScheduledItem(ref, "receivable", currency, amount, due, ref)


def payable(ref, due, amount, currency="EUR"):
    return ScheduledItem(ref, "payable", currency, amount, due, ref)


def closing_by_day(result) -> dict[str, int]:
    return {d["date"]: d["closing_minor"] for d in result["days"]}


def run(base, changes):
    normalized, result = scenarios.run(base, changes)
    return normalized, result


def test_no_changes_reproduces_the_base_exactly() -> None:
    base = inputs(items=[receivable("inv:1", date(2027, 2, 1), 5_000)])
    changes, result = run(base, [])
    assert changes == []
    assert result == project(base)


def test_delaying_receivables_moves_cash_and_finds_the_exact_low_cash_date() -> None:
    # 1,000.00 opening; rent of 1,200.00 on 1 Feb is only covered by the
    # 500.00 invoice due 31 Jan. Customers paying 5 days late → short 1–4 Feb.
    base = inputs(
        items=[
            receivable("inv:1", date(2027, 1, 31), 50_000),
            payable("bill:rent", date(2027, 2, 1), 120_000),
        ]
    )
    assert project(base)["low_cash_date"] is None
    _, result = run(base, [{"type": "delay", "target": "receivables", "days": 5}])
    by_day = closing_by_day(result)
    assert by_day["2027-01-31"] == 100_000
    assert by_day["2027-02-01"] == -20_000
    assert by_day["2027-02-04"] == -20_000
    assert by_day["2027-02-05"] == 30_000
    assert result["low_cash_date"] == "2027-02-01"
    assert result["lowest_balance_minor"] == -20_000
    assert result["lowest_balance_date"] == "2027-02-01"


def test_overdue_items_are_delayed_from_the_first_projected_day() -> None:
    base = inputs(items=[receivable("inv:old", date(2027, 1, 10), 7_000)])
    _, result = run(base, [{"type": "delay", "target": "receivables", "days": 3}])
    landed = [(d["date"], i) for d in result["days"] for i in d["items"]]
    assert [(day, i["due_date"], i["overdue"]) for day, i in landed] == [
        ("2027-02-01", "2027-02-01", False)
    ]
    assert result["overdue"]["count"] == 0


@pytest.mark.parametrize(
    ("as_of", "due", "days", "lands_on"),
    [
        # End of month in a common year: 31 Jan + 30 days is 2 Mar.
        (date(2027, 1, 20), date(2027, 1, 31), 30, "2027-03-02"),
        # The same in a leap year is 1 Mar, because 29 Feb exists.
        (date(2028, 1, 20), date(2028, 1, 31), 30, "2028-03-01"),
        # One day after 28 Feb 2028 is the leap day itself.
        (date(2028, 2, 20), date(2028, 2, 28), 1, "2028-02-29"),
        # 29 Feb + 1 day is 1 Mar, and 30 Apr + 1 day is 1 May.
        (date(2028, 2, 20), date(2028, 2, 29), 1, "2028-03-01"),
        (date(2027, 4, 25), date(2027, 4, 30), 1, "2027-05-01"),
        # Year end.
        (date(2027, 12, 20), date(2027, 12, 31), 1, "2028-01-01"),
    ],
)
def test_delays_count_calendar_days_across_month_ends_and_leap_days(
    as_of, due, days, lands_on
) -> None:
    base = inputs(as_of=as_of, horizon=60, items=[payable("bill:1", due, 1_000)])
    _, result = run(base, [{"type": "delay_item", "ref": "bill:1", "days": days}])
    landed = [d["date"] for d in result["days"] if d["items"]]
    assert landed == [lands_on]
    assert result["days"][-1]["closing_minor"] == 99_000


def test_item_delay_takes_precedence_over_the_group_delay() -> None:
    base = inputs(
        items=[
            receivable("inv:1", date(2027, 1, 30), 1_000),
            receivable("inv:2", date(2027, 1, 30), 2_000),
        ]
    )
    _, result = run(
        base,
        [
            {"type": "delay", "target": "receivables", "days": 5},
            {"type": "delay_item", "ref": "inv:2", "days": 1},
        ],
    )
    landed = {i["ref"]: d["date"] for d in result["days"] for i in d["items"]}
    assert landed == {"inv:1": "2027-02-04", "inv:2": "2027-01-31"}


def test_delay_only_touches_its_own_kind_and_currency() -> None:
    base = inputs(
        items=[
            receivable("inv:1", date(2027, 1, 30), 1_000),
            payable("bill:1", date(2027, 1, 30), 500),
            receivable("inv:usd", date(2027, 1, 30), 9_000, currency="USD"),
        ]
    )
    changed = apply_changes(base, [{"type": "delay", "target": "payables", "days": 2}])
    due = {i.ref: i.due_date for i in changed.items}
    assert due == {
        "inv:1": date(2027, 1, 30),
        "bill:1": date(2027, 2, 1),
        "inv:usd": date(2027, 1, 30),
    }
    assert base.items[1].due_date == date(2027, 1, 30)  # inputs untouched


def test_delay_past_the_horizon_is_counted_beyond_it() -> None:
    base = inputs(horizon=5, items=[receivable("inv:1", date(2027, 2, 1), 4_000)])
    _, result = run(base, [{"type": "delay", "target": "receivables", "days": 10}])
    assert result["inflows_minor"] == 0
    assert result["beyond_horizon"] == {"count": 1, "inflows_minor": 4_000, "outflows_minor": 0}


def test_one_off_cost_creates_a_dip_on_its_day() -> None:
    base = inputs(threshold=20_000)
    _, result = run(
        base,
        [
            {
                "type": "one_off",
                "id": "van-repair",
                "kind": "payable",
                "amount_minor": 85_000,
                "date": "2027-02-03",
                "label": " Van repair ",
            }
        ],
    )
    by_day = closing_by_day(result)
    assert by_day["2027-02-02"] == 100_000
    assert by_day["2027-02-03"] == 15_000
    assert result["low_cash_date"] == "2027-02-03"
    item = next(i for d in result["days"] for i in d["items"])
    assert item["ref"] == "scenario:van-repair"
    assert item["label"] == "Van repair"


def test_changes_are_an_unordered_set() -> None:
    base = inputs(items=[receivable("inv:1", date(2027, 1, 30), 1_000)])
    a = [
        {"type": "delay", "target": "receivables", "days": 2},
        {"type": "delay", "target": "payables", "days": 4},
    ]
    first = normalize_changes(a, base)
    second = normalize_changes(list(reversed(a)), base)
    assert first == second
    assert scenarios.changes_sha256(first) == scenarios.changes_sha256(second)


ONE_OFF = {
    "type": "one_off",
    "id": "x",
    "kind": "payable",
    "amount_minor": 100,
    "date": "2027-02-01",
}


@pytest.mark.parametrize(
    ("changes", "index", "code"),
    [
        ("delay", None, "invalid_changes"),
        ([{"type": "delay"}] * 51, None, "too_many_changes"),
        ([{"type": "rename"}], 0, "unknown_type"),
        ([{"type": "delay", "target": "invoices", "days": 1}], 0, "invalid_target"),
        ([{"type": "delay", "target": "payables", "days": 0}], 0, "invalid_days"),
        ([{"type": "delay", "target": "payables", "days": 93}], 0, "invalid_days"),
        ([{"type": "delay", "target": "payables", "days": 1.5}], 0, "invalid_days"),
        ([{"type": "delay", "target": "payables", "days": True}], 0, "invalid_days"),
        (
            [{"type": "delay", "target": "payables", "days": 1, "note": "x"}],
            0,
            "unknown_field",
        ),
        (
            [
                {"type": "delay", "target": "payables", "days": 1},
                {"type": "delay", "target": "payables", "days": 2},
            ],
            1,
            "duplicate_change",
        ),
        ([{"type": "delay_item", "ref": "inv:nope", "days": 1}], 0, "unknown_ref"),
        ([{"type": "delay_item", "ref": "inv:usd", "days": 1}], 0, "unknown_ref"),
        ([{**ONE_OFF, "id": "Bad Id"}], 0, "invalid_id"),
        ([{**ONE_OFF, "kind": "transfer"}], 0, "invalid_kind"),
        ([{**ONE_OFF, "amount_minor": 0}], 0, "invalid_amount"),
        ([{**ONE_OFF, "amount_minor": 1.5}], 0, "invalid_amount"),
        ([{**ONE_OFF, "amount_minor": 2**63}], 0, "invalid_amount"),
        ([{**ONE_OFF, "date": "2027-02-30"}], 0, "invalid_date"),
        ([{**ONE_OFF, "date": "20270201"}], 0, "invalid_date"),
        ([{**ONE_OFF, "date": "2027-01-28"}], 0, "date_not_after_as_of"),
        ([{**ONE_OFF, "label": "x" * 121}], 0, "invalid_label"),
        ([ONE_OFF, {**ONE_OFF, "amount_minor": 5}], 1, "duplicate_change"),
    ],
)
def test_invalid_changes_point_at_the_change(changes, index, code) -> None:
    base = inputs(
        items=[
            receivable("inv:1", date(2027, 1, 30), 1_000),
            receivable("inv:usd", date(2027, 1, 30), 1_000, currency="USD"),
        ]
    )
    with pytest.raises(ScenarioError) as caught:
        normalize_changes(changes, base)
    assert (caught.value.index, caught.value.code) == (index, code)


def test_compare_lines_up_days_and_reports_the_largest_shortfall() -> None:
    base_inputs = inputs(
        items=[
            receivable("inv:1", date(2027, 1, 31), 50_000),
            payable("bill:rent", date(2027, 2, 1), 120_000),
        ]
    )
    base = project(base_inputs)
    _, scenario = run(base_inputs, [{"type": "delay", "target": "receivables", "days": 5}])
    comparison = compare(base, scenario)
    assert len(comparison["days"]) == 10
    assert comparison["base"]["low_cash_date"] is None
    assert comparison["scenario"]["low_cash_date"] == "2027-02-01"
    assert comparison["closing_difference_minor"] == 0
    assert comparison["lowest_difference_minor"] == -50_000
    assert comparison["largest_shortfall"] == {
        "date": "2027-01-31",
        "base_closing_minor": 150_000,
        "scenario_closing_minor": 100_000,
        "difference_minor": -50_000,
    }


def test_compare_without_a_shortfall_and_mismatched_series() -> None:
    base_inputs = inputs()
    base = project(base_inputs)
    assert compare(base, base)["largest_shortfall"] is None
    with pytest.raises(ValueError):
        compare(base, project(inputs(horizon=11)))
