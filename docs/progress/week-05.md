# Week 05: Forecast engine & scenarios

- Goal: a deterministic daily cash projection from booked facts, stored as immutable
  snapshots, and "what if" scenarios that never touch the ledger.
- Delivered:
  - `modules/forecast` engine, policy `cash-daily-v1`: opening posted cash in one
    currency plus open receivables minus payables per calendar day; overdue items on
    day 1, items after the horizon counted, other currencies excluded, low-cash date and
    lowest balance; six golden fixtures
  - immutable forecast snapshots (canonical inputs and result with SHA-256, gap-free
    per-organization versions, identical inputs reuse the stored snapshot)
  - scenario overlays, policy `scenario-overlay-v1`: delay receivables/payables, delay
    one item, one-off inflow or cost; append-only scenario versions with stale-version
    conflicts; day-by-day comparison with the base
  - React `/scenarios`: delay sliders, one-off cost, live preview, runway chart and
    daily table, save and version scenarios
  - [Daily cash projection](../forecast/cash-projection.md): formula, a worked example
    checked by a test, an annotated screenshot, benchmark results and known limits
- Tests added / CI result: engine golden fixtures, leap-day and month-end scenario
  dates, concurrent snapshot and scenario saves on PostgreSQL, the documented worked
  example (`tests/test_forecast_docs.py`), the benchmark command
  (`tests/test_forecast_bench.py`): 632 pytest pass locally on PostgreSQL 17 (631 + 1
  PostgreSQL-only skip on SQLite); 85 web Vitest tests.
- Performance: `manage.py bench_forecast` over 100,000 transactions and 2,000 open
  documents: median 173 ms → 119 ms after reading all opening balances in one grouped
  query instead of one query per bank account.
- Security or reliability concerns: snapshots and scenario versions are append-only (model
  guard and PostgreSQL trigger); scenarios only change a copy of a snapshot's inputs.
- Unfinished work: forecasts are computed in the request (no Celery job yet); no
  recurring items or uncertainty range (see Known limits); the CI run is not observed.
- Next: week 6, AI categorization with review and background jobs.
