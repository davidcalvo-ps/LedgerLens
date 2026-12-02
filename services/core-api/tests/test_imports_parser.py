"""CSV parsing, normalization and row hashing (no database)."""

from datetime import date
from uuid import UUID

import pytest

from modules.imports import csv_parser
from modules.imports.csv_parser import ColumnMapping, CsvFileError, parse, parse_amount
from modules.ledger.money import MoneyError

ACCOUNT = UUID("00000000-0000-0000-0000-00000000a001")
SIMPLE = ColumnMapping(date_column=0, description_column=1, amount_column=2)


def csv_bytes(*lines: str) -> bytes:
    return ("\r\n".join(lines) + "\r\n").encode()


@pytest.mark.parametrize(
    ("raw", "separator", "currency", "expected"),
    [
        ("12.34", ".", "EUR", 1234),
        ("-12.34", ".", "EUR", -1234),
        ("+12.3", ".", "EUR", 1230),
        ("1,234.56", ".", "EUR", 123456),
        ("1.234,56", ",", "EUR", 123456),
        ("1 234,56", ",", "EUR", 123456),
        ("1'234.56", ".", "CHF", 123456),
        ("(45.00)", ".", "USD", -4500),
        ("45.00-", ".", "USD", -4500),
        ("€ 9.99", ".", "EUR", 999),
        ("-€9.99", ".", "EUR", -999),
        ("−5.00", ".", "EUR", -500),
        ("1500", ".", "JPY", 1500),
        ("1.250", ".", "KWD", 1250),
        ("0.10", ".", "EUR", 10),
    ],
)
def test_parse_amount_accepts_statement_formats(raw, separator, currency, expected) -> None:
    assert parse_amount(raw, separator, currency) == expected


@pytest.mark.parametrize(
    ("raw", "separator", "currency"),
    [
        ("", ".", "EUR"),
        ("abc", ".", "EUR"),
        ("12.345", ".", "EUR"),  # more decimals than EUR has: never rounded
        ("12.5", ".", "JPY"),
        ("1.2.3", ".", "EUR"),
        ("(-5.00)", ".", "EUR"),
        ("-5.00-", ".", "EUR"),
        ("1e3", ".", "EUR"),
        ("NaN", ".", "EUR"),
        ("12..34", ".", "EUR"),
        ("=1+1", ".", "EUR"),
        # The wrong decimal separator must fail, never change the value.
        ("1.250,00", ".", "EUR"),
        ("-20,00", ".", "EUR"),
        ("1,234.56", ",", "EUR"),
        ("12,34", ".", "EUR"),
        ("1,2345", ".", "EUR"),
        ("1234,567.00", ".", "EUR"),
        (".50", ".", "EUR"),
        ("5.", ".", "EUR"),
        ("١٢", ".", "EUR"),  # non-ASCII digits
    ],
)
def test_parse_amount_rejects_anything_else(raw, separator, currency) -> None:
    with pytest.raises(MoneyError):
        parse_amount(raw, separator, currency)


@pytest.mark.parametrize(
    ("raw", "separator", "expected"),
    [
        ("1,234,567.89", ".", 123456789),
        ("1.234.567,89", ",", 123456789),
        ("1234567,89", ",", 123456789),
        ("999,999", ".", 99999900),
    ],
)
def test_thousands_groups(raw, separator, expected) -> None:
    assert parse_amount(raw, separator, "EUR") == expected


def test_decimal_point_read_with_comma_mapping_fails() -> None:
    with pytest.raises(MoneyError):
        parse_amount("12.34", ",", "EUR")


def test_parse_normalizes_rows_and_reports_lines() -> None:
    data = csv_bytes(
        "Date,Description,Amount",
        "2026-11-02,  Client   payment ,1500.00",
        "2026-11-03,Coffee,-4.50",
        "",
        "2026-11-31,Bad date,-1.00",
        "2026-11-04,,2.00",
        "2026-11-05,Too precise,1.005",
        "2026-11-06,Zero,0.00",
        "2026-11-07,Short row",
    )

    result = parse(data, SIMPLE, "EUR")

    assert result.columns == ["Date", "Description", "Amount"]
    assert result.data_rows == 7
    assert [(r.line, r.posted_on, r.description, r.amount_minor) for r in result.rows] == [
        (2, date(2026, 11, 2), "Client payment", 150000),
        (3, date(2026, 11, 3), "Coffee", -450),
    ]
    assert [(e.line, e.field, e.code) for e in result.errors] == [
        (5, "date", "invalid_date"),
        (6, "description", "empty_description"),
        (7, "amount", "inexact_amount"),
        (8, "amount", "zero_amount"),
        (9, "row", "missing_columns"),
    ]
    assert result.errors[0].value == "2026-11-31"


def test_one_row_can_have_several_errors() -> None:
    result = parse(csv_bytes("Date,Description,Amount", "yesterday,,lots"), SIMPLE, "EUR")
    assert [(e.line, e.code) for e in result.errors] == [
        (2, "invalid_date"),
        (2, "empty_description"),
        (2, "invalid_amount"),
    ]


def test_quoted_multiline_field_reports_its_starting_line() -> None:
    data = csv_bytes(
        "Date,Description,Amount",
        '2026-11-02,"Split',
        'description",1.00',
        "2026-11-03,Next,abc",
    )
    result = parse(data, SIMPLE, "EUR")
    assert result.rows[0].line == 2
    assert result.rows[0].description == "Split description"
    assert result.errors[0].line == 4


def test_european_layout_with_semicolons_and_split_columns() -> None:
    mapping = ColumnMapping(
        date_column=0,
        description_column=1,
        debit_column=2,
        credit_column=3,
        date_format="DD.MM.YYYY",
        decimal_separator=",",
        delimiter=";",
    )
    data = csv_bytes(
        "Datum;Text;Soll;Haben",
        "01.11.2026;Miete;1.200,00;",
        "02.11.2026;Kunde;;3.400,50",
        "03.11.2026;Both;1,00;2,00",
        "04.11.2026;Neither;;",
        "05.11.2026;Negative;-1,00;",
    )
    result = parse(data, mapping, "EUR")
    assert [r.amount_minor for r in result.rows] == [-120000, 340050]
    assert [(e.line, e.code) for e in result.errors] == [
        (4, "debit_credit"),
        (5, "debit_credit"),
        (6, "negative_split_amount"),
    ]


def test_headerless_file_counts_from_line_one() -> None:
    mapping = ColumnMapping(
        date_column=2,
        description_column=0,
        amount_column=1,
        date_format="MM/DD/YYYY",
        has_header=False,
    )
    result = parse(csv_bytes("Rent,-950.00,11/01/2026", "Refund,12.00,11/02/2026"), mapping, "USD")
    assert result.columns == ["Column 1", "Column 2", "Column 3"]
    assert [(r.line, r.posted_on) for r in result.rows] == [
        (1, date(2026, 11, 1)),
        (2, date(2026, 11, 2)),
    ]


def test_byte_order_mark_and_control_characters_are_removed() -> None:
    data = "﻿Date,Description,Amount\n2026-11-02,Tab\there\x07,1.00\n".encode()
    result = parse(data, SIMPLE, "EUR")
    assert result.columns[0] == "Date"
    assert result.rows[0].description == "Tab here"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "empty_file"),
        (b"Date,Description,Amount\n2026-11-02,x\x00,1\n", "not_text"),
        ("Date,Description,Amount\n2026-11-02,Café,1\n".encode("latin-1"), "encoding"),
        (b"Date,Description,Amount\n", "no_rows"),
        (b'Date,Description,Amount\n2026-11-02,"unterminated,1\n', "malformed_csv"),
        (b"a" * (csv_parser.MAX_FILE_BYTES + 1), "file_too_large"),
        (b",".join([b"x"] * (csv_parser.MAX_COLUMNS + 1)) + b"\n", "too_many_columns"),
    ],
)
def test_file_level_problems(data, code) -> None:
    with pytest.raises(CsvFileError) as exc:
        parse(data, SIMPLE, "EUR")
    assert exc.value.code == code


def test_row_limit(monkeypatch) -> None:
    monkeypatch.setattr(csv_parser, "MAX_DATA_ROWS", 3)
    rows = [f"2026-11-0{i},Row {i},1.00" for i in range(1, 5)]
    with pytest.raises(CsvFileError) as exc:
        parse(csv_bytes("Date,Description,Amount", *rows), SIMPLE, "EUR")
    assert exc.value.code == "too_many_rows"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"amount_column": None}, "amount_column"),
        ({"debit_column": 3, "credit_column": 4}, "amount_column"),
        ({"amount_column": None, "debit_column": 2}, "debit_column"),
        ({"description_column": 0}, "columns"),
        ({"date_format": "YYYYMMDD"}, "date_format"),
        ({"decimal_separator": "'"}, "decimal_separator"),
        ({"delimiter": "|"}, "delimiter"),
        ({"amount_column": 99}, "columns"),
    ],
)
def test_mapping_problems(changes, field) -> None:
    mapping = ColumnMapping(**{**SIMPLE.to_json(), **changes})
    assert field in mapping.problems()


def test_inspect_sniffs_layout_and_suggests_columns() -> None:
    data = csv_bytes(
        "Booking date;Payee;Money out;Money in",
        "01/11/2026;Rent;950,00;",
        "02/11/2026;Client;;1200,00",
    )
    info = csv_parser.inspect(data)
    assert info["delimiter"] == ";"
    assert info["columns"] == ["Booking date", "Payee", "Money out", "Money in"]
    assert info["sample_rows"][0] == ["01/11/2026", "Rent", "950,00", ""]
    assert info["suggested_mapping"] == {
        "delimiter": ";",
        "has_header": True,
        "date_column": 0,
        "description_column": 1,
        "debit_column": 2,
        "credit_column": 3,
    }


def test_inspect_without_recognisable_header() -> None:
    info = csv_parser.inspect(csv_bytes("2026-11-01,Rent,-950.00"))
    assert info["suggested_mapping"] == {"delimiter": ",", "has_header": False}
    assert info["columns"] == ["Column 1", "Column 2", "Column 3"]
    assert info["sample_rows"] == [["2026-11-01", "Rent", "-950.00"]]


def test_row_hashes_are_stable_and_count_identical_rows() -> None:
    data = csv_bytes(
        "Date,Description,Amount",
        "2026-11-02,Coffee,-4.50",
        "2026-11-02,COFFEE,-4.50",
        "2026-11-02,Coffee,-4.60",
    )
    rows = parse(data, SIMPLE, "EUR").rows
    first = csv_parser.row_hashes(ACCOUNT, rows)

    assert len(set(first)) == 3  # two identical coffees stay two rows
    assert csv_parser.row_hashes(ACCOUNT, rows) == first
    # An overlapping export that repeats the first coffee matches its hash.
    assert csv_parser.row_hashes(ACCOUNT, rows[:1]) == first[:1]
    other = UUID("00000000-0000-0000-0000-00000000a002")
    assert set(csv_parser.row_hashes(other, rows)).isdisjoint(first)
