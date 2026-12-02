"""Wire format of the ledger API.

Amounts go out twice: `*_minor` as an integer number of minor units (exact,
what clients should compute with) and the same value as a decimal string
(`"1234.50"`) for display and for clients whose numbers are IEEE doubles.
Neither is ever a float.
"""

from rest_framework import serializers

from .models import BankAccount, BankAccountKind, Category, CategoryKind, JournalEntry, Transaction
from .money import MoneyError, minor_unit_exponent, to_decimal

SORTABLE_TRANSACTION_FIELDS = ("posted_on", "amount_minor", "description")
TRANSACTION_ORDERINGS = frozenset(
    prefix + field for field in SORTABLE_TRANSACTION_FIELDS for prefix in ("", "-")
)
MAX_SEARCH_LENGTH = 100


def decimal_string(amount_minor: int, currency: str) -> str:
    exponent = minor_unit_exponent(currency)
    return f"{to_decimal(amount_minor, currency):.{exponent}f}"


class BankAccountSerializer(serializers.ModelSerializer):
    balance_minor = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()
    transaction_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = BankAccount
        fields = [
            "id",
            "display_name",
            "kind",
            "currency",
            "last4",
            "is_archived",
            "balance_minor",
            "balance",
            "transaction_count",
        ]
        read_only_fields = ["id", "is_archived"]

    def get_balance_minor(self, account: BankAccount) -> int:
        return getattr(account, "balance_minor", 0) or 0

    def get_balance(self, account: BankAccount) -> str:
        return decimal_string(self.get_balance_minor(account), account.currency)


class BankAccountCreateSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=80, trim_whitespace=True)
    kind = serializers.ChoiceField(
        choices=BankAccountKind.choices, default=BankAccountKind.CHECKING
    )
    currency = serializers.CharField(max_length=3)
    last4 = serializers.RegexField(r"^[0-9]{4}$", required=False, allow_blank=True, default="")

    def validate_currency(self, value: str) -> str:
        try:
            minor_unit_exponent(value)
        except MoneyError:
            raise serializers.ValidationError("Use a supported ISO 4217 code, e.g. EUR.") from None
        return value

    def validate_display_name(self, value: str) -> str:
        organization = self.context["organization"]
        if BankAccount.objects.filter(
            organization=organization, display_name__iexact=value
        ).exists():
            raise serializers.ValidationError("An account with this name already exists.")
        return value


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "kind", "is_archived"]
        read_only_fields = ["id", "is_archived"]


class CategoryCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, trim_whitespace=True)
    kind = serializers.ChoiceField(choices=CategoryKind.choices)

    def validate_name(self, value: str) -> str:
        organization = self.context["organization"]
        if Category.objects.filter(organization=organization, name__iexact=value).exists():
            raise serializers.ValidationError("A category with this name already exists.")
        return value


class CategoryFilterSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=CategoryKind.choices, required=False)
    include_archived = serializers.BooleanField(required=False, default=False)


class _AccountRefSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankAccount
        fields = ["id", "display_name"]


class _CategoryRefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "kind"]


class TransactionSerializer(serializers.ModelSerializer):
    amount = serializers.SerializerMethodField()
    bank_account = _AccountRefSerializer(read_only=True)
    category = _CategoryRefSerializer(read_only=True)
    is_posted = serializers.SerializerMethodField()

    class Meta:
        model = Transaction
        fields = [
            "id",
            "posted_on",
            "description",
            "amount_minor",
            "amount",
            "currency",
            "bank_account",
            "category",
            "journal_entry_id",
            "is_posted",
        ]

    def get_amount(self, txn: Transaction) -> str:
        return decimal_string(txn.amount_minor, txn.currency)

    def get_is_posted(self, txn: Transaction) -> bool:
        return txn.journal_entry_id is not None


class TransactionFilterSerializer(serializers.Serializer):
    """Query parameters of `GET …/transactions` (all optional)."""

    bank_account = serializers.UUIDField(required=False)
    # A category UUID, or the literal `none` for uncategorized transactions.
    category = serializers.CharField(required=False)
    posted = serializers.BooleanField(required=False, allow_null=True, default=None)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    search = serializers.CharField(required=False, max_length=MAX_SEARCH_LENGTH)
    ordering = serializers.ChoiceField(
        choices=sorted(TRANSACTION_ORDERINGS), required=False, default="-posted_on"
    )

    def validate_category(self, value: str) -> str:
        if value == "none":
            return value
        try:
            return str(serializers.UUIDField().to_internal_value(value))
        except serializers.ValidationError:
            raise serializers.ValidationError("Use a category id or 'none'.") from None

    def validate(self, attrs: dict) -> dict:
        start, end = attrs.get("date_from"), attrs.get("date_to")
        if start and end and start > end:
            raise serializers.ValidationError({"date_to": ["Must be on or after date_from."]})
        return attrs


class JournalEntryFilterSerializer(serializers.Serializer):
    bank_account = serializers.UUIDField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    def validate(self, attrs: dict) -> dict:
        start, end = attrs.get("date_from"), attrs.get("date_to")
        if start and end and start > end:
            raise serializers.ValidationError({"date_to": ["Must be on or after date_from."]})
        return attrs


class JournalEntrySerializer(serializers.ModelSerializer):
    lines = serializers.SerializerMethodField()
    total_minor = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()
    reverses_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = JournalEntry
        fields = [
            "id",
            "entry_date",
            "memo",
            "currency",
            "reverses_id",
            "posted_at",
            "total_minor",
            "total",
            "lines",
        ]

    def get_lines(self, entry: JournalEntry) -> list[dict]:
        out = []
        for line in entry.lines.all():
            target = line.bank_account or line.category
            out.append(
                {
                    "target": {
                        "type": "bank_account" if line.bank_account_id else "category",
                        "id": str(target.pk),
                        "name": getattr(target, "display_name", None) or target.name,
                    },
                    "debit_minor": line.debit_minor,
                    "credit_minor": line.credit_minor,
                    "debit": decimal_string(line.debit_minor, entry.currency),
                    "credit": decimal_string(line.credit_minor, entry.currency),
                    "description": line.description,
                }
            )
        return out

    def get_total_minor(self, entry: JournalEntry) -> int:
        # Posted entries balance, so the debit total is the entry's size.
        return sum(line.debit_minor for line in entry.lines.all())

    def get_total(self, entry: JournalEntry) -> str:
        return decimal_string(self.get_total_minor(entry), entry.currency)
