"""Authorization audit of the AI API's routes.

Every route is either health (open) or internal (core-api only). The token
gate is a middleware that closes every path not listed as open, and the
audit walks the app's route table, so a router added later is probed here
too instead of shipping open.

Internal routes must refuse a caller without the token before reading the
body: FastAPI's validation errors echo the input they refused and describe
the schema, so an unauthenticated caller must only ever see
`{"code": "unauthorized"}`.
"""

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.config import Settings
from app.internal import is_open_path
from app.main import create_app

TOKEN = "audit-internal-token-0123456789abcdef"
ORG = "8f6f2a52-1111-4c1e-9a55-000000000001"
OPEN_ROUTES = {("GET", "/v1/health/live")}


class Recording:
    """Provider that records whether anything reached a model."""

    name = "recording"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, *_args, **_kwargs) -> str:
        self.calls += 1
        return "{}"

    def brief(self, *_args, **_kwargs) -> str:
        self.calls += 1
        return "{}"


def build(token: str = TOKEN) -> tuple[TestClient, Recording]:
    provider = Recording()
    settings = Settings(
        version="0.1.0", environment="local", docs_enabled=False, internal_token=token
    )
    app = create_app(settings, provider=provider, briefing_provider=provider)
    return TestClient(app), provider


def routes() -> list[tuple[str, str]]:
    app = build()[0].app
    return sorted(
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    )


def internal_routes() -> list[tuple[str, str]]:
    return [r for r in routes() if r not in OPEN_ROUTES]


HOSTILE_BODIES = [
    {"organization_id": "<script>alert(1)</script>", "junk": "x" * 50},
    {"organization_id": ORG},
    [],
    "not an object",
]


def test_only_health_is_open() -> None:
    for method, path in routes():
        assert is_open_path(path, docs_enabled=False) == ((method, path) in OPEN_ROUTES), path
    assert internal_routes(), "no internal routes found"


@pytest.mark.parametrize("path", ["/", "/v1", "/v1/unknown", "/v1/healthz", "/v1/health"])
def test_unknown_paths_need_the_token_too(path) -> None:
    client, _ = build()

    assert client.get(path).json() == {"code": "unauthorized"}
    assert client.get(path, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 404


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
def test_docs_are_closed_when_disabled(path) -> None:
    client, _ = build()

    assert client.get(path).status_code == 401


@pytest.mark.parametrize(("method", "path"), internal_routes())
@pytest.mark.parametrize(
    "authorization",
    [None, "", "Bearer", "Bearer ", "Bearer wrong", f"bearer {TOKEN}", f"Basic {TOKEN}", TOKEN],
)
@pytest.mark.parametrize("payload", HOSTILE_BODIES)
def test_without_the_token_nothing_is_read(method, path, authorization, payload) -> None:
    client, provider = build()
    headers = {"X-LedgerLens-Organization": ORG}
    if authorization is not None:
        headers["Authorization"] = authorization

    response = client.request(method, path, json=payload, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"code": "unauthorized"}
    assert "script" not in response.text
    assert provider.calls == 0


@pytest.mark.parametrize(("method", "path"), internal_routes())
def test_malformed_json_without_the_token_is_unauthorized(method, path) -> None:
    client, _ = build()

    response = client.request(
        method, path, content=b"{not json", headers={"Content-Type": "application/json"}
    )

    assert (response.status_code, response.json()) == (401, {"code": "unauthorized"})


@pytest.mark.parametrize(("method", "path"), internal_routes())
def test_unconfigured_token_refuses_before_the_body(method, path) -> None:
    client, provider = build(token="")

    response = client.request(
        method, path, json=HOSTILE_BODIES[0], headers={"Authorization": "Bearer "}
    )

    assert (response.status_code, response.json()) == (503, {"code": "not_configured"})
    assert provider.calls == 0


@pytest.mark.parametrize(("method", "path"), internal_routes())
def test_with_the_token_schema_errors_are_shown(method, path) -> None:
    client, provider = build()

    response = client.request(
        method,
        path,
        json={"organization_id": ORG},
        headers={"Authorization": f"Bearer {TOKEN}", "X-LedgerLens-Organization": ORG},
    )

    assert response.status_code == 422
    assert provider.calls == 0


def test_health_needs_no_token() -> None:
    client, _ = build()

    assert client.get("/v1/health/live").status_code == 200
