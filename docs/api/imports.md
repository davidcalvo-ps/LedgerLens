# Statement imports API

Bank statements come in as CSV files. An import is a three-step workflow:
**upload → preview → commit**. Only owners and accountants can use it
(analysts get 403, non-members 404). All paths are under
`/api/v1/orgs/<org_id>/`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `imports` | Recent batches, newest first (paginated like the ledger lists) |
| `POST` | `imports` | Upload a file (multipart: `bank_account`, `file`) |
| `GET` | `imports/<id>` | Batch + inspection of the stored file (columns, sample rows, suggested mapping) |
| `POST` | `imports/<id>/preview` | Parse with a column mapping; nothing is written to the ledger |
| `POST` | `imports/<id>/commit` | Insert the new rows once (`Idempotency-Key` header required) |

Refusals have the shape `{"code": "...", "detail": "...", "details": {...}}`.

## Upload

- UTF-8 text (a byte-order mark is fine), at most 2 MiB, 5,000 data rows and
  50 columns. Anything else is refused with `400` (`empty_file`, `not_text`,
  `encoding`, `no_rows`, `malformed_csv`) or `413 file_too_large`.
- The file is stored in the object store under
  `orgs/<org_id>/imports/<sha256>.csv` and the batch records the SHA-256.
- The same bytes uploaded again return the existing batch with `200` and
  `"replayed": true`. If that file was uploaded for a different account the
  answer is `409 file_already_uploaded`.
- The account must belong to the organization and not be archived.

Storage backends (`IMPORT_OBJECT_STORE`): `filesystem` (default; root from
`LEDGERLENS_IMPORT_STORE_DIR`, default `services/core-api/var/imports`, files
`0600`), `database` (rows of `import_stored_objects`, re-hashed on every
read; staging, where core-api and the worker share no disk) and `memory` (tests). Keys are validated so they cannot leave the root.

## Column mapping

```json
{
  "date_column": 0,
  "description_column": 1,
  "amount_column": 2,
  "debit_column": null,
  "credit_column": null,
  "date_format": "DD/MM/YYYY",
  "decimal_separator": ",",
  "delimiter": ";",
  "has_header": true
}
```

- Columns are 0-based. Map either one signed `amount_column` or both
  `debit_column` (money out) and `credit_column` (money in); a row must fill
  exactly one of the two, with a positive amount.
- `date_format`: `YYYY-MM-DD`, `DD/MM/YYYY`, `MM/DD/YYYY`, `DD.MM.YYYY`,
  `DD-MM-YYYY`. `delimiter`: `,` `;` or a tab.
- Amounts accept `-12.50`, `+12.50`, `12.50-`, `(12.50)`, one currency
  symbol, and thousands separators in groups of three (the other of `.`/`,`,
  a space or an apostrophe). A mapping with the wrong decimal separator makes
  the row an error; it never reads `1.250,00` as 1.25.
- More decimals than the account currency has (`1.005` EUR) is an error, not
  rounded. Zero amounts are errors.
- Descriptions are trimmed, control characters (C0 and C1) become spaces,
  invisible format characters (zero-width spaces and joiners, bidi overrides
  such as U+202E, soft hyphens, the BOM) are dropped, whitespace is collapsed;
  at most 200 characters. So a re-saved export that only differs by hidden
  characters is recognised as duplicates, and a hidden character in front of
  `=` does not hide a formula from the warning.
- Only UTF-8 text is accepted, whatever the file name or content type says:
  archives, office files, images, PDFs and UTF-16 exports are refused with
  `not_text`/`encoding` before anything is stored. A cell longer than the csv
  field limit (128 KiB) is `malformed_csv`.

## Preview

Returns `summary` (`data_rows`, `valid_rows`, `new_rows`, `duplicate_rows`,
`error_rows`, `warning_rows`, `can_commit`), the first 50 parsed `rows` (each
with `duplicate` and `warnings`), and up to 200 `errors`:

```json
{"line": 5, "field": "date", "code": "invalid_date", "message": "Not a YYYY-MM-DD date.", "value": "2026-11-31"}
```

`line` is the physical line of the file (the header is line 1); a quoted field
spanning lines reports the line its record starts on. The mapping is saved on
the batch. To fix errors, change the mapping and preview again, or correct the
file and upload it as a new batch.

## Formula-like text

A description starting with `=`, `+`, `-` or `@` (after leading spaces) would
run as a formula if someone opened it in a spreadsheet — for example
`=HYPERLINK("https://…","Refund")` or `=cmd|' /C calc'!A0`. Such rows import
normally and the description is stored exactly as the bank wrote it, but the
preview marks them with the warning `formula_like_description` (counted in
`summary.warning_rows`; warnings never block a commit). The API returns text
as JSON strings and the web app renders it as text, so nothing is evaluated
there. Any future CSV export must pass cells through
`modules.imports.csv_parser.spreadsheet_safe`, which prefixes formula-like text
with an apostrophe.

Uploaded file names are reduced to `[\w .()-]` (other characters become `_`,
directories are dropped) and are only shown, never used as a storage path —
objects are stored under the file's SHA-256.

## Duplicates

Each row gets a `source_row_hash`: SHA-256 over a version tag, the bank
account, date, amount, case-folded description and the row's occurrence
number among identical rows in the same file. Two genuine identical rows in
one file stay two rows; an overlapping export recognises rows already in the
ledger, and the transactions table's unique `(organization, source_row_hash)`
constraint backs this up.

## Commit

- Header `Idempotency-Key`: 8–80 characters of `A–Z a–z 0–9 . _ : -`
  (`400 idempotency_key_required` otherwise). Clients generate one per
  commit attempt and reuse it on retries.
- The rows are re-parsed from the **stored** file with the saved mapping; the
  file's hash is checked first (`409 stored_file_mismatch`).
- Refused with `409 preview_required` before a preview, `422
  import_has_errors` while any row has an error, `409 already_committed` for a
  committed batch with a different key, and `409 idempotency_key_reused` when
  the key belongs to another batch.
- New rows become **unposted, uncategorized** transactions in the account's
  currency; duplicates are skipped and counted. One transaction holds the
  batch and account row locks, so concurrent commits of the same batch insert
  once: the first gets `201`, the rest `200` with `Idempotent-Replayed: true`.
