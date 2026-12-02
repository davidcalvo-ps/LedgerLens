"""Invoice and bill lifecycles.

Both documents follow the same shape; only the name of the "issued" state
differs (an invoice is *sent* to a customer, a bill is *approved* for payment):

    draft ──issue──▶ sent/approved ──payment──▶ part_paid ──payment──▶ paid
      │                   │                         │
      └──void──▶ void ◀───┘ (only while nothing has been paid)

* Only drafts can be edited. Issuing freezes the amounts.
* A payment moves the document to `part_paid` or `paid`, depending on what is
  still outstanding; a payment larger than the outstanding amount is refused.
* `paid` and `void` are final. A document with any payment cannot be voided:
  money that was received or paid is never silently undone.

The transition tables are plain data so tests can walk every pair of states.
"""

from django.db import models


class InvoiceStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENT = "sent", "Sent"
    PART_PAID = "part_paid", "Partly paid"
    PAID = "paid", "Paid"
    VOID = "void", "Void"


class BillStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    APPROVED = "approved", "Approved"
    PART_PAID = "part_paid", "Partly paid"
    PAID = "paid", "Paid"
    VOID = "void", "Void"


# action → {from status: to status}. Payments are handled separately because
# their target depends on the amount.
INVOICE_ACTIONS: dict[str, dict[str, str]] = {
    "send": {InvoiceStatus.DRAFT: InvoiceStatus.SENT},
    "void": {InvoiceStatus.DRAFT: InvoiceStatus.VOID, InvoiceStatus.SENT: InvoiceStatus.VOID},
}
BILL_ACTIONS: dict[str, dict[str, str]] = {
    "approve": {BillStatus.DRAFT: BillStatus.APPROVED},
    "void": {BillStatus.DRAFT: BillStatus.VOID, BillStatus.APPROVED: BillStatus.VOID},
}

INVOICE_PAYABLE = frozenset({InvoiceStatus.SENT, InvoiceStatus.PART_PAID})
BILL_PAYABLE = frozenset({BillStatus.APPROVED, BillStatus.PART_PAID})

EDITABLE = "draft"
FINAL = frozenset({"paid", "void"})


def next_status(actions: dict[str, dict[str, str]], action: str, current: str) -> str | None:
    """Target status of `action` from `current`, or None when not allowed."""
    return actions.get(action, {}).get(current)


def status_after_payment(total_minor: int, paid_minor: int) -> str:
    """`paid` once nothing is outstanding, otherwise `part_paid`."""
    if not 0 < paid_minor <= total_minor:
        raise ValueError("paid amount must be positive and at most the total")
    return "paid" if paid_minor == total_minor else "part_paid"
