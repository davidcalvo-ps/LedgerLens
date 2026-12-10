"""`config.settings.staging`: passes Django's deploy checks and refuses unsafe values.

Each case loads the settings in a fresh interpreter with only the variables
Terraform gives the services (`infra/terraform/staging/main.tf`).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVICE_DIR = Path(__file__).resolve().parent.parent

STAGING_ENV = {
    "DJANGO_SETTINGS_MODULE": "config.settings.staging",
    "DJANGO_SECRET_KEY": "kq3V9wPz7Lm2Xc8Rt5Yb1Hn6Jd4Gf0Sa-Ue_Io9Pl3Mk7Nj2Bh5Vg8Cf1Dx4Zs6Aw",
    "DJANGO_ALLOWED_HOSTS": "staging.ledgerlens.example",
    "DJANGO_CSRF_TRUSTED_ORIGINS": "https://staging.ledgerlens.example",
    "DATABASE_URL": "postgresql://ledgerlens:p%40ss%2Fword@dpg-abc-a:5432/ledgerlens",
    "REDIS_URL": "redis://red-abc:6379",
}

DUMP = (
    "import django, json; django.setup(); from django.conf import settings as s; "
    "db = s.DATABASES['default']; "
    "print(json.dumps({'db': {k: db[k] for k in ('NAME','USER','PASSWORD','HOST','PORT')}, "
    "'sslmode': db['OPTIONS']['sslmode'], 'store': s.IMPORT_OBJECT_STORE['BACKEND'], "
    "'debug': s.DEBUG, 'hosts': s.ALLOWED_HOSTS, 'secure': s.SESSION_COOKIE_SECURE}))"
)


def run(args: list[str], **overrides: str | None) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", ""), **STAGING_ENV}
    for name, value in overrides.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return subprocess.run(
        [sys.executable, *args], cwd=SERVICE_DIR, env=env, capture_output=True, text=True
    )


def test_staging_settings_pass_the_deploy_checks() -> None:
    result = run(["manage.py", "check", "--deploy", "--fail-level", "WARNING"])
    assert result.returncode == 0, result.stderr


def test_staging_settings_read_the_managed_database_url() -> None:
    result = run(["-c", DUMP], RENDER_EXTERNAL_HOSTNAME="ledgerlens-core-api.onrender.com")
    assert result.returncode == 0, result.stderr
    loaded = json.loads(result.stdout)
    assert loaded == {
        "db": {
            "NAME": "ledgerlens",
            "USER": "ledgerlens",
            "PASSWORD": "p@ss/word",
            "HOST": "dpg-abc-a",
            "PORT": "5432",
        },
        "sslmode": "require",
        "store": "database",
        "debug": False,
        "hosts": ["staging.ledgerlens.example", "ledgerlens-core-api.onrender.com"],
        "secure": True,
    }


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"DJANGO_SECRET_KEY": None}, "DJANGO_SECRET_KEY"),
        ({"DJANGO_SECRET_KEY": "x" * 60}, "DJANGO_SECRET_KEY"),
        ({"DJANGO_SECRET_KEY": "django-insecure-" + "a1b2c3d4e5" * 5}, "DJANGO_SECRET_KEY"),
        ({"DJANGO_ALLOWED_HOSTS": None}, "DJANGO_ALLOWED_HOSTS"),
        ({"DJANGO_ALLOWED_HOSTS": "*"}, "DJANGO_ALLOWED_HOSTS"),
        ({"DJANGO_CSRF_TRUSTED_ORIGINS": None}, "DJANGO_CSRF_TRUSTED_ORIGINS"),
        (
            {"DJANGO_CSRF_TRUSTED_ORIGINS": "http://staging.ledgerlens.example"},
            "DJANGO_CSRF_TRUSTED_ORIGINS",
        ),
        ({"DATABASE_URL": None}, "DATABASE_URL"),
        ({"DATABASE_URL": "mysql://u:p@db/x"}, "DATABASE_URL"),
        ({"DATABASE_URL": "postgresql://u:p@db/"}, "DATABASE_URL"),
        ({"POSTGRES_SSLMODE": "disable"}, "TLS"),
        ({"DATABASE_URL": "postgresql://u:p@db/x?sslmode=prefer"}, "TLS"),
        ({"REDIS_URL": None}, "REDIS_URL"),
    ],
)
def test_staging_settings_refuse_unsafe_values(overrides, message) -> None:
    result = run(["-c", DUMP], **overrides)
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert message in result.stderr
    # The refusal never echoes the connection string or its password.
    assert "p%40ss" not in result.stderr and "p@ss" not in result.stderr
