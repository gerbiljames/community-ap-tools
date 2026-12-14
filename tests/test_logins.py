"""`cap logout`, and a new login replacing an old one: both log the old token out on the lobby."""

import httpx
import pytest
import respx
from click.testing import CliRunner

from community_ap_tools.cli import app
from community_ap_tools.config import Config, Credential, Credentials
from community_ap_tools.generate import wizard

LOBBY = "https://lobby.example.com"


@pytest.fixture
def logged_in(tmp_path, monkeypatch):
    monkeypatch.setenv("CAP_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CAP_DATA_DIR", str(tmp_path / "data"))
    config = Config.load()
    config.lobby_url = LOBBY
    config.save()
    Credentials().set(LOBBY, Credential(token="aplobby_old", username="Kestrel"))


@respx.mock
def test_logout_revokes_on_the_lobby(logged_in):
    route = respx.post(f"{LOBBY}/auth/tool/revoke").mock(return_value=httpx.Response(200))
    result = CliRunner().invoke(app, ["logout"])
    assert result.exit_code == 0, result.output
    assert "token=aplobby_old" in route.calls.last.request.content.decode()
    assert "Logged out" in result.output
    assert Credentials().get(LOBBY) is None


@respx.mock
def test_logout_of_an_expired_login_is_quiet(logged_in):
    # The lobby answers 200 for a token that doesn't work any more, see RFC 7009 section 2.2
    respx.post(f"{LOBBY}/auth/tool/revoke").mock(return_value=httpx.Response(200))
    result = CliRunner().invoke(app, ["logout"])
    assert result.exit_code == 0, result.output
    assert "Couldn't" not in result.output
    assert Credentials().get(LOBBY) is None


@respx.mock
def test_logout_forgets_the_login_even_when_the_lobby_is_unreachable(logged_in):
    respx.post(f"{LOBBY}/auth/tool/revoke").mock(side_effect=httpx.ConnectError("refused"))
    result = CliRunner().invoke(app, ["logout"])
    assert result.exit_code == 0, result.output
    assert "Couldn't log out on the lobby" in result.output
    assert "/auth/tokens" in result.output
    assert Credentials().get(LOBBY) is None


def test_logout_when_not_logged_in(tmp_path, monkeypatch):
    monkeypatch.setenv("CAP_CONFIG_DIR", str(tmp_path / "config"))
    result = CliRunner().invoke(app, ["logout"])
    assert result.exit_code == 0, result.output
    assert "Wasn't logged in" in result.output


class _FakeFlow:
    def __init__(self, lobby_url, *args, **kwargs):
        self.url = f"{lobby_url}/auth/tool/authorize?fake"

    def start(self, open_browser=None):
        return True

    def wait(self, timeout=None):
        return Credential(token="aplobby_new", username="Kestrel")


@respx.mock
def test_a_new_login_logs_the_old_one_out(logged_in, monkeypatch):
    monkeypatch.setattr(wizard, "LoginFlow", _FakeFlow)
    route = respx.post(f"{LOBBY}/auth/tool/revoke").mock(return_value=httpx.Response(200))
    assert wizard.login_interactive(LOBBY, Credentials()) == "aplobby_new"
    assert "token=aplobby_old" in route.calls.last.request.content.decode()
    assert Credentials().get(LOBBY).token == "aplobby_new"


@respx.mock
def test_a_new_login_still_works_when_the_old_one_cant_be_logged_out(logged_in, monkeypatch):
    monkeypatch.setattr(wizard, "LoginFlow", _FakeFlow)
    respx.post(f"{LOBBY}/auth/tool/revoke").mock(side_effect=httpx.ConnectError("refused"))
    assert wizard.login_interactive(LOBBY, Credentials()) == "aplobby_new"
    assert Credentials().get(LOBBY).token == "aplobby_new"
