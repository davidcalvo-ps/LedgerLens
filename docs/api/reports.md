# Reports API

Monthly figures read straight from the posted ledger (journal lines). Every
member of the organization can read them (owner, accountant, analyst); other
people get 404, signed-out callers 401. Nothing here writes.

| Method | Path | Returns |
|---|---|---|
| GET | `/api/v1/orgs/<org>/reports/net-cash` | money in / out, net and running balance per month |
| GET | `/api/v1/orgs/<org>/reports/category-trends` | cash effect per category per month |

## Parameters and limits

| Parameter | Meaning | Default |
|---|---|---|
| `from` | first month, `YYYY-MM` | 11 months before `to` |
| `to` | last month, `YYYY-MM`, not after the current month | current month |
| `currency` | ISO 4217 code; reports never add up two currencies | organization base currency |
| `kind` | category-trends only: `income`, `expense`, `transfer`, `equity` | all kinds |

A report covers whole calendar months: at least 1, at most **24**. Each
parameter may be given once; anything else is refused. Refusals are `400` with
a `code`:

| Code | When |
|---|---|
| `invalid_month` | `from`/`to` not `YYYY-MM` (or before 1900) |
| `future_month` | `to` after the current month |
| `invalid_range` | `from` after `to` |
| `range_too_long` | more than 24 months (`details.months`, `details.max_months`) |
| `unsupported_currency` | not an upper-case supported ISO 4217 code |
| `invalid_kind` | unknown category kind |
| `unknown_parameter`, `repeated_parameter` | anything not in the table above, or given twice |

## Shared response fields

`currency`, `from`, `to`, `period_start`, `period_end` (first and last day),
`other_currencies` (currencies of the organization's other bank accounts, not
included), and `notes`. A note `unposted_transactions` with a `count` means bank
transactions in the range are not posted yet: they are in no figure until they
are categorized and posted.

Amounts come twice, as integer minor units (`*_minor`) and as an exact decimal
string in the currency (`"950.50"`), like the rest of the API.

## Net cash

```json
{
  "months": [
    {"month": "2026-01", "partial": false,
     "opening_minor": 100000, "money_in_minor": 250000, "money_out_minor": 95050,
     "net_minor": 154950, "closing_minor": 254950, "...": "decimal strings too"}
  ],
  "totals": {"opening_minor": 100000, "money_in_minor": 290000, "...": "…"},
  "reconciliation": {"matches": true, "ledger_closing_minor": 147555,
                     "ledger_closing": "1475.55", "mismatched_months": []}
}
```

* **Money in** = credits to categories in the month, **money out** = debits to
  categories, **net** = in − out. Moves between the organization's own bank
  accounts have no category line, so they are neither.
* A reversal appears as the opposite flow in its own month: in and out are
  gross figures, the net is exact.
* **Opening** is the posted balance of the currency's bank accounts the day
  before the month; **closing** = opening + net. `partial` marks the current
  month.

### Reconciliation

The report sums the category side of the ledger; it then checks it against the
bank side:

* per month, net of category lines = debits − credits on the currency's bank
  account lines; months that differ are listed in `mismatched_months`;
* the last closing balance = the sum of `bank_account_balance` (the figure the
  bank-account list shows) on `period_end`, given as `ledger_closing`.

`matches` is true only when both hold. Every entry posted through the ledger
services balances, so a mismatch means a line was written around them (for
example a bank line in an entry of another currency) and needs an accountant.

## Category trends

```json
{
  "kind": null,
  "categories": [
    {"id": "…", "name": "Rent", "kind": "expense", "is_archived": false,
     "total_minor": -190100, "total": "-1901.00",
     "months": [{"month": "2026-01", "amount_minor": -95050, "amount": "-950.50"}, "…"]}
  ],
  "net_by_month": [{"month": "2026-01", "net_minor": 154950, "net": "1549.50"}]
}
```

* `amount` is the cash effect: credits − debits on the category's lines.
  Positive brought money in, negative took it out (expenses are negative).
* Every month of the range is listed for every category (zeros included) so the
  series can be charted as is; categories without posted lines in the range are
  left out. Archived categories with activity stay in.
* Order: income, expense, transfer, equity; inside a kind the largest absolute
  total first, then name.
* `net_by_month` adds up the listed categories. Without a `kind` filter it
  equals the net-cash report's `net` for each month (tested).

## Tests

`services/core-api/tests/test_reports_api.py` (figures, transfers, reversals,
unposted notes, reconciliation incl. a deliberately broken month, both reports
agreeing, tenant isolation, every limit) and the role matrix in
`tests/test_tenancy_permissions.py`.
