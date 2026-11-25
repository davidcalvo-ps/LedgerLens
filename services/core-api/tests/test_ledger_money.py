from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

import pytest

from modules.ledger.money import (
    MAX_MINOR,
    CurrencyMismatch,
    InexactAmount,
    Money,
    MoneyError,
    UnsupportedCurrency,
    sum_money,
    to_decimal,
    to_minor,
)


@pytest.mark.parametrize(
    ("amount", "currency", "minor"),
    [
        ("12.34", "EUR", 1234),
        (Decimal("-0.01"), "EUR", -1),
        ("12.30", "USD", 1230),
        ("12.3", "USD", 1230),
        (7, "GBP", 700),
        ("1500", "JPY", 1500),
        ("1.234", "KWD", 1234),
        ("0", "EUR", 0),
    ],
)
def test_exact_amounts_convert_to_minor_units(amount, currency, minor) -> None:
    assert to_minor(amount, currency) == minor


@pytest.mark.parametrize(
    ("amount", "currency"), [("12.345", "EUR"), ("0.5", "JPY"), ("1.2345", "KWD")]
)
def test_extra_precision_is_rejected_without_a_rounding_rule(amount, currency) -> None:
    with pytest.raises(InexactAmount):
        to_minor(amount, currency)


def test_rounding_happens_only_when_named() -> None:
    assert to_minor("0.125", "EUR", rounding=ROUND_HALF_EVEN) == 12
    assert to_minor("0.135", "EUR", rounding=ROUND_HALF_EVEN) == 14
    assert to_minor("0.125", "EUR", rounding=ROUND_HALF_UP) == 13
    assert to_minor("-0.125", "EUR", rounding=ROUND_HALF_UP) == -13


@pytest.mark.parametrize("bad", [0.1, True, "abc", "NaN", "Infinity", None])
def test_non_decimal_inputs_are_rejected(bad) -> None:
    with pytest.raises(MoneyError):
        to_minor(bad, "EUR")


@pytest.mark.parametrize("currency", ["eur", "EURO", "XYZ", "", None])
def test_unknown_or_malformed_currencies_are_rejected(currency) -> None:
    with pytest.raises(UnsupportedCurrency):
        to_minor("1", currency)


def test_round_trip_is_exact() -> None:
    assert to_decimal(1234, "EUR") == Decimal("12.34")
    assert to_decimal(-1, "EUR") == Decimal("-0.01")
    assert to_decimal(1500, "JPY") == Decimal("1500")
    assert to_decimal(to_minor("98765.43", "EUR"), "EUR") == Decimal("98765.43")


def test_tenth_plus_two_tenths_is_exactly_three_tenths() -> None:
    assert Money.of("0.1", "EUR") + Money.of("0.2", "EUR") == Money.of("0.3", "EUR")


def test_amounts_must_fit_a_bigint() -> None:
    assert Money(MAX_MINOR, "EUR").amount_minor == MAX_MINOR
    with pytest.raises(MoneyError):
        Money(MAX_MINOR + 1, "EUR")
    with pytest.raises(MoneyError):
        Money(MAX_MINOR, "EUR") + Money(1, "EUR")


def test_minor_amounts_must_be_integers() -> None:
    with pytest.raises(MoneyError):
        Money(Decimal("1.5"), "EUR")  # type: ignore[arg-type]
    with pytest.raises(MoneyError):
        Money(True, "EUR")  # type: ignore[arg-type]


def test_mixing_currencies_is_an_error() -> None:
    eur, usd = Money(100, "EUR"), Money(100, "USD")
    with pytest.raises(CurrencyMismatch):
        eur + usd
    with pytest.raises(CurrencyMismatch):
        eur - usd
    with pytest.raises(CurrencyMismatch):
        assert eur < usd
    with pytest.raises(CurrencyMismatch):
        sum_money([eur, usd], "EUR")
    with pytest.raises(CurrencyMismatch):
        sum_money([usd], "EUR")


def test_sum_and_ordering_in_one_currency() -> None:
    values = [Money.of("10.00", "EUR"), Money.of("-2.50", "EUR"), Money.of("0.01", "EUR")]
    assert sum_money(values, "EUR") == Money(751, "EUR")
    assert sum_money([], "EUR") == Money.zero("EUR")
    assert Money(1, "EUR") < Money(2, "EUR") <= Money(2, "EUR")
    assert -Money(5, "EUR") == Money(-5, "EUR")
    assert str(Money(-1205, "EUR")) == "-12.05 EUR"
