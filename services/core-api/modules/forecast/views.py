"""Forecast snapshot endpoints, scoped to one organization.

    GET  /orgs/<org>/forecasts        snapshot summaries, newest first (all roles)
    POST /orgs/<org>/forecasts        {"currency", "as_of", "horizon_days",
                                       "low_cash_threshold"} → 201 new snapshot,
                                       200 when identical inputs already have one
                                       (owner, accountant)
    GET  /orgs/<org>/forecasts/<id>   summary + daily series, items, exclusions

Scenarios overlay one snapshot (`scenarios.py`). Every member may try and
save them: they never touch the ledger, billing or the snapshot.

    POST /orgs/<org>/forecasts/<id>/scenario-preview   {"changes"} → comparison,
                                                       nothing stored
    GET  /orgs/<org>/forecasts/<id>/scenarios          scenarios of a snapshot
    POST /orgs/<org>/forecasts/<id>/scenarios          {"name", "changes"} → 201
    GET  /orgs/<org>/scenarios/<id>                    current version + comparison
    GET  /orgs/<org>/scenarios/<id>/versions           every version, newest first
    POST /orgs/<org>/scenarios/<id>/versions           {"base_version", "changes"}
                                                       → 201 new version, 200 unchanged,
                                                       409 stale_version
    GET  /orgs/<org>/scenarios/<id>/versions/<n>       one version + comparison

Snapshots and scenario versions are immutable; there is no PATCH or DELETE.
"""

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import ALL_ROLES, READ_ONLY_FOR_ALL, OrganizationScopedView
from modules.ledger.pagination import LedgerPagination

from . import facts, services
from . import scenarios as overlay
from .models import ForecastSnapshot, Scenario, ScenarioVersion
from .serializers import (
    ChangesRefused,
    ForecastRequestSerializer,
    ScenarioCreateSerializer,
    ScenarioPreviewSerializer,
    ScenarioVersionSerializer,
    changes_for_response,
    changes_from_request,
    comparison_out,
    scenario_detail,
    scenario_summary,
    snapshot_detail,
    snapshot_summary,
    version_summary,
)

BOOKKEEPERS = frozenset({Role.OWNER, Role.ACCOUNTANT})
NOT_FOUND = {"detail": "Not found."}


def refusal(exc: services.ForecastRefused) -> Response:
    body = {"code": exc.code, "detail": exc.message}
    if exc.details:
        body["details"] = exc.details
    return Response(body, status=exc.status)


def changes_refusal(exc: ChangesRefused) -> Response:
    return Response(
        {
            "code": "invalid_changes",
            "detail": exc.error["message"],
            "details": {"changes": [exc.error]},
        },
        status=422,
    )


class ForecastListView(OrganizationScopedView):
    org_roles = {**READ_ONLY_FOR_ALL, "POST": BOOKKEEPERS}

    def get(self, request: Request, org_id) -> Response:
        queryset = ForecastSnapshot.objects.filter(organization=self.organization).defer(
            "inputs", "result"
        )
        paginator = LedgerPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([snapshot_summary(s) for s in page])

    def post(self, request: Request, org_id) -> Response:
        serializer = ForecastRequestSerializer(
            data=request.data, default_currency=self.organization.base_currency
        )
        serializer.is_valid(raise_exception=True)
        try:
            snapshot, created = services.create_snapshot(
                self.organization, user=request.user, **serializer.validated_data
            )
        except services.ForecastRefused as exc:
            return refusal(exc)
        return Response(
            {**snapshot_detail(snapshot), "reused": not created},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ForecastDetailView(OrganizationScopedView):
    def get(self, request: Request, org_id, snapshot_id) -> Response:
        snapshot = ForecastSnapshot.objects.filter(
            organization=self.organization, pk=snapshot_id
        ).first()
        if snapshot is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(snapshot_detail(snapshot))


class SnapshotScopedView(OrganizationScopedView):
    def get_snapshot(self, snapshot_id) -> ForecastSnapshot | None:
        return ForecastSnapshot.objects.filter(
            organization=self.organization, pk=snapshot_id
        ).first()


class ScenarioPreviewView(SnapshotScopedView):
    org_roles = {"POST": ALL_ROLES}

    def post(self, request: Request, org_id, snapshot_id) -> Response:
        snapshot = self.get_snapshot(snapshot_id)
        if snapshot is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ScenarioPreviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            changes = changes_from_request(serializer.validated_data["changes"], snapshot.currency)
            preview = services.preview_scenario(snapshot, changes)
        except ChangesRefused as exc:
            return changes_refusal(exc)
        except services.ForecastRefused as exc:
            return refusal(exc)
        return Response(
            {
                "snapshot": snapshot_summary(snapshot),
                "changes": changes_for_response(preview["changes"], snapshot.currency),
                "changes_sha256": preview["changes_sha256"],
                "comparison": comparison_out(preview["comparison"]),
            }
        )


class ScenarioListView(SnapshotScopedView):
    org_roles = {**READ_ONLY_FOR_ALL, "POST": ALL_ROLES}

    def get(self, request: Request, org_id, snapshot_id) -> Response:
        snapshot = self.get_snapshot(snapshot_id)
        if snapshot is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = Scenario.objects.filter(snapshot=snapshot)
        paginator = LedgerPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([scenario_summary(s) for s in page])

    def post(self, request: Request, org_id, snapshot_id) -> Response:
        snapshot = self.get_snapshot(snapshot_id)
        if snapshot is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ScenarioCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            changes = changes_from_request(data["changes"], snapshot.currency)
            scenario, version = services.create_scenario(
                snapshot, name=data["name"], changes=changes, user=request.user
            )
        except ChangesRefused as exc:
            return changes_refusal(exc)
        except services.ForecastRefused as exc:
            return refusal(exc)
        return Response(
            scenario_detail(scenario, version, _comparison(scenario, version)),
            status=status.HTTP_201_CREATED,
        )


def _comparison(scenario: Scenario, version: ScenarioVersion) -> dict:
    return overlay.compare(scenario.snapshot.result, version.result)


class ScenarioScopedView(OrganizationScopedView):
    def get_scenario(self, scenario_id) -> Scenario | None:
        return (
            Scenario.objects.select_related("snapshot")
            .filter(organization=self.organization, pk=scenario_id)
            .first()
        )


class ScenarioDetailView(ScenarioScopedView):
    def get(self, request: Request, org_id, scenario_id) -> Response:
        scenario = self.get_scenario(scenario_id)
        if scenario is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        version = scenario.versions.get(version=scenario.current_version)
        return Response(scenario_detail(scenario, version, _comparison(scenario, version)))


class ScenarioVersionListView(ScenarioScopedView):
    org_roles = {**READ_ONLY_FOR_ALL, "POST": ALL_ROLES}

    def get(self, request: Request, org_id, scenario_id) -> Response:
        scenario = self.get_scenario(scenario_id)
        if scenario is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        currency = scenario.snapshot.currency
        queryset = scenario.versions.defer("result")
        paginator = LedgerPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([version_summary(v, currency) for v in page])

    def post(self, request: Request, org_id, scenario_id) -> Response:
        scenario = self.get_scenario(scenario_id)
        if scenario is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ScenarioVersionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            changes = changes_from_request(data["changes"], scenario.snapshot.currency)
            scenario, version, created = services.add_scenario_version(
                scenario, base_version=data["base_version"], changes=changes, user=request.user
            )
        except ChangesRefused as exc:
            return changes_refusal(exc)
        except services.ForecastRefused as exc:
            return refusal(exc)
        return Response(
            {
                **scenario_detail(scenario, version, _comparison(scenario, version)),
                "unchanged": not created,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ScenarioVersionDetailView(ScenarioScopedView):
    def get(self, request: Request, org_id, scenario_id, version: int) -> Response:
        scenario = self.get_scenario(scenario_id)
        found = scenario and scenario.versions.filter(version=version).first()
        if not found:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(scenario_detail(scenario, found, _comparison(scenario, found)))


class ScenarioVersionFactsView(ScenarioScopedView):
    """The facts envelope (`facts.v1`) a briefing of this version may cite."""

    def get(self, request: Request, org_id, scenario_id, version: int) -> Response:
        scenario = self.get_scenario(scenario_id)
        found = scenario and scenario.versions.filter(version=version).first()
        if not found:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        base = scenario.snapshot.result
        return Response(
            facts.scenario_envelope(
                organization_id=str(self.organization.id),
                scenario_version_id=str(found.id),
                comparison=_comparison(scenario, found),
                changes=found.changes,
                first_day=base["first_day"],
                last_day=base["last_day"],
                excluded_count=len(base["excluded"]),
            )
        )
