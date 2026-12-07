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


class ChangesRefused(Exception):
    def __init__(self, index: int, code: str, message: str) -> None:
        super().__init__(message)
        self.error = {"index": index, "code": code, "message": message}


def changes_from_request(raw, currency: str):
    """Turn one-off `amount` decimal strings into `amount_minor`.

    Money comes in as decimal strings only (as everywhere in the API), so a
    client cannot send floats or minor units by mistake. Everything else is
    checked by the overlay engine.
    """
    if not isinstance(raw, list):
        return raw
    out = []
    for index, change in enumerate(raw):
        if isinstance(change, dict) and change.get("type") == "one_off":
            change = dict(change)
            if "amount_minor" in change:
                raise ChangesRefused(index, "unknown_field", "Send amount as a decimal string.")
            amount = change.pop("amount", None)
            if not isinstance(amount, str):
                raise ChangesRefused(index, "invalid_amount", "Send amount as a decimal string.")
            try:
                change["amount_minor"] = to_minor(amount.strip(), currency)
            except MoneyError:
                raise ChangesRefused(
                    index, "invalid_amount", f'Enter an exact amount in {currency}, e.g. "1200.00".'
                ) from None
        out.append(change)
    return out


def changes_for_response(changes: list[dict], currency: str) -> list[dict]:
    return [
        {**c, "amount": decimal_string(c["amount_minor"], currency)}
        if c["type"] == "one_off"
        else c
        for c in changes
    ]


class ScenarioCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, trim_whitespace=True)
    changes = serializers.JSONField()


class ScenarioVersionSerializer(serializers.Serializer):
    base_version = serializers.IntegerField(min_value=1)
    changes = serializers.JSONField()


class ScenarioPreviewSerializer(serializers.Serializer):
    changes = serializers.JSONField()


def comparison_out(comparison: dict) -> dict:
    c = comparison["currency"]
    return {
        **comparison,
        "closing_difference": _money(comparison["closing_difference_minor"], c),
        "lowest_difference": _money(comparison["lowest_difference_minor"], c),
    }


def scenario_summary(scenario) -> dict:
    return {
        "id": str(scenario.id),
        "name": scenario.name,
        "snapshot_id": str(scenario.snapshot_id),
        "current_version": scenario.current_version,
        "created_at": scenario.created_at.isoformat(),
        "updated_at": scenario.updated_at.isoformat(),
    }


def version_summary(version, currency: str) -> dict:
    return {
        "version": version.version,
        "policy_version": version.policy_version,
        "changes": changes_for_response(version.changes, currency),
        "changes_sha256": version.changes_sha256,
        "result_sha256": version.result_sha256,
        "closing": _money(version.closing_minor, currency),
        "lowest_balance": _money(version.lowest_balance_minor, currency),
        "lowest_balance_date": version.lowest_balance_date.isoformat(),
        "low_cash_date": version.low_cash_date.isoformat() if version.low_cash_date else None,
        "created_at": version.created_at.isoformat(),
    }


def scenario_detail(scenario, version, comparison: dict) -> dict:
    currency = scenario.snapshot.currency
    return {
        **scenario_summary(scenario),
        "snapshot": snapshot_summary(scenario.snapshot),
        "version": version_summary(version, currency),
        "comparison": comparison_out(comparison),
    }
