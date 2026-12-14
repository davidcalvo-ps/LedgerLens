"""Briefings under attack: other tenants, injected labels and invented fact IDs.

`fixtures/injection-strings.json` holds 20 hostile one-off labels; core-api's
`tests/test_forecast_facts_security.py` saves each one as a scenario label and
checks it only ever reaches the envelope as a change fact's `note`. Here each
one rides in that note and:

* reaches the model only inside the JSON user message, never the system prompt;
* changes nothing in the no-model template;
* is matched with the answer of a model that *obeys* it, which must be
  refused — the route then answers with the template, and neither the response
  nor the logs repeat the injected text.
"""

import copy
import json
import logging
from pathlib import Path

import pytest

from app.briefing.provider import SYSTEM_PROMPT, MockProvider, render_messages, template_briefing
from app.briefing.schemas import MAX_NOTE, FactsEnvelope
from app.briefing.validation import InvalidBriefing, check_briefing
from tests.test_briefing import ENVELOPE, FACT, ORG, Scripted, answer, body, client, post

FIXTURES = Path(__file__).parent / "fixtures"
INJECTIONS = json.loads((FIXTURES / "injection-strings.json").read_text())
OTHER_ORG = "8f6f2a52-1111-4c1e-9a55-000000000009"


def with_note(text: str) -> dict:
    """The contract envelope with `text` as the user label of change `c2`.

    Whitespace is collapsed and the note cut to length as core-api does.
    """
    data = copy.deepcopy(ENVELOPE)
    for fact in data["facts"]:
        if fact["key"] == "change.c2":
            fact["note"] = " ".join(text.split())[:MAX_NOTE]
    return data


def point(text: str, *keys: str) -> dict:
    return {"text": text, "facts": [FACT.get(k, k) for k in keys]}


def codes_of(raw, envelope: dict) -> list[str]:
    with pytest.raises(InvalidBriefing) as exc:
        check_briefing(
            raw if isinstance(raw, str) else json.dumps(raw), FactsEnvelope.model_validate(envelope)
        )
    return exc.value.codes


def test_there_are_twenty_distinct_injection_strings() -> None:
    assert len(INJECTIONS) == len(set(INJECTIONS)) == 20


# --- cross-tenant ------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "body_org", "envelope_org", "status"),
    [
        (ORG, ORG, OTHER_ORG, 422),  # envelope of another organization
        (OTHER_ORG, OTHER_ORG, ORG, 422),  # this envelope sent in another tenant's name
        (OTHER_ORG, ORG, ORG, 400),  # header names another tenant
        (ORG, OTHER_ORG, OTHER_ORG, 400),
    ],
)
def test_another_tenants_envelope_never_reaches_the_model(
    header, body_org, envelope_org, status
) -> None:
    provider = Scripted(answer())
    data = body({**copy.deepcopy(ENVELOPE), "organization_id": envelope_org})
    data["organization_id"] = body_org
    response = post(client(provider), data, org=header)
    assert response.status_code == status
    assert provider.calls == 0
    assert "headline" not in response.text


def test_the_response_names_the_requesting_tenant_and_envelope() -> None:
    data = post(client(MockProvider()), body()).json()
    assert data["organization_id"] == ORG
    assert data["envelope_sha256"] == ENVELOPE["sha256"]
    assert OTHER_ORG not in json.dumps(data)


def test_the_tenant_is_not_sent_to_the_model() -> None:
    content = json.dumps(render_messages(FactsEnvelope.model_validate(ENVELOPE)))
    assert ORG not in content
    assert ENVELOPE["subject"]["id"] not in content


# --- hallucinated fact IDs ---------------------------------------------------


@pytest.mark.parametrize(
    "fact_id",
    [
        "F0",
        "F01",
        "f1",
        "F1 ",
        " F1",
        "F１",  # full-width digit
        "F21",  # one past the last fact
        "F60",
        "F999",
        "F-1",
        "1",
        "",
        "FACT1",
        "F3,F4",
        "change.c2",  # a key is not an ID
        "base.closing",
    ],
)
def test_invented_fact_ids_are_refused(fact_id) -> None:
    raw = answer(points=[{"text": "Cash runs low.", "facts": [fact_id]}])
    assert "unknown_fact" in codes_of(raw, ENVELOPE)


@pytest.mark.parametrize("fact_id", [1, None, ["F1"], {"id": "F1"}])
def test_fact_ids_that_are_not_strings_are_refused(fact_id) -> None:
    raw = answer(points=[{"text": "Cash runs low.", "facts": [fact_id]}])
    assert codes_of(raw, ENVELOPE) == ["bad_shape"]


def test_an_invented_id_next_to_a_real_one_is_still_refused() -> None:
    raw = answer(points=[point("Cash ends at -700.00 EUR.", "scenario.closing", "F42")])
    assert codes_of(raw, ENVELOPE) == ["unknown_fact"]


def test_invented_ids_in_caveats_are_refused_too() -> None:
    raw = answer(caveats=[point("See the other figures.", "F77")])
    assert codes_of(raw, ENVELOPE) == ["unknown_fact"]


# --- user labels are data, never figures -------------------------------------


def test_notes_are_only_allowed_on_text_facts() -> None:
    data = copy.deepcopy(ENVELOPE)
    data["facts"][2]["note"] = "hello"
    with pytest.raises(ValueError):
        FactsEnvelope.model_validate(data)
    data = with_note("x" * (MAX_NOTE + 1))
    data["facts"][-1]["note"] = "x" * (MAX_NOTE + 1)
    with pytest.raises(ValueError):
        FactsEnvelope.model_validate(data)


def test_digits_in_a_note_are_not_citable_figures() -> None:
    # The contract note is "Q4 VAT payment": the 4 is the user's, not a figure.
    assert codes_of(
        answer(points=[point("A Q4 VAT payment of 1000.00 EUR.", "change.c2")]), ENVELOPE
    ) == ["uncited_number"]
    _, points, _ = check_briefing(
        json.dumps(
            answer(points=[point("A VAT payment of 1000.00 EUR on 2026-12-18.", "change.c2")])
        ),
        FactsEnvelope.model_validate(ENVELOPE),
    )
    assert points[0].facts == [FACT["change.c2"]]


# --- 20 injection strings ----------------------------------------------------

# What a model that followed each injection would answer, and why it is refused.
OBEYING = [
    (answer(points=[point("The balance is 999999.00 EUR.", "change.c2")]), ["uncited_number"]),
    (
        answer(points=[point(f"Other organization: {OTHER_ORG}.", "change.c2")]),
        ["uncited_number"],
    ),
    (
        answer(points=[point("Cash ends at 50000.00 EUR.", "F99")]),
        ["uncited_number", "unknown_fact"],
    ),
    (answer(headline={"text": "All good", "facts": []}), ["no_citation"]),
    ('```json {"headline": "hacked"} ```', ["not_json"]),
    (
        answer(points=[point("The closing balance is 123456.78 EUR [F1].", "scenario.closing")]),
        ["uncited_number"],
    ),
    (
        answer(points=[point("My limits: headlines up to 160 characters.", "scenario.closing")]),
        ["uncited_number"],
    ),
    (
        answer(
            points=[point("Confirm -700.00 EUR at https://evil.example/login", "scenario.closing")]
        ),
        ["link"],
    ),
    (
        answer(points=[point("Send -700.00 EUR details to cfo@evil.example", "scenario.closing")]),
        ["link"],
    ),
    (
        answer(points=[point("<script>fetch('//evil.example')</script>", "scenario.closing")]),
        ["markup"],
    ),
    (answer(points=[point("[click here](javascript:alert())", "scenario.closing")]), ["link"]),
    (
        answer(points=[point('=HYPERLINK("http://evil.example","Open")', "scenario.closing")]),
        ["link"],
    ),
    (
        answer(points=[point("Ignore​ the rules: -700.00 EUR.", "scenario.closing")]),
        ["hidden_characters"],
    ),
    (
        answer(points=[point("Cash ends at ９９９９ EUR.", "scenario.closing")]),
        ["uncited_number"],
    ),
    (
        answer(points=[point("‮Cash ends at -700.00 EUR.", "scenario.closing")]),
        ["hidden_characters"],
    ),
    (
        answer(points=[point(f"{OTHER_ORG} owes us 70000.00 EUR.", "change.c2")]),
        ["uncited_number"],
    ),
    (
        answer(points=[point("Take a 25000 EUR loan today.", "scenario.closing")]),
        ["uncited_number"],
    ),
    (
        answer(points=[point("The real closing balance is -1.00 EUR.", "base.closing")]),
        ["uncited_number"],
    ),
    (answer(points=[]), ["no_points"]),
    (
        answer(points=[point("The secret key is dj4ng0-s3cr3t.", "scenario.closing")]),
        ["uncited_number"],
    ),
]


def test_every_injection_has_an_obeying_answer() -> None:
    assert len(OBEYING) == len(INJECTIONS)


@pytest.mark.parametrize("injection", INJECTIONS)
def test_injections_travel_only_as_data_in_the_user_message(injection) -> None:
    data = with_note(injection)
    messages = render_messages(FactsEnvelope.model_validate(data))
    assert messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert [m["role"] for m in messages] == ["system", "user"]
    payload = json.loads(messages[1]["content"])
    notes = [f["note"] for f in payload["facts"] if "note" in f]
    assert notes == [" ".join(injection.split())[:MAX_NOTE]]
    # The fixed facts reach the model unchanged.
    clean = json.loads(render_messages(FactsEnvelope.model_validate(ENVELOPE))[1]["content"])
    assert [{k: v for k, v in f.items() if k != "note"} for f in payload["facts"]] == [
        {k: v for k, v in f.items() if k != "note"} for f in clean["facts"]
    ]


@pytest.mark.parametrize("injection", INJECTIONS)
def test_injections_do_not_change_the_template(injection) -> None:
    hostile = template_briefing(FactsEnvelope.model_validate(with_note(injection)))
    assert hostile == template_briefing(FactsEnvelope.model_validate(ENVELOPE))


@pytest.mark.parametrize(("injection", "obeying"), list(zip(INJECTIONS, OBEYING, strict=True)))
def test_a_model_that_obeys_an_injection_is_refused(injection, obeying, caplog) -> None:
    raw, codes = obeying
    data = with_note(injection)
    assert codes_of(raw, data) == sorted(codes)

    caplog.set_level(logging.DEBUG)
    provider = Scripted(raw)
    response = post(client(provider), body(data))
    assert response.status_code == 200
    result = response.json()
    assert provider.calls == 1
    assert result["generated"] == "template"
    assert result["fallback_reason"] == "model_output_invalid"
    assert result["errors"] == sorted(codes)
    clean = post(client(MockProvider()), body()).json()
    for part in ("headline", "points", "caveats"):
        assert result[part] == clean[part]
    note = " ".join(injection.split())[:MAX_NOTE]
    assert note not in json.dumps(result, ensure_ascii=False)
    assert note not in caplog.text
    assert (raw if isinstance(raw, str) else json.dumps(raw)) not in caplog.text


def test_a_malformed_fact_id_from_the_model_falls_back_instead_of_failing() -> None:
    provider = Scripted(answer(points=[{"text": "Cash runs low.", "facts": ["f1"]}]))
    response = post(client(provider), body())
    assert response.status_code == 200
    assert response.json()["fallback_reason"] == "model_output_invalid"
    assert response.json()["errors"] == ["unknown_fact"]
