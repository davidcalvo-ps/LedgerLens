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

## Worked example

A EUR forecast as of 2026-12-07 over 7 days, threshold 0.00 (the same inputs
are rebuilt in `tests/test_forecast_docs.py`, which fails if this section and
the engine disagree):

| Fact | Amount | Due | Treated as |
|---|---|---|---|
| Operating account | 12,000.00 | — | opening cash |
| Card account | −1,500.00 | — | opening cash |
| USD account | 5,000.00 USD | — | excluded (`other_currency`) |
| INV-00007 | 2,000.00 in | 2026-12-03 | overdue → 2026-12-08 |
| Rent | 3,500.00 out | 2026-12-09 | on its due date |
| Payroll | 9,800.00 out | 2026-12-11 | on its due date |
| INV-00009 | 4,200.00 in | 2026-12-12 | on its due date |
| VAT | 7,900.00 out | 2026-12-20 | after the horizon, counted only |
| INV-00010 | 1,000.00 USD in | 2026-12-10 | excluded (`other_currency`) |

`opening = 12,000.00 − 1,500.00 = 10,500.00`. The second column of closing
balances is a scenario with `{"type": "delay", "target": "receivables", "days": 18}`:
the overdue INV-00007 moves from 2026-12-08 to 2026-12-26 and INV-00009 from
2026-12-12 to 2026-12-30, both past the horizon.

<!-- worked-example:start -->
| Date | In | Out | Base closing | Scenario closing | Difference |
|---|---|---|---|---|---|
| 2026-12-07 | | | 10,500.00 | 10,500.00 | 0.00 |
| 2026-12-08 | 2,000.00 | | 12,500.00 | 10,500.00 | -2,000.00 |
| 2026-12-09 | | 3,500.00 | 9,000.00 | 7,000.00 | -2,000.00 |
| 2026-12-10 | | | 9,000.00 | 7,000.00 | -2,000.00 |
| 2026-12-11 | | 9,800.00 | -800.00 | -2,800.00 | -2,000.00 |
| 2026-12-12 | 4,200.00 | | 3,400.00 | -2,800.00 | -6,200.00 |
| 2026-12-13 | | | 3,400.00 | -2,800.00 | -6,200.00 |
| 2026-12-14 | | | 3,400.00 | -2,800.00 | -6,200.00 |
<!-- worked-example:end -->

* Base: lowest balance −800.00 on 2026-12-11, which is also the low-cash date;
  closing 3,400.00; one payable (7,900.00) beyond the horizon; one overdue
  receivable (2,000.00).
* Scenario: low-cash date unchanged (2026-12-11) but the low point deepens to
  −2,800.00 and never recovers inside the horizon; the largest shortfall is
  −6,200.00 on 2026-12-12; beyond the horizon: 3 items, 6,200.00 in and
  7,900.00 out.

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

## On screen

![Scenarios page with numbered callouts](images/scenario-annotated.png)

The `/scenarios` page for the Lumen demo organization with a few demo invoices
and bills, a 60-day base forecast and customers paying 18 days late:

1. **Base forecast** — the stored snapshot the scenario starts from (version,
   currency, `as_of`, horizon). *New forecast from today* stores a new
   snapshot, or reuses the last one when nothing changed.
2. **Scenario changes** — the two delay sliders (`delay` receivables /
   payables) and one one-off cost. Every change is previewed at once; nothing
   is stored until *Save scenario*.
3. **Headline figures** — base → scenario for the low-cash date, lowest
   balance, closing balance (with the difference), the largest shortfall and
   what moved past the horizon.
4. **Runway chart** — closing balance per day, base in grey and scenario in
   blue, drawn as steps because cash changes only on due dates.
5. **Legend** — the dashed red line is the low-cash threshold; vertical dotted
   lines mark the low-cash dates. *Show daily table* lists the same numbers
   for screen readers and copying.

## Performance

`python manage.py bench_forecast` seeds a synthetic organization
(`forecast-bench`, fixed random seed, DEBUG only) and times `collect_inputs` +
`project` without storing a snapshot. `--explain N` prints
`EXPLAIN (ANALYZE, BUFFERS)` for the N slowest statements on PostgreSQL.

Measured 2026-12-07 on the development VPS (embedded PostgreSQL 17, default
settings, warm cache), 100,000 bank transactions over two years (99,000 posted,
1,000 unposted), 4 accounts, 1,000 invoices + 1,000 bills, 92-day horizon:

| Version | SQL statements | Median | Max (7 runs) |
|---|---|---|---|
| One balance query per bank account | 8 | 173 ms | 213 ms |
| One grouped balance query (current) | 5 | 119 ms | 166 ms |

The engine itself takes about 5 ms; the rest is SQL and building 2,000 Django
objects. The opening-cash query is the largest single cost (≈40–55 ms):

```
Finalize GroupAggregate                         (actual time=54.9..57.8 rows=4)
  Group Key: journal_lines.bank_account_id
  -> Parallel Hash Join                          (rows=49500 loops=2)
       Hash Cond: (journal_lines.entry_id = journal_entries.id)
       -> Parallel Seq Scan on journal_lines     Filter: bank_account_id IS NOT NULL
       -> Parallel Hash
            -> Parallel Seq Scan on journal_entries
                 Filter: entry_date <= '2026-12-07' AND organization_id = '…'
Execution Time: 57.8 ms
```

Indexes involved: `journal_entries (organization_id, entry_date)`,
`journal_lines (bank_account_id)` and `journal_lines (entry_id)` (foreign keys),
`invoices`/`bills (organization_id, status)` and `(organization_id, due_date)`,
`transactions (organization_id, posted_on)`. In the benchmark database the
bench organization owns every row, so PostgreSQL rightly prefers sequential
scans; with many tenants the `(organization_id, entry_date)` index narrows the
entries first. No new index was added: none of the plans showed a filter that
an index would have saved, and the forecast reads whole account histories by
design.

## Known limits

These are deliberate simplifications of `cash-daily-v1`, not bugs. Each one is
visible in the result (`overdue`, `beyond_horizon`, `excluded`, `notes`) rather
than hidden in a number.

| Limit | Effect | Where it shows |
|---|---|---|
| Opening cash is the whole posted history | Every forecast sums all journal lines up to `as_of` (see Performance); there is no balance cache or period close yet | response time grows with history |
| Due date = payment date | Customers who habitually pay late, early payment discounts and bank processing days are not modelled; weekends and holidays are not shifted | the scenario sliders are the way to test lateness |
| Overdue items land on day 1 | An invoice 90 days late is assumed to be paid tomorrow, in full | `overdue: true` on the item, `overdue` totals |
| Only invoices and bills | Recurring costs (payroll, rent, subscriptions) and expected sales without an invoice are missing unless entered as bills/invoices or scenario one-offs | horizon totals look better than reality the further out you go |
| Unposted bank rows are left out | Imported statement lines waiting for review do not count as cash | `notes.unposted_transactions` with count and sum |
| One currency per forecast | No FX conversion; a business holding EUR and USD sees two separate forecasts | `excluded` with `other_currency` |
| Document status is read as it is now | Payments are replayed by `paid_on`, but a document voided or edited after `as_of` is read in its current state, so an old `as_of` is not a full time machine | — |
| No uncertainty range | The series is a single deterministic path, not an interval; there is no calibration against past payment behaviour | — |
| Horizon at most 92 days | Longer views need a different policy (recurring items, uncertainty) | 400 on `horizon_days` |
| Scenarios move whole items | A delay moves an item's full outstanding amount; partial payments or instalment plans cannot be modelled yet | — |

Changing any of these means a new policy version and new golden fixtures (see
above); existing snapshots keep the policy they were computed with.
