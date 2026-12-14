"""`cap`: the Community AP tools. Each tool adds a command group here."""

from __future__ import annotations

import sys

import click

from rich.markup import escape

from . import __version__, ui
from .config import Config, Credentials, normalize_lobby_url
from .generate.commands import gen
from .generate.wizard import login_interactive, run_wizard
from .lobby.auth import LoginError
from .lobby.client import LobbyClient, LobbyError


@click.group(invoke_without_command=True)
@click.version_option(__version__, prog_name="cap")
@click.pass_context
def app(ctx: click.Context) -> None:
    """Community AP tools. Run without a command to generate a room step by step."""
    if ctx.invoked_subcommand is None:
        sys.exit(run_wizard())


@app.command()
@click.argument("url", required=False)
@click.option("--lobby-url", "lobby_option", metavar="URL", help="Same as URL.")
def login(url: str | None, lobby_option: str | None) -> None:
    """Log in to a lobby with Discord, through your browser.

    URL is the lobby, or any page on it such as a room's. Without it, logs in to the last lobby used.
    """
    config = Config.load()
    url = url or lobby_option
    if url:
        config.lobby_url = normalize_lobby_url(url)
        config.save()
    elif not config.lobby_url:
        config.lobby_url = normalize_lobby_url(click.prompt("Lobby URL (or a room's URL)"))
        config.save()
    try:
        login_interactive(config.lobby_url, Credentials())
    except LoginError as e:
        raise click.ClickException(str(e)) from e
    except KeyboardInterrupt:
        raise click.Abort() from None


@app.command()
def logout() -> None:
    """Log out of the lobby, and forget the login on this computer."""
    config = Config.load()
    credentials = Credentials()
    credential = credentials.get(config.lobby_url) if config.lobby_url else None
    if not config.lobby_url or not credential:
        ui.info("Wasn't logged in.")
        return

    try:
        with LobbyClient(config.lobby_url, credential.token) as client:
            client.revoke_token()
    except LobbyError as e:
        ui.warn(
            f"Couldn't log out on the lobby: {escape(str(e))}\n"
            f"The login is forgotten here anyway. To be sure it can't be used, log it out on "
            f"{escape(config.lobby_url)}/auth/tokens"
        )
    credentials.remove(config.lobby_url)
    ui.ok(f"Logged out of {escape(config.lobby_url)}")


app.add_command(gen)


def main() -> None:
    app()
