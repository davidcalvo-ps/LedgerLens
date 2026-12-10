"""Queue background jobs for one organization.

    POST /orgs/<org>/jobs   {"kind", "params"} + `Idempotency-Key` header
                            → 202 queued job, 200 + `Idempotent-Replayed`
                            when the key was already used with the same
                            parameters, 409 `idempotency_key_reused` otherwise
                            (owner, accountant)

Kinds and their parameters (IDs, dates and codes only):

    import_commit      {"batch_id"}                  previewed statement import
    categorization     {"transaction_ids"?}          AI category suggestions
    forecast_snapshot  {"currency"?, "as_of"?, "horizon_days"?,
                        "low_cash_threshold"?}       same as POST /forecasts
"""

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import OrganizationScopedView

from . import services
from .models import Job

BOOKKEEPERS = frozenset({Role.OWNER, Role.ACCOUNTANT})


class JobRequestSerializer(serializers.Serializer):
    kind = serializers.CharField(max_length=40)
    params = serializers.JSONField(required=False, default=dict)


def job_out(job: Job) -> dict:
    def iso(value):
        return value.isoformat().replace("+00:00", "Z") if value else None

    return {
        "id": str(job.id),
        "kind": job.kind,
        "status": job.status,
        "params": job.params,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "error_code": job.error_code or None,
        "last_error_code": job.last_error_code or None,
        "result": job.result,
        "created_at": iso(job.created_at),
        "run_after": iso(job.run_after),
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
    }


class JobListView(OrganizationScopedView):
    org_roles = {"POST": BOOKKEEPERS}

    def post(self, request: Request, org_id) -> Response:
        serializer = JobRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            job, created = services.enqueue(
                self.organization,
                kind=serializer.validated_data["kind"],
                key=request.headers.get("Idempotency-Key"),
                params=serializer.validated_data["params"],
                user=request.user,
            )
        except services.JobRefused as exc:
            body = {"code": exc.code, "detail": exc.message}
            if exc.details:
                body["details"] = exc.details
            return Response(body, status=exc.status)
        response = Response(
            job_out(job),
            status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
        )
        if not created:
            response["Idempotent-Replayed"] = "true"
        return response
