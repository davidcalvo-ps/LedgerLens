"""Helpers shared by the internal routes core-api calls.

Every internal route takes `Authorization: Bearer <AI_API_INTERNAL_TOKEN>` and
`X-LedgerLens-Organization`, which must equal the organization in the body.
"""

import hmac

from fastapi.responses import JSONResponse


def error(status: int, code: str, **extra: object) -> JSONResponse:
    return JSONResponse({"code": code, **extra}, status_code=status)


def authorized(expected: str, header: str | None) -> bool:
    if not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header.removeprefix("Bearer ").encode(), expected.encode())


def refuse_caller(
    expected_token: str, authorization: str | None, tenant_header: str | None, organization_id: str
) -> JSONResponse | None:
    """The refusal for a request that may not be answered, else `None`."""
    if not expected_token:
        return error(503, "not_configured")
    if not authorized(expected_token, authorization):
        return error(401, "unauthorized")
    if tenant_header != organization_id:
        return error(400, "tenant_mismatch")
    return None
