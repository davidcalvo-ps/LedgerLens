"""POST /v1/briefings — a fact-linked briefing for one facts envelope.

Internal only, with the same token and tenant header as categorization (the
header must equal the body's `organization_id`, and the envelope must belong
to that organization).

    200  BriefingResponse — always a briefing:
         generated "model"     the model's answer passed every citation check;
         generated "template"  fixed wording, no model; `fallback_reason` says
                               why (`disabled`, `model_unavailable`,
                               `model_output_invalid` + `errors` codes)
    401  missing or wrong token          {"code": "unauthorized"}
    400  tenant header ≠ body            {"code": "tenant_mismatch"}
    422  request outside the schema      (FastAPI validation errors; only after
                                         the token was accepted)
    503  token not configured            {"code": "not_configured"}

Nothing is stored here; core-api keeps the briefing with its provenance.
"""

import json
import logging

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from app.briefing.provider import DisabledProvider, ProviderUnavailable, template_briefing
from app.briefing.schemas import BriefingRequest, BriefingResponse, FallbackReason
from app.briefing.validation import InvalidBriefing, check_briefing
from app.internal import refuse_caller

router = APIRouter(prefix="/v1/briefings", tags=["briefings"])
log = logging.getLogger("ledgerlens.ai.briefing")

TEMPLATE_MODEL = "template-v1"
MODEL_LABEL = (
    "Written by a language model from the facts listed with it. Every statement cites "
    "its facts; check them before relying on it."
)
TEMPLATE_LABEL = "Written from fixed sentences, without a language model."


@router.post("", response_model=BriefingResponse)
def brief(
    body: BriefingRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    x_ledgerlens_organization: str | None = Header(default=None),
) -> BriefingResponse | JSONResponse:
    settings = request.app.state.settings
    refused = refuse_caller(
        settings.internal_token, authorization, x_ledgerlens_organization, body.organization_id
    )
    if refused is not None:
        return refused

    envelope = body.envelope
    provider = request.app.state.briefing_provider
    reason: FallbackReason | None = None
    errors: list[str] = []
    if isinstance(provider, DisabledProvider):
        reason = "disabled"
    else:
        try:
            raw = provider.complete(envelope)
            headline, points, caveats = check_briefing(raw, envelope)
        except ProviderUnavailable:
            log.warning("briefing provider unavailable provider=%s", provider.name)
            reason = "model_unavailable"
        except InvalidBriefing as exc:
            # Codes only: the raw answer may echo labels the user typed.
            log.warning("briefing output refused provider=%s codes=%s", provider.name, exc.codes)
            reason, errors = "model_output_invalid", exc.codes
    if reason is not None:
        headline, points, caveats = check_briefing(
            json.dumps(template_briefing(envelope), ensure_ascii=False), envelope
        )
    return BriefingResponse(
        organization_id=body.organization_id,
        subject=envelope.subject,
        envelope_sha256=envelope.sha256,
        prompt_version=body.prompt_version,
        model=TEMPLATE_MODEL if reason else provider.name,
        generated="template" if reason else "model",
        fallback_reason=reason,
        errors=errors,
        label=TEMPLATE_LABEL if reason else MODEL_LABEL,
        headline=headline,
        points=points,
        caveats=caveats,
    )
