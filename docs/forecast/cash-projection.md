# Daily cash projection (policy `cash-daily-v1`)

LedgerLens projects cash one calendar day at a time from facts that are
already booked: posted bank balances and the open invoices and bills. The
calculation runs in Django (`services/core-api/modules/forecast/engine.py`),
uses integer minor units only and never rounds. A model never calculates or
changes these numbers; later AI explanations may only describe them.

## Formula

For a forecast in currency `C`, as of date `D`, over `H` days (1–92):

```
opening        = Σ posted balance on D of every non-archived bank account in C
inflows(d)     = Σ outstanding amount of open invoices in C landing on d
outflows(d)    = Σ outstanding amount of open bills in C landing on d
closing(D)     = opening
closing(d)     = closing(d − 1) + inflows(d) − outflows(d)     for d = D+1 … D+H
```

* **lowest balance** — the smallest of `closing(D) … closing(D+H)`; on a tie the
  earliest date.
* **low-cash date** — the first projected day (`D+1 … D+H`) whose closing
  balance is *below* the threshold (default `0.00`). Reaching the threshold
  exactly is not low cash. No such day → `null`.

## Assumption policy

| Fact | Rule |
|---|---|
| Opening cash | Journal lines dated on or before `D` (posted balance), per bank account. Credit-card accounts count with their (usually negative) balance. |
| Archived accounts | Left out. A non-zero balance is reported in `notes` as `archived_account_balance`. |
| Imported rows not posted yet | Left out of opening cash (they are not in the ledger). Count and sum per currency are reported in `notes` as `unposted_transactions`. |
| Which documents | Issued invoices (sent, part paid, paid) and bills (approved, part paid, paid). Drafts and void documents are not cash plans. |
| Amount | `total − payments with paid_on ≤ D`. Payments are replayed by date, so a past `as_of` still sees what was outstanding then. Other status changes (void, edits) are read as they are now. |
| Landing date | The due date. Weekends and holidays are not shifted; collection behaviour is not modelled. |
| Overdue | Due on or before `D` → lands on `D+1`, flagged `overdue: true` and counted in `overdue`. Never dropped, never moved into the opening balance. |
| After the horizon | Due after `D+H` → not in the series; counted in `beyond_horizon`. |
| Other currencies | Accounts and documents in any other currency are listed in `excluded` (`other_currency`) and never added. There is no FX conversion; adding two currencies raises `CurrencyMismatch`. |
| `as_of` | Today or earlier; default today (server local date). Future dates → 422 `as_of_in_future`. |

## Snapshots

`POST /api/v1/orgs/<org>/forecasts` collects the inputs, runs the engine and
stores a `forecast_snapshots` row:

* the canonical inputs (sorted, JSON) and the result, each with a SHA-256
  (`inputs_sha256`, `result_sha256`);
* a per-organization `version`, assigned under an organization row lock, so
  versions have no gaps and concurrent requests are applied one after the
  other;
* one row per distinct set of inputs: asking again when nothing changed returns
  the existing snapshot with `200` and `"reused": true` instead of `201`.

Snapshots are immutable: the model refuses `save()` on an existing row and
`delete()`, and on PostgreSQL a trigger rejects `UPDATE` and `DELETE`. A
stored snapshot can be re-checked with `services.verify_snapshot`, which
recomputes it from its stored inputs and compares both hashes.

| Method | Path | Who |
|---|---|---|
| `GET` | `/orgs/<org>/forecasts` | everyone in the organization — summaries, newest first, paginated |
| `POST` | `/orgs/<org>/forecasts` | owner, accountant |
| `GET` | `/orgs/<org>/forecasts/<id>` | everyone in the organization — summary + daily series |

Request body (all optional):

```json
{"currency": "EUR", "as_of": "2026-12-07", "horizon_days": 30, "low_cash_threshold": "5000.00"}
```

`currency` defaults to the organization's base currency, `horizon_days` to 30.
The threshold is a decimal string with at most the currency's decimals (JSON
numbers are refused); it may be negative. Invalid fields → `400` with
per-field messages.

Each day in the response:

```json
{
  "date": "2026-12-10",
  "opening_minor": 11000000,
  "inflows_minor": 0,
  "outflows_minor": 5000000,
  "closing_minor": 6000000,
  "items": [
    {"ref": "bill:<uuid>", "kind": "payable", "label": "Payroll",
     "amount_minor": 5000000, "due_date": "2026-12-10", "overdue": false}
  ]
}
```

## Golden fixtures

`services/core-api/tests/fixtures/forecast/*.json` hold hand-computed cases
(inputs in canonical form + expected series) that `tests/test_forecast_engine.py`
replays unchanged:

| Fixture | What it pins down |
|---|---|
| `01-no-open-items` | opening cash only, negative card balance, flat series |
| `02-overdue-and-beyond-horizon` | overdue and due-today items on day 1, last day included, later items only counted |
| `03-threshold-and-negative-dip` | year-end crossing, low-cash date vs lowest (negative) balance |
| `04-other-currencies-excluded` | USD facts excluded from a EUR forecast; closing exactly at the threshold |
| `05-leap-day-jpy` | 29 February as a normal day, a zero-decimal currency |
| `06-tied-low-point` | no accounts, earliest date wins a tied low point |

Changing any rule above means a new policy version, new fixtures, and keeping
the old policy readable for existing snapshots.

## Scenarios (policy `scenario-overlay-v1`)

A scenario asks "what if" on top of one stored snapshot. It never edits the
ledger, billing documents or the snapshot: it copies the snapshot's stored
inputs, applies its changes to the copy and runs the same projection again,
so base and scenario follow the same formula and can be compared day by day.

| Change | Fields | Effect |
|---|---|---|
| `delay` | `target` (`receivables` / `payables`), `days` 1–92 | every open item of that kind in the forecast currency lands `days` later than in the base; overdue items move from the first projected day |
| `delay_item` | `ref` (an item of the base), `days` 1–92 | one item moves by its own `days`; it replaces (never adds to) a `delay` of its kind |
| `one_off` | `id`, `kind`, `amount` (decimal string), `date` after `as_of`, `label` | an extra inflow or cost on that day, ref `scenario:<id>` |

Rules:

* Days are calendar days. 31 January + 30 days is 2 March in 2027 and
  1 March in 2028; 28 February 2028 + 1 day is the leap day.
* A delayed item is an expectation, no longer flagged as overdue. Items
  pushed past the horizon are counted in `beyond_horizon`.
* Changes are a set (at most 50, no duplicates): their order does not
  matter and `changes_sha256` is computed over the sorted list.
* Errors are `422 invalid_changes` with `details.changes = [{index, code, message}]`.

Endpoints (every member may preview and save — scenarios never touch the books):

| Method | Path | Result |
|---|---|---|
| POST | `/orgs/<org>/forecasts/<id>/scenario-preview` | `{changes}` → comparison, nothing stored |
| GET/POST | `/orgs/<org>/forecasts/<id>/scenarios` | list / create `{name, changes}` → 201 (409 `scenario_name_taken`, case-insensitive per snapshot) |
| GET | `/orgs/<org>/scenarios/<id>` | current version + comparison |
| GET/POST | `/orgs/<org>/scenarios/<id>/versions` | list / save `{base_version, changes}` → 201, 200 `unchanged` if equal to the current version, 409 `stale_version` + `current_version` if someone saved first |
| GET | `/orgs/<org>/scenarios/<id>/versions/<n>` | one version + comparison |

Versions are append-only (model guard + PostgreSQL trigger). Saving locks the
scenario row, so of several saves made from the same `base_version` exactly one
wins and the others get 409. The comparison lists base and scenario closing
balances per day, the headline figures of both (closing, lowest balance and
date, low-cash date, beyond horizon), the differences at the close and at the
low point, and the day with the largest shortfall.
