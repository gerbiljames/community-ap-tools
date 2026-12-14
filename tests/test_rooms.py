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
