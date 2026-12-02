# Week 04: CSV import, bills & invoices

- Goal: bank statements come in through a CSV import that can never insert a row twice,
  and receivables/payables are tracked as invoices and bills with explicit states.
- Delivered:
  - `modules/imports`: import batches (one per organization and file hash), a
    content-addressed object store, a CSV parser with explicit date formats and exact
    amounts, upload → preview → commit with an `Idempotency-Key`;
    [Imports API](../api/imports.md)
  - React `/imports` wizard: upload, column mapping, preview with line-numbered errors,
    duplicates and spreadsheet-formula warnings, commit once
  - `modules/billing`: customers, vendors, invoices (per-organization numbering), bills,
    payments and an append-only event history; state machine with version checks,
    overpayment refusal, idempotent payments and a due-date calendar;
    [Invoices and bills API](../api/billing.md)
  - React `/invoices` page: invoice and bill tabs, status filter and paging in the URL,
    due/overdue labels, draft forms (invoice lines with an exact running total, inline
    new customer/vendor), document view with lines, payments and history, and the status
    actions the state machine allows (send/approve, void with a reason, record payment)
- Tests added / CI result: import abuse tests (duplicate files, replays, formula cells,
  malformed rows), billing state-machine, concurrency and role-matrix tests: 512 pytest
  pass locally on SQLite and on PostgreSQL 17; 68 web Vitest tests. The billing page was
  driven end to end in Chromium against the API on PostgreSQL (23 checks: draft → sent →
  part paid → paid, stale-version reload, overpayment refusal, bill void, duplicate
  reference, read-only analyst, 390 px layout).
- Security or reliability concerns: a retried payment reuses its `Idempotency-Key`, so a
  timeout cannot record it twice; actions always send the `version` they were based on,
  and a 409 asks the person to reload instead of overwriting someone else's change.
- Unfinished work: payments are not yet matched to imported bank transactions
  (reconciliation); no committed browser test suite yet; the CI run is not observed.
- Next: week 5, forecast engine and scenarios.
