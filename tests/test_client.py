from urllib.parse import parse_qs

import httpx
import pytest
import respx

from community_ap_tools.lobby.client import Forbidden, LobbyClient, LobbyError, NotLoggedIn, check_reachable

LOBBY = "https://lobby.example.com"
ROOM = "3f2b8c1e-9a4d-4e7f-8b2a-1c0d9e8f7a6b"


@pytest.fixture
def client():
    with LobbyClient(LOBBY, "the-token") as c:
        yield c


@respx.mock
def test_sends_the_token_as_bearer(client):
    route = respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(200, json={"name": "Room"}))
    assert client.room_info(ROOM) == {"name": "Room"}
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer the-token"
    assert "cookie" not in request.headers


@respx.mock
def test_login_redirect_means_not_logged_in(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(
        return_value=httpx.Response(303, headers={"location": f"/auth/login?redirect=/api/room/{ROOM}"})
    )
    with pytest.raises(NotLoggedIn, match="cap login"):
        client.room_info(ROOM)


@respx.mock
def test_other_redirect_means_a_lobby_without_tokens(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(303, headers={"location": "/"}))
    with pytest.raises(LobbyError, match="command line tools") as e:
        client.room_info(ROOM)
    assert not isinstance(e.value, (NotLoggedIn, Forbidden))


@respx.mock
def test_check_login(client):
    route = respx.get(f"{LOBBY}/auth/tool/me")
    route.mock(return_value=httpx.Response(200, json={"username": "Kestrel"}))
    assert client.check_login() == "Kestrel"

    route.mock(return_value=httpx.Response(401, text="Your login has expired or was revoked: log in again"))
    with pytest.raises(NotLoggedIn, match="revoked"):
        client.check_login()


@respx.mock
def test_revoke_token_is_rfc_7009s(client):
    route = respx.post(f"{LOBBY}/auth/tool/revoke")
    route.mock(return_value=httpx.Response(200))
    client.revoke_token()
    request = route.calls.last.request
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {
        "token": ["the-token"],
        "token_type_hint": ["access_token"],
        "client_id": ["cap"],
    }

    route.mock(return_value=httpx.Response(400, json={"error": "invalid_request", "error_description": "token is required"}))
    with pytest.raises(LobbyError, match="token is required"):
        client.revoke_token()

    route.mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(LobbyError, match="boom"):
        client.revoke_token()

    route.mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(LobbyError, match="Couldn't reach"):
        client.revoke_token()


@respx.mock
def test_server_error(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(LobbyError, match="500"):
        client.room_info(ROOM)


@respx.mock
def test_download_reports_progress_and_writes_file(client, tmp_path):
    body = b"x" * 10_000
    respx.get(f"{LOBBY}/room/{ROOM}/yamls").mock(
        return_value=httpx.Response(200, content=body, headers={"content-length": str(len(body))})
    )
    seen = []
    dest = client.download_yamls(ROOM, tmp_path / "d" / "yamls.zip", lambda done, total: seen.append((done, total)))
    assert dest.read_bytes() == body
    assert seen[-1] == (len(body), len(body))
    assert not (tmp_path / "d" / "yamls.zip.part").exists()


@respx.mock
def test_failed_download_leaves_nothing(client, tmp_path):
    respx.get(f"{LOBBY}/room/{ROOM}/worlds/download_used").mock(
        return_value=httpx.Response(303, headers={"location": "/auth/login?redirect=/room"})
    )
    with pytest.raises(NotLoggedIn):
        client.download_used_apworlds(ROOM, tmp_path / "apworlds.zip")
    assert list(tmp_path.iterdir()) == []


@respx.mock
def test_check_reachable():
    respx.get(f"{LOBBY}/health").mock(return_value=httpx.Response(200, json={"status": "ok"}))
    assert check_reachable(LOBBY) is None

    respx.get("https://down.example.com/health").mock(side_effect=httpx.ConnectError("refused"))
    assert "Couldn't reach" in check_reachable("https://down.example.com")


def _streaming(status, body=b"", headers=None):
    """A response that isn't read yet, like a real download's."""
    def chunks():
        yield body
    return httpx.Response(status, headers=headers, content=chunks())


@pytest.mark.parametrize("status", [500, 404])
def test_download_error_is_a_lobby_error_not_a_crash(tmp_path, status):
    transport = httpx.MockTransport(lambda request: _streaming(status, b"the lobby broke"))
    with LobbyClient(LOBBY, "t", transport=transport) as client:
        with pytest.raises(LobbyError, match="the lobby broke"):
            client.download_yamls(ROOM, tmp_path / "yamls.zip")
    assert list(tmp_path.iterdir()) == []


def test_every_broken_world_of_a_room_is_listed(tmp_path):
    reason = "\n".join(f"World {n} has no version 1.2.{n} in the index" for n in range(50))
    transport = httpx.MockTransport(lambda request: _streaming(409, reason.encode()))
    with LobbyClient(LOBBY, "t", transport=transport) as client:
        with pytest.raises(LobbyError) as e:
            client.download_used_apworlds(ROOM, tmp_path / "apworlds.zip")
    assert reason in str(e.value)


def test_refusal_of_a_download_gives_the_lobbys_reason(tmp_path):
    transport = httpx.MockTransport(lambda request: _streaming(403, b"Your account isn't allowed to do that"))
    with LobbyClient(LOBBY, "t", transport=transport) as client:
        with pytest.raises(Forbidden, match="isn't allowed"):
            client.download_used_apworlds(ROOM, tmp_path / "apworlds.zip")
    assert list(tmp_path.iterdir()) == []


@respx.mock
def test_401_is_a_lost_login(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(401, text="expired"))
    with pytest.raises(NotLoggedIn, match="cap login"):
        client.room_info(ROOM)


@respx.mock
def test_403_is_a_refusal_not_a_lost_login(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(403, text="Not your room"))
    with pytest.raises(Forbidden, match="Not your room"):
        client.room_info(ROOM)


@respx.mock
def test_all_apworlds_are_the_rooms_whole_set(client, tmp_path):
    respx.get(f"{LOBBY}/room/{ROOM}/worlds/download_all").mock(return_value=httpx.Response(200, content=b"zip"))
    assert client.download_all_apworlds(ROOM, tmp_path / "all.zip").read_bytes() == b"zip"
