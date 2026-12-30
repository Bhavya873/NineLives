"""Downloads the shared play moments from the sharing server (docs/contracts/play-moments.md).

    MOMENTS_TOKEN=... python -m ninelives.pull_moments --url https://<site> [--out FILE]

The token is read from the environment only and is never printed. It is sent over https
(plain http for localhost only) and never follows a redirect. The file is replaced, in one
step, only by a download in which every line is a good moment; an empty or broken download
leaves the old file as it was. The default file, data/play_moments.jsonl, is ignored by git.
"""

import argparse
import http.client
import logging
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from ninelives.play_moments import DEFAULT_MOMENTS_PATH, Moment, parse_moments, read_moments

log = logging.getLogger(__name__)

TOKEN_VARIABLE = "MOMENTS_TOKEN"
MOMENTS_ROUTE = "/api/moments"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
TIMEOUT_S = 60
# Far above the server's limit on stored moments; a longer answer is not a moments file.
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect, so the token only ever goes to the host that was named."""

    def redirect_request(self, *args: object) -> None:
        """None makes urllib report the redirect as an HTTP error."""
        return None


def moments_url(base_url: str) -> str:
    """The download address under `base_url`; exits unless the token is safe to send."""
    parts = urlsplit(base_url)
    local = parts.hostname in LOCAL_HOSTS
    if not parts.hostname or not (parts.scheme == "https" or (parts.scheme == "http" and local)):
        raise SystemExit("--url must be https://<host> (http is allowed for localhost only)")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise SystemExit("--url must not hold a user name, password, query or fragment")
    return base_url.rstrip("/") + MOMENTS_ROUTE


def read_token() -> str:
    """The owner's token from the environment; exits without showing it."""
    token = os.environ.get(TOKEN_VARIABLE, "")
    if not token:
        raise SystemExit(f"set {TOKEN_VARIABLE} to the sharing server's token")
    # http.client would quote a header value it refuses, so it is refused here first.
    if not (token.isascii() and token.isprintable()) or " " in token:
        raise SystemExit(f"{TOKEN_VARIABLE} holds a space or a character a token cannot have")
    return token


def download(url: str, token: str) -> str:
    """The server's answer to the owner's request; exits if it cannot be had whole."""
    handlers: list[urllib.request.BaseHandler] = [NoRedirects()]
    if url.startswith("http:"):
        # Plain http is localhost only: a proxy from the environment would see the token.
        handlers.append(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=TIMEOUT_S) as response:
            announced = response.headers.get("Content-Length")
            body = response.read(MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"the server answered {error.code} to GET {url}") from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise SystemExit(f"cannot download from {url}: {type(error).__name__}") from None
    if len(body) > MAX_DOWNLOAD_BYTES:
        raise SystemExit(f"the download is over {MAX_DOWNLOAD_BYTES} bytes; nothing was saved")
    if announced is not None and len(body) != int(announced):
        raise SystemExit("the download was cut off; nothing was saved")
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        raise SystemExit("the download is not text; nothing was saved") from None


def checked_moments(text: str) -> tuple[Moment, ...]:
    """The download's moments; exits if a line is bad or there is none."""
    try:
        moments = parse_moments(text)
    except ValueError as error:
        raise SystemExit(f"the download is broken, nothing was saved: {error}") from None
    if not moments:
        raise SystemExit("the server has no moments; nothing was saved")
    return moments


def known_ids(path: Path) -> set[str]:
    """The ids already in `path`; none if there is no file or it cannot be read."""
    if not path.exists():
        return set()
    try:
        return {moment.moment_id for moment in read_moments(path).moments}
    except (OSError, ValueError) as error:
        log.warning(f"the old file cannot be read, so every moment counts as new: {error}")
        return set()


def write_atomically(path: Path, text: str) -> None:
    """Puts `text` in `path` in one step: the file is either the old one or the whole new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    temporary = Path(name)
    try:
        with open(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def pull(base_url: str, out: Path) -> str:
    """Downloads the moments into `out`; returns what was saved."""
    url = moments_url(base_url)
    text = download(url, read_token())
    moments = checked_moments(text)
    new = {moment.moment_id for moment in moments} - known_ids(out)
    write_atomically(out, text)
    return f"saved {len(moments)} moments to {out}, {len(new)} of them new"


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Download the shared play moments.")
    parser.add_argument("--url", required=True, help="the site's address, e.g. https://<site>")
    parser.add_argument("--out", type=Path, default=DEFAULT_MOMENTS_PATH)
    args = parser.parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    log.info(pull(args.url, args.out))


if __name__ == "__main__":
    main()
