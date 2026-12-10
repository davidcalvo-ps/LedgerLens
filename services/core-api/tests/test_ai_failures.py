"""AI suggestions when things go wrong: outages, broken answers, answers that
claim another tenant's data, and unsure picks.

Every failure must leave the ledger exactly as it was, store a failed run with
codes only, and keep manual categorization working.
"""

import io
import json
import logging
import urllib.error
from datetime import date

import pytest

from modules.ai import client
from modules.ai.models import CategorizationRun, CategorySuggestion, RunStatus
from modules.ledger.models import BankAccount, Category, Transaction
from tests.test_ai_suggestions import FakeAi, decide, run, suggestions_url

pytestmark = pytest.mark.django_db

SECRET_DESCRIPTION = "Payment to jane.doe@example.com ref 99887766"


@pytest.fixture
def books(org_a, org_b):
    account = BankAccount.objects.create(organization=org_a, display_name="Main", currency="EUR")
    other_account = BankAccount.objects.create(
        organization=org_b, display_name="B main", currency="EUR"
    )
    cats = {
        "sales": Category.objects.create(organization=org_a, name="Sales", kind="income"),
        "rent": Category.objects.create(organization=org_a, name="Office rent", kind="expense"),
        "b_rent": Category.objects.create(organization=org_b, name="Rent", kind="expense"),
    }

    def txn(org, bank, description, amount, day):
        return Transaction.objects.create(
            organization=org,
            bank_account=bank,
            posted_on=date(2026, 11, day),
            description=description,
            amount_minor=amount,
            currency="EUR",
        )

    txns = {
        "sale": txn(org_a, account, "Customer invoice paid", 50000, 1),
        "rent": txn(org_a, account, SECRET_DESCRIPTION, -90000, 2),
        "b_rent": txn(org_b, other_account, "Monthly rent", -70000, 3),
    }
    return {"cats": cats, "txns": txns}


def snapshot(org) -> list[tuple]:
    return sorted(
        Transaction.objects.filter(organization=org).values_list(
            "id", "category_id", "journal_entry_id", "description", "amount_minor"
        )
    )


def answer_for(payload, **per_item):
    """A well-formed answer that picks rent for money out and sales for money in."""
    by_kind = {c["kind"]: c["id"] for c in payload["categories"]}
    return {
        "organization_id": payload["organization_id"],
        "model": "fake",
        "prompt_version": payload["prompt_version"],
        "suggestions": [
            {
                "transaction_id": t["id"],
                "category_id": by_kind["income" if t["direction"] == "in" else "expense"],
                "confidence": 0.9,
                "rationale": "fits",
                "low_confidence": False,
                **per_item,
            }
            for t in payload["transactions"]
        ],
    }


def with_answer(answer):
    client.use_transport(FakeAi(answer))


@pytest.fixture(autouse=True)
def restore_transport():
    yield
    client.use_transport(None)


def assert_failed_cleanly(response, org, before, status, code):
    assert response.status_code == status, response.json()
    body = response.json()
    assert body["code"] == code
    assert "by hand" in body["detail"]
    failed = CategorizationRun.objects.get(pk=body["details"]["run_id"])
    assert failed.status == RunStatus.FAILED
    assert failed.error_code == code
    assert failed.suggested_count == 0
    assert CategorySuggestion.objects.filter(organization=org).count() == 0
    assert snapshot(org) == before
    return body


# --- outages -----------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("connection refused"),
        TimeoutError("timed out"),
        ConnectionResetError("reset by peer"),
    ],
)
def test_unreachable_ai_api_is_a_503_and_changes_nothing(
    monkeypatch, settings, as_user, people, org_a, books, error
) -> None:
    settings.AI_API_INTERNAL_TOKEN = "secret-token"

    def down(request, timeout):
        raise error

    monkeypatch.setattr(client.urllib.request, "urlopen", down)
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before, 503, "model_unavailable")


@pytest.mark.parametrize(
    ("status", "body", "code", "errors"),
    [
        (503, b'{"code": "model_unavailable"}', "model_unavailable", []),
        (503, b'{"code": "not_configured"}', "not_configured", []),
        (401, b'{"code": "unauthorized"}', "not_configured", []),
        (500, b"Internal Server Error", "model_unavailable", []),
        (502, b"<html>bad gateway</html>", "model_unavailable", []),
        (418, b'{"code": "transaction_changed"}', "model_unavailable", []),
        (502, b'{"code": ["model_output_invalid"]}', "model_unavailable", []),
        (
            502,
            b'{"code": "model_output_invalid", "errors": ["unknown_category", "<b>x</b>", 7]}',
            "model_output_invalid",
            ["unknown_category"],
        ),
        (502, b'{"code": "model_output_invalid", "errors": "bad"}', "model_output_invalid", []),
    ],
)
def test_upstream_error_bodies_map_to_known_codes_only(
    monkeypatch, settings, status, body, code, errors
) -> None:
    settings.AI_API_INTERNAL_TOKEN = "secret-token"

    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, status, "x", {}, io.BytesIO(body))

    monkeypatch.setattr(client.urllib.request, "urlopen", refused)

    with pytest.raises(client.AiCallFailed) as caught:
        client.http_transport({}, "org-1")

    assert (caught.value.code, caught.value.errors) == (code, errors)


def test_wrong_token_reads_as_a_configuration_problem(
    monkeypatch, settings, as_user, people, org_a, books
) -> None:
    settings.AI_API_INTERNAL_TOKEN = "stale-token"

    def refused(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"code": "unauthorized"}')
        )

    monkeypatch.setattr(client.urllib.request, "urlopen", refused)
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before, 503, "not_configured")


def test_failures_never_log_transaction_text(
    monkeypatch, settings, caplog, as_user, people, org_a, books
) -> None:
    settings.AI_API_INTERNAL_TOKEN = "secret-token"
    echo = json.dumps({"code": "model_output_invalid", "echo": SECRET_DESCRIPTION}).encode()

    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 502, "x", {}, io.BytesIO(echo))

    monkeypatch.setattr(client.urllib.request, "urlopen", refused)

    with caplog.at_level(logging.DEBUG):
        response = run(as_user, people, org_a)

    assert response.status_code == 502
    assert "jane.doe" not in caplog.text
    assert "99887766" not in caplog.text
    assert "secret-token" not in caplog.text
    assert "jane.doe" not in json.dumps(response.json())


# --- invalid answers ---------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [b"", b"not json", b"{", b"[1, 2]", b'"text"', b"null", b'{"suggestions": "all"}'],
)
def test_invalid_json_answers_are_refused(
    monkeypatch, settings, as_user, people, org_a, books, raw
) -> None:
    settings.AI_API_INTERNAL_TOKEN = "secret-token"

    class Body(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(client.urllib.request, "urlopen", lambda request, timeout: Body(raw))
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before, 502, "model_output_invalid")


def test_oversized_answers_are_refused(monkeypatch, settings) -> None:
    settings.AI_API_INTERNAL_TOKEN = "secret-token"

    class Big(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        client.urllib.request,
        "urlopen",
        lambda request, timeout: Big(b" " * (client.MAX_RESPONSE_BYTES + 1)),
    )

    with pytest.raises(client.AiCallFailed) as caught:
        client.http_transport({}, "org-1")

    assert (caught.value.code, caught.value.errors) == ("model_output_invalid", ["too_large"])


@pytest.mark.parametrize(
    "change",
    [
        {"confidence": float("nan")},
        {"confidence": float("inf")},
        {"confidence": -0.1},
        {"confidence": True},
        {"confidence": "0.9"},
        {"rationale": ["fits"]},
        {"low_confidence": "false"},
        {"low_confidence": 0},
    ],
)
def test_wrongly_typed_items_are_refused(as_user, people, org_a, books, change) -> None:
    with_answer(lambda p: answer_for(p, **change))
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before, 502, "model_output_invalid")


def test_answer_for_another_prompt_version_is_refused(as_user, people, org_a, books) -> None:
    with_answer(lambda p: {**answer_for(p), "prompt_version": "categorize.v0"})
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    body = assert_failed_cleanly(response, org_a, before, 502, "model_output_invalid")
    assert body["details"]["errors"] == ["prompt_version"]


def test_repeated_transaction_is_refused(as_user, people, org_a, books) -> None:
    def repeated(payload):
        answer = answer_for(payload)
        answer["suggestions"].append(dict(answer["suggestions"][0]))
        return answer

    with_answer(repeated)
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before, 502, "model_output_invalid")


def test_kind_that_cannot_explain_the_money_is_refused(as_user, people, org_a, books) -> None:
    def backwards(payload):
        sales = next(c["id"] for c in payload["categories"] if c["kind"] == "income")
        return answer_for(payload, category_id=sales)  # income for money going out too

    with_answer(backwards)
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    body = assert_failed_cleanly(response, org_a, before, 502, "model_output_invalid")
    assert body["details"]["errors"] == ["unknown_category"]


# --- wrong-tenant claims -----------------------------------------------------


def test_answer_claiming_another_organization_is_refused(
    as_user, people, org_a, org_b, books
) -> None:
    with_answer(lambda p: {**answer_for(p), "organization_id": str(org_b.id)})
    before_a, before_b = snapshot(org_a), snapshot(org_b)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before_a, 502, "tenant_mismatch")
    assert snapshot(org_b) == before_b
    assert CategorizationRun.objects.filter(organization=org_b).count() == 0


def test_answer_naming_another_tenants_transaction_is_refused(
    as_user, people, org_a, org_b, books
) -> None:
    foreign = str(books["txns"]["b_rent"].id)

    def smuggled(payload):
        answer = answer_for(payload)
        answer["suggestions"][1]["transaction_id"] = foreign
        return answer

    with_answer(smuggled)
    before_a, before_b = snapshot(org_a), snapshot(org_b)

    response = run(as_user, people, org_a)

    body = assert_failed_cleanly(response, org_a, before_a, 502, "model_output_invalid")
    assert body["details"]["errors"] == ["unknown_transaction"]
    assert snapshot(org_b) == before_b
    assert not CategorySuggestion.objects.filter(transaction_id=foreign).exists()


def test_answer_naming_another_tenants_category_is_refused(as_user, people, org_a, books) -> None:
    with_answer(lambda p: answer_for(p, category_id=str(books["cats"]["b_rent"].id)))
    before = snapshot(org_a)

    response = run(as_user, people, org_a)

    assert_failed_cleanly(response, org_a, before, 502, "model_output_invalid")


def test_extra_answer_for_another_tenant_cannot_ride_along(
    as_user, people, org_a, org_b, books
) -> None:
    foreign = str(books["txns"]["b_rent"].id)

    def extra(payload):
        answer = answer_for(payload)
        answer["suggestions"].append({**answer["suggestions"][1], "transaction_id": foreign})
        return answer

    with_answer(extra)
    before_b = snapshot(org_b)

    response = run(as_user, people, org_a)

    assert response.status_code == 502
    assert snapshot(org_b) == before_b
    assert CategorySuggestion.objects.count() == 0


# --- low confidence and the manual fallback ---------------------------------


def test_low_confidence_pick_is_stored_without_a_category(as_user, people, org_a, books) -> None:
    with_answer(lambda p: answer_for(p, confidence=0.4, low_confidence=True))

    response = run(as_user, people, org_a)

    assert response.status_code == 201
    data = response.json()
    assert data["suggested_count"] == 0
    assert all(s["suggested_category"] is None for s in data["suggestions"])
    assert all(s["low_confidence"] for s in data["suggestions"])
    assert all(s["confidence"] == "0.400" for s in data["suggestions"])
    assert Transaction.objects.filter(organization=org_a, category__isnull=False).count() == 0


def test_low_confidence_suggestion_needs_the_reviewer_to_choose(
    as_user, people, org_a, books
) -> None:
    with_answer(lambda p: answer_for(p, confidence=0.5, low_confidence=True))
    data = run(as_user, people, org_a).json()
    rent_txn = books["txns"]["rent"]
    suggestion = next(
        s["id"] for s in data["suggestions"] if s["transaction"]["id"] == str(rent_txn.id)
    )
    reviewer = people["accountant"]

    refused = decide(as_user, reviewer, org_a, suggestion, decision="approve")
    assert refused.status_code == 422
    assert refused.json()["code"] == "category_required"
    rent_txn.refresh_from_db()
    assert rent_txn.category_id is None

    chosen = decide(
        as_user,
        reviewer,
        org_a,
        suggestion,
        decision="approve",
        category_id=str(books["cats"]["rent"].id),
    )
    assert chosen.status_code == 200
    assert chosen.json()["status"] == "approved"
    rent_txn.refresh_from_db()
    assert rent_txn.category_id == books["cats"]["rent"].id


def test_confident_and_unsure_picks_in_one_answer(as_user, people, org_a, books) -> None:
    def mixed(payload):
        answer = answer_for(payload)
        answer["suggestions"][1].update(confidence=0.3, low_confidence=True)
        return answer

    with_answer(mixed)

    data = run(as_user, people, org_a).json()

    assert data["suggested_count"] == 1
    by_txn = {s["transaction"]["id"]: s for s in data["suggestions"]}
    assert by_txn[str(books["txns"]["sale"].id)]["suggested_category"]["name"] == "Sales"
    assert by_txn[str(books["txns"]["rent"].id)]["suggested_category"] is None


def test_after_an_outage_manual_work_and_a_later_run_still_work(
    as_user, people, org_a, books
) -> None:
    with_answer(lambda p: client.AiCallFailed("model_unavailable"))
    assert run(as_user, people, org_a).status_code == 503

    sale = books["txns"]["sale"]
    sale.category = books["cats"]["sales"]
    sale.save(update_fields=["category"])

    with_answer(answer_for)
    response = run(as_user, people, org_a)

    assert response.status_code == 201
    data = response.json()
    assert [s["transaction"]["id"] for s in data["suggestions"]] == [str(books["txns"]["rent"].id)]
    runs = CategorizationRun.objects.filter(organization=org_a).order_by("created_at")
    assert [r.status for r in runs] == [RunStatus.FAILED, RunStatus.COMPLETED]
    listed = as_user(people["accountant"]).get(suggestions_url(org_a)).json()
    assert len(listed["results"]) == 1
