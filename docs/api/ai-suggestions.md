# AI category suggestions

Suggestions help sort uncategorized bank transactions. They are advice only:
nothing on a transaction changes until an owner or accountant approves a
suggestion. Posting the categorized transaction stays a separate step.

```mermaid
sequenceDiagram
    participant R as Reviewer (owner/accountant)
    participant C as core-api (Django)
    participant A as ai-api (FastAPI, internal)
    participant M as Model provider (mock by default)
    R->>C: POST /orgs/<org>/categorization-runs
    C->>A: POST /v1/categorizations (bearer token, X-LedgerLens-Organization)
    A->>A: safe input policy (mask, clean, cut)
    A->>M: SafePrompt
    M-->>A: raw JSON
    A->>A: allowlist + schema checks
    A-->>C: suggestions
    C->>C: re-check, store pending suggestions
    R->>C: POST …/category-suggestions/<id>/decision
    C->>C: approve → transaction.category set (locked, once)
```

## core-api endpoints

All under `/api/v1/orgs/<org_id>/`. Non-members get 404, analysts may read but not
ask or decide (403).

| Method | Path | Who | Result |
|---|---|---|---|
| POST | `categorization-runs` | owner, accountant | `{"transaction_ids"?: [uuid]}` → 201 run + pending suggestions |
| GET | `category-suggestions?status=pending\|approved\|rejected` | all roles | paginated; pending ordered by transaction date |
| GET | `category-suggestions/<id>` | all roles | one suggestion |
| POST | `category-suggestions/<id>/decision` | owner, accountant | `{"decision": "approve"\|"reject", "category_id"?, "note"?}` |

Without `transaction_ids`, a run takes up to 50 of the oldest transactions that
have no category, no journal entry and no pending suggestion. Every suggestion
carries `"generated": true`, the model's `rationale`, a `confidence` string
(`"0.800"`) and `low_confidence` when the pick fell below the AI API's floor.

### Errors

| Status | `code` | Meaning |
|---|---|---|
| 409 | `nothing_to_categorize` | no eligible transactions |
| 409 | `no_categories` / `too_many_categories` | no active categories / more than 200 |
| 422 | `transactions_not_eligible` | listed IDs unknown, other tenant, categorized, posted or already pending (`details.transaction_ids`) |
| 502 | `model_output_invalid`, `tenant_mismatch`, `unauthorized` | the answer was refused; a failed run is stored (`details.run_id`, error codes only) |
| 503 | `model_unavailable`, `not_configured` | AI API down, model down, or no token configured |
| 409 | `suggestion_not_pending` | already approved or rejected |
| 409 | `transaction_changed` | categorized or posted since the suggestion was made |
| 422 | `category_required` | no suggested category and none chosen |
| 422 | `invalid_category` | archived or another organization's category |
| 422 | `kind_mismatch` | e.g. an expense category for money coming in |

When a run fails, categorize by hand; nothing was stored except the failed run.

## ai-api: `POST /v1/categorizations`

Internal only (no route from outside the Compose `services` network). Requires
`Authorization: Bearer $AI_API_INTERNAL_TOKEN` and `X-LedgerLens-Organization`
equal to the body's `organization_id`. Prompt version `categorize.v1`, input
policy `safe-input.v1`.

### Safe input policy

The model sees only: transaction ID, cleaned description, direction (`in`/`out`),
amount in minor units and currency, plus the allowed categories (ID, cleaned
name, kind). No dates, account names, user identities or organization ID.
Descriptions are NFKC-normalized, control/invisible characters dropped, emails
→ `[email]`, IBAN-like strings → `[iban]`, runs of 6+ digits → `[number]`, then
cut to 120 characters. Descriptions go in the user message as JSON data, never
in the system prompt.

### Output checks

The model's answer must be one JSON object `{"suggestions": [...]}` with exactly
one item per requested transaction. Refused as a whole (502 with codes only)
when it is not JSON, has unknown fields or wrong types, misses/repeats/invents a
transaction, names a category outside the allowlist, picks a kind that cannot
explain the direction, gives a confidence outside 0–1, or writes a rationale
with a number that is in neither the description nor a category name
(`rationale_number`) or with a link (any scheme, `www.`) or a domain the
description does not hold (`rationale_link`) — rationales are shown to
reviewers, so a model obeying text planted in a statement line must not get a
link or a figure in front of them. Picks below
`AI_MIN_CONFIDENCE` (default 0.6) come back as no suggestion with
`low_confidence: true`. core-api repeats the tenant, allowlist and kind checks
on the answer before storing anything.

### When things go wrong

core-api treats every failure the same way: a failed run with codes only, no
suggestions, no change to any transaction, and a message telling the reviewer
to categorize by hand. Transactions stay eligible for the next run.

| What happened | core-api answers |
|---|---|
| AI API unreachable, timed out, connection reset | 503 `model_unavailable` |
| AI API refuses the token (`unauthorized`) or has none | 503 `not_configured` |
| AI API answers 5xx/other without a known code, or HTML | 503 `model_unavailable` |
| Not JSON, wrong types, `low_confidence` not a boolean, other prompt version | 502 `model_output_invalid` |
| Answer names another organization | 502 `tenant_mismatch` |
| Answer names a transaction or category outside this request | 502 `model_output_invalid` (`unknown_transaction` / `unknown_category`) |

Only the codes above are passed on; anything else upstream sends becomes
`model_unavailable`, and `errors` keeps only short lowercase codes. Response
bodies are never logged. A pick marked `low_confidence: true` is stored without
a category even if the answer named one, so approving it needs the reviewer to
choose (422 `category_required` otherwise). Covered by
`services/core-api/tests/test_ai_failures.py`.

### Configuration

| Variable | Service | Default |
|---|---|---|
| `AI_API_INTERNAL_TOKEN` | both | empty → 503 `not_configured` |
| `AI_API_URL` | core-api | `http://127.0.0.1:8100` |
| `AI_API_TIMEOUT_SECONDS` | core-api | `10` |
| `AI_PROVIDER` | ai-api | `mock` (deterministic keyword matcher) or `off` |
| `AI_MIN_CONFIDENCE` | ai-api | `0.6` |
