"""The guided generation: `cap` with no arguments.

Walks through every step with a default for each question, so that pressing Enter all the way
generates the room the usual way.
"""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import questionary
from rich.markup import escape
from rich.panel import Panel
from rich.style import Style
from rich.text import Text
from rich.table import Table

from .. import ui
from ..config import DEFAULT_BRANCH, Config, Credentials
from ..lobby.auth import LoginError, LoginFlow
from ..lobby.client import LobbyClient, LobbyError, NotLoggedIn, check_reachable
from ..lobby.rooms import RoomRef, parse_room
from . import pipeline, roms, stage, view
from .stage import describe_branch, repo_name
from .community import CommunityFileError, CommunityFiles, ResolvedFiles
from .parallel import DEFAULT_SPOILER, Batch, new_batch, run_batch

STEPS = 8


class Cancelled(Exception):
    pass


def _ask(question: questionary.Question) -> Any:
    # unsafe_ask raises KeyboardInterrupt on Ctrl-C, where ask() would return None
    return question.unsafe_ask()


def revoke_quietly(lobby_url: str, token: str) -> None:
    """Logs a token out on the lobby if it can, for a login being replaced: one left behind
    would only stop working after 90 days."""
    try:
        with LobbyClient(lobby_url, token) as client:
            client.revoke_token()
    except LobbyError:
        pass


def login_interactive(lobby_url: str, credentials: Credentials) -> str:
    """Logs in through the browser and saves the token. Returns the token."""
    previous = credentials.get(lobby_url)
    flow = LoginFlow(lobby_url)
    opened = flow.start()
    if opened:
        ui.info("Opened your browser on the lobby. Log in with Discord there, then confirm.")
    else:
        ui.warn("Couldn't open a browser. Open this link to log in:")
    ui.console.print(Text("  ") + Text(flow.url, style=Style(link=flow.url)), soft_wrap=True)
    with ui.console.status("[bold]Waiting for you to approve in the browser…[/]"):
        credential = flow.wait()
    credentials.set(lobby_url, credential)
    if previous and previous.token != credential.token:
        revoke_quietly(lobby_url, previous.token)
    ui.ok(f"Logged in as [bold]{escape(credential.username)}[/]")
    return credential.token


def _preflight() -> None:
    ui.step(1, STEPS, "Checking tools")
    missing = False
    for tool in stage.check_tools():
        if tool.found:
            ui.ok(f"{tool.name} [dim]{escape(tool.detail)}[/]")
        else:
            ui.fail(f"{tool.name} not found. {escape(tool.detail)}")
            missing = True
    if missing:
        raise Cancelled("Install the missing tools, then run `cap` again.")
    ui.ok(f"Python {stage.PYTHON_VERSION} [dim]is installed by uv for the stage if needed[/]")


def _pick_room(config: Config) -> RoomRef:
    """Asks for the room. Its URL says which lobby it's on, so there's no separate lobby question."""
    ui.step(2, STEPS, "Room")
    saved_lobby = config.lobby_url

    def valid(text: str) -> bool | str:
        try:
            room = parse_room(text)
        except ValueError as e:
            return str(e)
        if not room.lobby_url and not saved_lobby:
            return "Paste the room's whole URL, so that the tool knows which lobby it's on"
        return True

    while True:
        room = parse_room(_ask(questionary.text(
            "Room URL:",
            instruction="(copy it from your browser on the room's page)",
            validate=valid,
        )))
        lobby_url = room.lobby_url or saved_lobby
        assert lobby_url
        with ui.console.status("Checking the lobby…"):
            problem = check_reachable(lobby_url)
        if problem:
            ui.fail(escape(problem))
            continue
        ui.info(f"Lobby: [bold]{escape(lobby_url)}[/]")
        if config.lobby_url != lobby_url:
            # Remembered so that a bare room ID works next time
            config.lobby_url = lobby_url
            config.save()
        return RoomRef(room_id=room.room_id, lobby_url=lobby_url)


def _login(lobby_url: str, credentials: Credentials) -> LobbyClient:
    ui.step(3, STEPS, "Log in")
    credential = credentials.get(lobby_url)
    if credential:
        client = LobbyClient(lobby_url, credential.token)
        try:
            username = client.check_login()
            ui.ok(f"Logged in as [bold]{escape(username)}[/]")
            return client
        except NotLoggedIn:
            client.close()
            ui.warn("Your lobby login expired.")

    if not _ask(questionary.confirm("Log in with Discord now?", default=True)):
        raise Cancelled("A login is needed to download the room's YAMLs.")
    token = login_interactive(lobby_url, credentials)
    return LobbyClient(lobby_url, token)


def _default_branch(config: Config, repo_url: str) -> str:
    """The saved branch, or for another repository, the branch that repository names as its default."""
    if stage.same_repo(repo_url, config.repo_url):
        return config.branch
    try:
        return stage.default_branch(repo_url) or ""
    except stage.StageError:
        return ""


def ask_branch(repo_url: str, default: str = DEFAULT_BRANCH) -> str:
    """Asks which branch of the repository to generate with, completing branch names as you type."""
    with ui.console.status("Looking up branches…"):
        try:
            branches = stage.list_branches(repo_url)
        except stage.StageError as e:
            branches = []
            ui.warn(f"Couldn't list the branches of {escape(repo_url)}: {escape(str(e).splitlines()[0])}")

    def valid(text: str) -> bool | str:
        text = text.strip()
        if not text:
            return "Enter a branch"
        if branches and text not in branches:
            return f"There's no branch {text!r} in this repository"
        return True

    answer = _ask(questionary.autocomplete(
        f"Which branch of {repo_name(repo_url)}? (type to search, Tab to complete)",
        choices=branches,
        default=default if not branches or default in branches else "",
        validate=valid,
    ))
    return answer.strip()


def _summary(client: LobbyClient, room_id: str, config: Config, community: CommunityFiles,
             repo_url: str, branch: str | None) -> tuple[dict[str, Any], str, ResolvedFiles]:
    ui.step(4, STEPS, "Check the room")
    with ui.console.status("Reading the room…"):
        info = client.room_info(room_id)
    ui.ok(f"Found [bold]{escape(str(info.get('name', '?')))}[/]")
    with ui.console.status("Getting the meta file and option limits…"):
        resolved = community.resolve(config)
    for warning in resolved.warnings:
        ui.warn(escape(warning))

    if branch is None:
        branch = ask_branch(repo_url, _default_branch(config, repo_url))

    games = pipeline.summarize_room(info)
    table = Table(show_header=True, header_style="bold", box=None, padding=(0, 2))
    table.add_column("Game")
    table.add_column("YAMLs", justify="right")
    for game, count in games.items():
        table.add_row(escape(game), str(count))

    details = Table.grid(padding=(0, 2))
    details.add_row("[dim]Room[/]", f"[bold]{escape(str(info.get('name', '?')))}[/]")
    details.add_row("[dim]YAMLs[/]", f"{len(info.get('yamls', []))} in {len(games)} games")
    details.add_row("[dim]Room's AP version[/]", escape(str(info.get("ap_version", "?"))))
    # The stage's version only says something about this branch if the stage is already on it
    stage_dir = Path(config.stage_dir)
    on_branch = stage.current_branch(stage_dir) == branch and stage.same_repo(stage.current_repo(stage_dir) or "", repo_url)
    staged = pipeline.stage_version(stage_dir) if on_branch else None
    if staged:
        details.add_row("[dim]Branch's AP version[/]", escape(staged))
    details.add_row("[dim]Branch[/]", f"{escape(branch)} [dim]from {escape(repo_name(repo_url))}[/]")
    details.add_row("[dim]Meta file[/]", escape(resolved.meta.description))
    details.add_row("[dim]Option limits[/]", escape(resolved.limits.description) if resolved.limits else "none")
    ui.console.print(Panel(details, border_style="cyan", expand=False))
    ui.console.print(table)

    if not info.get("yamls"):
        raise Cancelled("This room has no YAMLs, so there's nothing to generate.")
    if staged and str(info.get("ap_version")) != staged:
        ui.warn(f"The room is on AP {escape(str(info.get('ap_version')))}, but {escape(branch)} is on {escape(staged)}.")
    if not info.get("locked"):
        ui.warn("The room isn't locked, so players can still change their YAMLs.")

    if not _ask(questionary.confirm("Generate this room?", default=True)):
        raise Cancelled("Not generating.")
    return info, branch, resolved


MAX_PARALLEL = 64


def ask_parallel(default: int = 1) -> int:
    import psutil

    cores = psutil.cpu_count() or 1
    memory = ui.format_size(psutil.virtual_memory().total)

    def valid(text: str) -> bool | str:
        text = text.strip()
        if text.isascii() and text.isdigit() and 1 <= int(text) <= MAX_PARALLEL:
            return True
        return f"Enter a number from 1 to {MAX_PARALLEL}"

    answer = _ask(questionary.text(
        "How many generations to run in parallel?",
        default=str(default),
        instruction=f"(each gets its own seed; this machine has {cores} cores and {memory} of RAM)",
        validate=valid,
    ))
    count = int(answer.strip())
    if count > cores:
        ui.warn(f"That's more generations than this machine has cores ({cores}), so each will be slower.")
    return count


def _stage(config: Config, repo_url: str, branch: str, room: dict[str, Any]) -> stage.StageInfo:
    ui.step(5, STEPS, "Archipelago")
    stage_dir = Path(config.stage_dir)
    switching = (stage.current_branch(stage_dir) not in (None, branch)
                 or not stage.same_repo(stage.current_repo(stage_dir) or repo_url, repo_url))
    action = "Cloning" if not (stage_dir / ".git").exists() else "Switching to" if switching else "Updating"
    described = escape(describe_branch(branch, repo_url))
    with ui.git_progress() as progress:
        task = progress.add_task(f"{action} {described}…", total=100)

        def on_progress(what: str, percent: float | None) -> None:
            if percent is not None:
                progress.update(task, description=f"{action} {described}: {escape(what)}", completed=percent)

        info = stage.update_checkout(stage_dir, repo_url, branch, on_progress)
    version = pipeline.stage_version(stage_dir)
    ui.ok(f"{described} at [bold]{info.commit[:9]}[/] [dim]{escape(info.subject)}[/]"
          + (f" [dim](AP {escape(version)})[/]" if version else ""))
    if version and str(room.get("ap_version")) != version:
        ui.warn(f"The room is on AP {escape(str(room.get('ap_version')))}, but {escape(branch)} is on {escape(version)}.")

    if stage.env_is_current(stage_dir):
        ui.ok("Dependencies up to date, skipping the install")
    else:
        with ui.spinner("Installing Archipelago's dependencies (this takes a few minutes the first time)…") as update:
            stage.ensure_env(stage_dir, on_line=update)
        ui.ok("Dependencies installed")
    return info


def _download(client: LobbyClient, room_id: str, config: Config) -> pipeline.RoomFiles:
    ui.step(6, STEPS, "Download")
    with ui.download_progress() as progress:
        yamls_task = progress.add_task("YAMLs", total=None)
        apworlds_task = progress.add_task("apworlds", total=None, start=False)

        def bar(task):
            def on_progress(done: int, total: int | None) -> None:
                progress.start_task(task)
                progress.update(task, completed=done, total=total or done)
            return on_progress

        files = pipeline.fetch_room(client, room_id, Path(config.runs_dir), bar(yamls_task), bar(apworlds_task))
    ui.ok(f"{ui.plural(files.yaml_count, 'YAML')}, {ui.plural(len(files.apworlds), 'apworld')}")
    return files


def _roms(stage_path: Path, games: set[str], rom_dir: Path) -> None:
    """Makes sure the stage has every ROM the room's games need, asking for the ones it can't find."""
    with ui.console.status("Checking which ROMs the room's games need…"):
        needs = roms.check_roms(stage_path, games, rom_dir)
    for need in needs:
        if not need.missing:
            ui.ok(f"ROM for {escape(', '.join(need.games))}: [dim]{escape(need.path or '')}[/]")

    while missing := [n for n in needs if n.missing]:
        ui.warn(f"{ui.plural(len(missing), 'ROM')} the room needs to generate "
                f"{'is' if len(missing) == 1 else 'are'} missing from {escape(str(rom_dir))}:")
        for n in missing:
            wrong = " [the file host.yaml names doesn't match]" if n.status == "invalid" else ""
            ui.output_line(f"  {roms.describe(n)}{wrong}")
        need = missing[0]
        answer = _ask(questionary.path(
            f"Path to the {need.description} for {', '.join(need.games)} (leave empty to stop):",
        )).strip()
        if not answer:
            raise Cancelled("Stopped: the room can't generate without "
                            + ", ".join(n.description for n in missing))
        try:
            added = roms.add_to_rom_dir(Path(answer), rom_dir)
        except OSError as e:
            ui.fail(escape(str(e)))
            continue
        copied = not Path(answer).expanduser().resolve().is_relative_to(rom_dir.expanduser().resolve())
        with ui.console.status("Checking the ROM…"):
            needs = roms.check_roms(stage_path, games, rom_dir)
        used_for = [n for n in needs if n.path and Path(n.path).resolve() == added.resolve() and not n.missing]
        if used_for:
            kept = ", and keeping a copy in the ROM folder" if copied else ""
            ui.ok(f"Using it for {escape(', '.join(g for n in used_for for g in n.games))}{kept}")
        else:
            if copied:
                added.unlink(missing_ok=True)
            ui.fail(f"{escape(answer)} isn't a ROM any of these games accept: "
                    "its checksum doesn't match the version Archipelago needs")


def _generate(staged: stage.StageInfo, files: pipeline.RoomFiles, resolved: ResolvedFiles, seed: int | None,
              parallel: int, rom_dir: Path, spoiler: int, progression_balancing: bool) -> Batch:
    ui.step(7, STEPS, "Generate")
    with ui.console.status("Loading Archipelago's worlds…"):
        prepared = pipeline.prepare_generation(staged.path, files, resolved.meta.path, resolved.limits_path)
    ui.ok(escape(pipeline.describe_apworlds(prepared.apworlds)))
    for warning in pipeline.preparation_warnings(prepared):
        ui.warn(escape(warning))
    filtered = prepared.meta
    game_sections = [s for s in filtered.meta if s not in ("meta_description", None)]
    ui.ok(f"Meta file ready [dim](settings for {len(game_sections)} of the room's games)[/]")
    if filtered.dropped_options:
        listed = ", ".join(f"{g}: {o}" for g, o in filtered.dropped_options)
        ui.warn(f"Left out meta options these worlds don't have: {escape(listed)}")
    for limit in prepared.limits.described:
        ui.ok(f"Option limit: {escape(limit)}")
    _roms(staged.path, prepared.games, rom_dir)

    if not progression_balancing:
        ui.info("Progression balancing is off for these generations")
    batch = new_batch(staged.path, files.players_dir, files.run_dir / "generations", parallel, seed,
                      prepared.limits_path, spoiler, progression_balancing)
    ui.info(f"Starting {ui.plural(parallel, 'generation')} [dim]({escape(str(batch.folder))})[/]")
    with view.LiveView() as on_update:
        run_batch(batch, on_update)
    view.print_summary(batch)
    for change in batch.limits_applied():
        ui.info(f"Option limit applied: {escape(change)}")
    if not batch.succeeded:
        raise pipeline.GenerationError(
            f"None of the {ui.plural(parallel, 'generation')} succeeded. Logs are in {batch.folder}"
        )
    return batch


def _done(batch: Batch, room: dict[str, Any]) -> None:
    ui.step(8, STEPS, "Done")
    grid = Table.grid(padding=(0, 2))
    grid.add_column()
    # Paths are folded onto more lines rather than cut short, so they can still be copied
    grid.add_column(overflow="fold")
    grid.add_row("[dim]Room[/]", f"[bold]{escape(str(room.get('name', '?')))}[/]")
    succeeded = batch.succeeded
    grid.add_row("[dim]Succeeded[/]", f"{len(succeeded)} of {len(batch.generations)}")
    for g in succeeded:
        grid.add_row(f"[dim]#{g.number} ({view.duration(g.elapsed)})[/]", escape(str(g.output_zip)))
    grid.add_row("[dim]Spoiler[/]", "inside each output zip")
    grid.add_row("[dim]Record[/]", escape(str(batch.folder / "generations.json")))
    ui.console.print(Panel(grid, title="[bold green]Generated[/]", border_style="green", expand=False))

    if not sys.stdin.isatty():
        return
    try:
        open_folder = _ask(questionary.confirm("Open the output folder?", default=False))
    except KeyboardInterrupt:
        return  # The generation is done: Ctrl-C here only means "no"
    if open_folder:
        opener = {"darwin": "open", "win32": "explorer"}.get(sys.platform, "xdg-open")
        try:
            subprocess.Popen([opener, str(batch.folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            ui.warn(f"Couldn't open it: it's {escape(str(batch.folder))}")


def run_wizard(community: CommunityFiles | None = None, seed: int | None = None, parallel: int | None = None,
               branch: str | None = None, spoiler: int = DEFAULT_SPOILER, repo: str | None = None,
               progression_balancing: bool = True) -> int:
    config = Config.load()
    credentials = Credentials()
    ui.console.print(Panel.fit("[bold]Community AP generator[/]\n[dim]Generates a lobby room with any branch "
                               "of Archipelago[/]", border_style="cyan"))
    client: LobbyClient | None = None
    try:
        _preflight()
        ref = _pick_room(config)
        room_id = ref.room_id
        client = _login(ref.lobby_url or "", credentials)
        repo_url = repo or config.repo_url
        room, branch, resolved = _summary(client, room_id, config, community or CommunityFiles(), repo_url, branch)
        if parallel is None:
            parallel = ask_parallel()
        staged = _stage(config, repo_url, branch, room)
        files = _download(client, room_id, config)
        batch = _generate(staged, files, resolved, seed, parallel, Path(config.rom_dir), spoiler,
                          progression_balancing)
        _done(batch, room)
        return 0
    except KeyboardInterrupt:
        ui.console.print()
        ui.warn("Cancelled.")
        return 130
    except Cancelled as e:
        ui.warn(str(e))
        return 1
    except NotLoggedIn as e:
        credentials.remove(config.lobby_url or "")
        ui.error_panel("Not logged in", str(e), hint="Run `cap` again to log in.")
        return 1
    except LoginError as e:
        ui.error_panel("Login failed", str(e))
        return 1
    except pipeline.GenerationError as e:
        ui.error_panel("Generation failed", str(e))
        return 1
    except CommunityFileError as e:
        ui.error_panel("Couldn't get the community's files", str(e))
        return 1
    except (LobbyError, stage.StageError) as e:
        ui.error_panel("Something went wrong", str(e))
        return 1
    except zipfile.BadZipFile as e:
        ui.error_panel("Bad download", f"A file from the lobby isn't a valid zip: {e}",
                       hint="Run `cap` again to download it again.")
        return 1
    except OSError as e:
        ui.error_panel("Couldn't read or write a file", str(e))
        return 1
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    sys.exit(run_wizard())
