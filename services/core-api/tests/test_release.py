"""Release candidate checks: one version everywhere, frozen API surface.

`docs/release/v1-scope.md` lists the core-api route groups of v1; the URL
resolver must expose exactly those. The version in the root `VERSION` file
must match the packages and the defaults the health endpoints report.
"""

import json
import re
import tomllib
from pathlib import Path

from django.conf import settings
from django.urls import get_resolver
from django.urls.resolvers import URLPattern, URLResolver

ROOT = Path(__file__).resolve().parents[3]
SCOPE = ROOT / "docs" / "release" / "v1-scope.md"
START, END = "<!-- api-groups:start -->", "<!-- api-groups:end -->"

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-(rc)\.(\d+))?$")


def version() -> str:
    return (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def pep440(semver: str) -> str:
    major, minor, patch, pre, n = SEMVER.match(semver).groups()
    return f"{major}.{minor}.{patch}" + (f"{pre}{n}" if pre else "")


def routes(patterns, prefix=""):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from routes(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern)


def group_of(route: str) -> str:
    assert route.startswith("api/v1/"), route
    parts = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", route.removeprefix("api/v1/")).split("/")
    parts = [p for p in parts if p]
    return "/".join(parts[:3]) if parts[0] == "orgs" else parts[0]


def documented_groups() -> list[str]:
    text = SCOPE.read_text(encoding="utf-8")
    table = text.split(START, 1)[1].split(END, 1)[0]
    rows = [line for line in table.splitlines() if line.startswith("| `")]
    return [row.split("`")[1] for row in rows]


def test_version_is_a_semver_release_or_release_candidate() -> None:
    assert SEMVER.match(version()), version()


def test_packages_and_service_defaults_carry_the_version() -> None:
    v = version()
    web = json.loads((ROOT / "apps" / "web" / "package.json").read_text(encoding="utf-8"))
    assert web["version"] == v
    for service in ("core-api", "ai-api"):
        pyproject = tomllib.loads(
            (ROOT / "services" / service / "pyproject.toml").read_text(encoding="utf-8")
        )
        assert pyproject["project"]["version"] == pep440(v), service
    assert settings.RELEASE_VERSION == v
    # ai-api is a separate package; read its constant from the source.
    ai_config = (ROOT / "services" / "ai-api" / "app" / "config.py").read_text(encoding="utf-8")
    assert re.search(r'^RELEASE_VERSION = "([^"]+)"$', ai_config, re.M).group(1) == v


def test_scope_document_names_the_version() -> None:
    text = SCOPE.read_text(encoding="utf-8")
    assert f"**{version()}**" in text
    assert f"`{pep440(version())}`" in text


def test_pep440_spelling() -> None:
    assert pep440("1.0.0-rc.1") == "1.0.0rc1"
    assert pep440("1.0.0") == "1.0.0"


def test_every_route_belongs_to_a_frozen_group() -> None:
    actual = {group_of(r) for r in routes(get_resolver().url_patterns)}
    documented = documented_groups()

    assert len(documented) == len(set(documented)), "route group listed twice"
    assert set(documented) == actual, (
        f"not in docs/release/v1-scope.md: {sorted(actual - set(documented))}; "
        f"documented but gone: {sorted(set(documented) - actual)}"
    )


def test_group_names_follow_the_route_shapes() -> None:
    assert group_of("api/v1/health/live") == "health"
    assert group_of("api/v1/orgs/<uuid:org_id>") == "orgs/{org_id}"
    assert group_of("api/v1/orgs/<uuid:org_id>/bills/<uuid:bill_id>/void") == "orgs/{org_id}/bills"
