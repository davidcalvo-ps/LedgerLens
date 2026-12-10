"""AI category suggestions, scoped to one organization.

    POST /orgs/<org>/categorization-runs           {"transaction_ids"?: [uuid]} → 201 run
                                                   + pending suggestions (owner, accountant);
                                                   409 nothing_to_categorize/no_categories,
                                                   422 transactions_not_eligible,
                                                   502 model_output_invalid/tenant_mismatch,
                                                   503 model_unavailable/not_configured
    GET  /orgs/<org>/category-suggestions          ?status=pending|approved|rejected (all roles)
    GET  /orgs/<org>/category-suggestions/<id>     one suggestion (all roles)
    POST /orgs/<org>/category-suggestions/<id>/decision
                                                   {"decision": "approve"|"reject",
                                                    "category_id"?, "note"?} (owner, accountant);
                                                   409 suggestion_not_pending/transaction_changed,
                                                   422 category_required/invalid_category/
                                                   kind_mismatch

Suggestions change nothing until a person approves one.
"""

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import READ_ONLY_FOR_ALL, OrganizationScopedView
from modules.ledger.pagination import LedgerPagination

from . import services
from .models import CategorizationRun, CategorySuggestion, SuggestionStatus

BOOKKEEPERS = frozenset({Role.OWNER, Role.ACCOUNTANT})


class RunRequestSerializer(serializers.Serializer):
    transaction_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, max_length=services.MAX_TRANSACTIONS
    )


class DecisionSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["approve", "reject"])
    category_id = serializers.UUIDField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, max_length=200, default="")


def refusal(exc: services.SuggestionRefused) -> Response:
    if exc.code == "not_found":
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
    body = {"code": exc.code, "detail": exc.message}
    if exc.details:
        body["details"] = exc.details
    return Response(body, status=exc.status)


def _category(category) -> dict | None:
    if category is None:
        return None
    return {"id": str(category.id), "name": category.name, "kind": category.kind}


def suggestion_out(s: CategorySuggestion) -> dict:
    txn = s.transaction
    return {
        "id": str(s.id),
        "run_id": str(s.run_id),
        "status": s.status,
        "transaction": {
            "id": str(txn.id),
            "posted_on": txn.posted_on.isoformat(),
            "description": txn.description,
            "amount_minor": txn.amount_minor,
            "currency": txn.currency,
            "bank_account_id": str(txn.bank_account_id),
            "category_id": str(txn.category_id) if txn.category_id else None,
        },
        "suggested_category": _category(s.suggested_category),
        "confidence": f"{s.confidence_permille / 1000:.3f}",
        "low_confidence": s.low_confidence,
        "rationale": s.rationale,
        "generated": True,
        "applied_category": _category(s.applied_category),
        "decided_at": s.decided_at.isoformat() if s.decided_at else None,
        "decision_note": s.decision_note,
        "created_at": s.created_at.isoformat(),
    }


def run_out(run: CategorizationRun) -> dict:
    return {
        "id": str(run.id),
        "status": run.status,
        "error_code": run.error_code or None,
        "model": run.model,
        "prompt_version": run.prompt_version,
        "transaction_count": run.transaction_count,
        "suggested_count": run.suggested_count,
        "created_at": run.created_at.isoformat(),
    }


def _suggestions(organization):
    return CategorySuggestion.objects.filter(organization=organization).select_related(
        "transaction", "suggested_category", "applied_category"
    )


class CategorizationRunListView(OrganizationScopedView):
    org_roles = {"POST": BOOKKEEPERS}

    def post(self, request: Request, org_id) -> Response:
        serializer = RunRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            run, created = services.request_suggestions(
                self.organization,
                user=request.user,
                transaction_ids=serializer.validated_data.get("transaction_ids"),
            )
        except services.SuggestionRefused as exc:
            return refusal(exc)
        rows = _suggestions(self.organization).filter(pk__in=[s.pk for s in created])
        return Response(
            {**run_out(run), "suggestions": [suggestion_out(s) for s in rows]},
            status=status.HTTP_201_CREATED,
        )


class SuggestionListView(OrganizationScopedView):
    org_roles = READ_ONLY_FOR_ALL

    def get(self, request: Request, org_id) -> Response:
        queryset = _suggestions(self.organization)
        wanted = request.query_params.get("status")
        if wanted is not None:
            if wanted not in SuggestionStatus.values:
                return Response(
                    {"status": [f"Choose one of: {', '.join(SuggestionStatus.values)}."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(status=wanted)
        if wanted == SuggestionStatus.PENDING:
            queryset = queryset.order_by("transaction__posted_on", "created_at", "id")
        paginator = LedgerPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([suggestion_out(s) for s in page])


class SuggestionDetailView(OrganizationScopedView):
    org_roles = READ_ONLY_FOR_ALL

    def get(self, request: Request, org_id, suggestion_id) -> Response:
        suggestion = _suggestions(self.organization).filter(pk=suggestion_id).first()
        if suggestion is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(suggestion_out(suggestion))


class SuggestionDecisionView(OrganizationScopedView):
    org_roles = {"POST": BOOKKEEPERS}

    def post(self, request: Request, org_id, suggestion_id) -> Response:
        serializer = DecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            services.decide(
                self.organization,
                suggestion_id,
                user=request.user,
                decision=data["decision"],
                category_id=data.get("category_id"),
                note=data.get("note", "").strip(),
            )
        except services.SuggestionRefused as exc:
            return refusal(exc)
        suggestion = _suggestions(self.organization).get(pk=suggestion_id)
        return Response(suggestion_out(suggestion))
