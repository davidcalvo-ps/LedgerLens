# Week 07: cited briefings, monthly reports and service objectives

- Goal: explain scenario results only with figures the system can point to,
  report monthly cash and category trends, and see when the service is unhealthy.
- Delivered:
  - `facts.v1` envelope per scenario version (`GET …/scenarios/<id>/versions/<n>/facts`)
    and ai-api `POST /v1/briefings`, whose statements must cite known facts and repeat
    their numbers exactly, with a fixed template when the model is off or wrong
    ([briefings](../api/briefings.md))
  - cross-tenant and prompt-injection tests over 20 hostile strings; scenario labels
    became non-citable notes
  - `GET …/reports/net-cash` and `…/reports/category-trends` from posted journal lines,
    with month-range limits and a reconciliation against bank balances
    ([reports](../api/reports.md))
  - request IDs across API, jobs and AI calls; per-minute metrics for API routes, job
    attempts and AI calls with estimated AI cost; staff-only SLO report
    `GET /api/v1/ops/slo` ([observability](../ops/observability.md))
- Tests added / CI result: 870 core-api pytest on PostgreSQL 17 (869 + 1 skip on
  SQLite), 192 ai-api pytest; 8 concurrent writers to one metric row keep an exact
  count on PostgreSQL. The CI run is not observed.
- Security or reliability concerns: metrics never name an organization, user or ID;
  a failed metrics write cannot fail a request or job; the SLO report is staff-only.
- Unfinished work: stored briefings and their UI, policy-document retrieval index,
  CSV export and printable report, load test of the ledger/forecast hot path, incident
  playbook with a restore rehearsal and a Redis outage test, a web page for the SLOs.
- Next: week 8, authorization review, readiness and rate limits, release packaging.
