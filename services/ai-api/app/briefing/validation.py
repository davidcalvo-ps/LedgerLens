"""Citation checks on a model's briefing before it may leave the AI API.

The answer is refused as a whole (`InvalidBriefing`, codes only) when:

* it is not one JSON object of the `ModelBriefing` shape — `not_json` /
  `bad_shape` (Markdown fences and extra fields included);
* a statement is empty or too long, or there are no points / too many points
  or caveats — `empty_text` / `too_long` / `no_points` / `too_many_points` /
  `too_many_caveats`;
* the headline or a point cites no fact — `no_citation` (caveats may cite
  none); a statement cites more than `MAX_CITATIONS` — `too_many_citations`;
* a cited ID is not in the envelope (however it is spelled: `F0`, `f1`, a key,
  a full-width digit) — `unknown_fact`; or is cited twice in one statement —
  `duplicate_citation`;
* a number in a statement does not appear in the `display` of a fact *that
  statement* cites — `uncited_number`. Only `display` counts: digits in a
  text fact's `note` (a label the user typed) are never citable figures.
  Numbers are compared as written (`1250.00`, `2026-12-15`, `14`), signs
  aside, so `1250` does not match `1250.00` and a date must be written as the fact shows it;
* it holds a link, e-mail address or markup — `link` / `markup`; or invisible
  format/control characters — `hidden_characters`.

Text is NFKC-normalized first (full-width digits become plain digits before
they are checked) and whitespace is collapsed.
"""

import json
import re
import unicodedata

from pydantic import ValidationError

from .schemas import (
    MAX_CAVEAT,
    MAX_CAVEATS,
    MAX_CITATIONS,
    MAX_HEADLINE,
    MAX_POINT,
    MAX_POINTS,
    FactsEnvelope,
    ModelBriefing,
    ModelStatement,
    Statement,
)

# A date as the envelope writes it, else a digit run with `.`/`,` groups.
NUMBER = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]+(?:[.,][0-9]+)*")
_LINK = re.compile(r"https?://|www\.|[^\s@]+@[^\s@]+\.[A-Za-z]{2,}|\]\(|mailto:", re.IGNORECASE)
_MARKUP = re.compile(r"[<>`]|\*\*|__")
_SPACES = re.compile(r"\s+")


class InvalidBriefing(Exception):
    def __init__(self, codes: list[str]) -> None:
        super().__init__(", ".join(sorted(set(codes))))
        self.codes = sorted(set(codes))


def numbers_in(text: str) -> set[str]:
    return set(NUMBER.findall(text))


def normalize(text: str) -> tuple[str, bool]:
    """NFKC + collapsed whitespace; second value: hidden characters were present."""
    text = unicodedata.normalize("NFKC", text)
    hidden = any(
        not ch.isspace() and unicodedata.category(ch) in {"Cc", "Cf", "Co", "Cs", "Cn"}
        for ch in text
    )
    return _SPACES.sub(" ", text).strip(), hidden


def _statement(
    item: ModelStatement,
    envelope_numbers: dict[str, set[str]],
    *,
    limit: int,
    needs_citation: bool,
    codes: list[str],
) -> Statement:
    text, hidden = normalize(item.text)
    if hidden:
        codes.append("hidden_characters")
    if not text:
        codes.append("empty_text")
    if len(text) > limit:
        codes.append("too_long")
    if _LINK.search(text):
        codes.append("link")
    if _MARKUP.search(text):
        codes.append("markup")
    if needs_citation and not item.facts:
        codes.append("no_citation")
    if len(item.facts) > MAX_CITATIONS:
        codes.append("too_many_citations")
    if len(set(item.facts)) != len(item.facts):
        codes.append("duplicate_citation")
    cited: set[str] = set()
    for fact_id in item.facts:
        if fact_id not in envelope_numbers:
            codes.append("unknown_fact")
            continue
        cited |= envelope_numbers[fact_id]
    if numbers_in(text) - cited:
        codes.append("uncited_number")
    # Unknown IDs are already codes; keep them out so a malformed ID (`F0`,
    # `f1`, `F１`) refuses the answer instead of failing the `FactId` pattern.
    known = [fact_id for fact_id in dict.fromkeys(item.facts) if fact_id in envelope_numbers]
    return Statement(text=text, facts=known)


def check_briefing(
    raw: str, envelope: FactsEnvelope
) -> tuple[Statement, list[Statement], list[Statement]]:
    """Parse and check `raw`; returns `(headline, points, caveats)`."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise InvalidBriefing(["not_json"]) from None
    try:
        output = ModelBriefing.model_validate(data)
    except ValidationError:
        raise InvalidBriefing(["bad_shape"]) from None

    envelope_numbers = {fact.id: numbers_in(fact.display) for fact in envelope.facts}
    codes: list[str] = []
    if not output.points:
        codes.append("no_points")
    if len(output.points) > MAX_POINTS:
        codes.append("too_many_points")
    if len(output.caveats) > MAX_CAVEATS:
        codes.append("too_many_caveats")
    headline = _statement(
        output.headline, envelope_numbers, limit=MAX_HEADLINE, needs_citation=True, codes=codes
    )
    points = [
        _statement(p, envelope_numbers, limit=MAX_POINT, needs_citation=True, codes=codes)
        for p in output.points
    ]
    caveats = [
        _statement(c, envelope_numbers, limit=MAX_CAVEAT, needs_citation=False, codes=codes)
        for c in output.caveats
    ]
    if codes:
        raise InvalidBriefing(codes)
    return headline, points, caveats
