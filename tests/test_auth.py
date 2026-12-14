import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from community_ap_tools.lobby.auth import LoginError, LoginFlow


def _callback(flow: LoginFlow, **params: str) -> int:
    url = f"http://127.0.0.1:{flow.port}/callback?{urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def test_login_url_points_at_lobby():
    flow = LoginFlow("https://lobby.example.com")
    url = urlparse(flow.url)
    assert (url.scheme, url.netloc, url.path) == ("https", "lobby.example.com", "/auth/cli")
    assert parse_qs(url.query) == {"port": [str(flow.port)], "state": [flow.state]}
    flow.start(open_browser=lambda _: True)
    _callback(flow, state=flow.state, token="t")
    flow.wait(5)


def test_login_returns_token():
    flow = LoginFlow("https://lobby.example.com")
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state=flow.state, token="secret+token/=", username="some user") == 200
    credential = flow.wait(5)
    assert credential.token == "secret+token/="
    assert credential.username == "some user"


def test_login_ignores_wrong_state_and_keeps_waiting():
    flow = LoginFlow("https://lobby.example.com")
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state="not-the-state", token="attacker") == 400
    assert _callback(flow, state=flow.state, token="real") == 200
    assert flow.wait(5).token == "real"


def test_login_without_token_fails():
    flow = LoginFlow("https://lobby.example.com")
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state=flow.state) == 400
    with pytest.raises(LoginError, match="token"):
        flow.wait(5)


def test_login_times_out():
    flow = LoginFlow("https://lobby.example.com")
    flow.start(open_browser=lambda _: False)
    with pytest.raises(LoginError, match="Timed out"):
        flow.wait(0.3)


def test_browser_that_fails_to_open_is_reported():
    flow = LoginFlow("https://lobby.example.com")

    def broken(_url):
        raise RuntimeError("no display")

    assert flow.start(open_browser=broken) is False
    threading.Thread(target=_callback, args=(flow,), kwargs={"state": flow.state, "token": "t"}).start()
    assert flow.wait(5).token == "t"


def test_an_idle_connection_doesnt_block_the_login():
    import socket
    import time

    flow = LoginFlow("https://lobby.example.com")
    flow.start(open_browser=lambda _: True)
    idle = socket.create_connection(("127.0.0.1", flow.port))  # connects, then sends nothing
    try:
        assert _callback(flow, state=flow.state, token="t") == 200
        started = time.monotonic()
        assert flow.wait(5).token == "t"
        assert time.monotonic() - started < 2
    finally:
        idle.close()


def test_an_idle_connection_doesnt_stop_the_timeout():
    import socket
    import time

    flow = LoginFlow("https://lobby.example.com")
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
    flow = LoginFlow("https://lobby.example.com")
    flow.start(open_browser=lambda _: True)
    assert _callback(flow, state="é" * 10, token="t") == 400
    assert _callback(flow, state=flow.state, token="t") == 200
    flow.wait(5)
