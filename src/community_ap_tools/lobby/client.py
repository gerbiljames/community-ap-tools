"""HTTP client for the lobby, logged in with the token from `cap login`."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from urllib.parse import urlencode

import httpx
from authlib.oauth2.rfc7009 import prepare_revoke_token_request

from .auth import CLIENT_ID, lobby_http, oauth_error

# Long enough for the lobby to list every broken world of a room, while a whole error page from
# something in front of the lobby is still cut short
MAX_ERROR_LENGTH = 4000


class LobbyError(Exception):
    pass


class NotLoggedIn(LobbyError):
    def __init__(self) -> None:
        super().__init__("Not logged in to the lobby, or the login expired or was revoked. Run `cap login`.")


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
        self._token = token
        self._http = lobby_http(
            base_url,
            transport,
            # A redirect would be the lobby treating the tool as a browser, see `_check`
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, read=300.0),
        )
        self._http.headers["Authorization"] = f"Bearer {token}"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> LobbyClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check(self, response: httpx.Response) -> None:
        path = response.url.path
        # For a tool logged in with a token, the lobby answers a refusal or an error with its
        # status and a message: 401 when the token doesn't work (any more), 403 when the account
        # isn't allowed. A redirect is what a browser would get, so this lobby doesn't know tokens.
        if response.is_redirect:
            location = response.headers.get("location", "")
            if location.startswith("/auth/login"):
                raise NotLoggedIn()
            raise LobbyError(
                f"The lobby sent {path} elsewhere ({location or 'nowhere'}), as it would a browser: it "
                "may not support logins from command line tools yet."
            )
        if response.status_code == 401:
            raise NotLoggedIn()
        if response.is_error:
            # A streamed response has to be read before its text can be
            response.read()
            detail = response.text.strip()[:MAX_ERROR_LENGTH]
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

    def check_login(self) -> str:
        """Who the token logs in as. Raises NotLoggedIn unless it still works."""
        username = self._get_json("/auth/tool/me").get("username")
        return username if isinstance(username, str) and username else "?"

    def revoke_token(self) -> None:
        """Logs the token out on the lobby (RFC 7009). A token that had already stopped working
        is no error."""
        body, headers = prepare_revoke_token_request(
            self._token, "access_token", body=urlencode({"client_id": CLIENT_ID})
        )
        try:
            response = self._http.post("/auth/tool/revoke", content=body, headers=headers)
        except httpx.HTTPError as e:
            raise LobbyError(f"Couldn't reach the lobby at {self.base_url}: {e}") from e
        if response.status_code != 200:
            raise LobbyError(f"The lobby couldn't log the token out: {oauth_error(response)}")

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
        """Zip of every YAML in the room."""
        return self._download(f"/room/{room_id}/yamls", dest, progress)

    def download_used_apworlds(self, room_id: str, dest: Path, progress: ProgressCallback | None = None) -> Path:
        """Zip of the apworlds for the games the room's YAMLs can roll."""
        return self._download(f"/room/{room_id}/worlds/download_used", dest, progress)

    def download_all_apworlds(self, room_id: str, dest: Path, progress: ProgressCallback | None = None) -> Path:
        """Zip of every apworld the room's manifest resolves to, usually the whole index."""
        return self._download(f"/room/{room_id}/worlds/download_all", dest, progress)
