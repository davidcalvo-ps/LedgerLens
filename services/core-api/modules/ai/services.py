"""Request AI category suggestions and apply reviewers' decisions.

`request_suggestions` sends the organization's uncategorized, unposted
transactions (those without a pending suggestion) to the AI API together with
the organization's active categories as the only allowed answers, checks the
answer again here, and stores one pending suggestion per transaction. Nothing
on the transaction changes.

`decide` is the only path from a suggestion to the ledger: an approval sets
the transaction's category (the suggested one or the reviewer's choice), a
rejection changes nothing. Both lock the suggestion and the transaction and
happen once.
"""

import math
from dataclasses import dataclass

from django.db import transaction as db_transaction
from django.utils import timezone

from modules.accounts.models import Organization
from modules.ledger.models import Category, Transaction

from . import client
from .models import CategorizationRun, CategorySuggestion, RunStatus, SuggestionStatus

PROMPT_VERSION = "categorize.v1"
MAX_TRANSACTIONS = 50
MAX_CATEGORIES = 200

KINDS_FOR_DIRECTION = {
    "in": frozenset({"income", "transfer", "equity"}),
    "out": frozenset({"expense", "transfer", "equity"}),
}


class SuggestionRefused(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def direction(txn: Transaction) -> str:
    return "in" if txn.amount_minor > 0 else "out"


def _eligible(organization: Organization):
    return (
        Transaction.objects.filter(
            organization=organization, category__isnull=True, journal_entry__isnull=True
        )
        .exclude(category_suggestions__status=SuggestionStatus.PENDING)
        .order_by("posted_on", "created_at", "id")
    )


def _payload(organization: Organization, categories, transactions) -> dict:
    return {
        "organization_id": str(organization.id),
        "prompt_version": PROMPT_VERSION,
        "categories": [{"id": str(c.id), "name": c.name, "kind": c.kind} for c in categories],
        "transactions": [
            {
                "id": str(t.id),
                "description": t.description,
                "direction": direction(t),
                "amount_minor": abs(t.amount_minor),
                "currency": t.currency,
            }
            for t in transactions
        ],
    }


@dataclass(frozen=True)
class CheckedSuggestion:
    transaction_id: str
    category_id: str | None
    confidence_permille: int
    low_confidence: bool
    rationale: str


def check_answer(answer: object, payload: dict) -> list[CheckedSuggestion]:
    """Re-check the AI API's answer against what this request allowed.

    Raises `client.AiCallFailed` with `tenant_mismatch` or `model_output_invalid`.
    """
    if not isinstance(answer, dict) or not isinstance(answer.get("organization_id"), str):
        raise client.AiCallFailed("model_output_invalid", ["bad_shape"])
    if answer.get("organization_id") != payload["organization_id"]:
        raise client.AiCallFailed("tenant_mismatch")
    if answer.get("prompt_version") != payload["prompt_version"]:
        raise client.AiCallFailed("model_output_invalid", ["prompt_version"])
    items = answer.get("suggestions")
    if not isinstance(items, list):
        raise client.AiCallFailed("model_output_invalid", ["bad_shape"])
    kinds = {c["id"]: c["kind"] for c in payload["categories"]}
    directions = {t["id"]: t["direction"] for t in payload["transactions"]}
    checked: dict[str, CheckedSuggestion] = {}
    for item in items:
        if not isinstance(item, dict):
            raise client.AiCallFailed("model_output_invalid", ["bad_shape"])
        txn_id = item.get("transaction_id")
        category_id = item.get("category_id")
        confidence = item.get("confidence")
        rationale = item.get("rationale", "")
        if txn_id not in directions or txn_id in checked:
            raise client.AiCallFailed("model_output_invalid", ["unknown_transaction"])
        if category_id is not None and (
            category_id not in kinds
            or kinds[category_id] not in KINDS_FOR_DIRECTION[directions[txn_id]]
        ):
            raise client.AiCallFailed("model_output_invalid", ["unknown_category"])
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, int | float)
            or not math.isfinite(confidence)
            or not 0 <= confidence <= 1
        ):
            raise client.AiCallFailed("model_output_invalid", ["bad_confidence"])
        low_confidence = item.get("low_confidence", False)
        if not isinstance(rationale, str) or not isinstance(low_confidence, bool):
            raise client.AiCallFailed("model_output_invalid", ["bad_shape"])
        if low_confidence:
            # A pick the AI API itself marked as unsure is never offered for
            # one-click approval: the reviewer chooses the category by hand.
            category_id = None
        checked[txn_id] = CheckedSuggestion(
            transaction_id=txn_id,
            category_id=category_id,
            confidence_permille=round(confidence * 1000),
            low_confidence=low_confidence,
            rationale=rationale[:240],
        )
    if set(checked) != set(directions):
        raise client.AiCallFailed("model_output_invalid", ["missing_transaction"])
    return [checked[t["id"]] for t in payload["transactions"]]


def _failed_run(organization, user, payload, exc: client.AiCallFailed) -> CategorizationRun:
    return CategorizationRun.objects.create(
        organization=organization,
        requested_by=user,
        status=RunStatus.FAILED,
        error_code=exc.code[:40] or "model_unavailable",
        prompt_version=PROMPT_VERSION,
        transaction_count=len(payload["transactions"]),
    )


def request_suggestions(
    organization: Organization, *, user, transaction_ids: list | None = None
) -> tuple[CategorizationRun, list[CategorySuggestion]]:
    eligible = _eligible(organization)
    if transaction_ids:
        wanted = {str(i) for i in transaction_ids}
        transactions = list(eligible.filter(id__in=wanted))
        missing = sorted(wanted - {str(t.id) for t in transactions})
        if missing:
            raise SuggestionRefused(
                422,
                "transactions_not_eligible",
                "Some transactions are unknown, already categorized, posted or awaiting review.",
                {"transaction_ids": missing},
            )
    else:
        transactions = list(eligible[:MAX_TRANSACTIONS])
    if not transactions:
        raise SuggestionRefused(
            409, "nothing_to_categorize", "There are no uncategorized transactions to suggest for."
        )
    categories = list(
        Category.objects.filter(organization=organization, is_archived=False).order_by("name")[
            : MAX_CATEGORIES + 1
        ]
    )
    if not categories:
        raise SuggestionRefused(
            409, "no_categories", "Create categories before asking for suggestions."
        )
    if len(categories) > MAX_CATEGORIES:
        raise SuggestionRefused(
            409, "too_many_categories", f"Suggestions support up to {MAX_CATEGORIES} categories."
        )

    payload = _payload(organization, categories, transactions)
    try:
        answer = client.categorize(payload, str(organization.id))
        checked = check_answer(answer, payload)
    except client.AiCallFailed as exc:
        run = _failed_run(organization, user, payload, exc)
        status = 503 if exc.code in {"model_unavailable", "not_configured"} else 502
        raise SuggestionRefused(
            status,
            exc.code,
            "Suggestions are unavailable right now; categorize these transactions by hand.",
            {"run_id": str(run.id), "errors": exc.errors},
        ) from None

    by_id = {str(c.id): c for c in categories}
    with db_transaction.atomic():
        locked = {
            str(t.id): t
            for t in Transaction.objects.select_for_update().filter(
                organization=organization, id__in=[t.id for t in transactions]
            )
        }
        still_open = set(
            str(i)
            for i in _eligible(organization)
            .filter(id__in=list(locked))
            .values_list("id", flat=True)
        )
        run = CategorizationRun.objects.create(
            organization=organization,
            requested_by=user,
            status=RunStatus.COMPLETED,
            model=str(answer.get("model", ""))[:60],
            prompt_version=PROMPT_VERSION,
            transaction_count=len(transactions),
        )
        created = []
        for item in checked:
            if item.transaction_id not in still_open:
                continue  # categorized, posted or suggested by someone else meanwhile
            created.append(
                CategorySuggestion.objects.create(
                    organization=organization,
                    run=run,
                    transaction=locked[item.transaction_id],
                    suggested_category=by_id[item.category_id] if item.category_id else None,
                    confidence_permille=item.confidence_permille,
                    low_confidence=item.low_confidence,
                    rationale=item.rationale,
                )
            )
        run.suggested_count = sum(1 for s in created if s.suggested_category_id)
        run.save(update_fields=["suggested_count"])
    return run, created


@db_transaction.atomic
def decide(
    organization: Organization,
    suggestion_id,
    *,
    user,
    decision: str,
    category_id=None,
    note: str = "",
) -> CategorySuggestion:
    suggestion = (
        CategorySuggestion.objects.select_for_update()
        .filter(organization=organization, pk=suggestion_id)
        .first()
    )
    if suggestion is None:
        raise SuggestionRefused(404, "not_found", "Not found.")
    if suggestion.status != SuggestionStatus.PENDING:
        raise SuggestionRefused(
            409,
            "suggestion_not_pending",
            "This suggestion has already been decided.",
            {"status": suggestion.status},
        )
    now = timezone.now()
    if decision == "reject":
        suggestion.status = SuggestionStatus.REJECTED
        suggestion.decided_by = user
        suggestion.decided_at = now
        suggestion.decision_note = note
        suggestion.save(update_fields=["status", "decided_by", "decided_at", "decision_note"])
        return suggestion

    chosen_id = category_id or suggestion.suggested_category_id
    if chosen_id is None:
        raise SuggestionRefused(
            422, "category_required", "There is no suggested category; choose one to approve."
        )
    category = Category.objects.filter(
        organization=organization, pk=chosen_id, is_archived=False
    ).first()
    if category is None:
        raise SuggestionRefused(
            422, "invalid_category", "Choose an active category of this organization."
        )
    txn = Transaction.objects.select_for_update().get(pk=suggestion.transaction_id)
    if txn.category_id is not None or txn.journal_entry_id is not None:
        raise SuggestionRefused(
            409, "transaction_changed", "The transaction was categorized or posted meanwhile."
        )
    if category.kind not in KINDS_FOR_DIRECTION[direction(txn)]:
        raise SuggestionRefused(
            422,
            "kind_mismatch",
            "This category's kind does not fit the direction of the money.",
        )
    txn.category = category
    txn.save(update_fields=["category"])
    suggestion.status = SuggestionStatus.APPROVED
    suggestion.applied_category = category
    suggestion.decided_by = user
    suggestion.decided_at = now
    suggestion.decision_note = note
    suggestion.save(
        update_fields=["status", "applied_category", "decided_by", "decided_at", "decision_note"]
    )
    return suggestion
