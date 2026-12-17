#!/usr/bin/env python3
"""Outside-in smoke check of a deployed LedgerLens (public demo or staging).

Walks the path a visitor takes, through the public web origin only:

  web_health    GET /healthz answers 200 (nginx is up)
  api_live      GET /api/v1/health/live: status ok, expected version, public demo flag
  api_ready     GET /api/v1/health/ready: PostgreSQL and Redis reachable
  headers       GET / is the app with nosniff, frame denial and (https) HSTS
  csrf          GET /api/v1/auth/csrf sets the CSRF cookie
  sign_in       POST /api/v1/auth/login with a demo account
  ledger        the demo organization's transactions are there
  sign_out      POST /api/v1/auth/logout, then the session is gone

Read-only apart from the session it opens and closes. The password comes from
DEMO_SMOKE_PASSWORD (never the command line, never printed). Remote origins
must use https; plain http is accepted for loopback hosts only.

Usage:
  DEMO_SMOKE_PASSWORD=… python3 scripts/demo_smoke.py https://demo.example.com \\
      [--expect-version <sha|1.0.0-rc.1>] [--email lucia@lumen.example] \\
      [--organization lumen-studio] [--staging]

Exit status: 0 every check passed, 1 a check failed, 2 bad usage or setup.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

PASSWORD_ENV = "DEMO_SMOKE_PASSWORD"
CSRF_COOKIE = "ledgerlens_csrftoken"
TIMEOUT_SECONDS = 15
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


class UsageError(Exception):
    pass


class CheckFailed(Exception):
    pass


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict:
        try:
            value = json.loads(self.body)
        except ValueError as error:
            raise CheckFailed(f"answer is not JSON (HTTP {self.status})") from error
        if not isinstance(value, dict):
            raise CheckFailed("answer is not a JSON object")
        return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect would carry the session cookie and CSRF token elsewhere;
    # the check reports it instead of following it.
    def redirect_request(self, *args, **kwargs):
        return None


def check_origin(origin: str) -> str:
    parts = urllib.parse.urlsplit(origin)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise UsageError(
            "origin must be an http(s) URL such as https://demo.example.com"
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise UsageError("origin must not contain credentials, a query or a fragment")
    if parts.path not in {"", "/"}:
        raise UsageError("origin must not contain a path")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        raise UsageError("remote origins must use https")
    return f"{parts.scheme}://{parts.netloc}"


class Client:
    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies), _NoRedirect
        )

    def cookie(self, name: str) -> str | None:
        for cookie in self.cookies:
            if cookie.name == name:
                return cookie.value
        return None

    def request(self, method: str, path: str, payload: dict | None = None) -> Response:
        headers = {"Accept": "application/json", "User-Agent": "ledgerlens-demo-smoke"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if method != "GET":
            # Django checks Origin against CSRF_TRUSTED_ORIGINS over https.
            headers["Origin"] = self.origin
            headers["Referer"] = f"{self.origin}/"
            token = self.cookie(CSRF_COOKIE)
            if token:
                headers["X-CSRFToken"] = token
        request = urllib.request.Request(
            self.origin + path, data=data, headers=headers, method=method
        )
        try:
            with self.opener.open(request, timeout=TIMEOUT_SECONDS) as answer:
                return Response(answer.status, _lower(answer.headers), answer.read())
        except urllib.error.HTTPError as error:
            return Response(error.code, _lower(error.headers), error.read())
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise CheckFailed(
                f"{method} {path} failed: {type(reason).__name__}"
            ) from error


def _lower(headers) -> dict[str, str]:
    return {name.lower(): value for name, value in headers.items()}


def expect_status(response: Response, expected: int, what: str) -> None:
    if response.status != expected:
        location = response.headers.get("location", "")
        hint = f" → {location}" if location and 300 <= response.status < 400 else ""
        raise CheckFailed(f"{what}: HTTP {response.status}{hint}, expected {expected}")


@dataclass
class Smoke:
    client: Client
    email: str
    password: str
    organization: str
    expect_version: str | None
    expect_public_demo: bool
    organization_id: str | None = None

    def web_health(self) -> str:
        response = self.client.request("GET", "/healthz")
        expect_status(response, 200, "/healthz")
        return "web answers"

    def api_live(self) -> str:
        response = self.client.request("GET", "/api/v1/health/live")
        expect_status(response, 200, "liveness")
        body = response.json()
        if body.get("status") != "ok":
            raise CheckFailed("liveness status is not ok")
        version = str(body.get("version", ""))
        if self.expect_version and version != self.expect_version:
            raise CheckFailed(f"version {version!r}, expected {self.expect_version!r}")
        if body.get("public_demo") is not self.expect_public_demo:
            mode = (
                "public demo"
                if self.expect_public_demo
                else "staging (not a public demo)"
            )
            raise CheckFailed(f"the API does not run as {mode}")
        return f"version {version}"

    def api_ready(self) -> str:
        response = self.client.request("GET", "/api/v1/health/ready")
        body = response.json()
        failing = sorted(
            name for name, state in body.get("checks", {}).items() if state != "ok"
        )
        if response.status != 200 or failing:
            raise CheckFailed(f"not ready (failing: {', '.join(failing) or 'unknown'})")
        return "database and broker reachable"

    def headers(self) -> str:
        response = self.client.request("GET", "/")
        expect_status(response, 200, "/")
        if b'<div id="root"' not in response.body:
            raise CheckFailed("/ is not the web app")
        problems = []
        if response.headers.get("x-content-type-options", "").lower() != "nosniff":
            problems.append("nosniff")
        if response.headers.get("x-frame-options", "").upper() != "DENY":
            problems.append("X-Frame-Options")
        if self.client.origin.startswith(
            "https://"
        ) and "max-age=" not in response.headers.get("strict-transport-security", ""):
            problems.append("HSTS")
        if problems:
            raise CheckFailed(f"missing headers: {', '.join(problems)}")
        return "app shell with security headers"

    def csrf(self) -> str:
        response = self.client.request("GET", "/api/v1/auth/csrf")
        expect_status(response, 204, "csrf")
        if not self.client.cookie(CSRF_COOKIE):
            raise CheckFailed("no CSRF cookie set")
        return "cookie set"

    def sign_in(self) -> str:
        response = self.client.request(
            "POST",
            "/api/v1/auth/login",
            {"email": self.email, "password": self.password},
        )
        expect_status(response, 200, "sign-in")
        memberships = response.json().get("memberships", [])
        for membership in memberships:
            organization = membership.get("organization") or {}
            if organization.get("slug") == self.organization:
                self.organization_id = str(organization.get("id"))
                return f"{membership.get('role')} of {self.organization}"
        raise CheckFailed(f"the demo account is not a member of {self.organization}")

    def ledger(self) -> str:
        if not self.organization_id:
            raise CheckFailed("skipped: not signed in")
        path = f"/api/v1/orgs/{self.organization_id}/transactions?page_size=1"
        response = self.client.request("GET", path)
        expect_status(response, 200, "transactions")
        count = response.json().get("count")
        if not isinstance(count, int) or count < 1:
            raise CheckFailed("the demo organization has no transactions")
        return f"{count} transactions"

    def sign_out(self) -> str:
        if not self.organization_id:
            raise CheckFailed("skipped: not signed in")
        response = self.client.request("POST", "/api/v1/auth/logout")
        expect_status(response, 204, "sign-out")
        after = self.client.request("GET", "/api/v1/auth/session")
        if after.status not in {401, 403}:
            raise CheckFailed(
                f"session still open after sign-out (HTTP {after.status})"
            )
        return "session closed"

    def checks(self) -> list[tuple[str, Callable[[], str]]]:
        return [
            ("web_health", self.web_health),
            ("api_live", self.api_live),
            ("api_ready", self.api_ready),
            ("headers", self.headers),
            ("csrf", self.csrf),
            ("sign_in", self.sign_in),
            ("ledger", self.ledger),
            ("sign_out", self.sign_out),
        ]


def run(smoke: Smoke, out=None) -> int:
    out = out or sys.stdout
    failed = 0
    for name, check in smoke.checks():
        try:
            detail = check()
        except CheckFailed as error:
            failed += 1
            print(f"FAIL {name}: {error}", file=out)
        else:
            print(f"ok   {name}: {detail}", file=out)
    total = len(smoke.checks())
    print(f"{total - failed}/{total} checks passed", file=out)
    return 1 if failed else 0


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "origin", help="public web origin, e.g. https://demo.example.com"
    )
    parser.add_argument("--expect-version", help="version the API must report")
    parser.add_argument("--email", default="lucia@lumen.example", help="demo account")
    parser.add_argument(
        "--organization", default="lumen-studio", help="demo organization slug"
    )
    parser.add_argument(
        "--staging",
        action="store_true",
        help="the target is plain staging (the API must not report public demo mode)",
    )
    args = parser.parse_args(argv)
    try:
        origin = check_origin(args.origin)
        password = environ.get(PASSWORD_ENV, "")
        if not password:
            raise UsageError(f"set {PASSWORD_ENV} to the demo password")
    except UsageError as error:
        print(f"demo_smoke: {error}", file=sys.stderr)
        return 2
    smoke = Smoke(
        client=Client(origin),
        email=args.email,
        password=password,
        organization=args.organization,
        expect_version=args.expect_version,
        expect_public_demo=not args.staging,
    )
    return run(smoke)


if __name__ == "__main__":
    sys.exit(main())
