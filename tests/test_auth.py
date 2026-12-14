import base64
import hashlib
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest

from community_ap_tools.lobby.auth import LoginError, LoginFlow, default_label


def code_challenge(verifier: str) -> str:
    """PKCE's S256 challenge, worked out here rather than with the library the code uses."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

LOBBY = "https://lobby.example.com"


class FakeLobby:
    """The lobby's token endpoint, as the real one: gives an access token for `code` if the client,
    redirect URI and PKCE verifier match the login's. And `/auth/tool/me`."""

    def __init__(self, code: str = "the-code", token: str = "aplobby_token", username: str = "some user"):
        self.code = code
        self.token = token
        self.username = username
        self.login: dict[str, str] = {}
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/auth/tool/me":
            assert request.headers["authorization"] == f"Bearer {self.token}"
            return httpx.Response(200, json={"username": self.username})

        assert (request.method, str(request.url)) == ("POST", f"{LOBBY}/auth/tool/token")
        assert request.headers["content-type"] == "application/x-www-form-urlencoded"
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        assert form["grant_type"] == "authorization_code"

        def invalid_grant(description: str) -> httpx.Response:
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": description})

        if form["code"] != self.code:
            return invalid_grant("This login has expired or was already used: log in again")
        if form["client_id"] != self.login["client_id"] or form["redirect_uri"] != self.login["redirect_uri"]:
            return invalid_grant("This code was given to another client")
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.login["code_challenge"]:
            return invalid_grant("The code_verifier doesn't match the code_challenge")
        return httpx.Response(200, json={"access_token": self.token, "token_type": "Bearer"})

    def flow(self, label: str | None = None) -> LoginFlow:
        flow = LoginFlow(LOBBY, label=label, transport=httpx.MockTransport(self.handle))
        self.login = {k: v[0] for k, v in parse_qs(urlparse(flow.url).query).items()}
        return flow

    def token_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == "/auth/tool/token"]


def _callback(flow: LoginFlow, **params: str) -> int:
    url = f"http://127.0.0.1:{flow.port}/callback?{urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def test_login_url_is_an_oauth_authorization_request():
    lobby = FakeLobby()
    flow = lobby.flow(label="cap on test")
    url = urlparse(flow.url)
    assert (url.scheme, url.netloc, url.path) == ("https", "lobby.example.com", "/auth/tool/authorize")
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert query == {
        "response_type": "code",
        "client_id": "cap",
        "redirect_uri": f"http://127.0.0.1:{flow.port}/callback",
        "state": flow.state,
        "code_challenge": code_challenge(flow._verifier),
        "code_challenge_method": "S256",
        "label": "cap on test",
    }
    # base64url of a SHA-256, without padding
    assert len(query["code_challenge"]) == 43
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    flow.wait(5)


def test_the_verifier_never_goes_to_the_browser():
    flow = FakeLobby().flow()
    assert flow._verifier not in flow.url
    assert 43 <= len(flow._verifier) <= 128


def test_default_label_names_the_computer():
    label = default_label()
    assert label.startswith("cap on ")
    assert socket.gethostname()[:20] in label
    assert len(label) <= 64


def test_login_exchanges_the_code_for_a_token():
    lobby = FakeLobby()
    flow = lobby.flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state=flow.state, code="the-code") == 200
    credential = flow.wait(5)
    assert credential.token == "aplobby_token"
    assert credential.username == "some user"
    [request] = lobby.token_requests()
    form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
    assert form == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "redirect_uri": flow.redirect_uri,
        "client_id": "cap",
        "code_verifier": flow._verifier,
    }


def test_login_ignores_wrong_state_and_keeps_waiting():
    lobby = FakeLobby()
    flow = lobby.flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state="not-the-state", code="attacker") == 400
    assert _callback(flow, state=flow.state, code="the-code") == 200
    assert flow.wait(5).token == "aplobby_token"
    # The code with the wrong state was never sent to the lobby
    codes = [parse_qs(r.content.decode())["code"][0] for r in lobby.token_requests()]
    assert codes == ["the-code"]


def test_login_without_code_fails():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state=flow.state) == 400
    with pytest.raises(LoginError, match="code"):
        flow.wait(5)


def test_refused_exchange_gives_the_lobbys_reason():
    flow = FakeLobby(code="another-code").flow()
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    with pytest.raises(LoginError, match="already used"):
        flow.wait(5)


def test_a_login_another_program_started_is_refused():
    lobby = FakeLobby()
    flow = lobby.flow()
    lobby.login["code_challenge"] = code_challenge("x" * 64)  # the code is for someone else's login
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    with pytest.raises(LoginError, match="code_verifier doesn't match"):
        flow.wait(5)


def test_cancelling_in_the_browser_ends_the_login():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state=flow.state, error="access_denied", error_description="The login was denied") == 400
    with pytest.raises(LoginError, match="cancelled in the browser"):
        flow.wait(5)


def test_an_error_from_the_lobby_is_shown():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, error="invalid_request", error_description="Invalid label")
    with pytest.raises(LoginError, match="Invalid label"):
        flow.wait(5)


def test_an_error_with_the_wrong_state_is_ignored():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state="not-the-state", error="access_denied") == 400
    assert _callback(flow, state=flow.state, code="the-code") == 200
    assert flow.wait(5).token == "aplobby_token"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"token_type": "Bearer"}),
        httpx.Response(200, json={"access_token": 42, "token_type": "Bearer"}),
        httpx.Response(200, json={"access_token": "aplobby_token", "token_type": "mac"}),
        httpx.Response(200, json=["access_token"]),
    ],
)
def test_a_strange_answer_is_an_error_not_a_crash(response):
    flow = LoginFlow(LOBBY, transport=httpx.MockTransport(lambda request: response))
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    with pytest.raises(LoginError, match="wasn't understood"):
        flow.wait(5)


def test_an_unreachable_lobby_is_reported():
    def unreachable(request):
        raise httpx.ConnectError("refused")

    flow = LoginFlow(LOBBY, transport=httpx.MockTransport(unreachable))
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    with pytest.raises(LoginError, match="Couldn't reach the lobby"):
        flow.wait(5)


def test_login_times_out():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: False)
    with pytest.raises(LoginError, match="Timed out"):
        flow.wait(0.3)


def test_browser_that_fails_to_open_is_reported():
    flow = FakeLobby().flow()

    def broken(_url):
        raise RuntimeError("no display")

    assert flow.start(open_browser=broken) is False
    threading.Thread(target=_callback, args=(flow,), kwargs={"state": flow.state, "code": "the-code"}).start()
    assert flow.wait(5).token == "aplobby_token"


def test_an_idle_connection_doesnt_block_the_login():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    idle = socket.create_connection(("127.0.0.1", flow.port))  # connects, then sends nothing
    try:
        assert _callback(flow, state=flow.state, code="the-code") == 200
        started = time.monotonic()
        assert flow.wait(5).token == "aplobby_token"
        assert time.monotonic() - started < 2
    finally:
        idle.close()


def test_an_idle_connection_doesnt_stop_the_timeout():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    idle = socket.create_connection(("127.0.0.1", flow.port))
    try:
        started = time.monotonic()
        with pytest.raises(LoginError, match="Timed out"):
            flow.wait(0.5)
        assert time.monotonic() - started < 3
    finally:
        idle.close()


def test_a_non_ascii_state_is_refused_not_a_crash():
    flow = FakeLobby().flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state="é" * 10, code="the-code") == 400
    assert _callback(flow, state=flow.state, code="the-code") == 200
    flow.wait(5)
