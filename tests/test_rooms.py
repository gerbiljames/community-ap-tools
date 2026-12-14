import pytest

from community_ap_tools.lobby.rooms import parse_room_id

ROOM = "3f2b8c1e-9a4d-4e7f-8b2a-1c0d9e8f7a6b"


@pytest.mark.parametrize(
    "text",
    [
        ROOM,
        f"  {ROOM}\n",
        ROOM.upper(),
        f"https://lobby.example.com/room/{ROOM}",
        f"https://lobby.example.com/room/{ROOM}/worlds",
        f"lobby.example.com/room/{ROOM}?tab=yamls",
    ],
)
def test_parse_room_id(text):
    assert parse_room_id(text) == ROOM


@pytest.mark.parametrize("text", ["", "https://lobby.example.com/rooms", "3f2b8c1e-9a4d-4e7f-8b2a"])
def test_parse_room_id_rejects(text):
    with pytest.raises(ValueError):
        parse_room_id(text)


from community_ap_tools.config import Config, normalize_lobby_url
from community_ap_tools.lobby.rooms import parse_room


@pytest.mark.parametrize(
    ("text", "lobby"),
    [
        (f"https://lobby.example.com/room/{ROOM}", "https://lobby.example.com"),
        (f"https://Lobby.Example.com:8443/room/{ROOM}/worlds?x=1", "https://lobby.example.com:8443"),
        (f"lobby.example.com/room/{ROOM}", "https://lobby.example.com"),
        (f"http://127.0.0.1:8000/room/{ROOM}", "http://127.0.0.1:8000"),
        (f"http://localhost:8000/room/{ROOM}", "http://localhost:8000"),
        (f"  https://lobby.example.com/room/{ROOM.upper()}  ", "https://lobby.example.com"),
        (ROOM, None),
        (f"room/{ROOM}", None),
        (f"/room/{ROOM}", None),
    ],
)
def test_parse_room_finds_the_lobby_in_a_room_url(text, lobby):
    room = parse_room(text)
    assert room.room_id == ROOM
    assert room.lobby_url == lobby


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://lobby.example.com", "https://lobby.example.com"),
        ("https://lobby.example.com/", "https://lobby.example.com"),
        ("lobby.example.com", "https://lobby.example.com"),
        (f"http://127.0.0.1:8000/room/{ROOM}", "http://127.0.0.1:8000"),
        ("https://LOBBY.example.com/auth/login?redirect=/", "https://lobby.example.com"),
    ],
)
def test_normalize_lobby_url_keeps_only_the_address(url, expected):
    assert normalize_lobby_url(url) == expected


def test_a_saved_room_url_is_read_as_its_lobby(tmp_path, monkeypatch):
    monkeypatch.setenv("CAP_CONFIG_DIR", str(tmp_path))
    Config(lobby_url=f"http://127.0.0.1:8000/room/{ROOM}").save()
    assert Config.load().lobby_url == "http://127.0.0.1:8000"
