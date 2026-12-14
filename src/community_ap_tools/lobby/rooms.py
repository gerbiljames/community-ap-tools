"""Turning what the user pastes into a room ID."""

from __future__ import annotations

import re

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def parse_room_id(text: str) -> str:
    """The room ID in a bare ID or any lobby URL for the room, such as `https://…/room/<id>/worlds`."""
    match = _UUID.search(text.strip())
    if not match:
        raise ValueError(f"No room ID found in {text!r}. Paste the room's URL or its ID.")
    return match.group(0).lower()
