"""Forecast snapshot endpoints, scoped to one organization.

    GET  /orgs/<org>/forecasts        snapshot summaries, newest first (all roles)
    POST /orgs/<org>/forecasts        {"currency", "as_of", "horizon_days",
                                       "low_cash_threshold"} → 201 new snapshot,
                                       200 when identical inputs already have one
                                       (owner, accountant)
    GET  /orgs/<org>/forecasts/<id>   summary + daily series, items, exclusions

Snapshots are immutable; there is no PATCH or DELETE.
"""

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import READ_ONLY_FOR_ALL, OrganizationScopedView
from modules.ledger.pagination import LedgerPagination

from . import services
from .models import ForecastSnapshot
from .serializers import ForecastRequestSerializer, snapshot_detail, snapshot_summary

BOOKKEEPERS = frozenset({Role.OWNER, Role.ACCOUNTANT})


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
            body = {"code": exc.code, "detail": exc.message}
            if exc.details:
                body["details"] = exc.details
            return Response(body, status=exc.status)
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
