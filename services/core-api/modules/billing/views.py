"""Billing endpoints, scoped to one organization.

    GET/POST  /orgs/<org>/customers               list / add (POST: owner, accountant)
    GET/POST  /orgs/<org>/vendors
    GET/POST  /orgs/<org>/invoices                `?status=sent,part_paid&due_from&due_to`
                                                  `&counterparty=<customer id>`
    GET/PATCH /orgs/<org>/invoices/<id>           detail (lines, payments, events) / edit draft
    POST      /orgs/<org>/invoices/<id>/send      {"version"}
    POST      /orgs/<org>/invoices/<id>/void      {"version", "reason"}
    POST      /orgs/<org>/invoices/<id>/payments  Idempotency-Key header +
                                                  {"amount", "paid_on", "reference"}
    GET/POST  /orgs/<org>/bills                   same filters as invoices
    GET/PATCH /orgs/<org>/bills/<id>
    POST      /orgs/<org>/bills/<id>/approve | void | payments
    GET       /orgs/<org>/billing/calendar        `?date_from&date_to&as_of` (≤ 92 days)

Everyone in the organization can read; owners and accountants write.
Refusals use `{"code", "detail", "details"}` (see `services.py`).
"""

from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import READ_ONLY_FOR_ALL, OrganizationScopedView
from modules.ledger.pagination import LedgerPagination
from modules.ledger.serializers import decimal_string

from . import services
from .models import Bill, Customer, Invoice, Vendor
from .serializers import (
    BILL_STATUSES,
    INVOICE_STATUSES,
    ActionSerializer,
    BillInputSerializer,
    CalendarFilterSerializer,
    CustomerSerializer,
    DocumentFilterSerializer,
    InvoiceInputSerializer,
    PaymentInputSerializer,
    PaymentSerializer,
    VendorSerializer,
    amount_to_minor,
    bill_payload,
    invoice_payload,
)
from .services import BillingRefused

BOOKKEEPERS = frozenset({Role.OWNER, Role.ACCOUNTANT})
READ_ALL_WRITE_BOOKKEEPERS = {**READ_ONLY_FOR_ALL, "POST": BOOKKEEPERS}
READ_ALL_EDIT_BOOKKEEPERS = {**READ_ONLY_FOR_ALL, "PATCH": BOOKKEEPERS}
BOOKKEEPER_ACTION = {"POST": BOOKKEEPERS}


def refused(exc: BillingRefused) -> Response:
    if exc.status == 404:
        return Response({"detail": "Not found."}, status=404)
    body = {"code": exc.code, "detail": exc.message}
    if exc.details:
        body["details"] = exc.details
    return Response(body, status=exc.status)


def _validated(serializer_class, data, **kwargs) -> dict:
    serializer = serializer_class(data=data, **kwargs)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _paginate(view, request, queryset, render) -> Response:
    paginator = LedgerPagination()
    page = paginator.paginate_queryset(queryset, request, view=view)
    return paginator.get_paginated_response([render(item) for item in page])


class _CounterpartyListView(OrganizationScopedView):
    org_roles = READ_ALL_WRITE_BOOKKEEPERS
    parser_classes = [JSONParser]
    model = Customer
    serializer_class = CustomerSerializer

    def get(self, request: Request, org_id) -> Response:
        items = self.model.objects.filter(organization=self.organization)
        if request.query_params.get("include_archived") != "true":
            items = items.filter(is_archived=False)
        items = items.order_by("name", "id")
        return _paginate(self, request, items, lambda c: self.serializer_class(c).data)

    def post(self, request: Request, org_id) -> Response:
        serializer = self.serializer_class(
            data=request.data, context={"organization": self.organization}
        )
        serializer.is_valid(raise_exception=True)
        item = serializer.save(organization=self.organization)
        return Response(self.serializer_class(item).data, status=status.HTTP_201_CREATED)


class CustomerListView(_CounterpartyListView):
    model = Customer
    serializer_class = CustomerSerializer


class VendorListView(_CounterpartyListView):
    model = Vendor
    serializer_class = VendorSerializer


def _filter_documents(request, queryset, statuses, counterparty_field):
    params = _validated(
        DocumentFilterSerializer, request.query_params.dict(), context={"statuses": statuses}
    )
    if "status" in params:
        queryset = queryset.filter(status__in=params["status"])
    if "due_from" in params:
        queryset = queryset.filter(due_date__gte=params["due_from"])
    if "due_to" in params:
        queryset = queryset.filter(due_date__lte=params["due_to"])
    if "counterparty" in params:
        queryset = queryset.filter(**{f"{counterparty_field}_id": params["counterparty"]})
    return queryset


# --- invoices ----------------------------------------------------------------


class _InvoiceMixin:
    def get_invoice(self) -> Invoice:
        invoice = (
            Invoice.objects.select_related("customer")
            .prefetch_related("lines", "payments")
            .filter(organization=self.organization, pk=self.kwargs["invoice_id"])
            .first()
        )
        if invoice is None:
            raise NotFound()
        return invoice


class InvoiceListView(OrganizationScopedView):
    org_roles = READ_ALL_WRITE_BOOKKEEPERS
    parser_classes = [JSONParser]

    def get(self, request: Request, org_id) -> Response:
        invoices = Invoice.objects.filter(organization=self.organization).select_related("customer")
        invoices = _filter_documents(request, invoices, INVOICE_STATUSES, "customer")
        invoices = invoices.order_by("due_date", "sequence")
        return _paginate(self, request, invoices, invoice_payload)

    def post(self, request: Request, org_id) -> Response:
        data = _validated(
            InvoiceInputSerializer, request.data, context={"organization": self.organization}
        )
        data.pop("version", None)
        try:
            invoice = services.create_invoice(self.organization, request.user, **data)
        except BillingRefused as exc:
            return refused(exc)
        return Response(invoice_payload(invoice, detail=True), status=status.HTTP_201_CREATED)


class InvoiceDetailView(_InvoiceMixin, OrganizationScopedView):
    org_roles = READ_ALL_EDIT_BOOKKEEPERS
    parser_classes = [JSONParser]

    def get(self, request: Request, org_id, invoice_id) -> Response:
        return Response(invoice_payload(self.get_invoice(), detail=True))

    def patch(self, request: Request, org_id, invoice_id) -> Response:
        invoice = self.get_invoice()
        data = _validated(
            InvoiceInputSerializer,
            request.data,
            partial=True,
            context={"organization": self.organization, "invoice": invoice},
        )
        version = data.pop("version")
        try:
            services.update_invoice(self.organization, request.user, invoice.pk, version, data)
        except BillingRefused as exc:
            return refused(exc)
        return Response(invoice_payload(self.get_invoice(), detail=True))


class InvoiceActionView(_InvoiceMixin, OrganizationScopedView):
    org_roles = BOOKKEEPER_ACTION
    parser_classes = [JSONParser]
    action = "send"

    def post(self, request: Request, org_id, invoice_id) -> Response:
        data = _validated(ActionSerializer, request.data)
        try:
            services.transition_invoice(
                self.organization,
                request.user,
                invoice_id,
                self.action,
                data["version"],
                data["reason"],
            )
        except BillingRefused as exc:
            return refused(exc)
        return Response(invoice_payload(self.get_invoice(), detail=True))


# --- bills -------------------------------------------------------------------


class _BillMixin:
    def get_bill(self) -> Bill:
        bill = (
            Bill.objects.select_related("vendor")
            .prefetch_related("payments")
            .filter(organization=self.organization, pk=self.kwargs["bill_id"])
            .first()
        )
        if bill is None:
            raise NotFound()
        return bill


class BillListView(OrganizationScopedView):
    org_roles = READ_ALL_WRITE_BOOKKEEPERS
    parser_classes = [JSONParser]

    def get(self, request: Request, org_id) -> Response:
        bills = Bill.objects.filter(organization=self.organization).select_related("vendor")
        bills = _filter_documents(request, bills, BILL_STATUSES, "vendor")
        bills = bills.order_by("due_date", "created_at", "id")
        return _paginate(self, request, bills, bill_payload)

    def post(self, request: Request, org_id) -> Response:
        data = _validated(
            BillInputSerializer, request.data, context={"organization": self.organization}
        )
        data.pop("version", None)
        try:
            bill = services.create_bill(self.organization, request.user, **data)
        except BillingRefused as exc:
            return refused(exc)
        return Response(bill_payload(bill, detail=True), status=status.HTTP_201_CREATED)


class BillDetailView(_BillMixin, OrganizationScopedView):
    org_roles = READ_ALL_EDIT_BOOKKEEPERS
    parser_classes = [JSONParser]

    def get(self, request: Request, org_id, bill_id) -> Response:
        return Response(bill_payload(self.get_bill(), detail=True))

    def patch(self, request: Request, org_id, bill_id) -> Response:
        bill = self.get_bill()
        data = _validated(
            BillInputSerializer,
            request.data,
            partial=True,
            context={"organization": self.organization, "bill": bill},
        )
        version = data.pop("version")
        try:
            services.update_bill(self.organization, request.user, bill.pk, version, data)
        except BillingRefused as exc:
            return refused(exc)
        return Response(bill_payload(self.get_bill(), detail=True))


class BillActionView(_BillMixin, OrganizationScopedView):
    org_roles = BOOKKEEPER_ACTION
    parser_classes = [JSONParser]
    action = "approve"

    def post(self, request: Request, org_id, bill_id) -> Response:
        data = _validated(ActionSerializer, request.data)
        try:
            services.transition_bill(
                self.organization,
                request.user,
                bill_id,
                self.action,
                data["version"],
                data["reason"],
            )
        except BillingRefused as exc:
            return refused(exc)
        return Response(bill_payload(self.get_bill(), detail=True))


# --- payments ----------------------------------------------------------------


class _PaymentView(OrganizationScopedView):
    org_roles = BOOKKEEPER_ACTION
    parser_classes = [JSONParser]
    model = Invoice
    url_kwarg = "invoice_id"

    def post(self, request: Request, org_id, **kwargs) -> Response:
        document = self.model.objects.filter(
            organization=self.organization, pk=kwargs[self.url_kwarg]
        ).first()
        if document is None:
            raise NotFound()
        try:
            key = services.check_idempotency_key(request.headers.get("Idempotency-Key"))
        except BillingRefused as exc:
            return refused(exc)
        data = _validated(PaymentInputSerializer, request.data)
        amount_minor = amount_to_minor(data["amount"], document.currency, "amount")
        try:
            document, payment, replayed = services.record_payment(
                self.model,
                self.organization,
                request.user,
                document.pk,
                key=key,
                amount_minor=amount_minor,
                paid_on=data["paid_on"],
                reference=data["reference"].strip(),
            )
        except BillingRefused as exc:
            return refused(exc)
        response = Response(
            {
                "payment": PaymentSerializer(payment).data,
                "status": document.status,
                "version": document.version,
                "paid_minor": document.paid_minor,
                "outstanding_minor": document.outstanding_minor,
                "outstanding": decimal_string(document.outstanding_minor, document.currency),
            },
            status=status.HTTP_200_OK if replayed else status.HTTP_201_CREATED,
        )
        if replayed:
            response["Idempotent-Replayed"] = "true"
        return response


class InvoicePaymentView(_PaymentView):
    model = Invoice
    url_kwarg = "invoice_id"


class BillPaymentView(_PaymentView):
    model = Bill
    url_kwarg = "bill_id"


# --- calendar ----------------------------------------------------------------


def _calendar_item(item: dict) -> dict:
    return {
        **item,
        "id": str(item["id"]),
        "due_date": item["due_date"].isoformat(),
        "outstanding": decimal_string(item["outstanding_minor"], item["currency"]),
    }


def _calendar_totals(totals: dict) -> dict:
    return {
        currency: {
            **values,
            "receivable": decimal_string(values["receivable_minor"], currency),
            "payable": decimal_string(values["payable_minor"], currency),
            "net_minor": values["receivable_minor"] - values["payable_minor"],
        }
        for currency, values in sorted(totals.items())
    }


class DueCalendarView(OrganizationScopedView):
    def get(self, request: Request, org_id) -> Response:
        params = _validated(CalendarFilterSerializer, request.query_params.dict())
        calendar = services.due_calendar(self.organization, **params)
        return Response(
            {
                "date_from": params["date_from"].isoformat(),
                "date_to": params["date_to"].isoformat(),
                "as_of": params["as_of"].isoformat(),
                "days": [
                    {
                        "date": day["date"].isoformat(),
                        "receivable": [_calendar_item(i) for i in day["receivable"]],
                        "payable": [_calendar_item(i) for i in day["payable"]],
                        "totals": _calendar_totals(day["totals"]),
                    }
                    for day in calendar["days"]
                ],
                "totals": _calendar_totals(calendar["totals"]),
            }
        )
