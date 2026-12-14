"""`cap`: the Community AP tools. Each tool adds a command group here."""

from __future__ import annotations

import sys

import click

from . import __version__, ui
from .config import Config, Credentials, normalize_lobby_url
from .generate.commands import gen
from .generate.wizard import login_interactive, run_wizard
from .lobby.auth import LoginError


@click.group(invoke_without_command=True)
@click.version_option(__version__, prog_name="cap")
@click.pass_context
def app(ctx: click.Context) -> None:
    """Community AP tools. Run without a command to generate a room step by step."""
    if ctx.invoked_subcommand is None:
        sys.exit(run_wizard())


@app.command()
@click.option("--lobby-url", help="The lobby to log in to. Saved for later runs.")
def login(lobby_url: str | None) -> None:
    """Log in to the lobby with Discord, through your browser."""
    config = Config.load()
    if lobby_url:
        config.lobby_url = normalize_lobby_url(lobby_url)
        config.save()
    elif not config.lobby_url:
        config.lobby_url = normalize_lobby_url(click.prompt("Lobby URL"))
        config.save()
    try:
        login_interactive(config.lobby_url, Credentials())
    except LoginError as e:
        raise click.ClickException(str(e)) from e
    except KeyboardInterrupt:
        raise click.Abort() from None


@app.command()
def logout() -> None:
    """Forget the saved lobby login."""
    config = Config.load()
    if config.lobby_url and Credentials().remove(config.lobby_url):
        ui.ok(f"Logged out of {config.lobby_url}")
    else:
        ui.info("Wasn't logged in.")


app.add_command(gen)


def main() -> None:
    app()
