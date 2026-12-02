# Ledger API

All ledger endpoints live under `/api/v1/orgs/<org_id>/` and use the session
cookie from `POST /api/v1/auth/login`; unsafe methods also need the
`X-CSRFToken` header. The usual tenancy rules apply: 401 when signed out, 404
when the caller is not a member of `<org_id>`, 403 when their role does not
allow the method.

| Endpoint | GET | POST |
|---|---|---|
| `bank-accounts` | every role | owner, accountant |
| `categories` | every role | owner, accountant |
| `transactions` | every role | — (403) |
| `journal-entries` | every role | — (403) |

Transactions and journal entries are read-only here: entries are written by
the posting service and corrected by reversal, never edited. The rules behind
the numbers, an ER diagram and worked entries are in
[ledger invariants](../ledger/invariants.md).

## Money

Every amount is sent twice and never as a float:

- `amount_minor` / `balance_minor` / `debit_minor` …: an integer number of
  minor units (cents for EUR, yen for JPY, fils for KWD). Compute with these.
- `amount` / `balance` / `debit` …: the same value as a decimal string with the
  currency's exact number of decimals (`"-950.50"`, `"1500"` for JPY).

JavaScript numbers lose precision above 2^53 (about 90 trillion euros), so
browser code should fall back to the decimal string when
`Number.isSafeInteger(amount_minor)` is false. The web app does this in
`apps/web/src/lib/ledger.ts`.

## Pagination

Every list is paginated by page number:

| Parameter | Default | Rules |
|---|---|---|
| `page` | `1` | whole number ≥ 1; a page past the end is 404 |
| `page_size` | `50` | 1–200 |

```json
{
  "count": 132,
  "page": 2,
  "page_size": 50,
  "num_pages": 3,
  "next": "…/transactions?page=3&page_size=50",
  "previous": "…/transactions?page_size=50",
  "results": []
}
```

`next` and `previous` keep the other query parameters. Invalid parameters are
400 with the offending parameter as the key, e.g.
`{"page_size": ["Enter a whole number from 1 to 200."]}`.

## `GET bank-accounts`

Accounts ordered active first, then by name. Each carries `balance_minor` /
`balance` — debits minus credits of its **posted** journal lines, so
uncategorized or unposted transactions do not move it, and reversals do — and
`transaction_count`.

`POST` body: `display_name` (unique per organization, case-insensitive),
`currency` (supported ISO 4217 code), optional `kind`
(`checking`/`savings`/`credit_card`/`cash`, default `checking`) and `last4`
(exactly four digits). Full account numbers and credentials are never stored.

## `GET categories`

| Parameter | Meaning |
|---|---|
| `kind` | `income`, `expense`, `transfer` or `equity` |
| `include_archived` | `true` to include archived categories (default `false`) |

Ordered by kind, then name. `POST` body: `name` (unique per organization,
case-insensitive) and `kind`.

## `GET transactions`

| Parameter | Meaning |
|---|---|
| `bank_account` | account id |
| `category` | category id, or `none` for uncategorized transactions |
| `posted` | `true` (has a journal entry) or `false` |
| `date_from`, `date_to` | inclusive `YYYY-MM-DD` bounds on `posted_on`; `date_to` ≥ `date_from` |
| `search` | case-insensitive substring of the description, ≤ 100 characters |
| `ordering` | `posted_on`, `amount_minor` or `description`, `-` prefix for descending; default `-posted_on` |

Ties are broken by newest date, newest import and then id, so pages never
overlap. Ids from another organization are accepted but match nothing, exactly
like unknown ids.

Each row: `id`, `posted_on`, `description`, `amount_minor`, `amount`,
`currency`, `bank_account {id, display_name}`, `category {id, name, kind}` or
`null`, `journal_entry_id`, `is_posted`.

## `GET journal-entries`

| Parameter | Meaning |
|---|---|
| `bank_account` | only entries with a line on this account |
| `date_from`, `date_to` | inclusive bounds on `entry_date` |

Newest entry date first. Each entry has `entry_date`, `memo`, `currency`,
`reverses_id`, `posted_at`, `total_minor` / `total` (the debit total, which
equals the credit total) and its `lines`, each with
`target {type: "bank_account" | "category", id, name}`, `debit_minor`,
`credit_minor`, `debit`, `credit` and `description`.
