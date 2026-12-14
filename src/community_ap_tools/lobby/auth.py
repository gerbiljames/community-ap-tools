"""Logging in to a lobby with Discord, through the user's browser.

This is OAuth's flow for native apps (RFC 8252) with PKCE (RFC 7636). The CLI listens on
127.0.0.1, makes a random verifier, and opens the lobby's `/auth/tool` page with the verifier's
SHA-256 as `code_challenge`. After the user logs in with Discord and confirms, the lobby sends the
browser back to `http://127.0.0.1:<port>/callback` with a one-time code. The CLI exchanges the
code and the verifier at `/auth/tool/token` for a token, which it sends as `Authorization: Bearer`.

The token can only read, and the lobby forgets it once it hasn't been used for 90 days.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import socket
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .. import __version__
from ..config import Credential

LOGIN_TIMEOUT = 300

_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;text-align:center}}</style>
</head><body><h1>{title}</h1><p>{body}</p></body></html>"""


class LoginError(Exception):
    pass


@dataclass
class _Result:
    code: str | None = None
    error: str | None = None


def _make_handler(state: str, result: _Result, done: threading.Event) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # A connection that sends nothing (a browser's spare connection, or anything else on this
        # machine) is dropped rather than kept open
        timeout = 10

        def do_GET(self) -> None:
            url = urlparse(self.path)
            if url.path != "/callback":
                self._reply(404, "Not found", "This page isn't part of the login.")
                return

            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            if not secrets.compare_digest(params.get("state", "").encode(), state.encode()):
                # Not from the login this CLI started: ignore it and keep waiting for the real one
                self._reply(400, "Login failed", "This login link doesn't match the one the tool opened.")
                return

            code = params.get("code")
            if not code:
                result.error = "The lobby didn't send a login code."
                self._reply(400, "Login failed", result.error)
            else:
                result.code = code
                self._reply(200, "Logged in", "You can close this tab and go back to the terminal.")
            done.set()

        def _reply(self, status: int, title: str, body: str) -> None:
            content = _PAGE.format(title=title, body=body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    # Each connection on its own thread, so one that stalls can't hold up the real callback, and
    # closing the server doesn't wait for it
    daemon_threads = True
    block_on_close = False


def default_label() -> str:
    """How the lobby lists this login, so that the user can tell which computer it's on."""
    host = socket.gethostname().strip() or "this computer"
    return f"cap on {host}"[:64]


def code_challenge(verifier: str) -> str:
    """PKCE's S256 challenge for a verifier."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class LoginFlow:
    """One browser login. Start it, show `url` to the user, then `wait()` for the result."""

    def __init__(
        self,
        lobby_url: str,
        label: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self.lobby_url = lobby_url
        self.state = secrets.token_urlsafe(32)
        # 64 characters: within the 43 to 128 that RFC 7636 allows
        self._verifier = secrets.token_urlsafe(48)
        self._transport = transport
        self._result = _Result()
        self._done = threading.Event()
        self._server = _Server(("127.0.0.1", 0), _make_handler(self.state, self._result, self._done))
        self.port = self._server.server_address[1]
        query = {
            "port": self.port,
            "state": self.state,
            "code_challenge": code_challenge(self._verifier),
            "label": label or default_label(),
        }
        self.url = f"{lobby_url}/auth/tool?{urlencode(query)}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self, open_browser: Callable[[str], object] = webbrowser.open) -> bool:
        """Starts listening and opens the browser. False if no browser could be opened."""
        self._thread.start()
        try:
            return bool(open_browser(self.url))
        except Exception:
            return False

    def wait(self, timeout: float = LOGIN_TIMEOUT) -> Credential:
        try:
            deadline = time.monotonic() + timeout
            # Short waits, so that Ctrl-C works while waiting
            while not self._done.wait(0.2):
                if time.monotonic() > deadline:
                    raise LoginError("Timed out waiting for the login to finish in the browser.")
        finally:
            self._server.shutdown()
            self._server.server_close()

        if self._result.error or not self._result.code:
            raise LoginError(self._result.error or "The login didn't finish.")
        return self._exchange(self._result.code)

    def _exchange(self, code: str) -> Credential:
        """The token for the code the browser brought back."""
        try:
            with httpx.Client(
                headers={"User-Agent": f"community-ap-tools/{__version__}"},
                timeout=30,
                transport=self._transport,
            ) as http:
                response = http.post(
                    f"{self.lobby_url}/auth/tool/token",
                    json={"code": code, "code_verifier": self._verifier},
                )
        except httpx.HTTPError as e:
            raise LoginError(f"Couldn't reach the lobby to finish the login: {e}") from e

        if response.status_code != 200:
            detail = response.text.strip()[:300] or f"it answered {response.status_code}"
            raise LoginError(f"The lobby refused the login: {detail}")
        try:
            body = response.json()
            token = body["token"]
        except (ValueError, KeyError, TypeError):
            raise LoginError("The lobby's answer to the login wasn't understood.") from None
        if not isinstance(token, str) or not token:
            raise LoginError("The lobby's answer to the login wasn't understood.")
        username = body.get("username")
        return Credential(token=token, username=username if isinstance(username, str) and username else "?")
