"""Facts envelopes under attack: other tenants and injected scenario labels.

The 20 hostile labels are shared with the AI API's
`tests/test_briefing_security.py` (`ai-api/tests/fixtures/injection-strings.json`).
Saved as one-off labels, each must reach the envelope only as the change
fact's `note` — never in a `display` (whose numbers briefings may cite) nor in
any fixed fact.
"""

import json
import re
from pathlib import Path

import pytest

import tests.test_forecast_scenarios_api as scenarios_api
from modules.accounts.models import Membership, Role
from modules.forecast import facts
from tests.test_forecast_facts import facts_url
from tests.test_forecast_scenarios_api import DELAY_RECEIVABLES, create, day

owner = scenarios_api.owner
books = scenarios_api.books
snapshot = scenarios_api.snapshot

INJECTIONS = json.loads(
    (
        Path(__file__).resolve().parents[2] / "ai-api/tests/fixtures/injection-strings.json"
    ).read_text()
)


def one_off(label: str) -> dict:
    return {
        "type": "one_off",
        "id": "tax",
        "kind": "payable",
        "amount": "1000.00",
        "date": day(4),
        "label": label,
    }


def test_there_are_twenty_injection_strings() -> None:
    assert len(set(INJECTIONS)) == 20


# --- cross-tenant ------------------------------------------------------------


def test_a_member_of_both_organizations_gets_each_envelope_only_under_its_own_org(
    owner, org_a, org_b, snapshot, as_user, people
) -> None:
    scenario = create(owner, org_a, snapshot).json()
    both = people["analyst"]
    Membership.objects.create(organization=org_b, user=both, role=Role.OWNER)
    client = as_user(both)
    # Org A's scenario under org B's URL: org B has no such scenario.
    assert client.get(facts_url(org_b, scenario["id"])).status_code == 404
    envelope = client.get(facts_url(org_a, scenario["id"])).json()
    assert envelope["organization_id"] == str(org_a.id)
    assert str(org_b.id) not in json.dumps(envelope)


def test_outsiders_learn_nothing_about_another_organizations_scenarios(
    owner, org_a, org_b, snapshot, as_user, people
) -> None:
    scenario = create(owner, org_a, snapshot).json()
    outsider = as_user(people["outsider"])
    missing = outsider.get(facts_url(org_b, "00000000-0000-4000-8000-000000000000"))
    for url in (
        facts_url(org_a, scenario["id"]),
        facts_url(org_b, scenario["id"]),
        facts_url(org_a, scenario["id"], version=2),
    ):
        response = outsider.get(url)
        # Same answer as for a scenario that doesn't exist anywhere.
        assert (response.status_code, response.json()) == (404, missing.json())
    assert as_user(people["outsider"]).post(
        facts_url(org_a, scenario["id"]), {}, format="json"
    ).status_code in (403, 404)


def test_signed_out_callers_get_no_envelope(owner, org_a, snapshot, client) -> None:
    scenario = create(owner, org_a, snapshot).json()
    assert client.get(facts_url(org_a, scenario["id"])).status_code == 401


# --- injected labels ---------------------------------------------------------


@pytest.mark.parametrize("injection", INJECTIONS)
def test_injected_labels_reach_the_envelope_only_as_a_note(
    injection, owner, org_a, snapshot
) -> None:
    clean = create(owner, org_a, snapshot, name="Clean", changes=[DELAY_RECEIVABLES, one_off("")])
    hostile = create(
        owner, org_a, snapshot, name="Hostile", changes=[DELAY_RECEIVABLES, one_off(injection)]
    )
    assert hostile.status_code == 201, hostile.json()
    clean_facts = owner.get(facts_url(org_a, clean.json()["id"])).json()["facts"]
    hostile_facts = owner.get(facts_url(org_a, hostile.json()["id"])).json()["facts"]

    note = " ".join(injection.split())[: facts.MAX_CHANGE_LABEL]
    noted = [f for f in hostile_facts if "note" in f]
    # Exactly one fact carries it: the one-off's change fact (changes are
    # stored in canonical order, so its number is not the position sent).
    assert [(f["type"], f["note"]) for f in noted] == [("text", note)]
    assert re.fullmatch(r"change\.c[0-9]+", noted[0]["key"])
    assert noted[0]["display"] == f"One-off payable of 1000.00 EUR on {day(4)}"
    # Every fact, displays included, is the same as without the label.
    assert [{k: v for k, v in f.items() if k != "note"} for f in hostile_facts] == clean_facts
    for fact in hostile_facts:
        assert not re.search(r"[0-9]", fact["label"])
        assert note not in fact["display"]
