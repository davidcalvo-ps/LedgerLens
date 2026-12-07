"""docs/forecast/cash-projection.md: the worked example matches the engine."""

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from modules.forecast import engine, scenarios

DOC = Path(__file__).resolve().parents[3] / "docs" / "forecast" / "cash-projection.md"
Item = engine.ScheduledItem

INPUTS = engine.ForecastInputs(
    as_of=date(2026, 12, 7),
    horizon_days=7,
    currency="EUR",
    balances=(
        engine.OpeningBalance("bank_account:operating", "EUR", 1_200_000),
        engine.OpeningBalance("bank_account:card", "EUR", -150_000),
        engine.OpeningBalance("bank_account:usd", "USD", 500_000),
    ),
    items=(
        Item("invoice:inv-7", "receivable", "EUR", 200_000, date(2026, 12, 3), "INV-00007"),
        Item("bill:rent", "payable", "EUR", 350_000, date(2026, 12, 9), "Rent"),
        Item("bill:payroll", "payable", "EUR", 980_000, date(2026, 12, 11), "Payroll"),
        Item("invoice:inv-9", "receivable", "EUR", 420_000, date(2026, 12, 12), "INV-00009"),
        Item("bill:vat", "payable", "EUR", 790_000, date(2026, 12, 20), "VAT"),
        Item("invoice:usd", "receivable", "USD", 100_000, date(2026, 12, 10), "INV-00010"),
    ),
)
DELAY = [{"type": "delay", "target": "receivables", "days": 18}]


def _minor(cell: str) -> int:
    cell = cell.strip().replace(",", "").replace("−", "-")
    return int(Decimal(cell or "0") * 100)


def _doc_rows() -> list[list[str]]:
    text = DOC.read_text(encoding="utf-8")
    block = re.search(r"<!-- worked-example:start -->(.*?)<!-- worked-example:end -->", text, re.S)
    assert block, "worked example markers missing"
    rows = [line.strip("|").split("|") for line in block.group(1).strip().splitlines()]
    return [r for r in rows[2:]]


def test_worked_example_table_matches_engine():
    base = engine.project(INPUTS)
    _, scenario = scenarios.run(INPUTS, DELAY)
    comparison = scenarios.compare(base, scenario)
    expected = [
        (INPUTS.as_of.isoformat(), 0, 0, base["opening_minor"], scenario["opening_minor"], 0)
    ] + [
        (
            b["date"],
            b["inflows_minor"],
            b["outflows_minor"],
            c["base_closing_minor"],
            c["scenario_closing_minor"],
            c["difference_minor"],
        )
        for b, c in zip(base["days"], comparison["days"], strict=True)
    ]
    documented = [
        (r[0].strip(), _minor(r[1]), _minor(r[2]), _minor(r[3]), _minor(r[4]), _minor(r[5]))
        for r in _doc_rows()
    ]
    assert documented == expected


def test_worked_example_headlines():
    base = engine.project(INPUTS)
    _, scenario = scenarios.run(INPUTS, DELAY)
    comparison = scenarios.compare(base, scenario)
    assert base["opening_minor"] == 1_050_000
    assert (base["lowest_balance_minor"], base["lowest_balance_date"]) == (-80_000, "2026-12-11")
    assert base["low_cash_date"] == "2026-12-11"
    assert base["closing_minor"] == 340_000
    assert base["beyond_horizon"] == {"count": 1, "inflows_minor": 0, "outflows_minor": 790_000}
    assert base["overdue"]["count"] == 1 and base["overdue"]["inflows_minor"] == 200_000
    assert {e["ref"] for e in base["excluded"]} == {"bank_account:usd", "invoice:usd"}
    assert scenario["low_cash_date"] == "2026-12-11"
    assert scenario["lowest_balance_minor"] == -280_000
    assert comparison["largest_shortfall"]["date"] == "2026-12-12"
    assert comparison["largest_shortfall"]["difference_minor"] == -620_000
    assert scenario["beyond_horizon"] == {
        "count": 3,
        "inflows_minor": 620_000,
        "outflows_minor": 790_000,
    }


def test_documented_screenshot_exists():
    text = DOC.read_text(encoding="utf-8")
    for target in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text):
        assert (DOC.parent / target).is_file(), target
