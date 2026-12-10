from django.urls import path

from .views import JobListView

app_name = "jobs"

urlpatterns = [
    path("orgs/<uuid:org_id>/jobs", JobListView.as_view(), name="jobs"),
]
