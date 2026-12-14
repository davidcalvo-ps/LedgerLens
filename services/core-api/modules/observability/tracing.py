"""Request IDs that follow one piece of work across services and log lines.

An HTTP request keeps a well-formed incoming `X-Request-ID` (a proxy's) or
gets a new one; a background job attempt uses `job-<job id>`. The ID is
returned in the response header, added to every log record as `request_id`
and sent to the AI API, so one ID finds the request, the job and the model
call in the logs.
"""

import contextvars
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

HEADER = "X-Request-ID"
_VALID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,63}")
_current: contextvars.ContextVar[str] = contextvars.ContextVar("ledgerlens_request_id", default="")


def new_id() -> str:
    return uuid.uuid4().hex


def accept(incoming: str | None) -> str:
    """Keep a caller's ID only if it is short and plain; otherwise make one."""
    if incoming and _VALID.fullmatch(incoming):
        return incoming
    return new_id()


def current() -> str:
    return _current.get()


@contextmanager
def bound(request_id: str) -> Iterator[str]:
    token = _current.set(request_id)
    try:
        yield request_id
    finally:
        _current.reset(token)


REQUEST_ATTRIBUTE = "ledgerlens_request_id"


class RequestIdFilter(logging.Filter):
    """Adds `record.request_id` (`-` outside a request or job).

    Django logs refused requests (`django.request`) after the middleware has
    returned, so the ID is also read from the request attached to the record.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        request = getattr(record, "request", None)
        record.request_id = getattr(request, REQUEST_ATTRIBUTE, "") or _current.get() or "-"
        return True
