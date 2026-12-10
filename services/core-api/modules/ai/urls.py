from django.urls import path

from .views import (
    CategorizationRunListView,
    SuggestionDecisionView,
    SuggestionDetailView,
    SuggestionListView,
)

app_name = "ai"

urlpatterns = [
    path(
        "orgs/<uuid:org_id>/categorization-runs",
        CategorizationRunListView.as_view(),
        name="categorization-runs",
    ),
    path(
        "orgs/<uuid:org_id>/category-suggestions",
        SuggestionListView.as_view(),
        name="category-suggestions",
    ),
    path(
        "orgs/<uuid:org_id>/category-suggestions/<uuid:suggestion_id>",
        SuggestionDetailView.as_view(),
        name="category-suggestion",
    ),
    path(
        "orgs/<uuid:org_id>/category-suggestions/<uuid:suggestion_id>/decision",
        SuggestionDecisionView.as_view(),
        name="category-suggestion-decision",
    ),
]
