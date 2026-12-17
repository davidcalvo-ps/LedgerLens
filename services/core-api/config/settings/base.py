"""Settings shared by every environment.

Values that differ between machines come from environment variables; see
`.env.example` at the repository root.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SERVICE_NAME = "core-api"
# Release version of this build (root `VERSION`, checked by tests/test_release.py).
RELEASE_VERSION = "1.0.0-rc.1"
SERVICE_VERSION = os.environ.get("LEDGERLENS_VERSION", RELEASE_VERSION)


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
DEBUG = False
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")


def env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes"}


INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "modules.health",
    "modules.accounts",
    "modules.ledger",
    "modules.imports",
    "modules.billing",
    "modules.forecast",
    "modules.ai",
    "modules.jobs",
    "modules.reports",
    "modules.observability",
]

MIDDLEWARE = [
    "modules.observability.middleware.RequestObservabilityMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "ledgerlens"),
        "USER": os.environ.get("POSTGRES_USER", "ledgerlens"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "OPTIONS": {"connect_timeout": 3},
    }
}

REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")

# Internal AI API (see `modules/ai/client.py`). Without a token, suggestion
# requests answer 503 `not_configured`; the rest of the app is unaffected.
AI_API_URL = os.environ.get("AI_API_URL", "http://127.0.0.1:8100")
AI_API_INTERNAL_TOKEN = os.environ.get("AI_API_INTERNAL_TOKEN", "")
AI_API_TIMEOUT_SECONDS = float(os.environ.get("AI_API_TIMEOUT_SECONDS", "10"))

# Operations metrics and SLOs (`modules/observability`, `docs/ops/observability.md`).
OBSERVABILITY_ENABLED = env_bool("LEDGERLENS_OBSERVABILITY_ENABLED", True)
OBSERVABILITY_RETENTION_DAYS = int(os.environ.get("LEDGERLENS_METRICS_RETENTION_DAYS", "35"))
# AI cost is estimated from request/response size (no usage is reported by the
# AI API yet): price per 1,000 estimated tokens and a daily budget, both in
# millionths of AI_COST_CURRENCY. 0 = no price / no budget.
AI_COST_CURRENCY = os.environ.get("LEDGERLENS_AI_COST_CURRENCY", "USD")
AI_COST_MICRO_PER_1K_TOKENS = int(os.environ.get("LEDGERLENS_AI_COST_MICRO_PER_1K_TOKENS", "0"))
AI_DAILY_COST_BUDGET_MICRO = int(os.environ.get("LEDGERLENS_AI_DAILY_COST_BUDGET_MICRO", "0"))

# Background jobs (`modules/jobs`): Celery on Redis carries job IDs only; the
# job rows in PostgreSQL hold state, attempts and results.
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", REDIS_URL)
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_BACKEND = None
# Acknowledge after the task ran: a worker killed mid-job leaves the message
# to be redelivered, and the job's lease decides whether it may run again.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BEAT_SCHEDULE = {
    "dispatch-due-jobs": {"task": "jobs.dispatch_due_jobs", "schedule": 60.0},
    "prune-metric-buckets": {
        "task": "observability.prune_metric_buckets",
        "schedule": 24 * 60 * 60.0,
    },
}
# Public demo (infra/terraform/staging, public_demo = true): the demo seed and
# the nightly `reset_demo` command may run without DEBUG. Everything in such a
# database is synthetic and is wiped every night.
PUBLIC_DEMO = env_bool("LEDGERLENS_PUBLIC_DEMO", False)

JOBS_MAX_ATTEMPTS = int(os.environ.get("LEDGERLENS_JOBS_MAX_ATTEMPTS", "3"))
JOBS_RETRY_BASE_SECONDS = float(os.environ.get("LEDGERLENS_JOBS_RETRY_BASE_SECONDS", "30"))
JOBS_RETRY_MAX_SECONDS = float(os.environ.get("LEDGERLENS_JOBS_RETRY_MAX_SECONDS", "600"))
JOBS_LEASE_SECONDS = float(os.environ.get("LEDGERLENS_JOBS_LEASE_SECONDS", "600"))

# Uploaded statement files (see `modules/imports/storage.py`). Local disk for
# now; the directory is outside the source tree's tracked files (`var/`).
IMPORT_OBJECT_STORE = {
    "BACKEND": os.environ.get("LEDGERLENS_IMPORT_STORE", "filesystem"),
    "ROOT": os.environ.get("LEDGERLENS_IMPORT_STORE_DIR", str(BASE_DIR / "var" / "imports")),
}
# Statement uploads are capped at 2 MiB by the import service; keep the whole
# request bounded too, and never spill uploads to temporary files.
DATA_UPLOAD_MAX_MEMORY_SIZE = 3 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 3 * 1024 * 1024

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.ScryptPasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Cookie policy. The SPA and API share an origin, so cookies never need to be
# sent cross-site. Secure-only by default; local HTTP development opts out.
SECURE_COOKIES = env_bool("DJANGO_SECURE_COOKIES", True)
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_NAME = "ledgerlens_session"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = SECURE_COOKIES
SESSION_SAVE_EVERY_REQUEST = False
CSRF_COOKIE_NAME = "ledgerlens_csrftoken"
CSRF_HEADER_NAME = "HTTP_X_CSRFTOKEN"
CSRF_COOKIE_HTTPONLY = False  # the SPA reads it to echo the X-CSRFToken header
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = SECURE_COOKIES
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Deny by default: every endpoint must opt out explicitly (health checks, login)
# or present a valid session.
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "modules.accounts.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "UNAUTHENTICATED_USER": None,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "mask_emails": {"()": "modules.accounts.masking.MaskEmailsFilter"},
        "request_id": {"()": "modules.observability.tracing.RequestIdFilter"},
    },
    "formatters": {
        "plain": {"format": "%(levelname)s %(name)s [%(request_id)s] %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["mask_emails", "request_id"],
            "formatter": "plain",
        },
    },
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
