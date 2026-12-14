"""Monthly report endpoints, scoped to one organization (all roles, read only).

    GET /orgs/<org>/reports/net-cash          ?from=YYYY-MM&to=YYYY-MM&currency=EUR
    GET /orgs/<org>/reports/category-trends   ?from&to&currency&kind=income|expense|…

`from`/`to` are whole months (default: the 12 months up to the current one),
at most 24 of them and none after the current month. `currency` defaults to
the organization's base currency. Refusals
are 400 with a `code`; see `docs/api/reports.md`.
"""

from django.utils import timezone
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.permissions import OrganizationScopedView
from modules.ledger.models import CategoryKind

from . import queries

ALLOWED_PARAMS = {
    "net-cash": {"from", "to", "currency"},
    "category-trends": {"from", "to", "currency", "kind"},
}


def refusal(exc: queries.ReportRefused) -> Response:
    body = {"code": exc.code, "detail": exc.message}
    if exc.details:
        body["details"] = exc.details
    return Response(body, status=400)


class _ReportView(OrganizationScopedView):
    report: str

    def params(self, request: Request) -> dict:
        params = request.query_params
        unknown = sorted(set(params) - ALLOWED_PARAMS[self.report])
        if unknown:
            raise queries.ReportRefused(
                "unknown_parameter",
                "This report does not take these parameters.",
                {"parameters": unknown},
            )
        for name in params:
            if len(params.getlist(name)) > 1:
                raise queries.ReportRefused(
                    "repeated_parameter", f"Give {name} once.", {"field": name}
                )
        today = timezone.localdate()
        return {
            "today": today,
            "months": queries.month_range(params.get("from"), params.get("to"), today),
            "currency": queries.report_currency(self.organization, params.get("currency")),
            "raw": params,
        }


class NetCashReportView(_ReportView):
    report = "net-cash"

    def get(self, request: Request, org_id) -> Response:
        try:
            p = self.params(request)
        except queries.ReportRefused as exc:
            return refusal(exc)
        return Response(queries.net_cash(self.organization, p["currency"], p["months"], p["today"]))


class CategoryTrendReportView(_ReportView):
    report = "category-trends"

    def get(self, request: Request, org_id) -> Response:
        try:
            p = self.params(request)
            kind = p["raw"].get("kind") or None
            if kind is not None and kind not in CategoryKind.values:
                raise queries.ReportRefused(
                    "invalid_kind",
                    "kind must be one of: " + ", ".join(CategoryKind.values) + ".",
                    {"field": "kind"},
                )
        except queries.ReportRefused as exc:
            return refusal(exc)
        return Response(
            queries.category_trends(
                self.organization, p["currency"], p["months"], p["today"], kind=kind
            )
        )
