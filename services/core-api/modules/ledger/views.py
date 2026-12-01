"""Read and set-up endpoints for the ledger, scoped to one organization.

    GET  /orgs/<org>/bank-accounts       accounts with posted balances (all roles)
    POST /orgs/<org>/bank-accounts       add an account (owner, accountant)
    GET  /orgs/<org>/categories          categories, `?kind=` / `?include_archived=` (all roles)
    POST /orgs/<org>/categories          add a category (owner, accountant)
    GET  /orgs/<org>/transactions        bank transactions, filtered + sorted (all roles)
    GET  /orgs/<org>/journal-entries     posted journal entries with lines (all roles)

Every list is paginated (`page`, `page_size` ≤ 200; see `pagination.py`).
Filter values that point at another organization's records behave like
unknown ids: they match nothing, so foreign ids cannot be probed.
"""

from django.db.models import BigIntegerField, Count, F, OuterRef, Prefetch, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import READ_ONLY_FOR_ALL, OrganizationScopedView

from .models import BankAccount, Category, JournalEntry, JournalLine, Transaction
from .pagination import LedgerPagination
from .serializers import (
    BankAccountCreateSerializer,
    BankAccountSerializer,
    CategoryCreateSerializer,
    CategoryFilterSerializer,
    CategorySerializer,
    JournalEntryFilterSerializer,
    JournalEntrySerializer,
    TransactionFilterSerializer,
    TransactionSerializer,
)

BOOKKEEPERS = {Role.OWNER, Role.ACCOUNTANT}
READ_ALL_WRITE_BOOKKEEPERS = {**READ_ONLY_FOR_ALL, "POST": BOOKKEEPERS}


def _query(request: Request, serializer_class) -> dict:
    # `.dict()`: DRF reads a missing boolean in a QueryDict as False, not as absent.
    serializer = serializer_class(data=request.query_params.dict())
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class _PaginatedListMixin:
    def paginate(self, request: Request, queryset, serializer_class) -> Response:
        paginator = LedgerPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(serializer_class(page, many=True).data)


def _zero() -> Value:
    return Value(0, output_field=BigIntegerField())


def _balance_by_account():
    """Posted balance (debits − credits) of the outer bank account."""
    return (
        JournalLine.objects.filter(bank_account=OuterRef("pk"))
        .order_by()
        .values("bank_account")
        .annotate(net=Sum(F("debit_minor") - F("credit_minor")))
        .values("net")
    )


def _count_by_account():
    return (
        Transaction.objects.filter(bank_account=OuterRef("pk"))
        .order_by()
        .values("bank_account")
        .annotate(n=Count("id"))
        .values("n")
    )


class BankAccountListView(_PaginatedListMixin, OrganizationScopedView):
    org_roles = READ_ALL_WRITE_BOOKKEEPERS

    def get(self, request: Request, org_id) -> Response:
        accounts = (
            BankAccount.objects.filter(organization=self.organization)
            # Subqueries, not joins: joining lines and transactions together
            # would multiply each sum by the other table's row count.
            .annotate(
                balance_minor=Coalesce(
                    Subquery(_balance_by_account(), output_field=BigIntegerField()), _zero()
                ),
                transaction_count=Coalesce(
                    Subquery(_count_by_account(), output_field=BigIntegerField()), _zero()
                ),
            )
            .order_by("is_archived", "display_name", "id")
        )
        return self.paginate(request, accounts, BankAccountSerializer)

    def post(self, request: Request, org_id) -> Response:
        serializer = BankAccountCreateSerializer(
            data=request.data, context={"organization": self.organization}
        )
        serializer.is_valid(raise_exception=True)
        account = BankAccount.objects.create(organization=self.organization, **serializer.data)
        return Response(BankAccountSerializer(account).data, status=status.HTTP_201_CREATED)


class CategoryListView(_PaginatedListMixin, OrganizationScopedView):
    org_roles = READ_ALL_WRITE_BOOKKEEPERS

    def get(self, request: Request, org_id) -> Response:
        params = _query(request, CategoryFilterSerializer)
        categories = Category.objects.filter(organization=self.organization)
        if "kind" in params:
            categories = categories.filter(kind=params["kind"])
        if not params["include_archived"]:
            categories = categories.filter(is_archived=False)
        return self.paginate(request, categories.order_by("kind", "name", "id"), CategorySerializer)

    def post(self, request: Request, org_id) -> Response:
        serializer = CategoryCreateSerializer(
            data=request.data, context={"organization": self.organization}
        )
        serializer.is_valid(raise_exception=True)
        category = Category.objects.create(organization=self.organization, **serializer.data)
        return Response(CategorySerializer(category).data, status=status.HTTP_201_CREATED)


class TransactionListView(_PaginatedListMixin, OrganizationScopedView):
    def get(self, request: Request, org_id) -> Response:
        params = _query(request, TransactionFilterSerializer)
        txns = Transaction.objects.filter(organization=self.organization).select_related(
            "bank_account", "category"
        )
        if "bank_account" in params:
            txns = txns.filter(bank_account_id=params["bank_account"])
        if params.get("category") == "none":
            txns = txns.filter(category__isnull=True)
        elif "category" in params:
            txns = txns.filter(category_id=params["category"])
        if params["posted"] is not None:
            txns = txns.filter(journal_entry__isnull=not params["posted"])
        if "date_from" in params:
            txns = txns.filter(posted_on__gte=params["date_from"])
        if "date_to" in params:
            txns = txns.filter(posted_on__lte=params["date_to"])
        if params.get("search"):
            txns = txns.filter(description__icontains=params["search"])
        # Ties fall back to newest date, newest import, then id, so pages never
        # overlap or skip rows when sort values repeat.
        ordering = params["ordering"]
        keys = [ordering]
        if ordering.lstrip("-") != "posted_on":
            keys.append("-posted_on")
        txns = txns.order_by(*keys, "-created_at", "id")
        return self.paginate(request, txns, TransactionSerializer)


class JournalEntryListView(_PaginatedListMixin, OrganizationScopedView):
    def get(self, request: Request, org_id) -> Response:
        params = _query(request, JournalEntryFilterSerializer)
        entries = JournalEntry.objects.filter(organization=self.organization)
        if "bank_account" in params:
            entries = entries.filter(
                pk__in=JournalLine.objects.filter(bank_account_id=params["bank_account"]).values(
                    "entry_id"
                )
            )
        if "date_from" in params:
            entries = entries.filter(entry_date__gte=params["date_from"])
        if "date_to" in params:
            entries = entries.filter(entry_date__lte=params["date_to"])
        entries = entries.order_by("-entry_date", "-posted_at", "id").prefetch_related(
            Prefetch(
                "lines",
                queryset=JournalLine.objects.select_related("bank_account", "category").order_by(
                    "id"
                ),
            )
        )
        return self.paginate(request, entries, JournalEntrySerializer)
