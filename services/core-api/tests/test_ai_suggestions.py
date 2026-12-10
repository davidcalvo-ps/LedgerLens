"""AI category suggestions: adapter, pending storage and the review gate."""

import io
import json
import urllib.error
from datetime import date

import pytest

from modules.ai import client
from modules.ai.models import CategorizationRun, CategorySuggestion, RunStatus
from modules.ledger.models import BankAccount, Category, Transaction
from modules.ledger.services import post_transaction

pytestmark = pytest.mark.django_db


@pytest.fixture
def ledger(org_a, org_b):
    account = BankAccount.objects.create(organization=org_a, display_name="Main", currency="EUR")
    cats = {
        "sales": Category.objects.create(organization=org_a, name="Sales", kind="income"),
        "rent": Category.objects.create(organization=org_a, name="Office rent", kind="expense"),
        "software": Category.objects.create(
            organization=org_a, name="Software subscriptions", kind="expense"
        ),
        "old": Category.objects.create(
            organization=org_a, name="Old stuff", kind="expense", is_archived=True
        ),
        "foreign": Category.objects.create(organization=org_b, name="Rent", kind="expense"),
    }

    def txn(description, amount, day=1, **extra):
        return Transaction.objects.create(
            organization=org_a,
            bank_account=account,
            posted_on=date(2026, 11, day),
            description=description,
            amount_minor=amount,
            currency="EUR",
            **extra,
        )

    txns = {
        "sale": txn("Customer invoice INV-00012 paid", 120000, 1),
        "rent": txn("Monthly rent office", -90000, 2),
        "misc": txn("Card 4111 1111 1111 1111", -999, 3),
        "done": txn("Already sorted", -500, 4, category=cats["software"]),
    }
    return {"account": account, "cats": cats, "txns": txns}


class FakeAi:
    """Stands in for the AI API: records payloads, answers via `answer(payload)`."""

    def __init__(self, answer=None) -> None:
        self.calls = []
        self.answer = answer or self.mock_answer

    @staticmethod
    def mock_answer(payload: dict) -> dict:
        names = {c["id"]: c["name"].lower() for c in payload["categories"]}
        suggestions = []
        for t in payload["transactions"]:
            pick = next(
                (
                    cid
                    for cid, name in names.items()
                    if name.split()[-1] in t["description"].lower()
                ),
                None,
            )
            if "invoice" in t["description"].lower():
                pick = next(cid for cid, name in names.items() if name == "sales")
            suggestions.append(
                {
                    "transaction_id": t["id"],
                    "category_id": pick,
                    "confidence": 0.8 if pick else 0.0,
                    "rationale": "matched words" if pick else "no match",
                    "low_confidence": False,
                }
            )
        return {
            "organization_id": payload["organization_id"],
            "model": "fake",
            "prompt_version": payload["prompt_version"],
            "suggestions": suggestions,
        }

    def __call__(self, payload: dict, organization_id: str) -> dict:
        self.calls.append((payload, organization_id))
        result = self.answer(payload)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def fake_ai():
    fake = FakeAi()
    client.use_transport(fake)
    yield fake
    client.use_transport(None)


def runs_url(org) -> str:
    return f"/api/v1/orgs/{org.id}/categorization-runs"


def suggestions_url(org, suggestion_id=None, suffix="") -> str:
    base = f"/api/v1/orgs/{org.id}/category-suggestions"
    return f"{base}/{suggestion_id}{suffix}" if suggestion_id else base


def run(as_user, people, org, **body):
    return as_user(people["accountant"]).post(runs_url(org), body, format="json")


# --- requesting suggestions --------------------------------------------------


def test_run_stores_pending_suggestions_and_changes_no_transaction(
    as_user, people, org_a, ledger, fake_ai
) -> None:
    response = run(as_user, people, org_a)

    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "completed"
    assert data["transaction_count"] == 3
    assert data["suggested_count"] == 2
    by_txn = {s["transaction"]["id"]: s for s in data["suggestions"]}
    txns, cats = ledger["txns"], ledger["cats"]
    assert by_txn[str(txns["sale"].id)]["suggested_category"]["id"] == str(cats["sales"].id)
    assert by_txn[str(txns["rent"].id)]["suggested_category"]["id"] == str(cats["rent"].id)
    assert by_txn[str(txns["misc"].id)]["suggested_category"] is None
    assert all(s["status"] == "pending" and s["generated"] for s in data["suggestions"])
    assert by_txn[str(txns["sale"].id)]["confidence"] == "0.800"
    assert Transaction.objects.filter(organization=org_a, category__isnull=False).count() == 1


def test_payload_holds_only_this_tenants_open_items_and_active_categories(
    as_user, people, org_a, ledger, fake_ai
) -> None:
    run(as_user, people, org_a)

    payload, organization_id = fake_ai.calls[0]
    assert organization_id == str(org_a.id) == payload["organization_id"]
    assert {c["name"] for c in payload["categories"]} == {
        "Sales",
        "Office rent",
        "Software subscriptions",
    }
    assert [t["description"] for t in payload["transactions"]] == [
        "Customer invoice INV-00012 paid",
        "Monthly rent office",
        "Card 4111 1111 1111 1111",
    ]
    assert [t["direction"] for t in payload["transactions"]] == ["in", "out", "out"]
    assert all(t["amount_minor"] > 0 for t in payload["transactions"])
    assert set(payload["transactions"][0]) == {
        "id",
        "description",
        "direction",
        "amount_minor",
        "currency",
    }


def test_second_run_skips_transactions_awaiting_review(
    as_user, people, org_a, ledger, fake_ai
) -> None:
    run(as_user, people, org_a)

    response = run(as_user, people, org_a)

    assert response.status_code == 409
    assert response.json()["code"] == "nothing_to_categorize"
    assert len(fake_ai.calls) == 1


def test_run_for_chosen_transactions_refuses_ineligible_ones(
    as_user, people, org_a, org_b, ledger, fake_ai
) -> None:
    txns = ledger["txns"]
    foreign = Transaction.objects.create(
        organization=org_b,
        bank_account=BankAccount.objects.create(
            organization=org_b, display_name="B", currency="EUR"
        ),
        posted_on=date(2026, 11, 1),
        description="Other tenant",
        amount_minor=-100,
        currency="EUR",
    )

    response = run(
        as_user,
        people,
        org_a,
        transaction_ids=[str(txns["rent"].id), str(txns["done"].id), str(foreign.id)],
    )

    assert response.status_code == 422
    assert response.json()["code"] == "transactions_not_eligible"
    assert set(response.json()["details"]["transaction_ids"]) == {
        str(txns["done"].id),
        str(foreign.id),
    }
    assert fake_ai.calls == []

    ok = run(as_user, people, org_a, transaction_ids=[str(txns["rent"].id)])
    assert ok.status_code == 201
    assert len(ok.json()["suggestions"]) == 1


def test_posted_transactions_are_not_sent(as_user, people, org_a, ledger, fake_ai) -> None:
    rent = ledger["txns"]["rent"]
    rent.category = ledger["cats"]["rent"]
    rent.save()
    post_transaction(rent)

    run(as_user, people, org_a)

    sent = {t["id"] for t in fake_ai.calls[0][0]["transactions"]}
    assert str(rent.id) not in sent


def test_run_without_categories_is_refused(as_user, people, org_a, fake_ai) -> None:
    account = BankAccount.objects.create(organization=org_a, display_name="M", currency="EUR")
    Transaction.objects.create(
        organization=org_a,
        bank_account=account,
        posted_on=date(2026, 11, 1),
        description="x",
        amount_minor=-1,
        currency="EUR",
    )

    response = run(as_user, people, org_a)

    assert response.status_code == 409
    assert response.json()["code"] == "no_categories"


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (client.AiCallFailed("model_unavailable"), 503, "model_unavailable"),
        (client.AiCallFailed("model_output_invalid", ["bad_shape"]), 502, "model_output_invalid"),
        (
            lambda p: {**FakeAi.mock_answer(p), "organization_id": "someone-else"},
            502,
            "tenant_mismatch",
        ),
        (
            lambda p: {
                **FakeAi.mock_answer(p),
                "suggestions": [
                    {**s, "category_id": "00000000-0000-0000-0000-000000000000"}
                    for s in FakeAi.mock_answer(p)["suggestions"]
                ],
            },
            502,
            "model_output_invalid",
        ),
        (
            lambda p: {
                **FakeAi.mock_answer(p),
                "suggestions": FakeAi.mock_answer(p)["suggestions"][:1],
            },
            502,
            "model_output_invalid",
        ),
        (
            lambda p: {
                **FakeAi.mock_answer(p),
                "suggestions": [
                    {**s, "confidence": 7} for s in FakeAi.mock_answer(p)["suggestions"]
                ],
            },
            502,
            "model_output_invalid",
        ),
    ],
)
def test_failed_calls_store_a_failed_run_and_no_suggestions(
    as_user, people, org_a, ledger, answer, status, code
) -> None:
    client.use_transport(FakeAi(answer if callable(answer) else (lambda p: answer)))
    try:
        response = run(as_user, people, org_a)
    finally:
        client.use_transport(None)

    assert response.status_code == status
    assert response.json()["code"] == code
    failed = CategorizationRun.objects.get(organization=org_a)
    assert failed.status == RunStatus.FAILED
    assert failed.error_code == code
    assert response.json()["details"]["run_id"] == str(failed.id)
    assert CategorySuggestion.objects.count() == 0


def test_category_from_another_tenant_is_refused(as_user, people, org_a, ledger) -> None:
    foreign = ledger["cats"]["foreign"]
    rigged = FakeAi(
        lambda p: {
            **FakeAi.mock_answer(p),
            "suggestions": [
                {**s, "category_id": str(foreign.id)} for s in FakeAi.mock_answer(p)["suggestions"]
            ],
        }
    )
    client.use_transport(rigged)
    try:
        response = run(as_user, people, org_a)
    finally:
        client.use_transport(None)

    assert response.status_code == 502
    assert CategorySuggestion.objects.count() == 0


# --- HTTP adapter ------------------------------------------------------------


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_http_transport_sends_token_and_tenant_header(monkeypatch, settings) -> None:
    settings.AI_API_URL = "http://ai.internal:8100/"
    settings.AI_API_INTERNAL_TOKEN = "secret-token"
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["timeout"] = timeout
        seen["body"] = json.loads(request.data)
        return FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(client.urllib.request, "urlopen", fake_urlopen)

    assert client.http_transport({"organization_id": "org-1"}, "org-1") == {"ok": True}
    assert seen["url"] == "http://ai.internal:8100/v1/categorizations"
    assert seen["headers"]["Authorization"] == "Bearer secret-token"
    assert seen["headers"]["X-ledgerlens-organization"] == "org-1"
    assert seen["timeout"] == settings.AI_API_TIMEOUT_SECONDS


def test_http_transport_without_token_is_not_configured(settings) -> None:
    settings.AI_API_INTERNAL_TOKEN = ""

    with pytest.raises(client.AiCallFailed) as caught:
        client.http_transport({}, "org-1")

    assert caught.value.code == "not_configured"


def test_http_transport_maps_error_bodies_and_outages(monkeypatch, settings) -> None:
    settings.AI_API_INTERNAL_TOKEN = "secret-token"

    def refused(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            502,
            "Bad Gateway",
            {},
            io.BytesIO(b'{"code": "model_output_invalid", "errors": ["unknown_category"]}'),
        )

    monkeypatch.setattr(client.urllib.request, "urlopen", refused)
    with pytest.raises(client.AiCallFailed) as caught:
        client.http_transport({}, "org-1")
    assert (caught.value.code, caught.value.errors) == (
        "model_output_invalid",
        ["unknown_category"],
    )

    def down(request, timeout):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(client.urllib.request, "urlopen", down)
    with pytest.raises(client.AiCallFailed) as caught:
        client.http_transport({}, "org-1")
    assert caught.value.code == "model_unavailable"

    monkeypatch.setattr(
        client.urllib.request, "urlopen", lambda r, timeout: FakeResponse(b"<html>")
    )
    with pytest.raises(client.AiCallFailed) as caught:
        client.http_transport({}, "org-1")
    assert caught.value.code == "model_output_invalid"


# --- review gate -------------------------------------------------------------


@pytest.fixture
def pending(as_user, people, org_a, ledger, fake_ai):
    data = run(as_user, people, org_a).json()
    txns = ledger["txns"]
    return {
        name: next(
            s["id"] for s in data["suggestions"] if s["transaction"]["id"] == str(txns[name].id)
        )
        for name in ("sale", "rent", "misc")
    }


def decide(as_user, user, org, suggestion_id, **body):
    return as_user(user).post(suggestions_url(org, suggestion_id, "/decision"), body, format="json")


def test_approve_applies_the_suggested_category_once(
    as_user, people, org_a, ledger, pending
) -> None:
    response = decide(as_user, people["owner"], org_a, pending["rent"], decision="approve")

    assert response.status_code == 200
    assert response.json()["status"] == "approved"
    assert response.json()["applied_category"]["id"] == str(ledger["cats"]["rent"].id)
    ledger["txns"]["rent"].refresh_from_db()
    assert ledger["txns"]["rent"].category == ledger["cats"]["rent"]
    assert ledger["txns"]["rent"].journal_entry is None  # posting stays a separate step

    again = decide(as_user, people["owner"], org_a, pending["rent"], decision="reject")
    assert again.status_code == 409
    assert again.json()["code"] == "suggestion_not_pending"


def test_reviewer_can_choose_another_category(as_user, people, org_a, ledger, pending) -> None:
    software = ledger["cats"]["software"]

    response = decide(
        as_user,
        people["accountant"],
        org_a,
        pending["misc"],
        decision="approve",
        category_id=str(software.id),
        note="Card subscription",
    )

    assert response.status_code == 200
    assert response.json()["suggested_category"] is None
    assert response.json()["applied_category"]["id"] == str(software.id)
    assert response.json()["decision_note"] == "Card subscription"


@pytest.mark.parametrize(
    ("name", "category", "code"),
    [
        ("misc", None, "category_required"),
        ("misc", "old", "invalid_category"),
        ("misc", "foreign", "invalid_category"),
        ("sale", "rent", "kind_mismatch"),
    ],
)
def test_approval_refusals_change_nothing(
    as_user, people, org_a, ledger, pending, name, category, code
) -> None:
    body = {"decision": "approve"}
    if category:
        body["category_id"] = str(ledger["cats"][category].id)

    response = decide(as_user, people["owner"], org_a, pending[name], **body)

    assert response.status_code == 422
    assert response.json()["code"] == code
    ledger["txns"][name].refresh_from_db()
    assert ledger["txns"][name].category is None
    assert CategorySuggestion.objects.get(pk=pending[name]).status == "pending"


def test_approval_after_manual_categorization_is_refused(
    as_user, people, org_a, ledger, pending
) -> None:
    rent = ledger["txns"]["rent"]
    rent.category = ledger["cats"]["software"]
    rent.save()

    response = decide(as_user, people["owner"], org_a, pending["rent"], decision="approve")

    assert response.status_code == 409
    assert response.json()["code"] == "transaction_changed"
    rent.refresh_from_db()
    assert rent.category == ledger["cats"]["software"]


def test_reject_leaves_the_transaction_alone(as_user, people, org_a, ledger, pending) -> None:
    response = decide(
        as_user, people["owner"], org_a, pending["sale"], decision="reject", note="Owner loan"
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    ledger["txns"]["sale"].refresh_from_db()
    assert ledger["txns"]["sale"].category is None


def test_rejected_transaction_can_be_suggested_again(
    as_user, people, org_a, ledger, pending, fake_ai
) -> None:
    decide(as_user, people["owner"], org_a, pending["sale"], decision="reject")

    response = run(as_user, people, org_a)

    assert response.status_code == 201
    assert [s["transaction"]["id"] for s in response.json()["suggestions"]] == [
        str(ledger["txns"]["sale"].id)
    ]


def test_list_filters_by_status(as_user, people, org_a, pending) -> None:
    decide(as_user, people["owner"], org_a, pending["rent"], decision="approve")
    client_ = as_user(people["analyst"])

    pending_rows = client_.get(suggestions_url(org_a) + "?status=pending").json()
    approved_rows = client_.get(suggestions_url(org_a) + "?status=approved").json()

    assert pending_rows["count"] == 2
    assert [r["transaction"]["description"] for r in pending_rows["results"]] == [
        "Customer invoice INV-00012 paid",
        "Card 4111 1111 1111 1111",
    ]
    assert approved_rows["count"] == 1
    assert client_.get(suggestions_url(org_a) + "?status=maybe").status_code == 400


def test_other_tenant_cannot_see_or_decide(as_user, people, org_a, org_b, pending) -> None:
    outsider = as_user(people["outsider"])

    assert outsider.get(suggestions_url(org_a, pending["rent"])).status_code == 404
    assert outsider.get(suggestions_url(org_b, pending["rent"])).status_code == 404
    response = outsider.post(
        suggestions_url(org_b, pending["rent"], "/decision"), {"decision": "approve"}, format="json"
    )
    assert response.status_code == 404
    assert CategorySuggestion.objects.get(pk=pending["rent"]).status == "pending"


@pytest.mark.parametrize(
    ("role", "expected"), [("owner", 200), ("accountant", 200), ("analyst", 403)]
)
def test_only_bookkeepers_decide(as_user, people, org_a, pending, role, expected) -> None:
    response = decide(as_user, people[role], org_a, pending["rent"], decision="reject")

    assert response.status_code == expected


def test_analysts_cannot_request_runs(as_user, people, org_a, ledger, fake_ai) -> None:
    response = as_user(people["analyst"]).post(runs_url(org_a), {}, format="json")

    assert response.status_code == 403
    assert fake_ai.calls == []
