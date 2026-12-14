"""Authenticated adapter from core-api to the internal AI API.

Every call carries the shared bearer token (`AI_API_INTERNAL_TOKEN`) and the
organization as `X-LedgerLens-Organization`; the AI API refuses a header that
differs from the body. Failures come back as `AiCallFailed(code)` with a short
code only — response bodies are not logged because they may echo transaction
text.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from django.conf import settings

from modules.observability import metrics, tracing
from modules.observability.models import Series

log = logging.getLogger("ledgerlens.ai.client")

MAX_RESPONSE_BYTES = 1024 * 1024

# Codes core-api passes on to its callers; anything else the AI API (or a proxy
# in front of it) answers is reported as `model_unavailable`. A refused token is
# a deployment problem, so it reads as `not_configured`.
KNOWN_CODES = frozenset(
    {"not_configured", "model_unavailable", "model_output_invalid", "tenant_mismatch"}
)
UPSTREAM_CODES = {**{c: c for c in KNOWN_CODES}, "unauthorized": "not_configured"}
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")


class AiCallFailed(Exception):
    def __init__(self, code: str, errors: list[str] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.errors = errors or []


Transport = Callable[[dict, str], dict]


def http_transport(payload: dict, organization_id: str) -> dict:
    base = settings.AI_API_URL.rstrip("/")
    token = settings.AI_API_INTERNAL_TOKEN
    if not base or not token:
        raise AiCallFailed("not_configured")
    request = urllib.request.Request(
        f"{base}/v1/categorizations",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-LedgerLens-Organization": organization_id,
            tracing.HEADER: tracing.current() or tracing.new_id(),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.AI_API_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code, errors = "model_unavailable", []
        try:
            body = json.loads(exc.read(MAX_RESPONSE_BYTES))
            code = UPSTREAM_CODES.get(body.get("code"), code)
            raw_errors = body.get("errors")
            if code == "model_output_invalid" and isinstance(raw_errors, list):
                errors = sorted(
                    {e for e in raw_errors if isinstance(e, str) and _ERROR_CODE.fullmatch(e)}
                )[:20]
        except (ValueError, AttributeError, TypeError):
            pass
        log.warning("ai-api answered status=%s code=%s", exc.code, code)
        raise AiCallFailed(code, errors) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.warning("ai-api unreachable error=%s", type(exc).__name__)
        raise AiCallFailed("model_unavailable") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise AiCallFailed("model_output_invalid", ["too_large"])
    try:
        return json.loads(raw)
    except ValueError:
        raise AiCallFailed("model_output_invalid", ["not_json"]) from None


_transport: Transport = http_transport


def categorize(payload: dict, organization_id: str) -> dict:
    """Call the AI API and record the call's latency, outcome and estimated cost.

    Tokens are estimated from the JSON sizes: request + answer when it
    answered, the request alone when the answer was unusable, nothing when
    the call never reached a model.
    """
    sent = json.dumps(payload)
    outcome, tokens = "ok", 0
    started = time.monotonic()
    try:
        answer = _transport(payload, organization_id)
        tokens = metrics.estimate_tokens(sent, json.dumps(answer))
        return answer
    except AiCallFailed as exc:
        outcome = exc.code
        tokens = metrics.estimate_tokens(sent) if exc.code == "model_output_invalid" else 0
        raise
    except Exception:
        outcome = "internal_error"
        raise
    finally:
        metrics.record(
            Series.AI,
            "categorize",
            outcome,
            int((time.monotonic() - started) * 1000),
            units=tokens,
            cost_micro=metrics.ai_cost_micro(tokens),
        )


def use_transport(transport: Transport | None) -> None:
    """Swap the transport (tests); `None` restores HTTP."""
    global _transport
    _transport = transport or http_transport
