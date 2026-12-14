"""Operations dashboard data (staff only).

    GET /api/v1/ops/slo?hours=24     objectives, AI cost, per-route/job breakdown

Members of an organization are not operators: only staff accounts may read
it (others 403, signed-out 401). The figures are service-wide and name no
organization or person.
"""

from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from . import slo


class IsStaff(BasePermission):
    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and user.is_staff)


class SloReportView(APIView):
    permission_classes = [IsStaff]

    def get(self, request: Request) -> Response:
        params = request.query_params
        unknown = sorted(set(params) - {"hours"})
        if unknown:
            return Response(
                {
                    "code": "unknown_parameter",
                    "detail": "This report only takes hours.",
                    "details": {"parameters": unknown},
                },
                status=400,
            )
        raw = params.getlist("hours")
        hours = 24
        if raw:
            value = raw[0]
            if len(raw) > 1 or not value.isascii() or not value.isdigit():
                return _bad_hours()
            hours = int(value)
            if not 1 <= hours <= slo.MAX_WINDOW_HOURS:
                return _bad_hours()
        return Response(slo.report(hours))


def _bad_hours() -> Response:
    return Response(
        {
            "code": "invalid_window",
            "detail": f"hours must be a whole number from 1 to {slo.MAX_WINDOW_HOURS}.",
            "details": {"field": "hours"},
        },
        status=400,
    )
