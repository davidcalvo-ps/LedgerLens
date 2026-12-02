"""Invoices, bills, payments and the due-date calendar."""

from datetime import date, timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from modules.billing import states
from modules.billing.models import (
    AppendOnlyError,
    Bill,
    BillingEvent,
    Customer,
    Invoice,
    Payment,
    Vendor,
)
from modules.billing.states import BillStatus, InvoiceStatus

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()
ISSUE = TODAY - timedelta(days=10)


@pytest.fixture
def customer(org_a) -> Customer:
    return Customer.objects.create(organization=org_a, name="Acme Studio")


@pytest.fixture
def vendor(org_a) -> Vendor:
    return Vendor.objects.create(organization=org_a, name="Cloud Hosting Ltd")


@pytest.fixture
def owner(as_user, people):
    return as_user(people["owner"])


def base(org) -> str:
    return f"/api/v1/orgs/{org.id}"


def invoice_body(customer, **overrides) -> dict:
    body = {
        "customer": str(customer.id),
        "currency": "EUR",
        "issue_date": ISSUE.isoformat(),
        "due_date": (ISSUE + timedelta(days=30)).isoformat(),
        "memo": "October retainer",
        "lines": [
            {"description": "Design work", "quantity": 3, "unit_price": "400.00"},
            {"description": "Hosting", "quantity": 1, "unit_price": "49.99"},
        ],
    }
    body.update(overrides)
    return body


def create_invoice(client, org, customer, **overrides) -> dict:
    response = client.post(
        f"{base(org)}/invoices", invoice_body(customer, **overrides), format="json"
    )
    assert response.status_code == 201, response.json()
    return response.json()


def act(client, org, kind, doc, action, **body):
    return client.post(
        f"{base(org)}/{kind}/{doc['id']}/{action}",
        {"version": doc["version"], **body},
        format="json",
    )


def pay(client, org, kind, doc_id, amount, key, paid_on=None, **extra):
    return client.post(
        f"{base(org)}/{kind}/{doc_id}/payments",
        {"amount": amount, "paid_on": (paid_on or TODAY).isoformat(), **extra},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def sent_invoice(client, org, customer) -> dict:
    invoice = create_invoice(client, org, customer)
    response = act(client, org, "invoices", invoice, "send")
    assert response.status_code == 200
    return response.json()


# --- state tables -------------------------------------------------------------


@pytest.mark.parametrize(
    ("actions", "statuses"),
    [(states.INVOICE_ACTIONS, InvoiceStatus), (states.BILL_ACTIONS, BillStatus)],
)
def test_final_states_have_no_way_out(actions, statuses) -> None:
    for action in actions:
        for final in states.FINAL:
            assert states.next_status(actions, action, final) is None
    # Nothing but payments leaves part_paid, and nothing goes back to draft.
    for action in actions:
        assert states.next_status(actions, action, statuses.PART_PAID) is None
        for current in statuses.values:
            assert states.next_status(actions, action, current) != statuses.DRAFT


def test_status_after_payment() -> None:
    assert states.status_after_payment(1000, 1) == "part_paid"
    assert states.status_after_payment(1000, 1000) == "paid"
    for paid in (0, 1001, -1):
        with pytest.raises(ValueError):
            states.status_after_payment(1000, paid)


# --- invoices -------------------------------------------------------------------


def test_create_invoice_totals_lines_and_numbers(owner, org_a, customer) -> None:
    first = create_invoice(owner, org_a, customer)
    second = create_invoice(owner, org_a, customer)

    assert first["number"] == "INV-00001"
    assert second["number"] == "INV-00002"
    assert first["status"] == "draft"
    assert first["total_minor"] == 3 * 40000 + 4999
    assert first["total"] == "1249.99"
    assert first["outstanding"] == "1249.99"
    assert [line["amount_minor"] for line in first["lines"]] == [120000, 4999]
    assert [e["event"] for e in first["events"]] == ["created"]
    assert first["version"] == 1


def test_numbering_is_per_organization(owner, as_user, people, org_a, org_b, customer) -> None:
    create_invoice(owner, org_a, customer)
    other = Customer.objects.create(organization=org_b, name="Acme Studio")

    invoice = create_invoice(as_user(people["outsider"]), org_b, other)

    assert invoice["number"] == "INV-00001"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"lines": []}, "lines"),
        ({"due_date": (ISSUE - timedelta(days=1)).isoformat()}, "due_date"),
        ({"currency": "XXX"}, "currency"),
        ({"currency": "eur"}, "currency"),
        ({"lines": [{"description": "x", "quantity": 1, "unit_price": 12.5}]}, "lines"),
        ({"lines": [{"description": "x", "quantity": 0, "unit_price": "1.00"}]}, "lines"),
    ],
)
def test_create_invoice_validation(owner, org_a, customer, overrides, field) -> None:
    response = owner.post(
        f"{base(org_a)}/invoices", invoice_body(customer, **overrides), format="json"
    )

    assert response.status_code == 400
    assert field in response.json()
    assert not Invoice.objects.exists()


@pytest.mark.parametrize(
    ("currency", "price", "ok"),
    [
        ("EUR", "10.001", False),
        ("EUR", "0.00", False),
        ("JPY", "1500", True),
        ("JPY", "1.5", False),
    ],
)
def test_unit_price_must_fit_the_currency(owner, org_a, customer, currency, price, ok) -> None:
    lines = [{"description": "Item", "quantity": 2, "unit_price": price}]
    response = owner.post(
        f"{base(org_a)}/invoices",
        invoice_body(customer, currency=currency, lines=lines),
        format="json",
    )

    assert (response.status_code == 201) is ok
    if ok:
        assert response.json()["total_minor"] == 3000
    else:
        assert "lines[0].unit_price" in response.json()


def test_customer_from_another_org_is_unknown(owner, org_a, org_b) -> None:
    foreign = Customer.objects.create(organization=org_b, name="Theirs")

    response = owner.post(f"{base(org_a)}/invoices", invoice_body(foreign), format="json")

    assert response.status_code == 400
    assert response.json() == {"customer": ["Unknown or archived."]}


def test_edit_draft_recomputes_total_and_bumps_version(owner, org_a, customer) -> None:
    invoice = create_invoice(owner, org_a, customer)

    response = owner.patch(
        f"{base(org_a)}/invoices/{invoice['id']}",
        {"version": 1, "lines": [{"description": "Audit", "quantity": 2, "unit_price": "75.50"}]},
        format="json",
    )

    body = response.json()
    assert response.status_code == 200
    assert body["total_minor"] == 15100
    assert body["version"] == 2
    assert [line["description"] for line in body["lines"]] == ["Audit"]
    assert [(e["event"], e["version"]) for e in body["events"]] == [
        ("created", 1),
        ("updated", 2),
    ]


def test_stale_edit_is_refused(owner, org_a, customer) -> None:
    invoice = create_invoice(owner, org_a, customer)
    url = f"{base(org_a)}/invoices/{invoice['id']}"
    assert owner.patch(url, {"version": 1, "memo": "first"}, format="json").status_code == 200

    response = owner.patch(url, {"version": 1, "memo": "second"}, format="json")

    assert response.status_code == 409
    assert response.json()["code"] == "stale_version"
    assert response.json()["details"] == {"current_version": 2}
    assert Invoice.objects.get().memo == "first"


def test_edit_requires_version_and_lines_on_currency_change(owner, org_a, customer) -> None:
    invoice = create_invoice(owner, org_a, customer)
    url = f"{base(org_a)}/invoices/{invoice['id']}"

    assert "version" in owner.patch(url, {"memo": "x"}, format="json").json()
    response = owner.patch(url, {"version": 1, "currency": "USD"}, format="json")
    assert response.status_code == 400
    assert "lines" in response.json()


def test_sent_invoice_cannot_be_edited(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)

    response = owner.patch(
        f"{base(org_a)}/invoices/{invoice['id']}",
        {"version": invoice["version"], "memo": "changed"},
        format="json",
    )

    assert response.status_code == 409
    assert response.json()["code"] == "not_editable"


def test_send_twice_is_an_invalid_transition(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)

    response = act(owner, org_a, "invoices", invoice, "send")

    assert response.status_code == 409
    assert response.json()["code"] == "invalid_transition"
    assert response.json()["details"] == {"status": "sent", "action": "send"}


def test_void_needs_a_reason_and_is_final(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)

    missing = act(owner, org_a, "invoices", invoice, "void", reason="  ")
    assert missing.status_code == 422
    assert Invoice.objects.get().status == "sent"

    voided = act(owner, org_a, "invoices", invoice, "void", reason="Client cancelled")
    body = voided.json()
    assert voided.status_code == 200
    assert body["status"] == "void"
    assert body["outstanding_minor"] == 0
    assert body["events"][-1]["note"] == "Client cancelled"

    again = act(owner, org_a, "invoices", body, "send")
    assert again.status_code == 409


# --- payments ---------------------------------------------------------------------


def test_partial_then_full_payment(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)

    first = pay(owner, org_a, "invoices", invoice["id"], "249.99", "pay-0001-abc")
    assert first.status_code == 201
    assert first.json()["status"] == "part_paid"
    assert first.json()["outstanding"] == "1000.00"

    second = pay(owner, org_a, "invoices", invoice["id"], "1000.00", "pay-0002-abc")
    assert second.json()["status"] == "paid"
    assert second.json()["outstanding_minor"] == 0

    detail = owner.get(f"{base(org_a)}/invoices/{invoice['id']}").json()
    assert [p["amount"] for p in detail["payments"]] == ["249.99", "1000.00"]
    assert [(e["event"], e["from_status"], e["to_status"]) for e in detail["events"]] == [
        ("created", "", "draft"),
        ("sent", "draft", "sent"),
        ("payment_recorded", "sent", "part_paid"),
        ("payment_recorded", "part_paid", "paid"),
    ]
    assert [e["version"] for e in detail["events"]] == [1, 2, 3, 4]


def test_overpayment_is_refused(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)
    pay(owner, org_a, "invoices", invoice["id"], "1000.00", "pay-0001-abc")

    response = pay(owner, org_a, "invoices", invoice["id"], "250.00", "pay-0002-abc")

    assert response.status_code == 409
    assert response.json()["code"] == "overpayment"
    assert response.json()["details"] == {"outstanding_minor": 24999}
    assert Payment.objects.count() == 1


def test_payment_replay_returns_the_same_payment(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)

    first = pay(owner, org_a, "invoices", invoice["id"], "100.00", "pay-replay-01")
    replay = pay(owner, org_a, "invoices", invoice["id"], "100.00", "pay-replay-01")

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay["Idempotent-Replayed"] == "true"
    assert replay.json()["payment"]["id"] == first.json()["payment"]["id"]
    assert Invoice.objects.get().paid_minor == 10000


def test_reused_key_with_other_amount_is_refused(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)
    pay(owner, org_a, "invoices", invoice["id"], "100.00", "pay-replay-01")

    response = pay(owner, org_a, "invoices", invoice["id"], "100.01", "pay-replay-01")

    assert response.status_code == 409
    assert response.json()["code"] == "idempotency_key_reused"


@pytest.mark.parametrize(
    ("amount", "key", "paid_on", "status", "code"),
    [
        ("10.00", None, TODAY, 400, "idempotency_key_required"),
        ("10.00", "short", TODAY, 400, "idempotency_key_required"),
        ("10.00", "pay-date-0001", ISSUE - timedelta(days=1), 422, "paid_on_before_document"),
        ("10.00", "pay-date-0002", TODAY + timedelta(days=1), 422, "paid_on_in_future"),
    ],
)
def test_payment_refusals(owner, org_a, customer, amount, key, paid_on, status, code) -> None:
    invoice = sent_invoice(owner, org_a, customer)
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}

    response = owner.post(
        f"{base(org_a)}/invoices/{invoice['id']}/payments",
        {"amount": amount, "paid_on": paid_on.isoformat()},
        format="json",
        **headers,
    )

    assert response.status_code == status
    assert response.json()["code"] == code
    assert not Payment.objects.exists()


@pytest.mark.parametrize("amount", [10, "0.00", "-5.00", "1.001", "abc"])
def test_payment_amount_must_be_a_positive_exact_string(owner, org_a, customer, amount) -> None:
    invoice = sent_invoice(owner, org_a, customer)

    response = pay(owner, org_a, "invoices", invoice["id"], amount, "pay-amount-01")

    assert response.status_code == 400
    assert not Payment.objects.exists()


def test_draft_invoice_cannot_take_payments(owner, org_a, customer) -> None:
    invoice = create_invoice(owner, org_a, customer)

    response = pay(owner, org_a, "invoices", invoice["id"], "10.00", "pay-draft-01")

    assert response.status_code == 409
    assert response.json()["code"] == "not_payable"


def test_paid_invoice_cannot_be_voided(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)
    pay(owner, org_a, "invoices", invoice["id"], "1.00", "pay-part-0001")
    current = owner.get(f"{base(org_a)}/invoices/{invoice['id']}").json()

    response = act(owner, org_a, "invoices", current, "void", reason="oops")

    assert response.status_code == 409
    assert response.json()["code"] == "invalid_transition"


def test_idempotency_keys_are_per_organization(as_user, people, org_a, org_b, customer) -> None:
    owner_a = as_user(people["owner"])
    owner_b = as_user(people["outsider"])
    invoice_a = sent_invoice(owner_a, org_a, customer)
    invoice_b = sent_invoice(
        owner_b, org_b, Customer.objects.create(organization=org_b, name="B customer")
    )

    assert (
        pay(owner_a, org_a, "invoices", invoice_a["id"], "1.00", "same-key-01").status_code == 201
    )
    assert (
        pay(owner_b, org_b, "invoices", invoice_b["id"], "1.00", "same-key-01").status_code == 201
    )


def test_other_orgs_invoice_is_not_found(as_user, people, org_a, customer) -> None:
    invoice = sent_invoice(as_user(people["owner"]), org_a, customer)
    outsider = as_user(people["outsider"])
    org_b_id = people["outsider"].memberships.get().organization_id
    url = f"/api/v1/orgs/{org_b_id}/invoices/{invoice['id']}"

    assert outsider.get(url).status_code == 404
    assert outsider.post(f"{url}/send", {"version": 2}, format="json").status_code == 404
    response = outsider.post(
        f"{url}/payments",
        {"amount": "1.00", "paid_on": TODAY.isoformat()},
        format="json",
        HTTP_IDEMPOTENCY_KEY="probe-key-01",
    )
    assert response.status_code == 404


def test_analyst_reads_but_cannot_act(as_user, people, org_a, customer) -> None:
    invoice = sent_invoice(as_user(people["owner"]), org_a, customer)
    analyst = as_user(people["analyst"])

    assert analyst.get(f"{base(org_a)}/invoices/{invoice['id']}").status_code == 200
    assert act(analyst, org_a, "invoices", invoice, "void", reason="x").status_code == 403
    assert pay(analyst, org_a, "invoices", invoice["id"], "1.00", "pay-analyst").status_code == 403


def test_invoice_list_filters(owner, org_a, customer) -> None:
    draft = create_invoice(owner, org_a, customer)
    sent = sent_invoice(owner, org_a, customer)
    url = f"{base(org_a)}/invoices"

    assert [i["id"] for i in owner.get(url, {"status": "sent"}).json()["results"]] == [sent["id"]]
    both = owner.get(url, {"status": "draft,sent"}).json()["results"]
    assert {i["id"] for i in both} == {draft["id"], sent["id"]}
    assert owner.get(url, {"status": "paid,bogus"}).status_code == 400


# --- bills ---------------------------------------------------------------------


def bill_body(vendor, **overrides) -> dict:
    body = {
        "vendor": str(vendor.id),
        "reference": "CH-2026-114",
        "description": "Hosting, November",
        "currency": "EUR",
        "bill_date": ISSUE.isoformat(),
        "due_date": (ISSUE + timedelta(days=14)).isoformat(),
        "total": "320.00",
    }
    body.update(overrides)
    return body


def test_bill_lifecycle(owner, org_a, vendor) -> None:
    created = owner.post(f"{base(org_a)}/bills", bill_body(vendor), format="json")
    bill = created.json()
    assert created.status_code == 201
    assert bill["total_minor"] == 32000

    assert pay(owner, org_a, "bills", bill["id"], "10.00", "bill-pay-01").status_code == 409
    approved = act(owner, org_a, "bills", bill, "approve").json()
    assert approved["status"] == "approved"

    pay(owner, org_a, "bills", bill["id"], "120.00", "bill-pay-02")
    final = pay(owner, org_a, "bills", bill["id"], "200.00", "bill-pay-03").json()
    assert final["status"] == "paid"

    events = owner.get(f"{base(org_a)}/bills/{bill['id']}").json()["events"]
    assert [e["event"] for e in events] == [
        "created",
        "approved",
        "payment_recorded",
        "payment_recorded",
    ]


def test_duplicate_vendor_reference_is_refused(owner, org_a, vendor) -> None:
    owner.post(f"{base(org_a)}/bills", bill_body(vendor), format="json")

    response = owner.post(f"{base(org_a)}/bills", bill_body(vendor), format="json")

    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_reference"
    # Bills without a reference never collide.
    for _ in range(2):
        blank = owner.post(f"{base(org_a)}/bills", bill_body(vendor, reference=""), format="json")
        assert blank.status_code == 201


def test_edit_bill_draft_only(owner, org_a, vendor) -> None:
    bill = owner.post(f"{base(org_a)}/bills", bill_body(vendor), format="json").json()
    url = f"{base(org_a)}/bills/{bill['id']}"

    edited = owner.patch(url, {"version": 1, "total": "330.50"}, format="json")
    assert edited.json()["total_minor"] == 33050

    approved = act(owner, org_a, "bills", edited.json(), "approve").json()
    response = owner.patch(url, {"version": approved["version"], "total": "1.00"}, format="json")
    assert response.status_code == 409
    assert response.json()["code"] == "not_editable"


# --- calendar ------------------------------------------------------------------


def test_due_calendar_groups_open_items(owner, org_a, customer, vendor) -> None:
    as_of = date(2026, 11, 20)
    draft = create_invoice(owner, org_a, customer, issue_date="2026-11-01", due_date="2026-11-25")
    sent = create_invoice(owner, org_a, customer, issue_date="2026-11-01", due_date="2026-11-15")
    act(owner, org_a, "invoices", sent, "send")
    bill = owner.post(
        f"{base(org_a)}/bills",
        bill_body(vendor, bill_date="2026-11-01", due_date="2026-11-15", total="300.00"),
        format="json",
    ).json()
    act(owner, org_a, "bills", bill, "approve")
    unapproved = bill_body(
        vendor, reference="", bill_date="2026-11-01", due_date="2026-11-16", total="5.00"
    )
    owner.post(f"{base(org_a)}/bills", unapproved, format="json")

    response = owner.get(
        f"{base(org_a)}/billing/calendar",
        {"date_from": "2026-11-01", "date_to": "2026-11-30", "as_of": as_of.isoformat()},
    )

    body = response.json()
    assert response.status_code == 200
    assert [day["date"] for day in body["days"]] == ["2026-11-15"]
    day = body["days"][0]
    assert [i["label"] for i in day["receivable"]] == [sent["number"]]
    assert day["receivable"][0]["days_overdue"] == 5
    assert [i["label"] for i in day["payable"]] == ["CH-2026-114"]
    assert body["totals"]["EUR"] == {
        "receivable_minor": 124999,
        "payable_minor": 30000,
        "receivable": "1249.99",
        "payable": "300.00",
        "net_minor": 94999,
    }
    assert draft["number"] not in str(body)


def test_calendar_uses_outstanding_not_total(owner, org_a, customer) -> None:
    invoice = sent_invoice(owner, org_a, customer)
    pay(owner, org_a, "invoices", invoice["id"], "1000.00", "pay-cal-0001")

    body = owner.get(
        f"{base(org_a)}/billing/calendar",
        {"date_from": ISSUE.isoformat(), "date_to": (ISSUE + timedelta(days=60)).isoformat()},
    ).json()

    assert body["totals"]["EUR"]["receivable_minor"] == 24999


@pytest.mark.parametrize(
    "params",
    [
        {"date_from": "2026-01-01", "date_to": "2026-04-03"},
        {"date_from": "2026-02-01", "date_to": "2026-01-31"},
        {"date_from": "nope"},
    ],
)
def test_calendar_window_validation(owner, org_a, params) -> None:
    assert owner.get(f"{base(org_a)}/billing/calendar", params).status_code == 400


def test_calendar_window_of_92_days_is_allowed(owner, org_a) -> None:
    response = owner.get(
        f"{base(org_a)}/billing/calendar", {"date_from": "2026-01-01", "date_to": "2026-04-02"}
    )
    assert response.status_code == 200


# --- database rules ------------------------------------------------------------


def test_events_are_append_only(owner, org_a, customer) -> None:
    create_invoice(owner, org_a, customer)
    event = BillingEvent.objects.get()

    with pytest.raises(AppendOnlyError):
        event.note = "rewritten"
        event.save()
    with pytest.raises(AppendOnlyError):
        event.delete()


@pytest.mark.parametrize(
    "changes",
    [
        {"paid_minor": 999_999},  # more than the total
        {"status": InvoiceStatus.PAID},  # paid without the money
        {"status": InvoiceStatus.PART_PAID},
        {"status": InvoiceStatus.SENT},  # issued without sent_at
        {"status": InvoiceStatus.VOID},  # void without reason
        {"status": "lost"},
        {"due_date": ISSUE - timedelta(days=1)},
    ],
)
def test_database_rejects_inconsistent_invoices(owner, org_a, customer, changes) -> None:
    invoice = create_invoice(owner, org_a, customer)

    with pytest.raises(IntegrityError), transaction.atomic():
        Invoice.objects.filter(pk=invoice["id"]).update(**changes)


def test_database_rejects_inconsistent_bills(owner, org_a, vendor) -> None:
    bill = owner.post(f"{base(org_a)}/bills", bill_body(vendor), format="json").json()

    with pytest.raises(IntegrityError), transaction.atomic():
        Bill.objects.filter(pk=bill["id"]).update(status=BillStatus.APPROVED)
    with pytest.raises(IntegrityError), transaction.atomic():
        Bill.objects.filter(pk=bill["id"]).update(total_minor=0)
