from django.urls import path

from .views import CategoryTrendReportView, NetCashReportView

app_name = "reports"

urlpatterns = [
    path("orgs/<uuid:org_id>/reports/net-cash", NetCashReportView.as_view(), name="net-cash"),
    path(
        "orgs/<uuid:org_id>/reports/category-trends",
        CategoryTrendReportView.as_view(),
        name="category-trends",
    ),
]
