"""POST /v1/categorizations — suggest categories for one organization's transactions.

Internal only: core-api calls it with `Authorization: Bearer <AI_API_INTERNAL_TOKEN>`
and `X-LedgerLens-Organization: <organization_id>`, which must equal the body's
`organization_id` (the tenant claim is checked twice so a mixed-up request is
refused rather than answered for the wrong tenant).

    200  CategorizationResponse (one suggestion per transaction, request order)
    401  missing or wrong token          {"code": "unauthorized"}
    400  tenant header ≠ body            {"code": "tenant_mismatch"}
    422  request outside the schema      (FastAPI validation errors; only after
                                         the token was accepted)
    502  model answer refused            {"code": "model_output_invalid", "errors": [...]}
    503  token not configured / model down  {"code": "not_configured" | "model_unavailable"}

Nothing is stored here; the AI API has no database (ADR 0001).
"""

import logging

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from app.categorization.policy import build_safe_prompt
from app.categorization.provider import ProviderUnavailable
from app.categorization.schemas import CategorizationRequest, CategorizationResponse
from app.categorization.validation import InvalidModelOutput, parse_model_output
from app.internal import error as _error
from app.internal import refuse_caller

router = APIRouter(prefix="/v1/categorizations", tags=["categorization"])
log = logging.getLogger("ledgerlens.ai.categorization")


@router.post("", response_model=CategorizationResponse)
def categorize(
    body: CategorizationRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    x_ledgerlens_organization: str | None = Header(default=None),
) -> CategorizationResponse | JSONResponse:
    settings = request.app.state.settings
    refused = refuse_caller(
        settings.internal_token, authorization, x_ledgerlens_organization, body.organization_id
    )
    if refused is not None:
        return refused

    provider = request.app.state.provider
    prompt = build_safe_prompt(body)
    try:
        raw = provider.complete(prompt)
    except ProviderUnavailable:
        log.warning("categorization provider unavailable provider=%s", provider.name)
        return _error(503, "model_unavailable")
    try:
        suggestions = parse_model_output(raw, body, min_confidence=settings.min_confidence)
    except InvalidModelOutput as exc:
        # Codes only: the raw answer may echo transaction text.
        log.warning("categorization output refused provider=%s codes=%s", provider.name, exc.codes)
        return _error(502, "model_output_invalid", errors=exc.codes)
    return CategorizationResponse(
        organization_id=body.organization_id,
        model=provider.name,
        prompt_version=body.prompt_version,
        suggestions=suggestions,
    )
