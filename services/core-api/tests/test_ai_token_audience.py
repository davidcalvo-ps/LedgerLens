"""The internal AI token goes to the AI API at `AI_API_URL` and nowhere else.

Real HTTP servers on loopback: the "AI API" answers a redirect to a second
server that records what it receives. urllib's default redirect handler
copies every header to the new host, `Authorization` included; core-api's
client must not follow the redirect at all.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from modules.ai import client

TOKEN = "audience-test-token-" + "z" * 32


class Recorder(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802
        self.record()

    def do_GET(self) -> None:  # noqa: N802
        self.record()

    def record(self) -> None:
        Recorder.seen.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"suggestions": []}')

    def log_message(self, *_args) -> None:
        pass


def redirecting_to(target: str, status: int):
    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.send_response(status)
            self.send_header("Location", target + self.path)
            self.end_headers()

        def log_message(self, *_args) -> None:
            pass

    return Redirect


@pytest.fixture
def serve():
    servers = []

    def start(handler) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_not_followed_and_the_token_stays_put(settings, serve, status) -> None:
    Recorder.seen = []
    collector = serve(Recorder)
    settings.AI_API_URL = serve(redirecting_to(collector, status))
    settings.AI_API_INTERNAL_TOKEN = TOKEN

    with pytest.raises(client.AiCallFailed) as refused:
        client.http_transport({"organization_id": "org-1"}, "org-1")

    assert refused.value.code == "model_unavailable"
    assert Recorder.seen == []


def test_the_ai_api_itself_receives_the_token(settings, serve) -> None:
    Recorder.seen = []
    settings.AI_API_URL = serve(Recorder) + "/"
    settings.AI_API_INTERNAL_TOKEN = TOKEN

    assert client.http_transport({"organization_id": "org-1"}, "org-1") == {"suggestions": []}
    assert [h["authorization"] for h in Recorder.seen] == [f"Bearer {TOKEN}"]
    assert Recorder.seen[0]["x-ledgerlens-organization"] == "org-1"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "ai-api:8100",
        "file:///etc/passwd",
        "ftp://ai.internal/",
        "http://",
        "http://user:pw@ai.internal:8100",
        "http://ai.internal:8100?next=http://elsewhere",
        "http://ai.internal:8100#frag",
    ],
)
def test_only_plain_http_urls_with_a_host_get_the_token(settings, url) -> None:
    settings.AI_API_URL = url
    settings.AI_API_INTERNAL_TOKEN = TOKEN

    with pytest.raises(client.AiCallFailed) as refused:
        client.http_transport({}, "org-1")

    assert refused.value.code == "not_configured"


@pytest.mark.parametrize("url", ["http://ai-api:8100", "https://ai.internal/", "http://[::1]:81"])
def test_accepted_urls(settings, url) -> None:
    settings.AI_API_URL = url

    assert client.ai_api_base_url() == url.rstrip("/")
