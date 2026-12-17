from fastapi import FastAPI

from app.briefing.provider import BriefingProvider, briefing_provider_for
from app.categorization.provider import CategorizationProvider, provider_for
from app.config import Settings, load_settings
from app.internal import InternalCallerGate
from app.routers import briefing, categorization, health


def create_app(
    settings: Settings | None = None,
    provider: CategorizationProvider | None = None,
    briefing_provider: BriefingProvider | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(
        title="LedgerLens AI API",
        version=settings.version,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings
    app.add_middleware(InternalCallerGate, settings=settings)
    app.state.provider = provider or provider_for(settings.ai_provider)
    app.state.briefing_provider = briefing_provider or briefing_provider_for(settings.ai_provider)
    app.include_router(health.router)
    app.include_router(categorization.router)
    app.include_router(briefing.router)
    return app


app = create_app()
