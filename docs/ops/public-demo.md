# Public demo

The public demo is the [staging stack](staging.md) applied with
`public_demo = true`. Visitors sign in with the published demo accounts, see
the two fictional organizations (Lumen Design Studio, Harbor Street Bakery)
and may change anything their role allows; every night the database is wiped
and the documented demo data is seeded again. Everything in it is synthetic:
the organizations, people, bank accounts and transactions are made up
([demo accounts](../setup/demo-accounts.md)).

```mermaid
flowchart LR
  visitor((Visitor)) -- HTTPS --> edge[Render edge<br/>TLS, HTTP → HTTPS]
  edge --> web[web: nginx<br/>SPA + /api/ proxy<br/>HSTS, nosniff, DENY]
  web --> core[core-api<br/>LEDGERLENS_PUBLIC_DEMO=true]
  cron[demo-reset cron job<br/>04:00 UTC<br/>manage.py reset_demo --yes] --> pg[(PostgreSQL 17)]
  core --> pg
  monitor[GitHub Actions<br/>demo-monitor every 30 min] -- HTTPS --> edge
```

## What `public_demo = true` changes

| Part | Effect |
|---|---|
| core-api and worker | `LEDGERLENS_PUBLIC_DEMO=true`: the demo seed commands may run without `DEBUG`, and the liveness answer reports `"public_demo": true` |
| `render_cron_job.demo_reset` | runs `python manage.py reset_demo --yes` from the deployed core-api image with core-api's settings, on `demo_reset_schedule` (default `0 4 * * *`, UTC) |
| `random_password.demo_password` | 24 generated characters, given only to the reset job (`LEDGERLENS_DEMO_PASSWORD`); published to visitors from `terraform output -raw demo_password` |
| AI | unchanged: `ai_provider` is `off` or `mock` in every staging stack, so no visitor text reaches a hosted model |
| Notifications | every service and the reset job e-mail the owner on failure (`notification_override = failure`) |

## `reset_demo`

```sh
python manage.py reset_demo --yes [--password …]   # default: $LEDGERLENS_DEMO_PASSWORD
```

Every check runs before anything is deleted; a refusal exits 1 and leaves the
database as it was:

| Refusal | When |
|---|---|
| `Demo data is only seeded when DEBUG is on or LEDGERLENS_PUBLIC_DEMO=true.` | a normal staging or production deployment |
| `reset_demo deletes every row; pass --yes to confirm.` | `--yes` missing |
| `Pass --password or set LEDGERLENS_DEMO_PASSWORD.` | no password |
| `A public demo password needs at least 16 characters.` | outside `DEBUG`; also Django's password validators |
| `N non-demo organization(s) in this database; nothing was deleted.` | any organization other than the two demo ones exists — a real staging database switched to demo mode by mistake keeps its data |

Then it empties every table (`flush`, a `TRUNCATE` on PostgreSQL — the
append-only triggers on billing events, forecast snapshots and scenario
versions guard `UPDATE`/`DELETE` only), runs `seed_demo_orgs` and
`seed_demo_ledger`, and checks the ledger invariants and the documented
balances (Lumen operating account 14,828.93 EUR, Harbor main checking
5,096.06 EUR). Output masks the e-mail addresses and never contains the
password.

Effects visitors notice: open sessions end (the sessions table is emptied),
and anything they created is gone. Jobs queued just before a reset find their
rows missing and fail; the reset runs at a quiet hour for that reason.

## Monitoring

`scripts/demo_smoke.py` checks the demo from outside, through the public
origin only, and is read-only apart from the session it opens and closes:

| Check | Passes when |
|---|---|
| `web_health` | `GET /healthz` answers 200 |
| `api_live` | liveness is ok, reports the expected version (`--expect-version`) and public demo mode (`--staging` expects the opposite) |
| `api_ready` | PostgreSQL and Redis are reachable |
| `headers` | `/` is the app shell with `nosniff`, `X-Frame-Options: DENY` and, over HTTPS, HSTS |
| `csrf` | the CSRF cookie is set |
| `sign_in` | the demo account signs in and belongs to the demo organization |
| `ledger` | the organization has transactions (the seed ran) |
| `sign_out` | sign-out closes the session |

```sh
DEMO_SMOKE_PASSWORD=$(terraform output -raw demo_password) \
  python3 scripts/demo_smoke.py https://demo.example.com --expect-version <sha>
```

Exit status: 0 all passed, 1 a check failed, 2 bad usage (remote origins must
be `https://`; the password comes only from `DEMO_SMOKE_PASSWORD`). Redirects
are reported, never followed, so the session cookie and CSRF token stay on the
origin. Terraform prints the exact command as `demo_smoke_command`.

`.github/workflows/demo-monitor.yml` runs it every 30 minutes (repository
variable `DEMO_URL`, optional `DEMO_EXPECT_VERSION`, secret
`DEMO_SMOKE_PASSWORD`); a failed scheduled run is the alert. Render's own
health check (`/healthz`) restarts a dead web instance, and the
[SLO report](observability.md) covers latency and error budgets from inside.

## Provisioning

As in [staging](staging.md), with `public_demo = true` in the tfvars:

```sh
terraform plan -var-file=demo.tfvars -out demo.plan && terraform apply demo.plan
terraform output -raw demo_password        # publish it with the demo link
# First seed (the reset job would do it at 04:00 anyway): trigger the
# demo-reset cron job once from the Render dashboard.
```

Rotating the password: `terraform apply -replace=random_password.demo_password`,
then run the reset job and update `DEMO_SMOKE_PASSWORD`.

## What is verified

- `terraform test` (10 runs): plain staging has no reset job, no password and
  `LEDGERLENS_PUBLIC_DEMO=false`; the demo mode wires the job to the deployed
  core-api image, core-api's settings and database, gives the password to the
  job only, notifies on failure, and refuses a malformed schedule.
- `tests/test_demo_reset.py` (SQLite and PostgreSQL 17): refusals delete
  nothing; a reset after visitor changes (renamed organization, extra member,
  extra transaction, an invoice with its append-only event) restores exactly
  the documented data; resets are repeatable and the password signs in.
- `scripts/tests/test_demo_smoke.py`: every check against a fake deployment,
  failure messages, usage errors, redirects not followed, password never printed.
- Locally, without Docker, on a stack like the hosted one: PostgreSQL 17 over
  TLS only, gunicorn with `config.settings.staging` and
  `LEDGERLENS_PUBLIC_DEMO=true`, nginx with the web image's config, and an
  nginx TLS edge setting `X-Forwarded-Proto`: refusals (short password, demo
  mode off, a non-demo organization), reset with the API running, visitor
  changes incl. a billing event gone after the next reset, smoke 8/8 before
  and after.

Not done: an actual `terraform apply` (no Render account here), the scheduled
workflow on GitHub, backup restore on the managed database.
