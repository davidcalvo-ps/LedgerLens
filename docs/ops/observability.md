# Observability: request IDs, metrics and SLOs

core-api measures three things and keeps them in PostgreSQL next to the data
they describe, so staging needs no extra metrics service:

| Series | One measurement per | `name` | `outcome` |
|---|---|---|---|
| `api` | HTTP request (health probes excluded) | method + URL route pattern, e.g. `GET /api/v1/orgs/<uuid:org_id>/reports/net-cash`; `unmatched` for unknown paths | `2xx` `3xx` `4xx` `5xx` |
| `job` | background job attempt | job kind (`import_commit`, `categorization`, `forecast_snapshot`) | `succeeded` `failed` `retry` `worker_lost` |
| `ai` | call to the AI API | `categorize` | `ok` or the failure code (`model_unavailable`, `model_output_invalid`, `not_configured`, `tenant_mismatch`, `internal_error`) |

Measurements are added to one row per minute and `(series, name, outcome)`
(`observability_metric_buckets`): a count, total milliseconds and a latency
histogram with buckets ≤50, ≤100, ≤250, ≤500, ≤1000, ≤2500, ≤10000, ≤60000 ms
and above. A database CHECK keeps the histogram equal to the count. No row
names an organization, a user, a transaction or a path with IDs in it.

A metrics write runs in its own savepoint and never fails the request or job;
a failed write is logged as `metric not recorded: <error class>`. Rows older
than `LEDGERLENS_METRICS_RETENTION_DAYS` (35) are deleted daily by the beat
task `observability.prune_metric_buckets`.

## Request IDs (traces)

- Every response has `X-Request-ID`. A caller's (or proxy's) value is kept if
  it is 8–64 characters of letters, digits, `.`, `_`, `-` and starts with a
  letter or digit; anything else is replaced by a new random ID.
- A job attempt runs under `job-<job id>`.
- The ID is sent to the AI API as `X-Request-ID` and printed in every log line:
  `WARNING django.request [3f2c…] Bad Request: /api/v1/ops/slo`.

One ID therefore finds the request, the job it queued (via the job ID in the
response) and the model call in the logs.

## SLO dashboard

`GET /api/v1/ops/slo?hours=24` — staff accounts only (organization members get
403, signed-out callers 401). `hours` is a whole number from 1 to 720 (default
24); other parameters are refused with `unknown_parameter`, bad windows with
`invalid_window`.

Ratios are integers in basis points (9950 = 99.50 %). An objective with no
measurements in the window is `no_data`, never `met`.

<!-- objectives:start -->
| Objective | Series | Target (bp) | Good measurement |
|---|---|---|---|
| `api_availability` | `api` | 9950 | API requests answered without a server error (5xx) |
| `api_latency` | `api` | 9500 | API requests answered within 500 ms |
| `job_success` | `job` | 9900 | Background jobs that end succeeded (retries are not counted) |
| `job_latency` | `job` | 9500 | Job attempts that finish within 60 s |
| `ai_availability` | `ai` | 9500 | AI API calls that return a usable answer |
<!-- objectives:end -->

Each objective reports `good`, `total`, `actual_bp`, `status`
(`met`/`breached`/`no_data`) and `error_budget_consumed_permille`: the share
of the window's allowed failures already used (1000 = all of it).

`breakdown` lists every route, job kind and AI operation with its count,
outcomes, mean duration and `p95_at_most_ms` — the upper bound of the
histogram bucket holding the 95th percentile (`null` when it is above 60 s).

### AI cost

The AI API does not report token usage yet, so cost is an estimate:
≈ 4 characters per token over the JSON sent and received (only the request
when the answer was unusable, nothing when no model was reached).

| Setting | Default | Meaning |
|---|---|---|
| `LEDGERLENS_AI_COST_CURRENCY` | `USD` | label for the amounts |
| `LEDGERLENS_AI_COST_MICRO_PER_1K_TOKENS` | `0` | price per 1,000 estimated tokens, in millionths |
| `LEDGERLENS_AI_DAILY_COST_BUDGET_MICRO` | `0` | daily budget in millionths; `0` = no budget |

`ai_cost` shows `estimated_tokens`, `spent_micro`, the budget scaled to the
window and `status` (`within_budget`, `over_budget`, `no_budget`).
The mock provider is free; set a price only for a hosted model.

## Reading it during an incident

1. `GET /api/v1/ops/slo?hours=1` — which objective is breached?
2. `breakdown` — which route or job kind carries the `5xx`/`failed` outcomes
   and whose `p95_at_most_ms` moved?
3. Take an `X-Request-ID` from a failing response (or `job-<id>`) and search
   the core-api and worker logs for it.

## Limits

- Per-minute rows in the application database: fine for one staging instance
  and a few hundred requests per minute; a busier deployment should export to
  a time-series store instead.
- Latency is measured inside Django (middleware to response), not at the
  proxy; time spent queued in gunicorn is not included.
- Job latency is the attempt's run time, not the wait in the queue.
- The ai-api service itself is not instrumented yet; its calls are measured
  from core-api.
- There is no web page for the report yet; it is JSON for operators.
