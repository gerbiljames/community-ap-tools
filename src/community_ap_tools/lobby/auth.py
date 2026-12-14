"""Logging in to a lobby with Discord, through the user's browser.

This is OAuth 2.0's authorization code grant as native apps use it (RFC 8252), with PKCE (RFC
7636), done with Authlib. `cap` listens on 127.0.0.1 and opens the lobby's `/auth/tool/authorize`
page. After the user logs in with Discord and allows the login, the lobby sends the browser back to
`http://127.0.0.1:<port>/callback` with a one-time code, which `cap` exchanges at
`/auth/tool/token` for an access token. `cap` sends the token as `Authorization: Bearer`.

The token can only read, and the lobby forgets it once it hasn't been used for 90 days.
"""

from __future__ import annotations

import secrets
import socket
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import httpx
from authlib.common.security import generate_token
from authlib.oauth2.rfc6749 import OAuth2Error
from authlib.oauth2.rfc6749.parameters import (
    parse_authorization_code_response,
    prepare_grant_uri,
    prepare_token_request,
)
from authlib.oauth2.rfc7636 import create_s256_code_challenge

from .. import __version__
from ..config import Credential

LOGIN_TIMEOUT = 300
CLIENT_ID = "cap"

_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;text-align:center}}</style>
</head><body><h1>{title}</h1><p>{body}</p></body></html>"""


class LoginError(Exception):
    pass


def lobby_http(lobby_url: str, transport: httpx.BaseTransport | None = None, **kwargs: Any) -> httpx.Client:
    """An HTTP client for the lobby, as `cap`."""
    return httpx.Client(
        base_url=lobby_url,
        headers={"User-Agent": f"community-ap-tools/{__version__}"},
        transport=transport,
        **kwargs,
    )


def oauth_error(response: httpx.Response) -> str:
    """What an error response of the token or revocation endpoint says (RFC 6749 section 5.2)."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        description = body.get("error_description")
        return description if isinstance(description, str) and description else body["error"]
    return response.text.strip()[:300] or f"it answered {response.status_code}"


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
                # Not from the login this tool started: ignore it and keep waiting for the real one
                self._reply(400, "Login failed", "This login link doesn't match the one the tool opened.")
                return

            if "error" in params:
                if params["error"] == "access_denied":
                    result.error = "The login was cancelled in the browser."
                else:
                    result.error = f"The lobby refused the login: {params.get('error_description') or params['error']}"
                self._reply(400, "Login failed", result.error)
            else:
                try:
                    callback = f"http://127.0.0.1{self.path}"
                    result.code = parse_authorization_code_response(callback, state=state)["code"]
                    self._reply(200, "Logged in", "You can close this tab and go back to the terminal.")
                except OAuth2Error:
                    result.error = "The lobby didn't send a login code."
                    self._reply(400, "Login failed", result.error)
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


class LoginFlow:
    """One browser login. Start it, show `url` to the user, then `wait()` for the result."""

    def __init__(
        self,
        lobby_url: str,
        label: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self.lobby_url = lobby_url
        self.state = generate_token(32)
        # 64 characters: within the 43 to 128 that RFC 7636 allows
        self._verifier = generate_token(64)
        self._transport = transport
        self._result = _Result()
        self._done = threading.Event()
        self._server = _Server(("127.0.0.1", 0), _make_handler(self.state, self._result, self._done))
        self.port = self._server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{self.port}/callback"
        self.url = prepare_grant_uri(
            f"{lobby_url}/auth/tool/authorize",
            CLIENT_ID,
            "code",
            redirect_uri=self.redirect_uri,
            state=self.state,
            code_challenge=create_s256_code_challenge(self._verifier),
            code_challenge_method="S256",
            # Not part of OAuth: how the lobby lists the login
            label=label or default_label(),
        )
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
        """The token for the code the browser brought back, and who it logs in as."""
        body = prepare_token_request(
            "authorization_code",
            code=code,
            redirect_uri=self.redirect_uri,
            code_verifier=self._verifier,
            client_id=CLIENT_ID,
        )
        try:
            with lobby_http(self.lobby_url, self._transport, timeout=30) as http:
                response = http.post(
                    "/auth/tool/token",
                    content=body,
                    headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                )
                if response.status_code != 200:
                    raise LoginError(f"The lobby refused the login: {oauth_error(response)}")
                token = _access_token(response)
                me = http.get("/auth/tool/me", headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            raise LoginError(f"Couldn't reach the lobby to finish the login: {e}") from e

        username = None
        if me.status_code == 200:
            try:
                username = me.json().get("username")
            except (ValueError, AttributeError):
                pass
        return Credential(token=token, username=username if isinstance(username, str) and username else "?")


def _access_token(response: httpx.Response) -> str:
    """The bearer token of a successful token response (RFC 6749 section 5.1)."""
    try:
        body = response.json()
        token, token_type = body["access_token"], body["token_type"]
    except (ValueError, KeyError, TypeError):
        raise LoginError("The lobby's answer to the login wasn't understood.") from None
    if not isinstance(token, str) or not token or not isinstance(token_type, str) or token_type.lower() != "bearer":
        raise LoginError("The lobby's answer to the login wasn't understood.")
    return token
