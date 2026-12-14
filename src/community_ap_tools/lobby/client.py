"""HTTP client for the lobby, logged in with the token from `cap login`."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import httpx

from .. import __version__

# A room ID no room has, to check a login: the lobby checks the login before looking the room up
_NO_ROOM = "00000000-0000-0000-0000-000000000000"


class LobbyError(Exception):
    pass


class NotLoggedIn(LobbyError):
    def __init__(self) -> None:
        super().__init__("Not logged in to the lobby, or the login expired. Run `cap login`.")


class Forbidden(LobbyError):
    """The lobby refused a request while logged in: the account isn't allowed, or something failed."""


def check_reachable(base_url: str) -> str | None:
    """None if something answers HTTP at the lobby URL, otherwise why not."""
    try:
        httpx.get(f"{base_url}/health", timeout=10, follow_redirects=False)
    except httpx.HTTPError as e:
        return f"Couldn't reach {base_url}: {e}"
    return None


ProgressCallback = Callable[[int, int | None], None]
"""Called with the bytes downloaded so far and the total, if the lobby sent one."""


class LobbyClient:
    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None):
        self.base_url = base_url
        self._http = httpx.Client(
            base_url=base_url,
            cookies={"session": token},
            headers={"User-Agent": f"community-ap-tools/{__version__}"},
            # The lobby answers a request it refuses with a redirect, see `_check`
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, read=300.0),
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> LobbyClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check(self, response: httpx.Response) -> None:
        path = response.url.path
        # The lobby turns a refused request into a redirect: to the login page when not logged in.
        # Anything else is an error on its side, or a refusal, and it puts the reason in a message
        # for the browser session, which the tool shares, rather than in the response
        if response.is_redirect:
            location = response.headers.get("location", "")
            if location.startswith("/auth/login"):
                raise NotLoggedIn()
            raise Forbidden(
                f"The lobby refused {path}: either your account isn't allowed to do that, or something "
                f"went wrong on the lobby. It shows why on the next page you open on {self.base_url} "
                "in your browser."
            )
        if response.status_code == 401:
            raise NotLoggedIn()
        if response.is_error:
            # A streamed response has to be read before its text can be
            response.read()
            detail = response.text.strip()[:300]
            if response.status_code == 403:
                raise Forbidden(f"The lobby refused {path}: {detail or 'your account is not allowed to do that'}")
            raise LobbyError(f"The lobby answered {response.status_code} for {path}: {detail}")

    def _get_json(self, path: str, **params: Any) -> Any:
        try:
            response = self._http.get(path, params=params or None)
        except httpx.HTTPError as e:
            raise LobbyError(f"Couldn't reach the lobby at {self.base_url}: {e}") from e
        self._check(response)
        return response.json()

    def check_login(self) -> None:
        """Raises NotLoggedIn unless the token is still good."""
        try:
            response = self._http.get(f"/api/room/{_NO_ROOM}")
        except httpx.HTTPError as e:
            raise LobbyError(f"Couldn't reach the lobby at {self.base_url}: {e}") from e
        if response.status_code == 404:
            return
        self._check(response)

    def room_info(self, room_id: str) -> dict[str, Any]:
        return self._get_json(f"/api/room/{room_id}")

    def _download(self, path: str, dest: Path, progress: ProgressCallback | None) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_name(dest.name + ".part")
        try:
            with self._http.stream("GET", path) as response:
                self._check(response)
                total = int(response.headers["content-length"]) if "content-length" in response.headers else None
                done = 0
                with partial.open("wb") as f:
                    for chunk in response.iter_bytes():
                        f.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
        except httpx.HTTPError as e:
            partial.unlink(missing_ok=True)
            raise LobbyError(f"Download of {path} failed: {e}") from e
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        partial.replace(dest)
        return dest

    def download_yamls(self, room_id: str, dest: Path, progress: ProgressCallback | None = None) -> Path:
        """Zip of every YAML in the room, the one the lobby's own generator uses."""
        return self._download(f"/room/{room_id}/yamls", dest, progress)

    def download_apworlds(self, room_id: str, dest: Path, progress: ProgressCallback | None = None) -> Path:
        """Zip of the apworlds the room's manifest resolves to."""
        return self._download(f"/room/{room_id}/worlds/download_all", dest, progress)
