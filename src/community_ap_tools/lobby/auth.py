"""Logging in to a lobby with Discord, through the user's browser.

The CLI listens on 127.0.0.1 and opens the lobby's `/auth/cli` page. After the user logs in with
Discord and confirms, the lobby sends the browser back to `http://127.0.0.1:<port>/callback` with
a token, which the CLI then sends as its `session` cookie.
"""

from __future__ import annotations

import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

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
    credential: Credential | None = None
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

            token = params.get("token")
            if not token:
                result.error = "The lobby didn't send a token."
                self._reply(400, "Login failed", result.error)
            else:
                result.credential = Credential(token=token, username=params.get("username") or "?")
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


class LoginFlow:
    """One browser login. Start it, show `url` to the user, then `wait()` for the result."""

    def __init__(self, lobby_url: str):
        self.state = secrets.token_urlsafe(32)
        self._result = _Result()
        self._done = threading.Event()
        self._server = _Server(("127.0.0.1", 0), _make_handler(self.state, self._result, self._done))
        self.port = self._server.server_address[1]
        self.url = f"{lobby_url}/auth/cli?{urlencode({'port': self.port, 'state': self.state})}"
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

        if self._result.error or not self._result.credential:
            raise LoginError(self._result.error or "The login didn't finish.")
        return self._result.credential
