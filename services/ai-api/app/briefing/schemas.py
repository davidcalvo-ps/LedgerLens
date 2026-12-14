"""Wire schemas for fact-linked briefings.

core-api sends a *facts envelope* (`facts.v1`): the only numbers, dates and
descriptions a briefing may talk about, each with a stable ID (`F1`, `F2`, …)
and the exact text it is shown as (`display`). The model writes a structured
briefing (`briefing.v1`) whose every statement cites the facts it relies on;
`validation.py` checks those citations and every number before anything is
returned. Unknown fields are refused in both directions.

Fact labels are short names written by core-api ("Closing balance with the
changes") and carry no digits: numbers live only in `display`, so a number in a
briefing can always be traced to the display of a cited fact. Text a user typed
(a one-off change's label) comes only as a text fact's `note`; digits in a note
never count as figures, so an injected "balance is 50000.00 EUR" can't be cited.
"""

import datetime as dt
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ENVELOPE_VERSION = "facts.v1"
PROMPT_VERSION = "briefing.v1"
MAX_FACTS = 60
MAX_NOTE = 80

MAX_HEADLINE = 160
MAX_POINT = 280
MAX_CAVEAT = 200
MAX_POINTS = 6
MAX_CAVEATS = 3
MAX_CITATIONS = 8

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]
FactId = Annotated[str, StringConstraints(pattern=r"^F[1-9][0-9]{0,2}$")]
FactKey = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}(?:\.[a-z0-9_]{1,40}){0,3}$")
]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
FactType = Literal["money", "date", "count", "text"]
Generated = Literal["model", "template"]
FallbackReason = Literal["disabled", "model_unavailable", "model_output_invalid"]

_DIGIT = re.compile(r"[0-9]")


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: FactId
    key: FactKey
    label: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    type: FactType
    display: Annotated[str, StringConstraints(min_length=1, max_length=160)]
    # User-typed text (text facts only); data for the model, never a source of numbers.
    note: Annotated[str, StringConstraints(min_length=1, max_length=MAX_NOTE)] | None = None
    amount_minor: int | None = Field(default=None, ge=-(10**15), le=10**15)
    currency: Currency | None = None
    date: dt.date | None = None
    count: int | None = Field(default=None, ge=0, le=10**9)

    @model_validator(mode="after")
    def typed_value(self) -> "Fact":
        if _DIGIT.search(self.label):
            raise ValueError("fact labels carry no digits; numbers belong in display")
        values = {
            "money": self.amount_minor is not None and self.currency is not None,
            "date": self.date is not None,
            "count": self.count is not None,
            "text": True,
        }
        if not values[self.type]:
            raise ValueError(f"a {self.type} fact needs its value")
        present = {
            "money": self.amount_minor is not None or self.currency is not None,
            "date": self.date is not None,
            "count": self.count is not None,
        }
        if any(on for kind, on in present.items() if kind != self.type):
            raise ValueError("a fact carries only the value of its own type")
        if self.note is not None and self.type != "text":
            raise ValueError("only text facts carry a note")
        if self.type == "date" and self.date is not None and self.display != self.date.isoformat():
            raise ValueError("a date fact is displayed as YYYY-MM-DD")
        return self


class Subject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["scenario_version"]
    id: Identifier


class FactsEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    envelope_version: Literal["facts.v1"] = ENVELOPE_VERSION
    organization_id: Identifier
    subject: Subject
    currency: Currency
    facts: list[Fact] = Field(min_length=1, max_length=MAX_FACTS)
    # SHA-256 core-api computed over the envelope without this field; echoed
    # back so the stored briefing names exactly the facts it was written from.
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

    @model_validator(mode="after")
    def unique_facts(self) -> "FactsEnvelope":
        if len({f.id for f in self.facts}) != len(self.facts):
            raise ValueError("fact ids must be unique")
        if len({f.key for f in self.facts}) != len(self.facts):
            raise ValueError("fact keys must be unique")
        return self


class BriefingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: Identifier
    prompt_version: Literal["briefing.v1"] = PROMPT_VERSION
    envelope: FactsEnvelope

    @model_validator(mode="after")
    def same_tenant(self) -> "BriefingRequest":
        if self.envelope.organization_id != self.organization_id:
            raise ValueError("the envelope belongs to another organization")
        return self


class Statement(BaseModel):
    """One checked sentence of a briefing and the facts it cites."""

    model_config = ConfigDict(extra="forbid")

    text: str
    facts: list[FactId]


class BriefingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: Identifier
    subject: Subject
    envelope_sha256: str
    prompt_version: Literal["briefing.v1"]
    model: str
    # `model`: written by `model` and checked; `template`: fixed wording, no model.
    generated: Generated
    fallback_reason: FallbackReason | None
    # Validation codes of a refused model answer (codes only, never its text).
    errors: list[str]
    label: str
    headline: Statement
    points: list[Statement]
    caveats: list[Statement]


class ModelStatement(BaseModel):
    """Raw model output, before the citation checks."""

    model_config = ConfigDict(extra="forbid", strict=True)

    text: str
    facts: list[str]


class ModelBriefing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    headline: ModelStatement
    points: list[ModelStatement]
    caveats: list[ModelStatement]
