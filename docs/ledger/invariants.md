# Ledger invariants and sample journal entries

LedgerLens keeps a small double-entry ledger per organization. Bank movements come in
as `transactions`; once a transaction has a category it is *posted* as a balanced
`journal_entry`. Balances, reports and (later) forecasts are read from journal lines,
never from the raw transactions, so the rules below are what keeps every number on
screen honest.

Code: `services/core-api/modules/ledger/` — `models.py` (tables and database
constraints), `money.py` (exact amounts), `services.py` (posting, reversal, balances
and the invariant audit). API shapes are in [Ledger API](../api/ledger.md).

## Data model

```mermaid
erDiagram
    ORGANIZATION ||--o{ BANK_ACCOUNT : owns
    ORGANIZATION ||--o{ CATEGORY : owns
    ORGANIZATION ||--o{ TRANSACTION : owns
    ORGANIZATION ||--o{ JOURNAL_ENTRY : owns
    BANK_ACCOUNT ||--o{ TRANSACTION : "reported on"
    CATEGORY |o--o{ TRANSACTION : "categorized as"
    TRANSACTION |o--o| JOURNAL_ENTRY : "posted as"
    JOURNAL_ENTRY ||--|{ JOURNAL_LINE : "has 2+"
    JOURNAL_ENTRY |o--o| JOURNAL_ENTRY : reverses
    BANK_ACCOUNT |o--o{ JOURNAL_LINE : "debited / credited"
    CATEGORY |o--o{ JOURNAL_LINE : "debited / credited"

    BANK_ACCOUNT {
        uuid id PK
        string display_name "unique per org"
        string kind "checking | savings | credit_card | cash"
        string currency "ISO 4217"
        string last4 "empty or 4 digits"
    }
    CATEGORY {
        uuid id PK
        string name "unique per org"
        string kind "income | expense | transfer | equity"
    }
    TRANSACTION {
        uuid id PK
        date posted_on
        bigint amount_minor "non-zero, + is money in"
        string currency
        string source_row_hash "unique per org when set"
    }
    JOURNAL_ENTRY {
        uuid id PK
        date entry_date
        string currency
        uuid reverses_id FK "unique, never self"
    }
    JOURNAL_LINE {
        bigint id PK
        bigint debit_minor
        bigint credit_minor
    }
```

## Invariants

"DB" rules are database constraints and hold whatever writes the row. "Service" rules
are checked by `post_journal_entry` / `post_transaction` / `reverse_journal_entry`
before anything is written. "Audit" rules are re-checked against stored data by
`check_ledger_invariants(organization)`, which returns a list of violations (empty when
sound); `seed_demo_ledger` runs it after every seed and the test suite runs it on
deliberately corrupted rows.

| # | Rule | Enforced by | Audit code |
|---|---|---|---|
| 1 | Amounts are integer minor units in an ISO 4217 currency; floats are refused and rounding only happens when a mode is named | `money.py`, DB currency checks | — |
| 2 | A journal line targets exactly one bank account **or** one category | DB `journal_line_single_target` | — |
| 3 | A journal line has exactly one positive side; the other is zero | DB `journal_line_one_positive_side` | — |
| 4 | An entry has at least two lines | Service | `too_few_lines` |
| 5 | Total debits equal total credits in every entry | Service | `unbalanced` |
| 6 | Every line targets a record of the entry's own organization | Service | `cross_tenant_line` |
| 7 | A bank line's account currency equals the entry currency (no implicit FX) | Service | `currency_mismatch` |
| 8 | An entry and its lines are written in one database transaction | Service (`transaction.atomic`) | — |
| 9 | A posted transaction's entry moves its bank account by exactly `amount_minor`, on `posted_on` | Service | `transaction_mismatch`, `transaction_date_mismatch` |
| 10 | A transaction is posted at most once, and only when categorized | DB one-to-one + service row lock | — |
| 11 | Posted entries are never edited; corrections are reversals | API exposes no write; service | — |
| 12 | An entry is reversed at most once, a reversal is never reversed, and it is not dated before the original | DB unique `reverses_id` + service row lock | `reversal_of_reversal`, `reversal_before_entry` |
| 13 | Re-importing the same bank row does nothing | DB unique `(organization, source_row_hash)` | — |
| 14 | A bank account's balance is debits minus credits of its journal lines; unposted transactions do not count | `bank_account_balance`, `GET bank-accounts` | — |

Sign convention: a bank account is an asset, so money in **debits** it. Income and
equity categories are credited when money comes in; expense categories are debited
when it goes out. A credit card is also a bank account here: spend credits it (its
balance goes negative, i.e. money owed) and a repayment debits it back.

## Sample journal entries

All taken from the demo ledger below (amounts in EUR).

**Client payment** — Lumen, 10 Sep 2026, "Northwind Florists invoice", +3,850.00:

| Line | Debit | Credit |
|---|---:|---:|
| Operating account (bank) | 3,850.00 | |
| Client fees (income) | | 3,850.00 |

**Expense** — Lumen, 1 Sep 2026, "Studio rent", −1,200.00:

| Line | Debit | Credit |
|---|---:|---:|
| Rent (expense) | 1,200.00 | |
| Operating account (bank) | | 1,200.00 |

**Card spend and repayment** — Lumen, September. The card is charged 59.99 + 23.80 on
the 5th; on the 28th the operating account pays it off. The bank reports the repayment
twice (once per account), so it is two transactions in the `Card repayment` transfer
category, which nets to zero:

| Date | Line | Debit | Credit |
|---|---|---:|---:|
| 05 Sep | Software subscriptions | 59.99 | |
| 05 Sep | Business card | | 59.99 |
| 05 Sep | Software subscriptions | 23.80 | |
| 05 Sep | Business card | | 23.80 |
| 28 Sep | Card repayment (transfer) | 83.79 | |
| 28 Sep | Operating account | | 83.79 |
| 28 Sep | Business card | 83.79 | |
| 28 Sep | Card repayment (transfer) | | 83.79 |

**Cash deposit** — Harbor, Saturday takings banked the following Monday. Same pattern:
`Cash drawer` is credited, `Main checking` is debited, and `Cash deposit` nets to zero.

**Correction by reversal** — if the 1 Sep rent had been posted twice, the duplicate is
not deleted; `reverse_journal_entry(duplicate, entry_date=...)` posts its mirror image
and links it through `reverses_id`:

| Line | Debit | Credit |
|---|---:|---:|
| Operating account (bank) | 1,200.00 | |
| Rent (expense) | | 1,200.00 |

Both entries stay visible in `GET journal-entries`; the account balance is back to
where it was. A second reversal of the same entry is refused with `already_reversed`.

## Demo ledger

`python manage.py seed_demo_ledger` (or `scripts/dev.sh seed`, which also runs
`seed_demo_orgs` first) loads 1 September – 30 November 2026 of invented activity into
the two [demo organizations](../setup/demo-accounts.md). The schedules live in
`modules/ledger/demo.py`: fixed amounts, no randomness, no clock. Every row carries a
content hash as its `source_row_hash`, so the command is safe to run again — it only
creates missing rows and posts categorized rows that have no entry yet. It only runs
with `DEBUG` on, and needs the demo organizations to exist.

Each organization also has one uncategorized row (Lumen: "Transfer ref 1182",
−45.00; Harbor: "Card refund - unknown merchant", +18.40) that stays unposted, so the
`category=none` and `posted=false` filters have something to show.

| Organization | Transactions | Posted |
|---|---:|---:|
| Lumen Design Studio | 29 | 28 |
| Harbor Street Bakery | 60 | 59 |

Posted balances at each month end (`bank_account_balance(account, as_of=...)`):

| Account | 30 Sep | 31 Oct | 30 Nov |
|---|---:|---:|---:|
| Lumen — Operating account | 8,261.31 | 11,542.37 | 14,828.93 |
| Lumen — Business card | 0.00 | 0.00 | 0.00 |
| Harbor — Main checking | 3,228.78 | 3,770.43 | 5,096.06 |
| Harbor — Cash drawer | 200.00 | 734.00 | 200.00 |

The drawer is above its 200.00 float on 31 October because that day is a Saturday: the
takings are banked on Monday 2 November.

Category totals for the quarter, which add up to the closing bank balances:

| Lumen Design Studio | EUR | Harbor Street Bakery | EUR |
|---|---:|---|---:|
| Owner contribution | 5,000.00 | Owner contribution | 3,200.00 |
| Client fees | 16,385.75 | Counter sales | 6,539.00 |
| Rent | −3,600.00 | Wholesale orders | 4,036.00 |
| Contractors | −2,690.75 | Flour and ingredients | −3,357.05 |
| Software subscriptions | −251.37 | Rent | −4,350.00 |
| Bank fees | −14.70 | Utilities | −752.39 |
| Card repayment | 0.00 | Bank fees | −19.50 |
| | | Cash deposit | 0.00 |
| **Total** | **14,828.93** | **Total** | **5,296.06** |

Harbor's total is checking (5,096.06) plus the drawer (200.00).

`tests/test_ledger_demo_seed.py` checks these figures: the closing balances equal both
`EXPECTED_BALANCES_MINOR` and the sum of posted bank rows, the month-end table above
matches, a second run creates nothing, and the audit finds no violations. If you change
a schedule, bump `SCHEDULE_VERSION` in `demo.py` and update this page and the tests in
the same change. The command prints a warning (not an error) when balances drift from
these figures, for example after you add your own rows to a demo account.
