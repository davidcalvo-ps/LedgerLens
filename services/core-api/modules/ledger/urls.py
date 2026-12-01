from django.urls import path

from .views import BankAccountListView, CategoryListView, JournalEntryListView, TransactionListView

app_name = "ledger"

urlpatterns = [
    path("orgs/<uuid:org_id>/bank-accounts", BankAccountListView.as_view(), name="bank-accounts"),
    path("orgs/<uuid:org_id>/categories", CategoryListView.as_view(), name="categories"),
    path("orgs/<uuid:org_id>/transactions", TransactionListView.as_view(), name="transactions"),
    path(
        "orgs/<uuid:org_id>/journal-entries",
        JournalEntryListView.as_view(),
        name="journal-entries",
    ),
]
