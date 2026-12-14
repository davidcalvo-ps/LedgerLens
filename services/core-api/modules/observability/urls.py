from django.urls import path

from .views import SloReportView

app_name = "observability"

urlpatterns = [path("ops/slo", SloReportView.as_view(), name="slo")]
