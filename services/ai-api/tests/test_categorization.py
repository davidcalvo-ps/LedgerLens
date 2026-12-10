import json

import pytest
from fastapi.testclient import TestClient

from app.categorization.policy import build_safe_prompt, clean_text
from app.categorization.provider import (
    SYSTEM_PROMPT,
    MockProvider,
    ProviderUnavailable,
    render_messages,
)
from app.categorization.schemas import CategorizationRequest
from app.categorization.validation import InvalidModelOutput, parse_model_output
from app.config import Settings
from app.main import create_app

TOKEN = "test-internal-token"
ORG = "8f6f2a52-1111-4c1e-9a55-000000000001"

CATEGORIES = [
    {"id": "cat-sales", "name": "Sales", "kind": "income"},
    {"id": "cat-rent", "name": "Office rent", "kind": "expense"},
    {"id": "cat-software", "name": "Software subscriptions", "kind": "expense"},
    {"id": "cat-transfer", "name": "Internal transfer", "kind": "transfer"},
]
TRANSACTIONS = [
    {
        "id": "txn-1",
        "description": "Customer invoice INV-00012 paid",
        "direction": "in",
        "amount_minor": 120000,
        "currency": "EUR",
    },
    {
        "id": "txn-2",
        "description": "Monthly rent December",
        "direction": "out",
        "amount_minor": 90000,
        "currency": "EUR",
    },
    {
        "id": "txn-3",
        "description": "AWS EMEA",
        "direction": "out",
        "amount_minor": 4312,
        "currency": "EUR",
    },
    {
        "id": "txn-4",
        "description": "Card 4111 1111 1111 1111 misc",
        "direction": "out",
        "amount_minor": 999,
        "currency": "EUR",
    },
]


def body(**overrides: object) -> dict:
    data = {"organization_id": ORG, "categories": CATEGORIES, "transactions": TRANSACTIONS}
    data.update(overrides)
    return data


class Scripted:
    name = "scripted"

    def __init__(self, answer: str | Exception) -> None:
        self.answer = answer
        self.prompts = []

    def complete(self, prompt) -> str:
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def client(provider=None, **overrides: object) -> TestClient:
    values = {
        "version": "0.1.0",
        "environment": "local",
        "docs_enabled": True,
        "internal_token": TOKEN,
    }
    values.update(overrides)
    return TestClient(create_app(Settings(**values), provider=provider))


def post(c: TestClient, data: dict, *, token: str = TOKEN, org: str = ORG):
    return c.post(
        "/v1/categorizations",
        json=data,
        headers={"Authorization": f"Bearer {token}", "X-LedgerLens-Organization": org},
    )


# --- safe input policy -------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Card 4111 1111 1111 1111 misc", "Card [number] misc"),
        ("Refund to anna.k@example.com", "Refund to [email]"),
        ("SEPA DE89 3704 0044 0532 0130 00 rent", "SEPA [iban] rent"),
        ("Call +34 600-123-456 now", "Call +[number] now"),
        ("Store 0423 coffee", "Store 0423 coffee"),
        ("Tab\there​ and\x00 nul", "Tab here and nul"),
        ("ＡＷＳ　ｆｕｌｌｗｉｄｔｈ", "AWS fullwidth"),
    ],
)
def test_clean_text_masks_identifiers_and_drops_invisible_characters(raw, expected) -> None:
    assert clean_text(raw, 120) == expected


def test_clean_text_truncates_after_masking() -> None:
    assert clean_text("x" * 300, 120) == "x" * 120


def test_safe_prompt_carries_only_allowed_fields() -> None:
    prompt = build_safe_prompt(CategorizationRequest.model_validate(body()))
    sent = json.loads(render_messages(prompt)[1]["content"])

    assert set(sent) == {"prompt_version", "categories", "transactions"}
    assert set(sent["transactions"][0]) == {
        "id",
        "description",
        "direction",
        "amount_minor",
        "currency",
    }
    assert "4111" not in render_messages(prompt)[1]["content"]
    assert ORG not in json.dumps(render_messages(prompt))


def test_descriptions_never_reach_the_system_prompt() -> None:
    prompt = build_safe_prompt(CategorizationRequest.model_validate(body()))

    assert render_messages(prompt)[0] == {"role": "system", "content": SYSTEM_PROMPT}


# --- mock provider -----------------------------------------------------------


def test_mock_provider_is_deterministic_and_kind_aware() -> None:
    prompt = build_safe_prompt(CategorizationRequest.model_validate(body()))
    first = MockProvider().complete(prompt)

    assert first == MockProvider().complete(prompt)
    picks = {s["transaction_id"]: s["category_id"] for s in json.loads(first)["suggestions"]}
    assert picks == {
        "txn-1": "cat-sales",
        "txn-2": "cat-rent",
        "txn-3": "cat-software",
        "txn-4": None,
    }


# --- output validation -------------------------------------------------------


def request_model() -> CategorizationRequest:
    return CategorizationRequest.model_validate(body(transactions=TRANSACTIONS[:2]))


def answer(*items: dict) -> str:
    return json.dumps({"suggestions": list(items)})


def item(txn: str, cat: str | None, confidence: float = 0.9, **extra: object) -> dict:
    return {
        "transaction_id": txn,
        "category_id": cat,
        "confidence": confidence,
        "rationale": "because",
        **extra,
    }


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("not json", "not_json"),
        ("```json\n{}\n```", "not_json"),
        (json.dumps([]), "bad_shape"),
        (answer(item("txn-1", "cat-sales", note="x"), item("txn-2", "cat-rent")), "bad_shape"),
        (answer(item("txn-1", "cat-sales", confidence="0.9"), item("txn-2", None)), "bad_shape"),
        (answer(item("txn-1", "cat-sales")), "missing_transaction"),
        (
            answer(item("txn-1", "cat-sales"), item("txn-1", "cat-sales"), item("txn-2", None)),
            "duplicate_transaction",
        ),
        (
            answer(item("txn-1", "cat-sales"), item("txn-2", None), item("txn-9", None)),
            "unknown_transaction",
        ),
        (answer(item("txn-1", "cat-new"), item("txn-2", None)), "unknown_category"),
        (answer(item("txn-1", "cat-rent"), item("txn-2", None)), "kind_mismatch"),
        (answer(item("txn-1", "cat-sales", 1.5), item("txn-2", None)), "bad_confidence"),
    ],
)
def test_invalid_output_is_refused(raw, code) -> None:
    with pytest.raises(InvalidModelOutput) as caught:
        parse_model_output(raw, request_model(), min_confidence=0.6)

    assert code in caught.value.codes


def test_low_confidence_pick_becomes_no_suggestion() -> None:
    raw = answer(item("txn-2", "cat-rent", 0.59), item("txn-1", "cat-sales", 0.6))

    result = parse_model_output(raw, request_model(), min_confidence=0.6)

    assert [(s.transaction_id, s.category_id, s.low_confidence) for s in result] == [
        ("txn-1", "cat-sales", False),
        ("txn-2", None, True),
    ]


def test_rationale_is_cleaned() -> None:
    raw = answer(
        item("txn-1", "cat-sales", rationale="Paid by bob@example.com " + "y" * 400),
        item("txn-2", None, 0),
    )

    result = parse_model_output(raw, request_model(), min_confidence=0.6)

    assert result[0].rationale.startswith("Paid by [email] ")
    assert len(result[0].rationale) == 240


# --- router ------------------------------------------------------------------


def test_router_returns_suggestions_in_request_order() -> None:
    response = post(client(), body())

    assert response.status_code == 200
    data = response.json()
    assert data["organization_id"] == ORG
    assert data["model"] == "mock-keyword-v1"
    assert data["prompt_version"] == "categorize.v1"
    assert [s["transaction_id"] for s in data["suggestions"]] == [
        "txn-1",
        "txn-2",
        "txn-3",
        "txn-4",
    ]


@pytest.mark.parametrize("token", ["", "wrong", TOKEN + "x"])
def test_router_requires_the_internal_token(token) -> None:
    provider = Scripted("{}")
    response = post(client(provider), body(), token=token)

    assert response.status_code == 401
    assert response.json() == {"code": "unauthorized"}
    assert provider.prompts == []


def test_router_without_configured_token_is_unavailable() -> None:
    response = post(client(internal_token=""), body(), token="")

    assert response.status_code == 503
    assert response.json() == {"code": "not_configured"}


def test_router_refuses_a_tenant_header_that_differs_from_the_body() -> None:
    provider = Scripted("{}")
    response = post(client(provider), body(), org="someone-else")

    assert response.status_code == 400
    assert response.json() == {"code": "tenant_mismatch"}
    assert provider.prompts == []


def test_router_maps_provider_outage_to_503() -> None:
    response = post(client(Scripted(ProviderUnavailable("down"))), body())

    assert response.status_code == 503
    assert response.json() == {"code": "model_unavailable"}


def test_router_maps_refused_output_to_502_without_echoing_it() -> None:
    response = post(client(Scripted('{"suggestions": [], "leak": "Card 4111"}')), body())

    assert response.status_code == 502
    assert response.json() == {"code": "model_output_invalid", "errors": ["bad_shape"]}


def test_provider_off_answers_503() -> None:
    response = post(client(ai_provider="off"), body())

    assert response.status_code == 503


@pytest.mark.parametrize(
    "change",
    [
        {"transactions": []},
        {"categories": []},
        {"transactions": TRANSACTIONS[:1] * 2},
        {"transactions": [{**TRANSACTIONS[0], "account_name": "Main"}]},
        {"transactions": [{**TRANSACTIONS[0], "amount_minor": 0}]},
        {"transactions": [{**TRANSACTIONS[0], "id": "txn 1"}]},
        {"transactions": [dict(TRANSACTIONS[0], id=f"t{i}") for i in range(51)]},
    ],
)
def test_router_refuses_requests_outside_the_schema(change) -> None:
    assert post(client(), body(**change)).status_code == 422
