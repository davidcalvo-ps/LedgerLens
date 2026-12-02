"""Exact money values.

Amounts are stored as integer minor units (cents for EUR) together with an ISO
4217 currency code. Floats are rejected outright, decimals are converted only
when they fit the currency's minor unit exactly, and rounding happens only when
the caller asks for it by name. Adding or comparing two different currencies is
an error: LedgerLens has no FX conversion in the MVP.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

# Minor-unit exponents for the currencies the MVP accepts. Kept explicit so an
# unknown code fails loudly instead of silently assuming two decimals.
MINOR_UNITS: dict[str, int] = {
    "EUR": 2,
    "USD": 2,
    "GBP": 2,
    "CHF": 2,
    "CAD": 2,
    "AUD": 2,
    "MXN": 2,
    "COP": 2,
    "SEK": 2,
    "JPY": 0,
    "KWD": 3,
}

# Largest magnitude a PostgreSQL bigint column can hold.
MAX_MINOR = 2**63 - 1

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class MoneyError(ValueError):
    """A money value or operation that would lose or invent precision."""


class UnsupportedCurrency(MoneyError):
    pass


class CurrencyMismatch(MoneyError):
    pass


class InexactAmount(MoneyError):
    pass


def minor_unit_exponent(currency: str) -> int:
    if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
        raise UnsupportedCurrency(f"{currency!r} is not an upper-case ISO 4217 code")
    try:
        return MINOR_UNITS[currency]
    except KeyError:
        raise UnsupportedCurrency(f"{currency} is not supported yet") from None


def check_minor(amount_minor: int) -> int:
    # bool is an int subclass; True cents is never what the caller meant.
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int):
        raise MoneyError(f"minor-unit amounts must be integers, got {type(amount_minor).__name__}")
    if abs(amount_minor) > MAX_MINOR:
        raise MoneyError("amount does not fit a 64-bit integer")
    return amount_minor


def to_minor(amount: Decimal | int | str, currency: str, rounding: str | None = None) -> int:
    """Convert a major-unit amount (``Decimal("12.34")``) to minor units.

    Raises `InexactAmount` when the value has more decimals than the currency
    allows, unless a `decimal` rounding mode (e.g. ``ROUND_HALF_EVEN``) is given.
    """
    if isinstance(amount, float):
        raise MoneyError("floats are not accepted for money; pass a Decimal or string")
    if isinstance(amount, bool):
        raise MoneyError("booleans are not money")
    exponent = minor_unit_exponent(currency)
    try:
        value = Decimal(amount)
    except (InvalidOperation, TypeError, ValueError):
        raise MoneyError(f"{amount!r} is not a decimal amount") from None
    if not value.is_finite():
        raise MoneyError("amount must be finite")
    scaled = value.scaleb(exponent)
    integral = scaled.to_integral_value(rounding=rounding or ROUND_HALF_EVEN)
    if integral != scaled and rounding is None:
        raise InexactAmount(f"{amount} has more than {exponent} decimals for {currency}")
    return check_minor(int(integral))


def to_decimal(amount_minor: int, currency: str) -> Decimal:
    exponent = minor_unit_exponent(currency)
    return Decimal(check_minor(amount_minor)).scaleb(-exponent)


@dataclass(frozen=True, slots=True)
class Money:
    amount_minor: int
    currency: str

    def __post_init__(self) -> None:
        minor_unit_exponent(self.currency)
        check_minor(self.amount_minor)

    @classmethod
    def zero(cls, currency: str) -> Money:
        return cls(0, currency)

    @classmethod
    def of(cls, amount: Decimal | int | str, currency: str, rounding: str | None = None) -> Money:
        return cls(to_minor(amount, currency, rounding), currency)

    @property
    def amount(self) -> Decimal:
        return to_decimal(self.amount_minor, self.currency)

    def _same_currency(self, other: object) -> Money:
        if not isinstance(other, Money):
            raise TypeError(f"cannot combine Money with {type(other).__name__}")
        if other.currency != self.currency:
            raise CurrencyMismatch(f"cannot combine {self.currency} with {other.currency}")
        return other

    def __add__(self, other: Money) -> Money:
        return Money(self.amount_minor + self._same_currency(other).amount_minor, self.currency)

    def __sub__(self, other: Money) -> Money:
        return Money(self.amount_minor - self._same_currency(other).amount_minor, self.currency)

    def __neg__(self) -> Money:
        return Money(-self.amount_minor, self.currency)

    def __lt__(self, other: Money) -> bool:
        return self.amount_minor < self._same_currency(other).amount_minor

    def __le__(self, other: Money) -> bool:
        return self.amount_minor <= self._same_currency(other).amount_minor

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}"


def sum_money(values, currency: str) -> Money:
    """Sum `Money` values that must all be in `currency` (empty → zero)."""
    total = Money.zero(currency)
    for value in values:
        total = total + value
    return total
