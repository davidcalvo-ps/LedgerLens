from django.urls import include, path

urlpatterns = [
    path("api/v1/health/", include("modules.health.urls")),
    path("api/v1/", include("modules.accounts.urls")),
    path("api/v1/", include("modules.ledger.urls")),
    path("api/v1/", include("modules.imports.urls")),
    path("api/v1/", include("modules.billing.urls")),
    path("api/v1/", include("modules.forecast.urls")),
    path("api/v1/", include("modules.ai.urls")),
    path("api/v1/", include("modules.jobs.urls")),
    path("api/v1/", include("modules.reports.urls")),
    path("api/v1/", include("modules.observability.urls")),
]
