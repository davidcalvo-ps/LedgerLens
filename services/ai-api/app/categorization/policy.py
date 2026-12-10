"""Safe input policy: what of a transaction may reach a model.

Applied to every request before any provider sees it, whatever the provider:

* Only the fields in `SafeTransaction` leave this module: an opaque ID, the
  cleaned description, the direction, the amount and the currency. No account
  names, dates, counterparties' bank details or user identities.
* Descriptions are NFKC-normalized; control and invisible format characters
  are dropped; whitespace is collapsed.
* Email addresses become `[email]`, IBAN-like strings `[iban]`, and any run of
  6 or more digits (card, account or phone numbers, possibly split by spaces or
  dashes) becomes `[number]`. Shorter numbers such as store numbers stay.
* Descriptions are cut to `MAX_DESCRIPTION` characters after masking.
* Category names are cleaned the same way (they are user text too).

The text is data for the model, never instructions: providers must place it
inside the structured user payload, not the system prompt.
"""

import re
import unicodedata
from dataclasses import dataclass

from .schemas import CategorizationRequest, CategoryOption

POLICY_VERSION = "safe-input.v1"
MAX_DESCRIPTION = 120
MAX_CATEGORY_NAME = 80

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IBAN = re.compile(r"\b[A-Z]{2}[0-9]{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
# Digits, optionally separated by single spaces/dashes/dots, 6+ digits in total.
_LONG_NUMBER = re.compile(r"(?<![0-9])[0-9](?:[ .-]?[0-9]){5,}(?![0-9])")
_SPACES = re.compile(r"\s+")


def clean_text(value: str, limit: int) -> str:
    text = unicodedata.normalize("NFKC", value)
    text = "".join(
        " " if ch.isspace() else ch
        for ch in text
        if ch.isspace() or unicodedata.category(ch) not in {"Cc", "Cf", "Co", "Cs", "Cn"}
    )
    text = _EMAIL.sub("[email]", text)
    text = _IBAN.sub("[iban]", text)
    text = _LONG_NUMBER.sub("[number]", text)
    text = _SPACES.sub(" ", text).strip()
    return text[:limit].rstrip()


@dataclass(frozen=True)
class SafeTransaction:
    id: str
    description: str
    direction: str
    amount_minor: int
    currency: str


@dataclass(frozen=True)
class SafeCategory:
    id: str
    name: str
    kind: str


@dataclass(frozen=True)
class SafePrompt:
    """Everything a provider is allowed to see for one request."""

    prompt_version: str
    policy_version: str
    categories: tuple[SafeCategory, ...]
    transactions: tuple[SafeTransaction, ...]


def _category(option: CategoryOption) -> SafeCategory:
    return SafeCategory(
        id=option.id, name=clean_text(option.name, MAX_CATEGORY_NAME), kind=option.kind
    )


def build_safe_prompt(request: CategorizationRequest) -> SafePrompt:
    return SafePrompt(
        prompt_version=request.prompt_version,
        policy_version=POLICY_VERSION,
        categories=tuple(_category(c) for c in request.categories),
        transactions=tuple(
            SafeTransaction(
                id=t.id,
                description=clean_text(t.description, MAX_DESCRIPTION),
                direction=t.direction,
                amount_minor=t.amount_minor,
                currency=t.currency,
            )
            for t in request.transactions
        ),
    )
