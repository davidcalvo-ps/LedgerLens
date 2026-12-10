# Week 06: AI categorization, background jobs & staging

- Goal: category suggestions that change nothing until a person approves them,
  slow work on a Celery worker, and a staging environment described as code.
- Delivered:
  - ai-api `POST /v1/categorizations` (`categorize.v1`, allowlisted category IDs,
    `safe-input.v1` masking, deterministic mock provider, `off` switch) and core-api
    `modules/ai`: suggestion runs, pending suggestions, approve/reject as the only path
    to a transaction's category ([AI suggestions API](../api/ai-suggestions.md))
  - failure handling: outages, invalid or oversized answers, answers naming another
    organization, transaction or category, low-confidence picks
  - `modules/jobs`: idempotent jobs for import commits, categorization and forecast
    snapshots on Celery with leases, retries with backoff and a beat dispatcher
    ([jobs API](../api/jobs.md))
  - staging in Terraform on Render with managed PostgreSQL 17, private core-api/ai-api,
    a Celery worker, nginx web image, generated secrets and `config.settings.staging`;
    uploads kept in PostgreSQL because the API and the worker share no disk
    ([staging](../ops/staging.md))
- Tests added / CI result: 779 core-api pytest on PostgreSQL 17 (778 + 1 skip on
  SQLite), 52 ai-api pytest, `terraform test` 7 runs against mocked providers, a CI job
  that builds the three images and runs Django's deploy checks inside the core-api one.
  The CI run is not observed.
- Security or reliability concerns: staging refuses weak secrets, `*` hosts, non-HTTPS
  origins and database connections without TLS; PostgreSQL and the broker accept no
  connections from outside Render; the model is off in staging by default.
- Unfinished work: nothing applied to a real Render account yet; job status API and UI
  polling; React review center for suggestions; prompt/privacy doc and evaluation corpus.
- Next: week 7, staging migration and worker retry tests, runbook, cited briefings.
