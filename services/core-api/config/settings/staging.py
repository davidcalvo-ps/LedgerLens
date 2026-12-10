"""Settings for the hosted staging environment (`infra/terraform/staging`).

Everything comes from the environment Terraform gives each service; nothing
falls back to a development default. Missing or unsafe values stop the process
at import time, so a misconfigured release fails its pre-deploy migration
instead of serving traffic.
"""

import os
from urllib.parse import parse_qs, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import BASE_DIR, MIDDLEWARE, SECRET_KEY, env_list

DEBUG = False

if len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 5 or SECRET_KEY.startswith("django-insecure-"):
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set to at least 50 random characters.")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "")
# Render sends health checks to the service's own hostname.
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must list the staging host names (no '*').")

CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
if not CSRF_TRUSTED_ORIGINS or any(not o.startswith("https://") for o in CSRF_TRUSTED_ORIGINS):
    raise ImproperlyConfigured("DJANGO_CSRF_TRUSTED_ORIGINS must list https:// origins only.")


def database_from_url(url: str, sslmode: str) -> dict:
    """A Django DATABASES entry from `postgresql://user:password@host:port/name`."""
    parts = urlsplit(url)
    if parts.scheme not in {"postgres", "postgresql"} or not parts.hostname or not parts.path[1:]:
        raise ImproperlyConfigured("DATABASE_URL must be postgresql://user:password@host/name.")
    options = {"connect_timeout": 3, "sslmode": sslmode}
    query_sslmode = parse_qs(parts.query).get("sslmode")
    if query_sslmode:
        options["sslmode"] = query_sslmode[0]
    if options["sslmode"] not in {"require", "verify-ca", "verify-full"}:
        raise ImproperlyConfigured("Staging connects to PostgreSQL over TLS only (sslmode).")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parts.path[1:]),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname,
        "PORT": str(parts.port or 5432),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": options,
    }


_database_url = os.environ.get("DATABASE_URL", "")
if not _database_url:
    raise ImproperlyConfigured("DATABASE_URL must be set (managed PostgreSQL connection string).")
DATABASES = {
    "default": database_from_url(_database_url, os.environ.get("POSTGRES_SSLMODE", "require"))
}

REDIS_URL = os.environ.get("REDIS_URL", "")
if not REDIS_URL:
    raise ImproperlyConfigured("REDIS_URL must be set.")
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", REDIS_URL)

# The API and the worker run on separate machines: uploads go to PostgreSQL.
IMPORT_OBJECT_STORE = {
    "BACKEND": os.environ.get("LEDGERLENS_IMPORT_STORE", "database"),
    "ROOT": os.environ.get("LEDGERLENS_IMPORT_STORE_DIR", str(BASE_DIR / "var" / "imports")),
}

# TLS ends at the platform's proxy, which sets X-Forwarded-Proto.
SECURE_COOKIES = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
# Platform health checks call the service directly over HTTP.
SECURE_REDIRECT_EXEMPT = [r"^api/v1/health/"]
# One day while staging settles; raise it (and add includeSubDomains) for production.
SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "86400"))
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
MIDDLEWARE = [*MIDDLEWARE, "django.middleware.clickjacking.XFrameOptionsMiddleware"]
# Staging lives on one host name of a shared domain: HSTS must not cover the
# other subdomains, and a staging host never goes on the preload list.
SILENCED_SYSTEM_CHECKS = ["security.W005", "security.W021"]
