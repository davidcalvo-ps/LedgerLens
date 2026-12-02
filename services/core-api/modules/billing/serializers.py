"""Wire format of the billing API.

Money comes in as a decimal *string* in the document's currency (`"1250.00"`)
and is converted exactly; JSON numbers are refused so a float never decides an
amount. Money goes out as `*_minor` integers plus decimal strings, like the
ledger API.
"""

from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from modules.ledger.money import MoneyError, minor_unit_exponent, to_minor
from modules.ledger.serializers import decimal_string

from .models import Bill, BillingEvent, Customer, Invoice, Payment, Vendor
from .services import MAX_CALENDAR_DAYS, LineInput
from .states import BillStatus, InvoiceStatus

MAX_LINES = 100
MAX_QUANTITY = 1_000_000


def validate_currency(value: str) -> str:
    try:
        minor_unit_exponent(value)
    except MoneyError:
        raise serializers.ValidationError("Use a supported ISO 4217 code, e.g. EUR.") from None
    return value


class AmountField(serializers.Field):
    """A positive decimal string; converted to minor units in `validate`."""

    default_error_messages = {
        "type": 'Send the amount as a decimal string, e.g. "125.50".',
    }

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("type")
        return data.strip()

    def to_representation(self, value):
        return value


def amount_to_minor(raw: str, currency: str, field: str) -> int:
    try:
        minor = to_minor(raw, currency)
    except MoneyError:
        exponent = minor_unit_exponent(currency)
        raise serializers.ValidationError(
            {field: [f"Enter an amount with at most {exponent} decimals for {currency}."]}
        ) from None
    if minor <= 0:
        raise serializers.ValidationError({field: ["Must be more than zero."]})
    return minor


# --- counterparties ----------------------------------------------------------


class _CounterpartySerializer(serializers.ModelSerializer):
    class Meta:
        fields = ["id", "name", "email", "is_archived"]
        read_only_fields = ["id", "is_archived"]

    def validate_name(self, value: str) -> str:
        value = value.strip()
        model = self.Meta.model
        if model.objects.filter(
            organization=self.context["organization"], name__iexact=value
        ).exists():
            raise serializers.ValidationError("This name is already in use.")
        return value


class CustomerSerializer(_CounterpartySerializer):
    class Meta(_CounterpartySerializer.Meta):
        model = Customer


class VendorSerializer(_CounterpartySerializer):
    class Meta(_CounterpartySerializer.Meta):
        model = Vendor


def _counterparty(model, organization, pk, field: str):
    found = model.objects.filter(organization=organization, pk=pk, is_archived=False).first()
    if found is None:
        # Another organization's id looks exactly like an unknown one.
        raise serializers.ValidationError({field: ["Unknown or archived."]})
    return found


# --- output ------------------------------------------------------------------


def money_fields(prefix: str, amount_minor: int, currency: str) -> dict:
    return {f"{prefix}_minor": amount_minor, prefix: decimal_string(amount_minor, currency)}


class BillingEventSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()

    class Meta:
        model = BillingEvent
        fields = [
            "id",
            "event",
            "from_status",
            "to_status",
            "version",
            "amount_minor",
            "payment",
            "note",
            "actor",
            "created_at",
        ]

    def get_actor(self, event: BillingEvent) -> str | None:
        return event.actor.get_username() if event.actor else None


class PaymentSerializer(serializers.ModelSerializer):
    amount = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = ["id", "amount_minor", "amount", "currency", "paid_on", "reference", "created_at"]

    def get_amount(self, payment: Payment) -> str:
        return decimal_string(payment.amount_minor, payment.currency)


def _document_money(document) -> dict:
    return {
        **money_fields("total", document.total_minor, document.currency),
        **money_fields("paid", document.paid_minor, document.currency),
        **money_fields("outstanding", document.outstanding_minor, document.currency),
    }


def invoice_payload(invoice: Invoice, detail: bool = False) -> dict:
    body = {
        "id": str(invoice.id),
        "number": invoice.number,
        "status": invoice.status,
        "customer": {"id": str(invoice.customer_id), "name": invoice.customer.name},
        "currency": invoice.currency,
        "issue_date": invoice.issue_date.isoformat(),
        "due_date": invoice.due_date.isoformat(),
        **_document_money(invoice),
        "memo": invoice.memo,
        "version": invoice.version,
        "sent_at": invoice.sent_at,
        "voided_at": invoice.voided_at,
        "void_reason": invoice.void_reason,
        "created_at": invoice.created_at,
    }
    if detail:
        body["lines"] = [
            {
                "position": line.position,
                "description": line.description,
                "quantity": line.quantity,
                **money_fields("unit_price", line.unit_price_minor, invoice.currency),
                **money_fields("amount", line.amount_minor, invoice.currency),
            }
            for line in invoice.lines.all()
        ]
        body["payments"] = PaymentSerializer(invoice.payments.all(), many=True).data
        body["events"] = BillingEventSerializer(
            invoice.events.select_related("actor"), many=True
        ).data
    return body


def bill_payload(bill: Bill, detail: bool = False) -> dict:
    body = {
        "id": str(bill.id),
        "reference": bill.reference,
        "description": bill.description,
        "status": bill.status,
        "vendor": {"id": str(bill.vendor_id), "name": bill.vendor.name},
        "currency": bill.currency,
        "bill_date": bill.bill_date.isoformat(),
        "due_date": bill.due_date.isoformat(),
        **_document_money(bill),
        "version": bill.version,
        "approved_at": bill.approved_at,
        "voided_at": bill.voided_at,
        "void_reason": bill.void_reason,
        "created_at": bill.created_at,
    }
    if detail:
        body["payments"] = PaymentSerializer(bill.payments.all(), many=True).data
        body["events"] = BillingEventSerializer(bill.events.select_related("actor"), many=True).data
    return body


# --- invoice input -----------------------------------------------------------


class InvoiceLineInputSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=200)
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_QUANTITY)
    unit_price = AmountField()


class InvoiceInputSerializer(serializers.Serializer):
    """Create (all fields) or edit a draft (`partial=True`, plus `version`)."""

    customer = serializers.UUIDField()
    currency = serializers.CharField(max_length=3, validators=[validate_currency])
    issue_date = serializers.DateField()
    due_date = serializers.DateField()
    memo = serializers.CharField(max_length=500, required=False, allow_blank=True)
    lines = InvoiceLineInputSerializer(many=True, allow_empty=False, max_length=MAX_LINES)
    version = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        if self.partial and "version" not in attrs:
            raise serializers.ValidationError({"version": ["Send the version you edited."]})
        instance: Invoice | None = self.context.get("invoice")
        if "customer" in attrs:
            attrs["customer"] = _counterparty(
                Customer, self.context["organization"], attrs["customer"], "customer"
            )
        currency = attrs.get("currency") or instance.currency
        issue = attrs.get("issue_date") or instance.issue_date
        due = attrs.get("due_date") or instance.due_date
        if due < issue:
            raise serializers.ValidationError({"due_date": ["Must be on or after the issue date."]})
        if "lines" in attrs:
            attrs["lines"] = [
                LineInput(
                    description=line["description"].strip(),
                    quantity=line["quantity"],
                    unit_price_minor=amount_to_minor(
                        line["unit_price"], currency, f"lines[{i}].unit_price"
                    ),
                )
                for i, line in enumerate(attrs["lines"])
            ]
        elif "currency" in attrs and instance is not None:
            # Changing currency re-reads the stored prices in the new currency;
            # require them to be sent again so nothing is silently rescaled.
            raise serializers.ValidationError(
                {"lines": ["Send the lines again when changing the currency."]}
            )
        return attrs


# --- bill input --------------------------------------------------------------


class BillInputSerializer(serializers.Serializer):
    vendor = serializers.UUIDField()
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True)
    description = serializers.CharField(max_length=200)
    currency = serializers.CharField(max_length=3, validators=[validate_currency])
    bill_date = serializers.DateField()
    due_date = serializers.DateField()
    total = AmountField()
    version = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        if self.partial and "version" not in attrs:
            raise serializers.ValidationError({"version": ["Send the version you edited."]})
        instance: Bill | None = self.context.get("bill")
        if "vendor" in attrs:
            attrs["vendor"] = _counterparty(
                Vendor, self.context["organization"], attrs["vendor"], "vendor"
            )
        if "reference" in attrs:
            attrs["reference"] = attrs["reference"].strip()
        currency = attrs.get("currency") or instance.currency
        start = attrs.get("bill_date") or instance.bill_date
        due = attrs.get("due_date") or instance.due_date
        if due < start:
            raise serializers.ValidationError({"due_date": ["Must be on or after the bill date."]})
        if "total" in attrs:
            attrs["total_minor"] = amount_to_minor(attrs.pop("total"), currency, "total")
        elif "currency" in attrs and instance is not None:
            raise serializers.ValidationError(
                {"total": ["Send the total again when changing the currency."]}
            )
        return attrs


# --- actions, payments, filters ----------------------------------------------


class ActionSerializer(serializers.Serializer):
    version = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class PaymentInputSerializer(serializers.Serializer):
    amount = AmountField()
    paid_on = serializers.DateField()
    reference = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")


class DocumentFilterSerializer(serializers.Serializer):
    status = serializers.CharField(required=False)
    due_from = serializers.DateField(required=False)
    due_to = serializers.DateField(required=False)
    counterparty = serializers.UUIDField(required=False)

    def validate_status(self, value: str) -> list[str]:
        allowed = set(self.context["statuses"])
        values = [v for v in value.split(",") if v]
        unknown = [v for v in values if v not in allowed]
        if unknown or not values:
            raise serializers.ValidationError(f"Use one or more of: {', '.join(sorted(allowed))}.")
        return values


INVOICE_STATUSES = InvoiceStatus.values
BILL_STATUSES = BillStatus.values


class CalendarFilterSerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    as_of = serializers.DateField(required=False)

    def validate(self, attrs):
        as_of = attrs.get("as_of") or timezone.localdate()
        start = attrs.get("date_from") or as_of
        end = attrs.get("date_to") or start + timedelta(days=30)
        if end < start:
            raise serializers.ValidationError({"date_to": ["Must be on or after date_from."]})
        if (end - start).days + 1 > MAX_CALENDAR_DAYS:
            raise serializers.ValidationError(
                {"date_to": [f"The window can span at most {MAX_CALENDAR_DAYS} days."]}
            )
        return {"date_from": start, "date_to": end, "as_of": as_of}
