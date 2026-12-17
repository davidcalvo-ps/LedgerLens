"""Bank statement CSV parsing and normalization.

Pure functions, no database: bytes + a column mapping in, normalized rows and
line-numbered errors out. Nothing is guessed silently — the date format and
decimal separator come from the mapping, amounts that do not fit the account
currency's minor unit are errors (never rounded), and every problem names the
physical line of the file it came from so the person can fix the source.

Line numbers count lines of the file starting at 1 (the header is line 1 when
the file has one). A quoted field spanning several lines reports the line on
which its record starts.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from modules.ledger.money import MoneyError, to_minor

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_DATA_ROWS = 5_000
MAX_COLUMNS = 50
MAX_DESCRIPTION = 200
SAMPLE_ROWS = 5

DELIMITERS = {",": "comma", ";": "semicolon", "\t": "tab"}
DATE_FORMATS = {
    "YYYY-MM-DD": "%Y-%m-%d",
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
    "DD.MM.YYYY": "%d.%m.%Y",
    "DD-MM-YYYY": "%d-%m-%Y",
}
DECIMAL_SEPARATORS = (".", ",")

# Bumping this changes every row hash, so old imports would no longer be
# recognised as duplicates. Only change it together with a migration plan.
ROW_HASH_VERSION = "ledgerlens-import-v1"

# A spreadsheet evaluates a cell starting with one of these as a formula
# ("CSV injection": `=HYPERLINK(...)`, `=cmd|...`, `@SUM(...)`). Statement text
# is kept as the bank wrote it — the ledger is not a spreadsheet — but previews
# flag it, and anything written back out to CSV goes through `spreadsheet_safe`.
FORMULA_PREFIXES = frozenset("=+-@\t\r")

_CURRENCY_SYMBOLS = "€$£¥"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


class CsvFileError(ValueError):
    """The file as a whole cannot be read (encoding, size, shape)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ColumnMapping:
    """How to read one statement layout. Columns are 0-based indexes."""

    date_column: int
    description_column: int
    amount_column: int | None = None
    debit_column: int | None = None
    credit_column: int | None = None
    date_format: str = "YYYY-MM-DD"
    decimal_separator: str = "."
    delimiter: str = ","
    has_header: bool = True

    def problems(self) -> dict[str, str]:
        errors: dict[str, str] = {}
        if self.date_format not in DATE_FORMATS:
            errors["date_format"] = f"Use one of: {', '.join(DATE_FORMATS)}."
        if self.decimal_separator not in DECIMAL_SEPARATORS:
            errors["decimal_separator"] = "Use '.' or ','."
        if self.delimiter not in DELIMITERS:
            errors["delimiter"] = "Use a comma, semicolon or tab."
        split = self.debit_column is not None or self.credit_column is not None
        if self.amount_column is None and not split:
            errors["amount_column"] = "Map an amount column, or both debit and credit columns."
        elif self.amount_column is not None and split:
            errors["amount_column"] = "Map either one amount column or debit and credit, not both."
        elif split and (self.debit_column is None or self.credit_column is None):
            errors["debit_column"] = "Map both the debit and the credit column."
        used = [c for c in self.columns() if c is not None]
        if any(c < 0 or c >= MAX_COLUMNS for c in used):
            errors["columns"] = f"Column numbers run from 0 to {MAX_COLUMNS - 1}."
        elif len(used) != len(set(used)):
            errors["columns"] = "Each column can only be mapped once."
        return errors

    def columns(self) -> tuple[int | None, ...]:
        return (
            self.date_column,
            self.description_column,
            self.amount_column,
            self.debit_column,
            self.credit_column,
        )

    def to_json(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ParsedRow:
    line: int
    posted_on: date
    description: str
    amount_minor: int

    @property
    def warnings(self) -> tuple[str, ...]:
        return ("formula_like_description",) if looks_like_formula(self.description) else ()


@dataclass(frozen=True)
class RowError:
    line: int
    field: str
    code: str
    message: str
    value: str = ""


@dataclass
class ParseResult:
    rows: list[ParsedRow] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    data_rows: int = 0


def decode(data: bytes) -> str:
    if not data:
        raise CsvFileError("empty_file", "The file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise CsvFileError(
            "file_too_large", f"Files can be at most {MAX_FILE_BYTES // (1024 * 1024)} MiB."
        )
    if b"\x00" in data:
        raise CsvFileError("not_text", "This does not look like a text CSV file.")
    try:
        # `utf-8-sig` drops the byte-order mark spreadsheet exports often add.
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvFileError("encoding", "Save the file as UTF-8 and upload it again.") from None


def _records(text: str, delimiter: str):
    """Yield `(start_line, cells)` for every non-blank record."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    start = 1
    try:
        for cells in reader:
            line, start = start, reader.line_num + 1
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) > MAX_COLUMNS:
                raise CsvFileError(
                    "too_many_columns", f"Line {line} has more than {MAX_COLUMNS} columns."
                )
            yield line, cells
    except csv.Error as exc:
        raise CsvFileError("malformed_csv", f"Line {reader.line_num}: {exc}.") from None


def _cell_count(line: str, delimiter: str) -> int:
    """Cells on one physical line; 0 when the csv module cannot read it.

    A line can be unreadable on its own (a cell longer than the csv field
    limit, an open quote continued on the next line); the full read in
    `_records` reports it as `malformed_csv` instead of failing here.
    """
    try:
        return len(next(csv.reader([line], delimiter=delimiter), []))
    except csv.Error:
        return 0


def sniff_delimiter(text: str) -> str:
    """The delimiter that splits the first lines most consistently."""
    head = [line for line in text.splitlines()[:20] if line.strip()]
    best, best_score = ",", (0, 0)
    for delimiter in DELIMITERS:
        counts = [_cell_count(line, delimiter) for line in head]
        if not counts:
            continue
        common, hits = Counter(counts).most_common(1)[0]
        score = (hits if common > 1 else 0, common)
        if score > best_score:
            best, best_score = delimiter, score
    return best


_HEADER_HINTS = {
    "date_column": ("date", "posted", "booking", "fecha", "datum", "value date"),
    "description_column": ("description", "memo", "payee", "details", "concept", "narrative"),
    "amount_column": ("amount", "importe", "betrag", "value"),
    "debit_column": ("debit", "withdrawal", "money out", "paid out", "cargo"),
    "credit_column": ("credit", "deposit", "money in", "paid in", "abono"),
}


def _guess_columns(header: list[str]) -> dict[str, int]:
    guess: dict[str, int] = {}
    taken: set[int] = set()
    for name, hints in _HEADER_HINTS.items():
        for index, cell in enumerate(header):
            label = cell.strip().casefold()
            if index not in taken and any(hint in label for hint in hints):
                guess[name] = index
                taken.add(index)
                break
    if "amount_column" in guess and ("debit_column" in guess or "credit_column" in guess):
        guess.pop("debit_column", None)
        guess.pop("credit_column", None)
    return guess


def inspect(data: bytes) -> dict:
    """What the mapping wizard needs to start: delimiter, columns, a few rows."""
    text = decode(data)
    delimiter = sniff_delimiter(text)
    records = []
    for record in _records(text, delimiter):
        records.append(record)
        if len(records) > SAMPLE_ROWS:
            break
    if not records:
        raise CsvFileError("no_rows", "The file has no rows.")
    header = records[0][1]
    guess = _guess_columns(header)
    has_header = "date_column" in guess or "description_column" in guess
    if has_header and len(records) == 1:
        raise CsvFileError("no_rows", "The file only has a header row.")
    suggested: dict = {"delimiter": delimiter, "has_header": has_header}
    if has_header:
        suggested.update(guess)
    return {
        "delimiter": delimiter,
        "columns": _column_labels(header, has_header),
        "sample_rows": [cells for _, cells in records[1 if has_header else 0 :][:SAMPLE_ROWS]],
        "suggested_mapping": suggested,
    }


def _column_labels(first: list[str], has_header: bool) -> list[str]:
    if has_header:
        return [cell.strip() or f"Column {i + 1}" for i, cell in enumerate(first)]
    return [f"Column {i + 1}" for i in range(len(first))]


def looks_like_formula(text: str) -> bool:
    """True when a spreadsheet would treat the cell as a formula.

    Leading whitespace and invisible format characters are ignored because
    some spreadsheet imports trim them.
    """
    stripped = text
    while stripped and (stripped[0] in " \u00a0" or unicodedata.category(stripped[0]) == "Cf"):
        stripped = stripped[1:]
    return bool(stripped) and stripped[0] in FORMULA_PREFIXES


def spreadsheet_safe(text: str) -> str:
    """Cell text that a spreadsheet shows literally instead of evaluating.

    Prefixes formula-like text with an apostrophe (the OWASP recommendation);
    other text is returned unchanged. Use for every user- or bank-supplied
    value written to a CSV that people open in a spreadsheet.
    """
    return f"'{text}" if looks_like_formula(text) else text


def normalize_description(raw: str) -> str:
    """Statement text as stored: NFC, one space between words, nothing hidden.

    Control characters (C0 and C1) become spaces. Invisible format characters
    (Unicode category Cf: zero-width spaces and joiners, bidi overrides such as
    U+202E, soft hyphens, the BOM) are dropped: they would make two identical
    rows hash differently — so a re-saved export slips past the duplicate
    check — hide a leading `=` from the formula flag, or show reviewers text
    in another order than it is stored.
    """
    text = unicodedata.normalize("NFC", raw)
    text = _CONTROL.sub(" ", text)
    text = "".join(
        " " if unicodedata.category(ch) == "Cc" else ch
        for ch in text
        if unicodedata.category(ch) != "Cf"
    )
    return _SPACES.sub(" ", text).strip()


def parse_date(raw: str, date_format: str) -> date:
    return datetime.strptime(raw.strip(), DATE_FORMATS[date_format]).date()


def parse_amount(raw: str, decimal_separator: str, currency: str) -> int:
    """Statement amount text → signed minor units, exactly.

    Accepts a leading `+`/`-`, a trailing `-`, accounting parentheses, one
    currency symbol, and thousands separators (the other of `.`/`,`, spaces
    and apostrophes). Raises `MoneyError` for anything else.
    """
    text = raw.strip().replace(" ", " ").replace("−", "-")
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1].strip()
    elif text.endswith("-"):
        negative, text = True, text[:-1].strip()
    text = text.strip(_CURRENCY_SYMBOLS + " ")
    if text[:1] and text[0] in "+-":
        if negative:
            raise MoneyError(f"{raw!r} has conflicting signs")
        negative, text = text[0] == "-", text[1:].strip()
    text = text.strip(_CURRENCY_SYMBOLS + " ")
    # Thousands separators only count in groups of three before the decimal
    # separator, so a mapping with the wrong separator fails ("1.250,00" read
    # with "." is an error) instead of being read as a different number.
    whole, has_point, fraction = text.partition(decimal_separator)
    group = re.escape("," if decimal_separator == "." else ".")
    if not re.fullmatch(rf"[0-9]+|[0-9]{{1,3}}(?:[{group} '][0-9]{{3}})+", whole):
        raise MoneyError(f"{raw!r} is not an amount")
    if has_point and not re.fullmatch(r"[0-9]+", fraction):
        raise MoneyError(f"{raw!r} is not an amount")
    whole = re.sub(rf"[{group} ']", "", whole)
    minor = to_minor(f"{whole}.{fraction}" if fraction else whole, currency)
    return -minor if negative else minor


def parse(data: bytes, mapping: ColumnMapping, currency: str) -> ParseResult:
    """Parse a whole statement. File-level problems raise `CsvFileError`."""
    text = decode(data)
    result = ParseResult()
    records = _records(text, mapping.delimiter)
    width = max(c for c in mapping.columns() if c is not None) + 1

    for index, (line, cells) in enumerate(records):
        if index == 0:
            result.columns = _column_labels(cells, mapping.has_header)
            if mapping.has_header:
                continue
        result.data_rows += 1
        if result.data_rows > MAX_DATA_ROWS:
            raise CsvFileError(
                "too_many_rows", f"Split the file: at most {MAX_DATA_ROWS} rows per import."
            )
        row, errors = _parse_row(line, cells, mapping, currency, width)
        if errors:
            result.errors.extend(errors)
        else:
            result.rows.append(row)
    if result.data_rows == 0:
        raise CsvFileError("no_rows", "The file has no data rows.")
    return result


def _cell(cells: list[str], column: int | None) -> str:
    return cells[column].strip() if column is not None else ""


def _parse_row(
    line: int, cells: list[str], mapping: ColumnMapping, currency: str, width: int
) -> tuple[ParsedRow | None, list[RowError]]:
    if len(cells) < width:
        return None, [
            RowError(
                line,
                "row",
                "missing_columns",
                f"Expected at least {width} columns, found {len(cells)}.",
            )
        ]
    errors: list[RowError] = []

    raw_date = _cell(cells, mapping.date_column)
    posted_on = None
    try:
        posted_on = parse_date(raw_date, mapping.date_format)
    except ValueError:
        errors.append(
            RowError(
                line,
                "date",
                "invalid_date",
                f"Not a {mapping.date_format} date.",
                raw_date[:40],
            )
        )

    description = normalize_description(cells[mapping.description_column])
    if not description:
        errors.append(RowError(line, "description", "empty_description", "Description is empty."))
    elif len(description) > MAX_DESCRIPTION:
        errors.append(
            RowError(
                line,
                "description",
                "description_too_long",
                f"Descriptions can be at most {MAX_DESCRIPTION} characters.",
                description[:40],
            )
        )

    amount_minor, amount_error = _amount(line, cells, mapping, currency)
    if amount_error:
        errors.append(amount_error)

    if errors:
        return None, errors
    return ParsedRow(line, posted_on, description, amount_minor), []


def _amount(
    line: int, cells: list[str], mapping: ColumnMapping, currency: str
) -> tuple[int | None, RowError | None]:
    def read(column: int | None, field_name: str) -> tuple[int | None, RowError | None]:
        raw = _cell(cells, column)
        try:
            return parse_amount(raw, mapping.decimal_separator, currency), None
        except MoneyError as exc:
            code = "inexact_amount" if "decimals" in str(exc) else "invalid_amount"
            message = (
                f"More decimals than {currency} allows."
                if code == "inexact_amount"
                else "Not an amount."
            )
            return None, RowError(line, field_name, code, message, raw[:40])

    if mapping.amount_column is not None:
        amount, error = read(mapping.amount_column, "amount")
    else:
        debit_raw = _cell(cells, mapping.debit_column)
        credit_raw = _cell(cells, mapping.credit_column)
        if bool(debit_raw) == bool(credit_raw):
            return None, RowError(
                line, "amount", "debit_credit", "Fill in exactly one of debit and credit."
            )
        field_name = "debit" if debit_raw else "credit"
        amount, error = read(
            mapping.debit_column if debit_raw else mapping.credit_column, field_name
        )
        if error:
            return None, error
        if amount < 0:
            return None, RowError(
                line, field_name, "negative_split_amount", "Debit and credit are positive."
            )
        # A debit on a bank statement is money leaving the account.
        amount = -amount if debit_raw else amount
    if error:
        return None, error
    if amount == 0:
        return None, RowError(line, "amount", "zero_amount", "Amount is zero.")
    return amount, None


def row_hashes(bank_account_id, rows: list[ParsedRow]) -> list[str]:
    """Stable dedupe key per row.

    Built from the account, date, amount and case-folded description plus the
    row's occurrence number among identical rows in the same file — so two
    genuine identical coffees on one day stay two rows, while re-importing an
    overlapping export recognises both.
    """
    seen: Counter = Counter()
    hashes = []
    for row in rows:
        key = (row.posted_on.isoformat(), row.amount_minor, row.description.casefold())
        seen[key] += 1
        parts = [ROW_HASH_VERSION, str(bank_account_id), *map(str, key), str(seen[key])]
        hashes.append(hashlib.sha256("\x1f".join(parts).encode()).hexdigest())
    return hashes
