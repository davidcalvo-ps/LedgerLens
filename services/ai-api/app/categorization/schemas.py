"""Wire schemas for transaction categorization (prompt version `categorize.v1`).

core-api sends one organization's uncategorized transactions together with the
only category IDs the model may choose from (the allowlist). The answer names a
category ID from that list or `null`; it never creates categories and never
touches the ledger. Unknown fields are refused in both directions.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

PROMPT_VERSION = "categorize.v1"
MAX_TRANSACTIONS = 50
MAX_CATEGORIES = 200

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]
CategoryKind = Literal["income", "expense", "transfer", "equity"]
Direction = Literal["in", "out"]

# Which category kinds can explain money moving in each direction.
KINDS_FOR_DIRECTION: dict[str, frozenset[str]] = {
    "in": frozenset({"income", "transfer", "equity"}),
    "out": frozenset({"expense", "transfer", "equity"}),
}


class CategoryOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier
    name: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    kind: CategoryKind


class TransactionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier
    description: Annotated[str, StringConstraints(max_length=200)]
    direction: Direction
    amount_minor: int = Field(gt=0, le=10**15)
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class CategorizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: Identifier
    prompt_version: Literal["categorize.v1"] = PROMPT_VERSION
    categories: list[CategoryOption] = Field(min_length=1, max_length=MAX_CATEGORIES)
    transactions: list[TransactionInput] = Field(min_length=1, max_length=MAX_TRANSACTIONS)

    @model_validator(mode="after")
    def unique_ids(self) -> "CategorizationRequest":
        if len({c.id for c in self.categories}) != len(self.categories):
            raise ValueError("category ids must be unique")
        if len({t.id for t in self.transactions}) != len(self.transactions):
            raise ValueError("transaction ids must be unique")
        return self


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_id: Identifier
    category_id: Identifier | None
    confidence: float = Field(ge=0, le=1)
    rationale: Annotated[str, StringConstraints(max_length=240)]
    # True when the model's pick was dropped for being below the confidence floor.
    low_confidence: bool = False


class CategorizationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: Identifier
    model: str
    prompt_version: Literal["categorize.v1"]
    suggestions: list[Suggestion]


class ModelSuggestion(BaseModel):
    """One item of the raw model output, before the allowlist checks."""

    model_config = ConfigDict(extra="forbid", strict=True)

    transaction_id: str
    category_id: str | None
    confidence: float | int
    rationale: str


class ModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    suggestions: list[ModelSuggestion]
