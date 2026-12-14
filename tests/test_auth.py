import base64
import hashlib
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest

from community_ap_tools.lobby.auth import LoginError, LoginFlow, code_challenge, default_label

LOBBY = "https://lobby.example.com"


class FakeLobby:
    """The lobby's `/auth/tool/token`: gives a token for `code` if the verifier matches the challenge
    of the login, as the real one does."""

    def __init__(self, code: str = "the-code", token: str = "aplobby_token", username: str = "some user"):
        self.code = code
        self.token = token
        self.username = username
        self.challenge: str | None = None
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.method == "POST"
        assert str(request.url) == f"{LOBBY}/auth/tool/token"
        body = json.loads(request.content)
        if body["code"] != self.code:
            return httpx.Response(400, text="This login has expired or was already used: log in again")
        digest = hashlib.sha256(body["code_verifier"].encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenge:
            return httpx.Response(400, text="This login was started by another program")
        return httpx.Response(200, json={"token": self.token, "username": self.username})

    def flow(self, label: str | None = None) -> LoginFlow:
        flow = LoginFlow(LOBBY, label=label, transport=httpx.MockTransport(self.handle))
        self.challenge = parse_qs(urlparse(flow.url).query)["code_challenge"][0]
        return flow


def _callback(flow: LoginFlow, **params: str) -> int:
    url = f"http://127.0.0.1:{flow.port}/callback?{urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def test_login_url_points_at_lobby():
    lobby = FakeLobby()
    flow = lobby.flow(label="cap on test")
    url = urlparse(flow.url)
    assert (url.scheme, url.netloc, url.path) == ("https", "lobby.example.com", "/auth/tool")
    query = parse_qs(url.query)
    assert query["port"] == [str(flow.port)]
    assert query["state"] == [flow.state]
    assert query["label"] == ["cap on test"]
    # base64url of a SHA-256, without padding
    assert len(query["code_challenge"][0]) == 43
    assert set(query) == {"port", "state", "code_challenge", "label"}
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    flow.wait(5)


def test_the_verifier_never_goes_to_the_browser():
    flow = FakeLobby().flow()
    assert flow._verifier not in flow.url
    assert 43 <= len(flow._verifier) <= 128


def test_code_challenge_is_rfc_7636s():
    # The example of RFC 7636's appendix B
    assert code_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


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
    assert len(lobby.requests) == 1


def test_login_ignores_wrong_state_and_keeps_waiting():
    lobby = FakeLobby()
    flow = lobby.flow()
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state="not-the-state", code="attacker") == 400
    assert _callback(flow, state=flow.state, code="the-code") == 200
    assert flow.wait(5).token == "aplobby_token"
    # The code with the wrong state was never sent to the lobby
    assert [json.loads(r.content)["code"] for r in lobby.requests] == ["the-code"]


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
    lobby.challenge = code_challenge("x" * 64)  # the code is for someone else's login
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, code="the-code")
    with pytest.raises(LoginError, match="another program"):
        flow.wait(5)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"username": "no token"}),
        httpx.Response(200, json={"token": 42}),
        httpx.Response(200, json=["token"]),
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
