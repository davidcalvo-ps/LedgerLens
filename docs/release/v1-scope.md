# v1 scope freeze

Version **1.0.0-rc.1** is the first release candidate of LedgerLens. From this
point v1 takes fixes, tests and documentation only; anything new goes to the
v1.1 backlog below. The version lives in the root `VERSION` file and is
repeated in the service packages and health endpoints; the API surface below
is checked against the code. Both are enforced by
`services/core-api/tests/test_release.py`.

## Version

| Where | Value | Format |
|---|---|---|
| `VERSION` | `1.0.0-rc.1` | Semantic Versioning, source of truth |
| `apps/web/package.json` | `1.0.0-rc.1` | npm (SemVer) |
| `services/core-api/pyproject.toml`, `services/ai-api/pyproject.toml` | `1.0.0rc1` | PEP 440 spelling of the same version |
| `RELEASE_VERSION` in core-api settings and ai-api config | `1.0.0-rc.1` | default for `LEDGERLENS_VERSION` |
| `GET /api/v1/health/live`, ai-api `GET /v1/health/live` | `version` field | `LEDGERLENS_VERSION` when set (staging sets the image tag), else `RELEASE_VERSION` |

## Frozen API surface

Every core-api endpoint belongs to one of these route groups (all under
`/api/v1/`). Who may call each route is in
[the authorization matrix](../security/authorization-matrix.md). A route group
that is not in this table fails the release test: new groups wait for v1.1.

<!-- api-groups:start -->
| Route group | Area | What v1 promises |
|---|---|---|
| `health` | Operations | Liveness and readiness (PostgreSQL, Redis) without credentials |
| `auth` | Identity | Session sign-in with CSRF, sign-out, current session |
| `ops` | Operations | Staff-only SLO and AI cost summary |
| `orgs/{org_id}` | Tenancy | Organization details; owners rename |
| `orgs/{org_id}/members` | Tenancy | Member list (owners) and the caller's own membership |
| `orgs/{org_id}/bank-accounts` | Ledger | Bank accounts with posted balances |
| `orgs/{org_id}/categories` | Ledger | Category list; owners and accountants create |
| `orgs/{org_id}/transactions` | Ledger | Read-only, filtered, paginated transactions |
| `orgs/{org_id}/journal-entries` | Ledger | Read-only balanced journal entries with lines |
| `orgs/{org_id}/imports` | Imports | CSV upload, preview with mapping, idempotent commit |
| `orgs/{org_id}/customers` | Billing | Customers for invoices |
| `orgs/{org_id}/vendors` | Billing | Vendors for bills |
| `orgs/{org_id}/invoices` | Billing | Invoices with numbering, send, payments, void, audit events |
| `orgs/{org_id}/bills` | Billing | Bills with approval, payments, void, audit events |
| `orgs/{org_id}/billing` | Billing | Due-date calendar of open items |
| `orgs/{org_id}/forecasts` | Forecast | Immutable daily cash snapshots, scenario preview and creation |
| `orgs/{org_id}/scenarios` | Forecast | Versioned scenario overlays and their facts envelopes |
| `orgs/{org_id}/categorization-runs` | AI review | Request category suggestions from the AI API |
| `orgs/{org_id}/category-suggestions` | AI review | Review queue; approval is the only way a suggestion changes a transaction |
| `orgs/{org_id}/jobs` | Jobs | Queue import commits, categorization and forecast snapshots idempotently |
| `orgs/{org_id}/reports` | Reports | Monthly net cash (reconciled) and category trends |
<!-- api-groups:end -->

The internal AI API (`services/ai-api`, reachable only with the internal
token) is frozen at `GET /v1/health/live`, `POST /v1/categorizations` and
`POST /v1/briefings`.

### What may still change before 1.0.0

* Bug fixes that keep request and response shapes, including stricter
  validation of input that was already documented as invalid.
* New optional response fields. Removing or renaming a field, changing a type
  or a status code, or adding a required request field waits for v2.
* Migrations: additive only (new tables, nullable columns, indexes,
  constraints that existing data already satisfies) and reversible.

## Web app in v1

| Page | State |
|---|---|
| Sign-in, workspace switcher | Done |
| Transactions `/transactions` | Done |
| Imports `/imports` | Done (upload, mapping, preview, commit) |
| Invoices and bills `/invoices` | Done |
| Scenarios `/scenarios` | Done (sliders, runway chart, versions) |
| Dashboard `/` | Placeholder tiles with an empty state; figures are on the Transactions and Scenarios pages |
| AI review `/ai-review`, Settings `/settings` | Placeholder pages; the review queue is API-only in v1 |

## Deferred to v1.1

Planned items that are not in v1. Each is either API-only today or absent.

| Item | Today |
|---|---|
| AI review center in the web app | Suggestions are reviewed through the API |
| Dashboard figures (cash on hand, bills due, receivables, runway) | Placeholder tiles |
| Job status and progress API, job polling and failure notices in the UI | Jobs are queued and run; status is visible only in the database and logs |
| Stored briefings and a fact-linked narrative view | The AI API answers briefings; core-api does not store or show them |
| Policy-document search (pgvector) | Not built; no retrieval index exists |
| Prompt and privacy documentation, labelled evaluation corpus, explanation coverage measurements | Not done; behaviour is covered by tests only |
| CSV export of reports and a printable monthly report | Reports are JSON only |
| Load test of the ledger and forecast hot paths, restore rehearsal, Redis outage test, incident playbook | Forecast benchmark only (`manage.py bench_forecast`) |
| Readiness rehearsal of migrations, dependency and container scanning, rate limits and AI cost quotas in core-api | Readiness endpoint exists; AI daily budget is reported by `/ops/slo` but not enforced |
| Architecture decision log beyond ADR 0001, privacy and retention notice, secrets inventory, accessibility audit | Not done |
| Public demo applied on Render | `public_demo = true` mode, nightly `reset_demo`, `scripts/demo_smoke.py` and the monitor workflow exist and are rehearsed locally ([public demo](../ops/public-demo.md)); never applied |

## Release candidate checklist

1. Tests pass: `ruff check .` and `pytest` in both services, web lint,
   typecheck, tests and build (`scripts/dev.sh check`), migrations job on
   PostgreSQL.
2. `CHANGELOG.md` regenerated: `python3 -B scripts/changelog.py --output CHANGELOG.md`.
   It lists every merged branch from the `--no-ff` merges on `main`; commits of
   a branch that is not merged yet are listed under "Not merged yet".
3. After the release branch is merged into `main`, the merge commit is tagged
   `v1.0.0-rc.1` (annotated) and the tag is pushed.
