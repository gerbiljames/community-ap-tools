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
def test_sends_session_cookie(client):
    route = respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(200, json={"name": "Room"}))
    assert client.room_info(ROOM) == {"name": "Room"}
    assert "session=the-token" in route.calls.last.request.headers["cookie"]


@respx.mock
def test_login_redirect_means_not_logged_in(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(
        return_value=httpx.Response(303, headers={"location": f"/auth/login?redirect=/api/room/{ROOM}"})
    )
    with pytest.raises(NotLoggedIn, match="cap login"):
        client.room_info(ROOM)


@respx.mock
def test_redirect_home_means_forbidden(client):
    respx.get(f"{LOBBY}/api/room/{ROOM}").mock(return_value=httpx.Response(303, headers={"location": "/"}))
    with pytest.raises(Forbidden):
        client.room_info(ROOM)


@respx.mock
def test_check_login(client):
    route = respx.get(f"{LOBBY}/api/room/00000000-0000-0000-0000-000000000000")
    route.mock(return_value=httpx.Response(404, json={"error": "Couldn't find the room"}))
    client.check_login()

    route.mock(return_value=httpx.Response(303, headers={"location": "/auth/login?redirect=/api/room/x"}))
    with pytest.raises(NotLoggedIn):
        client.check_login()


@respx.mock
def test_list_rooms_for_admin_and_non_admin(client):
    route = respx.get(f"{LOBBY}/api/rooms", params={"closed_within": "604800"})
    route.mock(return_value=httpx.Response(200, json={"rooms": [{"id": ROOM}]}))
    assert client.list_rooms() == [{"id": ROOM}]

    route.mock(return_value=httpx.Response(303, headers={"location": "/"}))
    assert client.list_rooms() is None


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
    respx.get(f"{LOBBY}/room/{ROOM}/worlds/download_all").mock(
        return_value=httpx.Response(303, headers={"location": "/auth/login?redirect=/room"})
    )
    with pytest.raises(NotLoggedIn):
        client.download_apworlds(ROOM, tmp_path / "apworlds.zip")
    assert list(tmp_path.iterdir()) == []


@respx.mock
def test_check_reachable():
    respx.get(f"{LOBBY}/health").mock(return_value=httpx.Response(200, json={"status": "ok"}))
    assert check_reachable(LOBBY) is None

    respx.get("https://down.example.com/health").mock(side_effect=httpx.ConnectError("refused"))
    assert "Couldn't reach" in check_reachable("https://down.example.com")
