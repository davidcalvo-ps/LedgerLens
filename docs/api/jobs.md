# Background jobs API

Slow work runs on a Celery worker instead of inside the web request:
committing a statement import, asking the AI API for category suggestions and
storing a cash forecast snapshot. Each job is a row in PostgreSQL (`jobs`);
the Celery message carries only the job ID.

## Queue a job

```
POST /api/v1/orgs/<org>/jobs
Idempotency-Key: import-2026-11-a1
{"kind": "import_commit", "params": {"batch_id": "<import id>"}}
```

Owners and accountants only (analysts 403, non-members 404).

| Kind | Parameters | Does the same as |
|---|---|---|
| `import_commit` | `batch_id` (a previewed import of this organization) | `POST /imports/<id>/commit` |
| `categorization` | `transaction_ids` (optional, 1–50 UUIDs) | `POST /categorization-runs` |
| `forecast_snapshot` | `currency`, `as_of`, `horizon_days`, `low_cash_threshold` (all optional) | `POST /forecasts` |

Parameters hold IDs, dates, codes and amounts in minor units only. A forecast
job without `as_of` is fixed to the current UTC date when it is queued,
so every attempt computes the same forecast.

| Response | When |
|---|---|
| `202` + job | queued; dispatched to the worker after the request's transaction commits |
| `200` + job, `Idempotent-Replayed: true` | the same key was already used for the same kind and parameters |
| `400 idempotency_key_required` | missing header, or not 8–80 of `A-Z a-z 0-9 . _ : -` |
| `409 idempotency_key_reused` | the key was used for this kind with other parameters (`details.job_id`) |
| `422 invalid_kind` / `invalid_params` / `unknown_batch` | nothing was stored |

A job looks like this (the status endpoint comes next):

```json
{
  "id": "…", "kind": "import_commit", "status": "succeeded",
  "params": {"batch_id": "…"}, "attempts": 1, "max_attempts": 3,
  "error_code": null, "last_error_code": null,
  "result": {"batch_id": "…", "imported_count": 41, "duplicate_count": 2, "replayed": false},
  "created_at": "…", "run_after": "…", "started_at": "…", "finished_at": "…"
}
```

Results hold IDs and counts: `import_commit` → `batch_id`, `imported_count`,
`duplicate_count`, `replayed`; `categorization` → `run_id`, `suggestion_count`,
`suggested_count`; `forecast_snapshot` → `snapshot_id`, `version`, `reused`.

## Idempotent identifiers

- A job is unique per `(organization, kind, Idempotency-Key)` (database
  constraint); concurrent requests with one key store one job.
- An import job commits its batch with the key `job:<job id>`, so a later
  attempt of the same job is a replay of the commit, never a second insert.
  If the batch was committed another way meanwhile, the job fails with
  `already_committed`.
- Forecast snapshots are already reused when their inputs hash matches, so two
  jobs over the same facts point at the same snapshot (`reused: true`).
- Categorization only looks at transactions without a pending suggestion, so a
  second job finds nothing to send (`nothing_to_categorize`).

## Running, retries and leases

```
queued ──claim──▶ running ──▶ succeeded
   ▲                 │  └───▶ failed       (refusal, or attempts used up)
   └──── retry ──────┘                     (retryable error, after a delay)
```

1. **Claim** (own transaction): only a `queued` job whose `run_after` has come,
   or a `running` job whose lease expired, is claimed. The claim counts the
   attempt and sets a lease (`LEDGERLENS_JOBS_LEASE_SECONDS`, 600). A
   duplicate Celery message finds the job running or finished and does nothing.
2. **Run** (second transaction, job row locked): the handler runs and the
   job's outcome is saved in the same transaction. A worker that dies half way
   commits nothing; once the lease expires the job may be claimed again (on the
   last attempt it fails with `worker_lost`).

| Error | Retried? | Notes |
|---|---|---|
| `model_unavailable` (AI API down or timed out) | yes | each attempt leaves a failed categorization run on record |
| any unexpected exception → `internal_error` | yes | the handler's writes are rolled back; only the exception class is logged |
| every other refusal (`import_has_errors`, `already_committed`, `nothing_to_categorize`, `not_configured`, `model_output_invalid`, `as_of_in_future`, …) | no | the job fails with that code |

Retries wait 30 s, 60 s, 120 s … (`LEDGERLENS_JOBS_RETRY_BASE_SECONDS`, capped
by `LEDGERLENS_JOBS_RETRY_MAX_SECONDS`, 600) up to
`LEDGERLENS_JOBS_MAX_ATTEMPTS` (3) attempts. `last_error_code` keeps the most
recent failure while a job waits for its retry; `error_code` is set only on
`failed` jobs.

Celery is configured with late acknowledgement and a prefetch of 1. Celery beat
runs `jobs.dispatch_due_jobs` every minute: it re-sends queued jobs that are
due and running jobs whose lease ran out, which also covers jobs queued while
Redis was unreachable (the request still answers `202`; dispatch failures are
logged as a warning with the error class).

## Running the worker

Compose starts a `worker` service (`celery -A config worker --beat`) from the
core-api image; it shares the `import-files` volume with core-api so it can
read uploaded statements (staging uses the `database` import store instead, see
[staging](../ops/staging.md)). Outside Compose:

```
cd services/core-api
celery -A config worker --beat --loglevel INFO
```

The handler of a categorization job keeps the job row locked while it waits
for the AI API (bounded by `AI_API_TIMEOUT_SECONDS`).
