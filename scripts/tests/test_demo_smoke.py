"""Tests for scripts/demo_smoke.py against a fake deployment on loopback.

Run from the repository root: python3 -B -m unittest discover -s scripts/tests
"""

import importlib.util
import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "demo_smoke.py"
spec = importlib.util.spec_from_file_location("demo_smoke", SCRIPT)
demo_smoke = importlib.util.module_from_spec(spec)
sys.modules["demo_smoke"] = demo_smoke  # dataclasses look the module up
spec.loader.exec_module(demo_smoke)

PASSWORD = "public-demo-password-2026"
ORG_ID = "6f1c2a8e-0000-4000-8000-000000000001"


class FakeDeployment:
    """Just enough of web + core-api to walk the smoke path."""

    def __init__(self) -> None:
        self.version = "1.0.0-rc.1"
        self.public_demo = True
        self.ready = True
        self.headers = True
        self.transactions = 42
        self.redirect_login = False
        self.seen_passwords: list[str] = []
        self.sessions: set[str] = set()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # quiet
                pass

            def send(
                self, status, body=b"", content_type="application/json", extra=None
            ):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                for name, value in (extra or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def session(self) -> str | None:
                for part in self.headers.get("Cookie", "").split(";"):
                    name, _, value = part.strip().partition("=")
                    if name == "ledgerlens_session":
                        return value
                return None

            def csrf_ok(self) -> bool:
                cookie = "ledgerlens_csrftoken=" in self.headers.get("Cookie", "")
                return (
                    cookie
                    and bool(self.headers.get("X-CSRFToken"))
                    and bool(self.headers.get("Origin"))
                )

            def do_GET(self) -> None:
                path = self.path.split("?")[0]
                if path == "/healthz":
                    self.send(200, b"ok\n", "text/plain")
                elif path == "/":
                    extra = (
                        {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}
                        if fake.headers
                        else {}
                    )
                    self.send(200, b'<div id="root"></div>', "text/html", extra)
                elif path == "/api/v1/health/live":
                    body = {
                        "status": "ok",
                        "version": fake.version,
                        "public_demo": fake.public_demo,
                    }
                    self.send(200, json.dumps(body).encode())
                elif path == "/api/v1/health/ready":
                    state = "ok" if fake.ready else "failing"
                    status = 200 if fake.ready else 503
                    body = {"checks": {"database": "ok", "redis": state}}
                    self.send(status, json.dumps(body).encode())
                elif path == "/api/v1/auth/csrf":
                    self.send(
                        204, extra={"Set-Cookie": "ledgerlens_csrftoken=t0k; Path=/"}
                    )
                elif path == "/api/v1/auth/session":
                    self.send(200 if self.session() in fake.sessions else 401, b"{}")
                elif path == f"/api/v1/orgs/{ORG_ID}/transactions":
                    if self.session() not in fake.sessions:
                        self.send(401, b"{}")
                    else:
                        self.send(
                            200, json.dumps({"count": fake.transactions}).encode()
                        )
                else:
                    self.send(404, b"{}")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not self.csrf_ok():
                    self.send(403, b"{}")
                elif self.path == "/api/v1/auth/login":
                    if fake.redirect_login:
                        self.send(302, extra={"Location": "https://elsewhere.example/"})
                        return
                    fake.seen_passwords.append(payload.get("password", ""))
                    if payload.get("password") != PASSWORD:
                        self.send(400, b'{"detail": "Invalid email or password."}')
                        return
                    fake.sessions.add("s1")
                    body = {
                        "memberships": [
                            {
                                "role": "owner",
                                "organization": {"id": ORG_ID, "slug": "lumen-studio"},
                            }
                        ]
                    }
                    self.send(
                        200,
                        json.dumps(body).encode(),
                        extra={"Set-Cookie": "ledgerlens_session=s1; Path=/"},
                    )
                elif self.path == "/api/v1/auth/logout":
                    fake.sessions.discard(self.session())
                    self.send(204)
                else:
                    self.send(404, b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class DemoSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeDeployment()
        self.addCleanup(self.fake.close)

    def smoke(self, *extra: str, password: str = PASSWORD) -> tuple[int, str]:
        out = io.StringIO()
        smoke_args = [self.fake.origin, *extra]
        env = {demo_smoke.PASSWORD_ENV: password}
        original = sys.stdout
        sys.stdout = out
        try:
            code = demo_smoke.main(smoke_args, env)
        finally:
            sys.stdout = original
        return code, out.getvalue()

    def test_healthy_demo_passes_every_check(self) -> None:
        code, output = self.smoke("--expect-version", "1.0.0-rc.1")
        self.assertEqual(code, 0, output)
        self.assertIn("8/8 checks passed", output)
        self.assertIn("ok   ledger: 42 transactions", output)
        self.assertEqual(self.fake.sessions, set())  # signed out again
        self.assertNotIn(PASSWORD, output)

    def test_wrong_version_fails(self) -> None:
        code, output = self.smoke("--expect-version", "0" * 40)
        self.assertEqual(code, 1)
        self.assertIn("FAIL api_live: version '1.0.0-rc.1'", output)

    def test_staging_mode_refuses_a_public_demo_and_back(self) -> None:
        code, output = self.smoke("--staging")
        self.assertEqual(code, 1)
        self.assertIn("does not run as staging", output)
        self.fake.public_demo = False
        code, output = self.smoke()
        self.assertEqual(code, 1)
        self.assertIn("does not run as public demo", output)

    def test_unready_backend_and_missing_headers_fail(self) -> None:
        self.fake.ready = False
        self.fake.headers = False
        code, output = self.smoke()
        self.assertEqual(code, 1)
        self.assertIn("FAIL api_ready: not ready (failing: redis)", output)
        self.assertIn("FAIL headers: missing headers: nosniff, X-Frame-Options", output)

    def test_wrong_password_fails_without_printing_it(self) -> None:
        code, output = self.smoke(password="not-the-demo-password")
        self.assertEqual(code, 1)
        self.assertIn("FAIL sign_in: sign-in: HTTP 400", output)
        self.assertIn("FAIL ledger: skipped", output)
        self.assertNotIn("not-the-demo-password", output)

    def test_empty_ledger_fails(self) -> None:
        self.fake.transactions = 0
        code, output = self.smoke()
        self.assertEqual(code, 1)
        self.assertIn("FAIL ledger: the demo organization has no transactions", output)

    def test_redirects_are_reported_not_followed(self) -> None:
        self.fake.redirect_login = True
        code, output = self.smoke()
        self.assertEqual(code, 1)
        self.assertIn("HTTP 302 → https://elsewhere.example/", output)

    def test_unreachable_origin_fails(self) -> None:
        self.fake.close()
        code, output = self.smoke()
        self.assertEqual(code, 1)
        self.assertIn("0/8 checks passed", output)


class UsageTest(unittest.TestCase):
    def run_main(self, argv, env) -> tuple[int, str]:
        err = io.StringIO()
        with redirect_stderr(err):
            code = demo_smoke.main(argv, env)
        return code, err.getvalue()

    def test_remote_http_and_odd_origins_are_refused(self) -> None:
        env = {demo_smoke.PASSWORD_ENV: PASSWORD}
        for origin in (
            "http://demo.example.com",
            "ftp://demo.example.com",
            "https://user:pw@demo.example.com",
            "https://demo.example.com/app",
            "https://demo.example.com/?x=1",
        ):
            code, err = self.run_main([origin], env)
            self.assertEqual(code, 2, origin)
            self.assertIn("demo_smoke:", err)

    def test_password_is_required(self) -> None:
        code, err = self.run_main(["https://demo.example.com"], {})
        self.assertEqual(code, 2)
        self.assertIn(demo_smoke.PASSWORD_ENV, err)

    def test_https_and_loopback_origins_are_normalized(self) -> None:
        self.assertEqual(
            demo_smoke.check_origin("https://demo.example.com/"),
            "https://demo.example.com",
        )
        self.assertEqual(
            demo_smoke.check_origin("http://localhost:8467"), "http://localhost:8467"
        )


if __name__ == "__main__":
    unittest.main()
