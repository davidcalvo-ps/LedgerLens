from rest_framework import serializers

from modules.ledger.money import MINOR_UNITS, MoneyError, to_minor
from modules.ledger.serializers import decimal_string

from .engine import MAX_HORIZON_DAYS, MIN_HORIZON_DAYS


class ForecastRequestSerializer(serializers.Serializer):
    currency = serializers.CharField(required=False, max_length=3)
    as_of = serializers.DateField(required=False)
    horizon_days = serializers.IntegerField(
        required=False, default=30, min_value=MIN_HORIZON_DAYS, max_value=MAX_HORIZON_DAYS
    )
    # Decimal string in the forecast currency, e.g. "5000.00"; default 0.
    low_cash_threshold = serializers.CharField(required=False, max_length=32)

    def __init__(self, *args, default_currency: str, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.default_currency = default_currency

    def validate_currency(self, value: str) -> str:
        if value not in MINOR_UNITS:
            raise serializers.ValidationError("Use a supported ISO 4217 code, e.g. EUR.")
        return value

    def validate(self, attrs):
        currency = attrs.get("currency") or self.default_currency
        raw = attrs.pop("low_cash_threshold", None)
        threshold = 0
        if raw is not None:
            if not isinstance(self.initial_data.get("low_cash_threshold"), str):
                raise serializers.ValidationError(
                    {"low_cash_threshold": ["Send the amount as a decimal string."]}
                )
            try:
                threshold = to_minor(raw.strip(), currency)
            except MoneyError:
                raise serializers.ValidationError(
                    {
                        "low_cash_threshold": [
                            f'Enter an exact amount in {currency}, e.g. "5000.00".'
                        ]
                    }
                ) from None
        return {**attrs, "currency": currency, "low_cash_threshold_minor": threshold}


def _money(amount_minor: int | None, currency: str) -> dict | None:
    if amount_minor is None:
        return None
    return {"minor": amount_minor, "amount": decimal_string(amount_minor, currency)}


def snapshot_summary(snapshot) -> dict:
    c = snapshot.currency
    return {
        "id": str(snapshot.id),
        "version": snapshot.version,
        "policy_version": snapshot.policy_version,
        "currency": c,
        "as_of": snapshot.as_of.isoformat(),
        "horizon_days": snapshot.horizon_days,
        "opening": _money(snapshot.opening_minor, c),
        "closing": _money(snapshot.closing_minor, c),
        "lowest_balance": _money(snapshot.lowest_balance_minor, c),
        "lowest_balance_date": snapshot.lowest_balance_date.isoformat(),
        "low_cash_threshold": _money(snapshot.low_cash_threshold_minor, c),
        "low_cash_date": snapshot.low_cash_date.isoformat() if snapshot.low_cash_date else None,
        "inputs_sha256": snapshot.inputs_sha256,
        "result_sha256": snapshot.result_sha256,
        "created_at": snapshot.created_at.isoformat(),
    }


def snapshot_detail(snapshot) -> dict:
    result = snapshot.result
    return {
        **snapshot_summary(snapshot),
        "first_day": result["first_day"],
        "last_day": result["last_day"],
        "inflows_minor": result["inflows_minor"],
        "outflows_minor": result["outflows_minor"],
        "overdue": result["overdue"],
        "beyond_horizon": result["beyond_horizon"],
        "excluded": result["excluded"],
        "notes": snapshot.inputs.get("notes", []),
        "days": result["days"],
    }
