"""Turning what the user pastes into a room ID, and the lobby the room is on."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..config import normalize_lobby_url

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def parse_room_id(text: str) -> str:
    """The room ID in a bare ID or any lobby URL for the room, such as `https://…/room/<id>/worlds`."""
    match = _UUID.search(text.strip())
    if not match:
        raise ValueError(f"No room ID found in {text!r}. Paste the room's URL or its ID.")
    return match.group(0).lower()


@dataclass(frozen=True)
class RoomRef:
    room_id: str
    lobby_url: str | None
    """The lobby the room is on, when what was pasted was a URL rather than a bare ID"""


def parse_room(text: str) -> RoomRef:
    """The room ID and, from a room URL, the lobby: a room's URL says which lobby it's on."""
    room_id = parse_room_id(text)
    text = text.strip()
    before_id = text[: text.lower().index(room_id)]
    lobby = None
    if "/" in before_id:
        candidate = normalize_lobby_url(before_id)
        host = urlsplit(candidate).hostname or ""
        # With http:// or https:// it's a URL, whatever the host. Without, it must look like a
        # host, not just the "room/" of a path pasted without its lobby
        if host and ("://" in before_id or "." in host or ":" in host or host == "localhost"):
            lobby = candidate
    return RoomRef(room_id=room_id, lobby_url=lobby)
