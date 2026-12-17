"""Helpers shared by the internal routes core-api calls.

Every internal route takes `Authorization: Bearer <AI_API_INTERNAL_TOKEN>` and
`X-LedgerLens-Organization`, which must equal the organization in the body.

The token is checked twice:

* `InternalCallerGate`, a middleware, runs before routing and before FastAPI
  reads the body. Every path is internal unless listed as open (health, and
  the interactive docs when they are enabled), so a router added later is
  closed by default. A caller without the token gets 401 (503 when no token
  is configured) and never learns the request schema: validation errors echo
  the input they refused, so only authenticated callers may see them.
* `refuse_caller`, called by the handler once the body is parsed, repeats the
  token check and compares the tenant header with the body.
"""

import hmac

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import Settings

OPEN_PATH_PREFIXES = ("/v1/health/",)
DOCS_PATHS = ("/docs", "/docs/oauth2-redirect", "/openapi.json")


def error(status: int, code: str, **extra: object) -> JSONResponse:
    return JSONResponse({"code": code, **extra}, status_code=status)


def authorized(expected: str, header: str | None) -> bool:
    if not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header.removeprefix("Bearer ").encode(), expected.encode())


def token_refusal(expected_token: str, authorization: str | None) -> tuple[int, str] | None:
    if not expected_token:
        return 503, "not_configured"
    if not authorized(expected_token, authorization):
        return 401, "unauthorized"
    return None


def is_open_path(path: str, docs_enabled: bool) -> bool:
    if path.startswith(OPEN_PATH_PREFIXES):
        return True
    return docs_enabled and path in DOCS_PATHS


class InternalCallerGate:
    """ASGI middleware: refuse callers without the token before anything else runs."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_open_path(scope["path"], self.settings.docs_enabled):
            await self.app(scope, receive, send)
            return
        authorization = Headers(scope=scope).get("authorization")
        refusal = token_refusal(self.settings.internal_token, authorization)
        if refusal is None:
            await self.app(scope, receive, send)
            return
        await error(*refusal)(scope, receive, send)


def refuse_caller(
    expected_token: str, authorization: str | None, tenant_header: str | None, organization_id: str
) -> JSONResponse | None:
    """The refusal for a request that may not be answered, else `None`."""
    refusal = token_refusal(expected_token, authorization)
    if refusal is not None:
        return error(*refusal)
    if tenant_header != organization_id:
        return error(400, "tenant_mismatch")
    return None
