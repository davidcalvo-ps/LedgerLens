"""Facts envelopes (`facts.v1`) for scenario versions.

The envelope built from `COMPARISON` must equal the contract fixture the AI
API's tests read (`services/ai-api/tests/fixtures/scenario-envelope.json`), so
both services agree on the shape. Rewrite it with
`LEDGERLENS_WRITE_FACTS_FIXTURE=1` after a deliberate change.
"""

import json
import os
import re
from pathlib import Path

import pytest

import tests.test_forecast_scenarios_api as scenarios_api
from modules.forecast import engine, facts
from modules.forecast.models import Scenario
from tests.test_forecast_api import base
from tests.test_forecast_scenarios_api import create, day

# Shared fixtures of the scenario tests (owner client, booked balances, snapshot).
owner = scenarios_api.owner
books = scenarios_api.books
snapshot = scenarios_api.snapshot

FIXTURE = Path(__file__).resolve().parents[2] / "ai-api/tests/fixtures/scenario-envelope.json"
ORG = "8f6f2a52-1111-4c1e-9a55-000000000001"
VERSION = "0c3f6f6e-2222-4b9e-8d4c-000000000002"

COMPARISON = {
    "currency": "EUR",
    "low_cash_threshold_minor": 0,
    "base": {
        "closing_minor": 130_000,
        "lowest_balance_minor": 30_000,
        "lowest_balance_date": "2026-12-20",
        "low_cash_date": None,
        "beyond_horizon": {"count": 0, "inflows_minor": 0, "outflows_minor": 0},
    },
    "scenario": {
        "closing_minor": -70_000,
        "lowest_balance_minor": -70_000,
        "lowest_balance_date": "2026-12-20",
        "low_cash_date": "2026-12-20",
        "beyond_horizon": {"count": 1, "inflows_minor": 100_000, "outflows_minor": 0},
    },
    "closing_difference_minor": -200_000,
    "lowest_difference_minor": -100_000,
    "largest_shortfall": {"date": "2026-12-19", "difference_minor": -200_000},
    "days": [],
}
CHANGES = [
    {"type": "delay", "target": "receivables", "days": 10},
    {
        "type": "one_off",
        "id": "tax",
        "kind": "payable",
        "amount_minor": 100_000,
        "date": "2026-12-18",
        "label": "Q4 VAT   payment",
    },
]


def envelope(**overrides) -> dict:
    values = {
        "organization_id": ORG,
        "scenario_version_id": VERSION,
        "comparison": COMPARISON,
        "changes": CHANGES,
        "first_day": "2026-12-15",
        "last_day": "2026-12-28",
        "excluded_count": 1,
    }
    values.update(overrides)
    return facts.scenario_envelope(**values)


def test_envelope_matches_the_ai_api_contract_fixture() -> None:
    built = envelope()
    if os.environ.get("LEDGERLENS_WRITE_FACTS_FIXTURE") == "1":
        FIXTURE.write_text(json.dumps(built, indent=2, ensure_ascii=False) + "\n")
    assert json.loads(FIXTURE.read_text()) == built


def test_facts_are_numbered_in_order_with_one_spelling_per_value() -> None:
    built = envelope()
    by_key = {f["key"]: f for f in built["facts"]}
    assert [f["id"] for f in built["facts"]] == [f"F{i}" for i in range(1, len(built["facts"]) + 1)]
    assert by_key["difference.closing"]["display"] == "-2000.00 EUR"
    assert by_key["difference.closing"]["amount_minor"] == -200_000
    assert by_key["scenario.low_cash_date"] == {
        "id": by_key["scenario.low_cash_date"]["id"],
        "key": "scenario.low_cash_date",
        "label": "First day below the threshold with the changes",
        "type": "date",
        "display": "2026-12-20",
        "date": "2026-12-20",
    }
    # A day that never happened is left out, not written as zero or "none".
    assert "base.low_cash_date" not in by_key
    assert by_key["scenario.beyond_horizon_count"]["display"] == "1"
    assert by_key["change.c1"]["display"] == "Open receivables expected 10 days later"
    assert by_key["change.c2"]["display"] == "One-off payable of 1000.00 EUR on 2026-12-18"
    # The user's label travels apart from the display, whitespace collapsed.
    assert by_key["change.c2"]["note"] == "Q4 VAT payment"
    assert "note" not in by_key["change.c1"]
    for fact in built["facts"]:
        assert not re.search(r"[0-9]", fact["label"]), fact["label"]


def test_sha256_covers_the_envelope_without_itself() -> None:
    built = envelope()
    digest = built.pop("sha256")
    assert digest == engine.sha256_of(built)
    assert envelope(excluded_count=2)["sha256"] != digest
    assert envelope()["sha256"] == digest


def test_zero_decimal_currencies_and_long_labels() -> None:
    jpy = {**COMPARISON, "currency": "JPY"}
    built = envelope(
        comparison=jpy,
        changes=[{**CHANGES[1], "amount_minor": 5000, "label": "x" * 200}],
    )
    by_key = {f["key"]: f for f in built["facts"]}
    assert by_key["base.closing"]["display"] == "130000 JPY"
    assert by_key["change.c1"]["display"] == "One-off payable of 5000 JPY on 2026-12-18"
    assert by_key["change.c1"]["note"] == "x" * facts.MAX_CHANGE_LABEL


def test_fifty_changes_stay_within_the_ai_api_fact_limit() -> None:
    many = [
        {
            "type": "one_off",
            "id": f"c{i}",
            "kind": "payable",
            "amount_minor": 100 + i,
            "date": "2026-12-18",
            "label": "",
        }
        for i in range(50)
    ]
    built = envelope(changes=many)
    keys = [f["key"] for f in built["facts"]]
    assert len(built["facts"]) <= 60
    assert keys.count("scenario.change_count") == 1
    assert sum(k.startswith("change.") for k in keys) == facts.MAX_CHANGE_FACTS
    assert {f["key"]: f for f in built["facts"]}["scenario.change_count"]["count"] == 50


# --- API ---------------------------------------------------------------------


def facts_url(org, scenario_id, version=1) -> str:
    return f"{base(org)}/scenarios/{scenario_id}/versions/{version}/facts"


def test_facts_endpoint_builds_the_envelope_from_the_stored_version(
    owner, org_a, snapshot, as_user, people
) -> None:
    scenario = create(owner, org_a, snapshot).json()
    response = owner.get(facts_url(org_a, scenario["id"]))
    assert response.status_code == 200, response.json()
    body = response.json()
    version = Scenario.objects.get(pk=scenario["id"]).versions.get(version=1)
    assert body["organization_id"] == str(org_a.id)
    assert body["subject"] == {"type": "scenario_version", "id": str(version.id)}
    by_key = {f["key"]: f for f in body["facts"]}
    # Same numbers as the scenario detail (see test_forecast_scenarios_api).
    assert by_key["scenario.low_cash_date"]["display"] == day(6)
    assert by_key["scenario.lowest"]["display"] == "-700.00 EUR"
    assert by_key["base.lowest"]["display"] == "300.00 EUR"
    assert by_key["scenario.beyond_horizon_inflows"]["display"] == "1000.00 EUR"
    assert by_key["horizon.first_day"]["display"] == day(1)
    assert by_key["change.c1"]["display"] == "Open receivables expected 10 days later"
    # The USD account is outside the EUR forecast.
    assert by_key["base.excluded_count"]["count"] == 1
    # Read-only for every role; repeated reads give the same digest.
    analyst = as_user(people["analyst"])
    again = analyst.get(facts_url(org_a, scenario["id"]))
    assert again.status_code == 200
    assert again.json()["sha256"] == body["sha256"]


def test_facts_endpoint_is_tenant_scoped(owner, org_a, org_b, snapshot, as_user, people) -> None:
    scenario = create(owner, org_a, snapshot).json()
    outsider = as_user(people["outsider"])
    assert outsider.get(facts_url(org_a, scenario["id"])).status_code == 404
    # The other org's URL with this scenario id finds nothing either.
    assert outsider.get(facts_url(org_b, scenario["id"])).status_code == 404
    assert owner.get(facts_url(org_a, scenario["id"], version=2)).status_code == 404
    assert owner.post(facts_url(org_a, scenario["id"]), {}, format="json").status_code == 403


@pytest.mark.parametrize("role", ["analyst", "accountant", "owner"])
def test_every_role_reads_facts(role, owner, org_a, snapshot, as_user, people) -> None:
    scenario = create(owner, org_a, snapshot).json()
    assert as_user(people[role]).get(facts_url(org_a, scenario["id"])).status_code == 200
