"""Runtime settings read from the environment once at startup."""

import os
from dataclasses import dataclass

SERVICE_NAME = "ai-api"
# Release version of this build (root `VERSION`, checked by core-api tests/test_release.py).
RELEASE_VERSION = "1.0.0-rc.1"


@dataclass(frozen=True)
class Settings:
    version: str
    environment: str
    # The AI API is internal; interactive docs are only exposed for local work.
    docs_enabled: bool
    # Shared secret core-api presents as a bearer token. Empty: categorization
    # answers 503 `not_configured` (health stays up).
    internal_token: str = ""
    # `mock` (deterministic, default) or `off`.
    ai_provider: str = "mock"
    # Picks below this confidence come back as "no suggestion".
    min_confidence: float = 0.6


class ConfigurationError(RuntimeError):
    pass


def load_settings() -> Settings:
    environment = os.environ.get("LEDGERLENS_ENV", "local")
    settings = Settings(
        version=os.environ.get("LEDGERLENS_VERSION", RELEASE_VERSION),
        environment=environment,
        docs_enabled=environment == "local",
        internal_token=os.environ.get("AI_API_INTERNAL_TOKEN", ""),
        ai_provider=os.environ.get("AI_PROVIDER", "mock"),
        min_confidence=float(os.environ.get("AI_MIN_CONFIDENCE", "0.6")),
    )
    if environment != "local":
        # Hosted environments refuse to start half-configured.
        if len(settings.internal_token) < 32:
            raise ConfigurationError("AI_API_INTERNAL_TOKEN must be at least 32 characters")
        if settings.ai_provider not in {"mock", "off"}:
            raise ConfigurationError("AI_PROVIDER must be mock or off")
    return settings
