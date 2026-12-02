# Invoices and bills API

Receivables (invoices to customers) and payables (bills from vendors) are the
cash LedgerLens expects to come in or go out. They are schedules, not ledger
postings: recording a payment here confirms that money moved, and the bank
transaction that carries it arrives through a statement import. Matching the
two is reconciliation work for a later week.

All routes are under `/api/v1/orgs/<org_id>/`. Everyone in the organization can
read; owners and accountants write. Another organization's ids behave like
unknown ids (404, or "Unknown or archived." for a customer/vendor in a body).

## Lifecycle

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> sent: send (invoice) / approve (bill)
    draft --> void: void + reason
    sent --> void: void + reason (nothing paid yet)
    sent --> part_paid: payment < outstanding
    sent --> paid: payment = outstanding
    part_paid --> part_paid: payment < outstanding
    part_paid --> paid: payment = outstanding
    paid --> [*]
    void --> [*]
```

For bills the issued state is `approved` instead of `sent`.

* Only drafts can be edited. Every write bumps `version`; edits and actions
  send the `version` they were based on and get `409 stale_version` (with
  `details.current_version`) when someone else changed the document first.
* A document with any payment cannot be voided, and `paid`/`void` are final.
* Every change appends a `BillingEvent` (`created`, `updated`, `sent`,
  `approved`, `voided`, `payment_recorded`) with from/to status, the new
  version, the amount and the actor. Events are append-only: the model refuses
  updates and deletes, and on PostgreSQL a trigger does too.

## Money

Amounts are sent as decimal **strings** in the document's currency
(`"1250.00"`, `"1500"` for JPY). JSON numbers are refused, as is any amount
with more decimals than the currency allows; nothing is rounded. Responses
carry `*_minor` integers plus decimal strings (`total`, `paid`, `outstanding`).

An invoice's total is the sum of its lines; each line is
`quantity × unit_price`. The database checks the per-row rules: total > 0,
`0 ≤ paid ≤ total`, paid agrees with the status (`0` until `part_paid`, equal to
the total at `paid`), due date not before the issue/bill date, line amount =
quantity × unit price, void documents carry a reason.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| GET/POST | `customers`, `vendors` | `name` unique per organization (case-insensitive), optional `email` |
| GET | `invoices`, `bills` | `?status=sent,part_paid`, `due_from`, `due_to`, `counterparty`; paginated |
| POST | `invoices` | `customer`, `currency`, `issue_date`, `due_date`, `memo`, `lines[]` (`description`, `quantity` 1–1,000,000, `unit_price`), ≤ 100 lines; numbered `INV-00001`, … per organization |
| POST | `bills` | `vendor`, `reference` (vendor's number, unique per vendor when set), `description`, `currency`, `bill_date`, `due_date`, `total` |
| GET/PATCH | `invoices/<id>`, `bills/<id>` | detail with lines, payments and events; PATCH = edit a draft, needs `version`; changing `currency` needs the lines/total again |
| POST | `invoices/<id>/send`, `bills/<id>/approve` | `{"version"}` |
| POST | `invoices/<id>/void`, `bills/<id>/void` | `{"version", "reason"}` |
| POST | `invoices/<id>/payments`, `bills/<id>/payments` | `Idempotency-Key` header (8–80 chars) + `{"amount", "paid_on", "reference"}` |
| GET | `billing/calendar` | `?date_from`, `date_to` (≤ 92 days, default 30 from `as_of`), `as_of` (default today) |

### Payments

```http
POST /api/v1/orgs/<org>/invoices/<id>/payments
Idempotency-Key: acme-oct-transfer-1

{"amount": "249.99", "paid_on": "2026-11-28", "reference": "SEPA 4471"}
```

* `201` with the payment, new status, version and outstanding amount.
* Same key and same payment again → `200` with `Idempotent-Replayed: true`
  and the original payment; same key with anything different →
  `409 idempotency_key_reused`. Keys are unique per organization.
* `409 not_payable` for drafts, void and paid documents;
  `409 overpayment` (with `details.outstanding_minor`) when the amount is more
  than what is outstanding; `422 paid_on_before_document` /
  `422 paid_on_in_future` for impossible dates.
* The document row is locked for the whole check-and-write, so concurrent
  payments are applied one at a time and can never add up to more than the
  total.

### Due-date calendar

Open items only — sent/part-paid invoices and approved/part-paid bills — by due
date, with the **outstanding** amount (not the original total), `days_overdue`
relative to `as_of`, and receivable/payable/net totals per currency, per day
and for the whole window. Drafts and void documents are not part of the cash
plan.

## Web views

`/invoices` in the web app lists invoices or bills (`?tab=bills`), filtered by status
(`?status=sent,part_paid`) and paged; `?doc=<id>` opens a document with its lines,
payments and history. Owners and accountants get the actions the current status allows
(the same table as above) plus draft forms; analysts read only. Typed amounts are parsed
from the string into minor units only to show a running total — the API checks them
again. A payment keeps its `Idempotency-Key` across retries until it succeeds, and a
`409 stale_version` (or a state conflict) offers to reload the document.

## Refusal format

```json
{"code": "overpayment", "detail": "The payment is more than the amount outstanding.",
 "details": {"outstanding_minor": 24999}}
```

Field validation errors use DRF's `{"field": ["message"]}` shape with `400`.
