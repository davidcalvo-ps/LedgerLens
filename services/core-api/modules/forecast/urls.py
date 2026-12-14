from django.urls import path

from .views import (
    ForecastDetailView,
    ForecastListView,
    ScenarioDetailView,
    ScenarioListView,
    ScenarioPreviewView,
    ScenarioVersionDetailView,
    ScenarioVersionFactsView,
    ScenarioVersionListView,
)

app_name = "forecast"

urlpatterns = [
    path("orgs/<uuid:org_id>/forecasts", ForecastListView.as_view(), name="forecasts"),
    path(
        "orgs/<uuid:org_id>/forecasts/<uuid:snapshot_id>",
        ForecastDetailView.as_view(),
        name="forecast",
    ),
    path(
        "orgs/<uuid:org_id>/forecasts/<uuid:snapshot_id>/scenario-preview",
        ScenarioPreviewView.as_view(),
        name="scenario-preview",
    ),
    path(
        "orgs/<uuid:org_id>/forecasts/<uuid:snapshot_id>/scenarios",
        ScenarioListView.as_view(),
        name="scenarios",
    ),
    path(
        "orgs/<uuid:org_id>/scenarios/<uuid:scenario_id>",
        ScenarioDetailView.as_view(),
        name="scenario",
    ),
    path(
        "orgs/<uuid:org_id>/scenarios/<uuid:scenario_id>/versions",
        ScenarioVersionListView.as_view(),
        name="scenario-versions",
    ),
    path(
        "orgs/<uuid:org_id>/scenarios/<uuid:scenario_id>/versions/<int:version>",
        ScenarioVersionDetailView.as_view(),
        name="scenario-version",
    ),
    path(
        "orgs/<uuid:org_id>/scenarios/<uuid:scenario_id>/versions/<int:version>/facts",
        ScenarioVersionFactsView.as_view(),
        name="scenario-version-facts",
    ),
]
