"""Wire format of the imports API."""

from rest_framework import serializers

from modules.ledger.serializers import decimal_string

from .csv_parser import DATE_FORMATS, DECIMAL_SEPARATORS, DELIMITERS, MAX_COLUMNS
from .models import ImportBatch

PREVIEW_ROW_LIMIT = 50
PREVIEW_ERROR_LIMIT = 200


class ImportBatchSerializer(serializers.ModelSerializer):
    bank_account = serializers.SerializerMethodField()

    class Meta:
        model = ImportBatch
        fields = [
            "id",
            "bank_account",
            "original_filename",
            "content_sha256",
            "size_bytes",
            "status",
            "mapping",
            "row_count",
            "error_count",
            "duplicate_count",
            "imported_count",
            "created_at",
            "committed_at",
        ]

    def get_bank_account(self, batch: ImportBatch) -> dict:
        account = batch.bank_account
        return {
            "id": str(account.id),
            "display_name": account.display_name,
            "currency": account.currency,
        }


class UploadSerializer(serializers.Serializer):
    bank_account = serializers.UUIDField()
    file = serializers.FileField(allow_empty_file=True)


def _column() -> serializers.IntegerField:
    return serializers.IntegerField(min_value=0, max_value=MAX_COLUMNS - 1)


def _optional_column() -> serializers.IntegerField:
    return serializers.IntegerField(
        min_value=0, max_value=MAX_COLUMNS - 1, required=False, allow_null=True, default=None
    )


class MappingSerializer(serializers.Serializer):
    date_column = _column()
    description_column = _column()
    amount_column = _optional_column()
    debit_column = _optional_column()
    credit_column = _optional_column()
    date_format = serializers.ChoiceField(choices=list(DATE_FORMATS))
    decimal_separator = serializers.ChoiceField(choices=list(DECIMAL_SEPARATORS))
    delimiter = serializers.ChoiceField(choices=list(DELIMITERS))
    has_header = serializers.BooleanField()


def preview_payload(batch: ImportBatch, preview) -> dict:
    currency = batch.bank_account.currency
    rows = [
        {
            "line": row.line,
            "posted_on": row.posted_on.isoformat(),
            "description": row.description,
            "amount_minor": row.amount_minor,
            "amount": decimal_string(row.amount_minor, currency),
            "duplicate": row_hash in preview.duplicates,
            "warnings": list(row.warnings),
        }
        for row, row_hash in zip(preview.rows, preview.hashes, strict=True)
    ]
    error_lines = {e.line for e in preview.errors}
    return {
        "batch": ImportBatchSerializer(batch).data,
        "columns": preview.columns,
        "summary": {
            "data_rows": preview.data_rows,
            "valid_rows": len(preview.rows),
            "new_rows": len(preview.rows) - len(preview.duplicates),
            "duplicate_rows": len(preview.duplicates),
            "error_rows": len(error_lines),
            "warning_rows": sum(1 for row in preview.rows if row.warnings),
            "can_commit": not error_lines,
        },
        "rows": rows[:PREVIEW_ROW_LIMIT],
        "rows_truncated": len(rows) > PREVIEW_ROW_LIMIT,
        "errors": [
            {
                "line": e.line,
                "field": e.field,
                "code": e.code,
                "message": e.message,
                "value": e.value,
            }
            for e in preview.errors[:PREVIEW_ERROR_LIMIT]
        ],
        "errors_truncated": len(preview.errors) > PREVIEW_ERROR_LIMIT,
    }
