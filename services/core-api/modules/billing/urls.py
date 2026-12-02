from django.urls import path

from . import views

app_name = "billing"

invoice = "orgs/<uuid:org_id>/invoices/<uuid:invoice_id>"
bill = "orgs/<uuid:org_id>/bills/<uuid:bill_id>"

urlpatterns = [
    path("orgs/<uuid:org_id>/customers", views.CustomerListView.as_view(), name="customers"),
    path("orgs/<uuid:org_id>/vendors", views.VendorListView.as_view(), name="vendors"),
    path("orgs/<uuid:org_id>/invoices", views.InvoiceListView.as_view(), name="invoices"),
    path(invoice, views.InvoiceDetailView.as_view(), name="invoice"),
    path(f"{invoice}/send", views.InvoiceActionView.as_view(action="send"), name="invoice-send"),
    path(f"{invoice}/void", views.InvoiceActionView.as_view(action="void"), name="invoice-void"),
    path(f"{invoice}/payments", views.InvoicePaymentView.as_view(), name="invoice-payments"),
    path("orgs/<uuid:org_id>/bills", views.BillListView.as_view(), name="bills"),
    path(bill, views.BillDetailView.as_view(), name="bill"),
    path(f"{bill}/approve", views.BillActionView.as_view(action="approve"), name="bill-approve"),
    path(f"{bill}/void", views.BillActionView.as_view(action="void"), name="bill-void"),
    path(f"{bill}/payments", views.BillPaymentView.as_view(), name="bill-payments"),
    path(
        "orgs/<uuid:org_id>/billing/calendar",
        views.DueCalendarView.as_view(),
        name="calendar",
    ),
]
