# Authorization matrix

Who may call each core-api endpoint, and how the internal AI API is reached.
The routes table is generated from the code's own declarations and checked by
`services/core-api/tests/test_authorization_audit.py`: when a view's
permission class or `org_roles` changes, or an endpoint is added, that test
fails until this table says the same thing.

## Access kinds

| Access | Who | Refusals |
|---|---|---|
| public | anyone, no session | — (login still needs the CSRF cookie and token) |
| signed-in | any active signed-in user | 401 signed out |
| member | members of the organization in the path, by role | 401 signed out · 404 not a member (also for unknown organizations, so other tenants' IDs cannot be probed) · 403 role not granted |
| staff | staff accounts (operators), not organization members | 401 signed out · 403 not staff |

Methods a view does not list are refused for everyone, owners and staff
included (403 on organization routes, 405 elsewhere). `HEAD` follows `GET`.
Objects are always looked up inside the organization in the path, so an ID
from another organization answers 404 even for that organization's owner.

## Routes

`✅` granted, `—` refused with 403, `·` not role-based.

<!-- routes:start -->
| Route | Method | Access | Owner | Accountant | Analyst |
|---|---|---|---|---|---|
| `/api/v1/health/live` | GET | public | · | · | · |
| `/api/v1/health/ready` | GET | public | · | · | · |
| `/api/v1/auth/csrf` | GET | public | · | · | · |
| `/api/v1/auth/login` | POST | public | · | · | · |
| `/api/v1/auth/logout` | POST | signed-in | · | · | · |
| `/api/v1/auth/session` | GET | signed-in | · | · | · |
| `/api/v1/orgs/{org_id}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}` | PATCH | member | ✅ | — | — |
| `/api/v1/orgs/{org_id}/members` | GET | member | ✅ | — | — |
| `/api/v1/orgs/{org_id}/members/me` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/bank-accounts` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/bank-accounts` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/categories` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/categories` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/transactions` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/journal-entries` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/imports` | GET | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/imports` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/imports/{batch_id}` | GET | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/imports/{batch_id}/preview` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/imports/{batch_id}/commit` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/customers` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/customers` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/vendors` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/vendors` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/invoices` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/invoices` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/invoices/{invoice_id}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/invoices/{invoice_id}` | PATCH | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/invoices/{invoice_id}/send` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/invoices/{invoice_id}/void` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/invoices/{invoice_id}/payments` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/bills` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/bills` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/bills/{bill_id}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/bills/{bill_id}` | PATCH | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/bills/{bill_id}/approve` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/bills/{bill_id}/void` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/bills/{bill_id}/payments` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/billing/calendar` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/forecasts` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/forecasts` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/forecasts/{snapshot_id}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/forecasts/{snapshot_id}/scenario-preview` | POST | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/forecasts/{snapshot_id}/scenarios` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/forecasts/{snapshot_id}/scenarios` | POST | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/scenarios/{scenario_id}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/scenarios/{scenario_id}/versions` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/scenarios/{scenario_id}/versions` | POST | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/scenarios/{scenario_id}/versions/{version}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/scenarios/{scenario_id}/versions/{version}/facts` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/categorization-runs` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/category-suggestions` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/category-suggestions/{suggestion_id}` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/category-suggestions/{suggestion_id}/decision` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/jobs` | POST | member | ✅ | ✅ | — |
| `/api/v1/orgs/{org_id}/reports/net-cash` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/orgs/{org_id}/reports/category-trends` | GET | member | ✅ | ✅ | ✅ |
| `/api/v1/ops/slo` | GET | staff | · | · | · |
<!-- routes:end -->

## What the audit checks

`test_authorization_audit.py` walks Django's URL resolver, so a new endpoint
is covered without editing the test:

- the table above equals the code;
- only the four public endpoints above are open; every route under
  `/orgs/<org_id>/` uses `OrganizationScopedView` and nothing else does;
- `org_roles` grants only methods the view handles, and every handler is
  granted to at least one role; analysts write nothing but scenarios;
- every protected route × method answers 401 signed out, 404 to a signed-in
  user without a membership and to the owner of another organization, 403 to
  each role it is not granted, and is not refused for the roles it is;
- the staff route answers staff only;
- unhandled methods are refused for owners and staff;
- real objects of organization B (invoice, bill, forecast snapshot, scenario
  and version, import batch, category suggestion), addressed under
  organization A's path by A's owner, answer 404 for every method and stay
  unchanged.

## Internal AI token

`AI_API_INTERNAL_TOKEN` has exactly one audience: core-api presents it to the
AI API. It is never a credential for core-api (core-api only accepts its
session cookie; a request carrying the token as a bearer is still signed out,
which the audit checks on every protected route).

- **Sending side (core-api, `modules/ai/client.py`):** the token goes only to
  `AI_API_URL`, which must be plain `http`/`https` with a host and no
  credentials, query or fragment (anything else is `not_configured`).
  Redirects are never followed: urllib's default handler turns a POST
  answered with 301/302/303 into a GET to whatever host the `Location` names
  and copies the `Authorization` header along (the audit reproduced this
  with two loopback servers). Any 3xx answer is now reported as
  `model_unavailable` and the token stays put
  (`services/core-api/tests/test_ai_token_audience.py`).
- **Receiving side (ai-api, `app/internal.py`):** a middleware refuses every
  path except health (and the docs, locally) without the token, before
  routing or reading the body: 401 `unauthorized`, or 503 `not_configured`
  when no token is set. FastAPI's validation errors echo the input they
  refused and describe the schema, so callers without the token used to get
  them; now only core-api does. Each handler then checks the token again and
  requires `X-LedgerLens-Organization` to equal the body's organization.
  `services/ai-api/tests/test_internal_routes.py` walks the app's routes and
  probes each with missing, malformed and wrong tokens and hostile bodies.
