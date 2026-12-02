# Week 03: Ledger & accounting primitives

- Goal: bank accounts, categories, transactions and balanced journal posting with exact
  money handling, readable through paginated endpoints and a React transactions table.
- Delivered:
  - `modules/ledger`: bank accounts, categories, transactions, journal entries and lines
    with database constraints (one target and one positive side per line, ISO currency,
    non-zero transactions, re-import dedupe key) and migration `0001`
  - `money.py`: integer minor units per currency, floats refused, rounding only when
    named, currency mismatches are errors
  - Posting service: balanced, same tenant, same currency, atomic; reversal instead of
    edits, at most once; `post_transaction` for categorized bank rows
  - Paginated `bank-accounts` (posted balances), `categories`, `transactions` (filters,
    whitelisted ordering, stable tie-breakers) and `journal-entries`;
    [Ledger API](../api/ledger.md)
  - React `/transactions` page: account tiles, sortable and paginated table, URL state
  - `check_ledger_invariants(organization)`: re-checks stored entries for balance, line
    count, tenant and currency agreement, transaction ↔ entry agreement and reversal rules
  - `seed_demo_ledger`: three months of invented transactions for both demo
    organizations, idempotent, with documented closing balances
  - [Ledger invariants, ER diagram and sample journal entries](../ledger/invariants.md)
- Tests added / CI result: money, posting boundary (one minor unit off, bigint limits,
  JPY/KWD), API role-matrix and pagination tests, demo-seed and invariant-audit tests:
  248 pytest pass locally on SQLite and on PostgreSQL 17. The CI `migrations` job now
  also runs the ledger seed twice and checks the documented balances.
- Security or reliability concerns: no FX; journal entries are only written by the
  service, but there is no write API yet, so posting from the UI waits for week 4
  (CSV import).
- Unfinished work: the React page and the new CI steps still need a first run in CI;
  no browser test of the transactions page yet.
- Next: week 4, CSV import, reconciliation, bills and invoices.
