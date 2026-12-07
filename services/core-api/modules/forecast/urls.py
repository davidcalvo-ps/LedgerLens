from django.urls import path

from .views import ForecastDetailView, ForecastListView

app_name = "forecast"

urlpatterns = [
    path("orgs/<uuid:org_id>/forecasts", ForecastListView.as_view(), name="forecasts"),
    path(
        "orgs/<uuid:org_id>/forecasts/<uuid:snapshot_id>",
        ForecastDetailView.as_view(),
        name="forecast",
    ),
]
