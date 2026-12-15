"""`cap gen …`: generation steps one at a time, for scripts. `cap gen` alone runs the wizard."""

from __future__ import annotations

import contextlib
import sys
import zipfile
from pathlib import Path

import click

from rich.markup import escape

from .. import ui
from ..config import Config, Credentials
from ..lobby.client import LobbyClient, LobbyError, NotLoggedIn
from ..lobby.rooms import RoomRef, parse_room
from . import pipeline, roms, stage, view
from .stage import describe_branch
from .community import CommunityFileError, CommunityFiles
from .parallel import DEFAULT_SPOILER, new_batch, run_batch
from .wizard import MAX_PARALLEL, run_wizard


def _room(text: str, config: Config) -> RoomRef:
    """The room and its lobby: from the room's URL, or the last lobby used for a bare room ID."""
    try:
        room = parse_room(text)
    except ValueError as e:
        raise click.BadParameter(str(e)) from e
    lobby_url = room.lobby_url or config.lobby_url
    if not lobby_url:
        raise click.BadParameter("Give the room's whole URL, so that the tool knows which lobby it's on.")
    if config.lobby_url != lobby_url:
        config.lobby_url = lobby_url
        config.save()
    return RoomRef(room_id=room.room_id, lobby_url=lobby_url)


def _client(lobby_url: str) -> LobbyClient:
    credential = Credentials().get(lobby_url)
    if not credential:
        raise click.ClickException(f"Not logged in to {lobby_url}. Run `cap login {lobby_url}` first.")
    return LobbyClient(lobby_url, credential.token)


def _branch_for_run(config: Config, repo: str | None, branch: str | None) -> str | None:
    """The branch to use this time: the one asked for, or with only another repository asked for,
    that repository's default branch."""
    if branch or not repo or stage.same_repo(repo, config.repo_url):
        return branch
    try:
        default = stage.default_branch(repo)
    except stage.StageError as e:
        raise click.ClickException(f"Couldn't look up {repo}: {str(e).splitlines()[0]}") from e
    if not default:
        raise click.ClickException(f"{repo} doesn't name a default branch: pass --branch too.")
    return default


def _do_stage(config: Config, repo_url: str | None = None, branch: str | None = None) -> stage.StageInfo:
    """Updates the stage to `branch` of `repo_url`, or to the saved ones."""
    repo_url = repo_url or config.repo_url
    branch = branch or config.branch
    described = describe_branch(branch, repo_url)
    with ui.spinner(f"Updating {described}…") as update:
        info = stage.update_checkout(Path(config.stage_dir), repo_url, branch,
                                     lambda what, _: update(what))
    ui.ok(f"{escape(described)} at {info.commit[:9]} {escape(info.subject)}")
    with ui.spinner("Checking Archipelago's dependencies…") as update:
        installed = stage.ensure_env(info.path, on_line=update)
    ui.ok("Dependencies installed" if installed else "Dependencies up to date")
    return info


def _do_fetch(config: Config, client: LobbyClient, room_id: str) -> pipeline.RoomFiles:
    info = client.room_info(room_id)
    ui.info(f"{escape(str(info.get('name', '?')))}: {len(info.get('yamls', []))} YAMLs, "
            f"AP {escape(str(info.get('ap_version', '?')))}")
    staged = pipeline.stage_version(Path(config.stage_dir))
    if staged and str(info.get("ap_version")) != staged:
        ui.warn(f"The room is on AP {escape(str(info.get('ap_version')))}, but the stage is on {escape(staged)}.")
    files = pipeline.fetch_room(client, room_id, Path(config.runs_dir))
    ui.ok(f"Downloaded {ui.plural(files.yaml_count, 'YAML')} and {ui.plural(len(files.apworlds), 'apworld')} "
          f"to {escape(str(files.run_dir))}")
    return files


def _staged(config: Config, no_stage: bool, repo: str | None, branch: str | None) -> Path:
    """The stage to generate with: updated, unless --no-stage."""
    if no_stage:
        if not stage.venv_python(Path(config.stage_dir)).exists():
            raise click.ClickException("There's no stage yet: run without --no-stage once.")
        return Path(config.stage_dir)
    return _do_stage(config, repo, _branch_for_run(config, repo, branch)).path


def _fail(e: Exception) -> click.ClickException:
    return click.ClickException(str(e))


_PARALLEL = click.option(
    "--parallel", "-j", type=click.IntRange(1, MAX_PARALLEL),
    help="How many generations to run at once, each with its own seed.",
)


_META = click.option(
    "--meta", "meta_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Meta file to use instead of the Community AP one, which is downloaded.",
)
_LIMITS = click.option(
    "--limits", "limits_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Option limits file to use instead of the Community AP one, which is downloaded.",
)
_SPOILER = click.option(
    "--spoiler", type=click.IntRange(0, 3), default=DEFAULT_SPOILER, show_default=True,
    help="Spoiler level: 0 none, 1 basic, 2 with the playthrough, 3 with paths to the items too. "
         "The playthrough adds time on big rooms.",
)
_NO_BALANCING = click.option(
    "--no-progression-balancing", "no_balancing", is_flag=True,
    help="Skip progression balancing for every player, whatever their YAML sets. Faster on big rooms, "
         "but progression items can end up late.",
)
_REPO_FOR_RUN = click.option(
    "--repo", help="Git URL of Archipelago to generate with this time, instead of the saved one. Not saved: "
                   "`cap gen stage --repo` changes the saved one.",
)
_NO_LIMITS = click.option("--no-limits", is_flag=True, help="Generate without the option limits.")


def _community_files(meta_path: Path | None, limits_path: Path | None, no_limits: bool) -> CommunityFiles:
    if limits_path and no_limits:
        raise click.UsageError("Use --limits or --no-limits, not both.")
    return CommunityFiles(meta_path, limits_path, no_limits)


@click.group("gen", invoke_without_command=True)
@_META
@_LIMITS
@_NO_LIMITS
@click.option("--seed", type=int, help="Seed to generate with. Parallel generations use the seeds after it.")
@_PARALLEL
@_REPO_FOR_RUN
@click.option("--branch", help="Branch of Archipelago to generate with, instead of asking. Not saved.")
@_SPOILER
@_NO_BALANCING
@click.pass_context
def gen(ctx: click.Context, meta_path: Path | None, limits_path: Path | None, no_limits: bool,
        seed: int | None, parallel: int | None, repo: str | None, branch: str | None, spoiler: int,
        no_balancing: bool) -> None:
    """Generate a lobby room. Without a subcommand, walks you through it."""
    if ctx.invoked_subcommand is None:
        sys.exit(run_wizard(_community_files(meta_path, limits_path, no_limits), seed, parallel, branch, spoiler,
                            repo, progression_balancing=not no_balancing))


@gen.command("stage")
@click.option("--repo", help="Git URL of Archipelago to generate with. Saved for later runs.")
@click.option("--branch", help="Branch to generate with. Saved for later runs. With --repo alone, that "
                               "repository's default branch.")
def stage_cmd(repo: str | None, branch: str | None) -> None:
    """Clone or update Archipelago and install its dependencies."""
    config = Config.load()
    if repo or branch:
        branch = _branch_for_run(config, repo, branch)
        config.repo_url = repo or config.repo_url
        config.branch = branch or config.branch
        config.save()
    try:
        with stage.stage_lock(Path(config.stage_dir), "updating Archipelago"):
            _do_stage(config)
    except stage.StageError as e:
        raise _fail(e) from e


@gen.command("fetch")
@click.argument("room")
def fetch_cmd(room: str) -> None:
    """Download a room's YAMLs and apworlds. ROOM is the room's URL or ID."""
    config = Config.load()
    ref = _room(room, config)
    room_id = ref.room_id
    try:
        with _client(ref.lobby_url or "") as client:
            _do_fetch(config, client, room_id)
    except LobbyError as e:
        raise _fail(e) from e


def _check_roms(staged_path: Path, games: set[str], rom_dir: Path) -> None:
    needs = roms.check_roms(staged_path, games, rom_dir)
    for need in needs:
        if not need.missing:
            ui.info(f"ROM for {escape(', '.join(need.games))}: {escape(need.path or '')}")
    missing = [n for n in needs if n.missing]
    if missing:
        listed = "\n".join(f"  {roms.describe(n)}" for n in missing)
        raise click.ClickException(
            f"The room can't generate without these ROMs, which aren't in {rom_dir}:\n{listed}\n"
            "Put them in that folder (any file name), or pass --roms with the folder they're in."
        )


@gen.command("run")
@click.argument("room", required=False)
@click.option("--yamls", "yamls_zip", type=click.Path(dir_okay=False, exists=True, path_type=Path),
              help="Generate from this zip of YAMLs instead of a lobby room, without logging in: the room "
                   "page's Download all YAMLs.")
@click.option("--apworlds", "apworlds_zip", type=click.Path(dir_okay=False, exists=True, path_type=Path),
              help="With --yamls, the zip of apworlds to generate with: the room's Download all apworlds. "
                   "Leave it out if the room only has Archipelago's own games.")
@click.option("--seed", type=int, help="Seed to generate with. Parallel generations use the seeds after it.")
@_PARALLEL
@_META
@_LIMITS
@_NO_LIMITS
@_SPOILER
@_NO_BALANCING
@_REPO_FOR_RUN
@click.option("--branch", help="Branch to generate with this time, instead of the saved one. Not saved. "
                               "With --repo alone, that repository's default branch.")
@click.option("--no-stage", is_flag=True, help="Use the stage as it is, without updating it.")
@click.option("--output", type=click.Path(file_okay=False, path_type=Path),
              help="Folder to put this run's generations in. Defaults to the room's run folder.")
@click.option("--roms", "rom_dir", type=click.Path(file_okay=False, path_type=Path),
              help="Folder with the ROMs games like A Link to the Past need to generate. "
                   "Defaults to the roms folder in the tool's data folder.")
def run_cmd(room: str | None, yamls_zip: Path | None, apworlds_zip: Path | None, seed: int | None,
            parallel: int | None, meta_path: Path | None,
            limits_path: Path | None, no_limits: bool, spoiler: int, no_balancing: bool, repo: str | None,
            branch: str | None, no_stage: bool, output: Path | None, rom_dir: Path | None) -> None:
    """Update the stage, download ROOM, and generate it. ROOM is the room's URL or ID.

    Or instead of ROOM, give --yamls and --apworlds: the zips from the room's page, which need no login.

    With --parallel N, runs N generations at once, each with its own seed, and shows each one's
    progress, CPU and memory. The exit code is 0 if at least one succeeded.
    """
    parallel = parallel or 1
    asked = _community_files(meta_path, limits_path, no_limits)
    if no_stage and (repo or branch):
        raise click.UsageError("--no-stage uses the stage as it is, so it can't go with --repo or --branch.")
    if room and yamls_zip:
        raise click.UsageError("Give a room or --yamls, not both.")
    if not room and not yamls_zip:
        raise click.UsageError("Give the room's URL or ID, or --yamls with the zip of its YAMLs.")
    if apworlds_zip and not yamls_zip:
        raise click.UsageError("--apworlds goes with --yamls: a room's apworlds come from the lobby.")
    config = Config.load()
    ref = _room(room, config) if room else None
    batch = None
    # Held from updating the stage until the generations end; let go of on any way out
    held = contextlib.ExitStack()
    try:
        doing = f"generating room {ref.room_id}" if ref else f"generating {yamls_zip.name if yamls_zip else '?'}"
        held.enter_context(stage.stage_lock(Path(config.stage_dir), doing))
        resolved = asked.resolve(config)
        for warning in resolved.warnings:
            ui.warn(escape(warning))
        ui.info(f"Meta file: {escape(resolved.meta.description)}")
        ui.info(f"Option limits: {escape(resolved.limits.description) if resolved.limits else 'none'}")
        if ref is None:
            assert yamls_zip is not None
            staged_path = _staged(config, no_stage, repo, branch)
            files = pipeline.unpack_local(yamls_zip, apworlds_zip, Path(config.runs_dir))
            ui.ok(f"Unpacked {ui.plural(files.yaml_count, 'YAML')} and {ui.plural(len(files.apworlds), 'apworld')} "
                  f"to {escape(str(files.run_dir))}")
        else:
            with _client(ref.lobby_url or "") as client:
                client.check_login()
                staged_path = _staged(config, no_stage, repo, branch)
                files = _do_fetch(config, client, ref.room_id)

        prepared = pipeline.prepare_generation(staged_path, files, resolved.meta.path, resolved.limits_path)
        ui.info(escape(pipeline.describe_apworlds(prepared.apworlds)))
        for warning in pipeline.preparation_warnings(prepared):
            ui.warn(escape(warning))
        filtered = prepared.meta
        for game, option in filtered.dropped_options:
            ui.warn(f"Left out meta option {escape(game)}: {escape(option)}, which this world doesn't have")
        for limit in prepared.limits.described:
            ui.info(f"Option limit: {escape(limit)}")
        _check_roms(staged_path, prepared.games, rom_dir or Path(config.rom_dir))

        if no_balancing:
            ui.info("Progression balancing is off for these generations")
        batch = new_batch(staged_path, files.players_dir, output or files.run_dir / "generations", parallel, seed,
                          prepared.limits_path, spoiler, progression_balancing=not no_balancing)
        ui.info(f"Starting {ui.plural(parallel, 'generation')} in {escape(str(batch.folder))}")
        with view.LiveView() as on_update:
            run_batch(batch, on_update)
    except KeyboardInterrupt:
        ui.console.print()
        if batch is not None:
            view.print_summary(batch)
            ui.info(f"Record: {escape(str(batch.folder / 'generations.json'))}")
        ui.warn("Cancelled.")
        sys.exit(130)
    except NotLoggedIn as e:
        raise click.ClickException(str(e)) from e
    except CommunityFileError as e:
        raise click.ClickException(str(e)) from e
    except (LobbyError, stage.StageError, pipeline.LocalFilesError) as e:
        raise _fail(e) from e
    except zipfile.BadZipFile as e:
        raise click.ClickException(f"A file from the lobby isn't a valid zip: {e}. Run it again to download it again.") from e
    except OSError as e:
        raise click.ClickException(f"Couldn't read or write a file: {e}") from e
    finally:
        held.close()

    view.print_summary(batch)
    for change in batch.limits_applied():
        ui.info(f"Option limit applied: {escape(change)}")
    for g in batch.succeeded:
        ui.ok(f"Generation {g.number}: seed {g.seed_name or '?'} in {view.duration(g.elapsed)}: "
              f"{escape(str(g.output_zip))}")
    ui.info(f"Record: {escape(str(batch.folder / 'generations.json'))}")
    if not batch.succeeded:
        raise click.ClickException(f"None of the {ui.plural(parallel, 'generation')} succeeded.")
