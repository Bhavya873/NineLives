"""`ninelives.pull_moments` against a local HTTP server. The moments and the token are made
up."""

import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from play_helpers import made_up_jsonl

from ninelives.pull_moments import main

TOKEN = "made-up-test-token"


class Server:
    """A sharing server that answers every GET with one settable reply."""

    def __init__(self) -> None:
        self.status = 200
        self.body = made_up_jsonl(3)
        self.headers: dict[str, str] = {}
        self.requests: list[tuple[str, str | None]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                server.requests.append((self.path, self.headers.get("Authorization")))
                body = server.body.encode()
                self.send_response(server.status)
                headers = {"Content-Length": str(len(body)), **server.headers}
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def server(monkeypatch) -> Iterator[Server]:
    monkeypatch.setenv("MOMENTS_TOKEN", TOKEN)
    # A proxy from the environment must not be used for plain http.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    running = Server()
    yield running
    running.close()


def pull(server: Server, out) -> None:
    main(["--url", server.url, "--out", str(out)])


def test_a_download_is_saved_and_says_how_many_are_new(server, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    out = tmp_path / "data" / "moments.jsonl"

    pull(server, out)
    server.body = made_up_jsonl(5)
    pull(server, out)

    assert out.read_text() == made_up_jsonl(5)
    assert server.requests[0] == ("/api/moments", f"Bearer {TOKEN}")
    assert "3 moments" in caplog.text and "3 of them new" in caplog.text
    assert "5 moments" in caplog.text and "2 of them new" in caplog.text
    assert TOKEN not in caplog.text
    assert list(out.parent.iterdir()) == [out]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"body": ""}, "no moments"),
        ({"body": made_up_jsonl(2) + '{"v":1'}, "line 3"),
        ({"headers": {"Content-Length": "999999"}}, "cannot download|cut off"),
        ({"status": 401}, "answered 401"),
    ],
)
def test_a_bad_download_leaves_the_good_file_alone(server, tmp_path, caplog, changes, message):
    out = tmp_path / "moments.jsonl"
    pull(server, out)
    good = out.read_text()
    for name, value in changes.items():
        setattr(server, name, value)

    with pytest.raises(SystemExit, match=message) as refusal:
        pull(server, out)

    assert out.read_text() == good
    assert TOKEN not in str(refusal.value) + caplog.text
    assert list(tmp_path.iterdir()) == [out]


def test_the_server_cannot_write_control_characters_to_the_terminal(server, tmp_path):
    # A field name holding the escape code that turns terminal text red.
    server.body = '{"\\u001b[31mowned": 1}\n'

    with pytest.raises(SystemExit, match="line 1.*owned") as refusal:
        pull(server, tmp_path / "moments.jsonl")

    assert str(refusal.value).isprintable()


def test_a_redirect_is_refused_and_the_token_goes_nowhere_else(server, tmp_path):
    elsewhere = Server()
    server.status = 302
    server.headers = {"Location": f"{elsewhere.url}/api/moments"}

    with pytest.raises(SystemExit, match="answered 302"):
        pull(server, tmp_path / "moments.jsonl")

    elsewhere.close()
    assert elsewhere.requests == []


@pytest.mark.parametrize(
    "url", ["http://example.com", "ftp://localhost", "https://user:pw@example.com", "example.com"]
)
def test_an_address_that_would_expose_the_token_is_refused(monkeypatch, tmp_path, url):
    monkeypatch.setenv("MOMENTS_TOKEN", TOKEN)

    with pytest.raises(SystemExit, match="--url"):
        main(["--url", url, "--out", str(tmp_path / "m.jsonl")])


@pytest.mark.parametrize("token", ["", "two words", "secret\nheader"])
def test_a_missing_or_unsendable_token_is_refused_without_showing_it(
    server, tmp_path, token, monkeypatch
):
    monkeypatch.setenv("MOMENTS_TOKEN", token)

    with pytest.raises(SystemExit, match="MOMENTS_TOKEN") as refusal:
        pull(server, tmp_path / "m.jsonl")

    assert "secret" not in str(refusal.value)
    assert server.requests == []
