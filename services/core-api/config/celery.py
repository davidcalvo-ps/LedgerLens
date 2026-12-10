"""Celery application: `celery -A config worker` / `celery -A config beat`.

Settings come from Django settings with the `CELERY_` prefix (see
`config/settings/base.py`). Job state lives in PostgreSQL (`modules.jobs`),
so there is no result backend.
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")

app = Celery("ledgerlens")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
