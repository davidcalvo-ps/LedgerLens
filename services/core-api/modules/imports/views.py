"""Statement import endpoints (owners and accountants only).

    GET  /orgs/<org>/imports                 recent batches, paginated
    POST /orgs/<org>/imports                 multipart `file` + `bank_account`
                                             → 201 new batch / 200 same file again
    GET  /orgs/<org>/imports/<id>            batch + column inspection of the file
    POST /orgs/<org>/imports/<id>/preview    JSON mapping → rows, errors, duplicates
    POST /orgs/<org>/imports/<id>/commit     `Idempotency-Key` header → 201 / 200 replay

Refusals use `{"code", "detail", "details"}` with the status from the service.
"""

from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from modules.accounts.models import Role
from modules.accounts.permissions import OrganizationScopedView
from modules.ledger.models import BankAccount
from modules.ledger.pagination import LedgerPagination

from . import csv_parser
from .csv_parser import CsvFileError
from .models import ImportBatch
from .serializers import (
    ImportBatchSerializer,
    MappingSerializer,
    UploadSerializer,
    preview_payload,
)
from .services import (
    ImportRefused,
    check_idempotency_key,
    commit_batch,
    create_batch,
    mapping_from,
    preview_batch,
    stored_bytes,
)

BOOKKEEPERS = frozenset({Role.OWNER, Role.ACCOUNTANT})
BOOKKEEPERS_ONLY = {"GET": BOOKKEEPERS, "HEAD": BOOKKEEPERS, "POST": BOOKKEEPERS}
BOOKKEEPERS_READ = {"GET": BOOKKEEPERS, "HEAD": BOOKKEEPERS}
BOOKKEEPERS_POST = {"POST": BOOKKEEPERS}


def refused(exc: ImportRefused) -> Response:
    body = {"code": exc.code, "detail": exc.message}
    if exc.details:
        body["details"] = exc.details
    return Response(body, status=exc.status)


class _BatchMixin:
    def get_batch(self) -> ImportBatch:
        batch = (
            ImportBatch.objects.select_related("bank_account")
            .filter(organization=self.organization, pk=self.kwargs["batch_id"])
            .first()
        )
        if batch is None:
            raise NotFound()
        return batch


class ImportBatchListView(OrganizationScopedView):
    org_roles = BOOKKEEPERS_ONLY
    parser_classes = [MultiPartParser]

    def get(self, request: Request, org_id) -> Response:
        batches = (
            ImportBatch.objects.filter(organization=self.organization)
            .select_related("bank_account")
            .order_by("-created_at", "id")
        )
        paginator = LedgerPagination()
        page = paginator.paginate_queryset(batches, request, view=self)
        return paginator.get_paginated_response(ImportBatchSerializer(page, many=True).data)

    def post(self, request: Request, org_id) -> Response:
        serializer = UploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["file"]
        if upload.size > csv_parser.MAX_FILE_BYTES:
            return refused(ImportRefused(413, "file_too_large", "Files can be at most 2 MiB."))
        account = BankAccount.objects.filter(
            organization=self.organization, pk=serializer.validated_data["bank_account"]
        ).first()
        if account is None:
            return refused(ImportRefused(400, "unknown_account", "Unknown bank account."))
        try:
            batch, created = create_batch(
                self.organization, account, upload.name or "", upload.read(), request.user
            )
        except ImportRefused as exc:
            return refused(exc)
        return Response(
            {**ImportBatchSerializer(batch).data, "replayed": not created},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ImportBatchDetailView(_BatchMixin, OrganizationScopedView):
    org_roles = BOOKKEEPERS_READ

    def get(self, request: Request, org_id, batch_id) -> Response:
        batch = self.get_batch()
        try:
            inspection = csv_parser.inspect(stored_bytes(batch))
        except ImportRefused as exc:
            return refused(exc)
        except CsvFileError as exc:
            return refused(ImportRefused(422, exc.code, exc.message))
        return Response({**ImportBatchSerializer(batch).data, "inspection": inspection})


class ImportPreviewView(_BatchMixin, OrganizationScopedView):
    org_roles = BOOKKEEPERS_POST
    parser_classes = [JSONParser]

    def post(self, request: Request, org_id, batch_id) -> Response:
        batch = self.get_batch()
        serializer = MappingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            preview = preview_batch(batch, mapping_from(serializer.validated_data))
        except ImportRefused as exc:
            return refused(exc)
        return Response(preview_payload(batch, preview))


class ImportCommitView(_BatchMixin, OrganizationScopedView):
    org_roles = BOOKKEEPERS_POST
    parser_classes = [JSONParser]

    def post(self, request: Request, org_id, batch_id) -> Response:
        batch = self.get_batch()
        try:
            key = check_idempotency_key(request.headers.get("Idempotency-Key"))
            batch, replayed = commit_batch(batch.pk, self.organization, key, request.user)
        except ImportRefused as exc:
            return refused(exc)
        response = Response(
            ImportBatchSerializer(batch).data,
            status=status.HTTP_200_OK if replayed else status.HTTP_201_CREATED,
        )
        if replayed:
            response["Idempotent-Replayed"] = "true"
        return response
