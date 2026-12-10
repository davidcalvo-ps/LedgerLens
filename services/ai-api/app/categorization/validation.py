"""Checks on raw model output before it may leave the AI API.

The model's answer is refused as a whole (`InvalidModelOutput`) when it:

* is not one JSON object of the `ModelOutput` shape (unknown fields, wrong
  types and Markdown fences included) — `not_json` / `bad_shape`;
* misses a transaction, repeats one or names one that was not asked —
  `missing_transaction` / `duplicate_transaction` / `unknown_transaction`;
* names a category ID outside the request's allowlist — `unknown_category`;
* picks a category whose kind cannot explain the direction — `kind_mismatch`;
* gives a confidence outside 0–1 — `bad_confidence`.

Picks below `min_confidence` are kept as "no suggestion" (`category_id` null,
`low_confidence` true) so a person categorizes them by hand. Rationales are
cleaned with the same policy as descriptions.
"""

import json

from pydantic import ValidationError

from .policy import clean_text
from .schemas import (
    KINDS_FOR_DIRECTION,
    CategorizationRequest,
    ModelOutput,
    Suggestion,
)

MAX_RATIONALE = 240


class InvalidModelOutput(Exception):
    def __init__(self, codes: list[str]) -> None:
        super().__init__(", ".join(codes))
        self.codes = sorted(set(codes))


def parse_model_output(
    raw: str, request: CategorizationRequest, *, min_confidence: float
) -> list[Suggestion]:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise InvalidModelOutput(["not_json"]) from None
    try:
        output = ModelOutput.model_validate(data)
    except ValidationError:
        raise InvalidModelOutput(["bad_shape"]) from None

    kinds = {c.id: c.kind for c in request.categories}
    directions = {t.id: t.direction for t in request.transactions}
    codes: list[str] = []
    seen: set[str] = set()
    picked: dict[str, Suggestion] = {}
    for item in output.suggestions:
        if item.transaction_id not in directions:
            codes.append("unknown_transaction")
            continue
        if item.transaction_id in seen:
            codes.append("duplicate_transaction")
            continue
        seen.add(item.transaction_id)
        confidence = float(item.confidence)
        if not 0 <= confidence <= 1:
            codes.append("bad_confidence")
            continue
        category_id = item.category_id
        if category_id is not None:
            if category_id not in kinds:
                codes.append("unknown_category")
                continue
            if kinds[category_id] not in KINDS_FOR_DIRECTION[directions[item.transaction_id]]:
                codes.append("kind_mismatch")
                continue
        low = category_id is not None and confidence < min_confidence
        picked[item.transaction_id] = Suggestion(
            transaction_id=item.transaction_id,
            category_id=None if low else category_id,
            confidence=round(confidence, 4),
            rationale=clean_text(item.rationale, MAX_RATIONALE),
            low_confidence=low,
        )
    if set(directions) - seen:
        codes.append("missing_transaction")
    if codes:
        raise InvalidModelOutput(codes)
    # Same order as the request.
    return [picked[t.id] for t in request.transactions]
