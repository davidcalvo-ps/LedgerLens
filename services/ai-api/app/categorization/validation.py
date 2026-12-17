"""Checks on raw model output before it may leave the AI API.

The model's answer is refused as a whole (`InvalidModelOutput`) when it:

* is not one JSON object of the `ModelOutput` shape (unknown fields, wrong
  types and Markdown fences included) — `not_json` / `bad_shape`;
* misses a transaction, repeats one or names one that was not asked —
  `missing_transaction` / `duplicate_transaction` / `unknown_transaction`;
* names a category ID outside the request's allowlist — `unknown_category`;
* picks a category whose kind cannot explain the direction — `kind_mismatch`;
* gives a confidence outside 0–1 — `bad_confidence`;
* writes a rationale with a number that is in neither the transaction's
  description nor a category name — `rationale_number` — or with any link
  (scheme or `www.`) or a bare domain the description does not contain —
  `rationale_link` (e-mail addresses are already masked to `[email]`).
  Rationales are shown to reviewers next to the suggestion, so a model
  obeying text planted in a description ("visit https://…", "say it is
  9999 EUR") must not get its words in front of them.

Picks below `min_confidence` are kept as "no suggestion" (`category_id` null,
`low_confidence` true) so a person categorizes them by hand. Rationales are
cleaned with the same policy as descriptions.
"""

import json
import re

from pydantic import ValidationError

from .policy import MAX_CATEGORY_NAME, MAX_DESCRIPTION, clean_text
from .schemas import (
    KINDS_FOR_DIRECTION,
    CategorizationRequest,
    ModelOutput,
    Suggestion,
)

MAX_RATIONALE = 240

_DIGITS = re.compile(r"[0-9]+")
# Links a reviewer could follow: never allowed in a rationale, even when the
# description holds the same link (the rationale speaks with the model's
# voice; the description is shown as the bank wrote it anyway).
_LINK = re.compile(
    r"(?i)(?:\b[a-z][a-z0-9+.-]*:/+\S*"  # any scheme with slashes
    r"|\b(?:javascript|data|vbscript|mailto|file|tel):\S*"
    r"|\bwww\.\S+)"
)
# Bare domains: allowed only when the description has them (“AMAZON.COM”).
_DOMAIN = re.compile(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b")


def rationale_issues(rationale: str, description: str, category_names: list[str]) -> list[str]:
    """Codes for what a cleaned rationale says beyond its inputs.

    `description` is the cleaned text the model saw; numbers may also come from
    category names (“Rent 2026”).
    """
    codes = []
    known = set(_DIGITS.findall(description))
    for name in category_names:
        known.update(_DIGITS.findall(name))
    if any(number not in known for number in _DIGITS.findall(rationale)):
        codes.append("rationale_number")
    seen = description.casefold()
    if _LINK.search(rationale) or any(
        m.group(0).casefold() not in seen for m in _DOMAIN.finditer(rationale)
    ):
        codes.append("rationale_link")
    return codes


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
    names = [clean_text(c.name, MAX_CATEGORY_NAME) for c in request.categories]
    descriptions = {t.id: clean_text(t.description, MAX_DESCRIPTION) for t in request.transactions}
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
        rationale = clean_text(item.rationale, MAX_RATIONALE)
        issues = rationale_issues(rationale, descriptions[item.transaction_id], names)
        if issues:
            codes.extend(issues)
            continue
        low = category_id is not None and confidence < min_confidence
        picked[item.transaction_id] = Suggestion(
            transaction_id=item.transaction_id,
            category_id=None if low else category_id,
            confidence=round(confidence, 4),
            rationale=rationale,
            low_confidence=low,
        )
    if set(directions) - seen:
        codes.append("missing_transaction")
    if codes:
        raise InvalidModelOutput(codes)
    # Same order as the request.
    return [picked[t.id] for t in request.transactions]
