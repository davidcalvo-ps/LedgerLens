"""Request ID + per-route latency and status metrics for every API request."""

import time

from . import metrics, tracing
from .models import Series

SKIP_PREFIXES = ("/api/v1/health/",)  # probes would drown the real traffic


class RequestObservabilityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = tracing.accept(request.headers.get(tracing.HEADER))
        setattr(request, tracing.REQUEST_ATTRIBUTE, request_id)
        with tracing.bound(request_id):
            started = time.monotonic()
            response = self.get_response(request)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            response[tracing.HEADER] = request_id
            if not request.path.startswith(SKIP_PREFIXES):
                match = getattr(request, "resolver_match", None)
                route = f"/{match.route}" if match else "unmatched"
                metrics.record(
                    Series.API,
                    f"{request.method} {route}",
                    f"{response.status_code // 100}xx",
                    elapsed_ms,
                )
        return response
