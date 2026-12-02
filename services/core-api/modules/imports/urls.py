from django.urls import path

from .views import ImportBatchDetailView, ImportBatchListView, ImportCommitView, ImportPreviewView

app_name = "imports"

urlpatterns = [
    path("orgs/<uuid:org_id>/imports", ImportBatchListView.as_view(), name="batches"),
    path(
        "orgs/<uuid:org_id>/imports/<uuid:batch_id>",
        ImportBatchDetailView.as_view(),
        name="batch",
    ),
    path(
        "orgs/<uuid:org_id>/imports/<uuid:batch_id>/preview",
        ImportPreviewView.as_view(),
        name="preview",
    ),
    path(
        "orgs/<uuid:org_id>/imports/<uuid:batch_id>/commit",
        ImportCommitView.as_view(),
        name="commit",
    ),
]
