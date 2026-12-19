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
from .wizard import MAX_PARALLEL, behind_warning, run_wizard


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


def _do_stage(checkout: stage.Checkout) -> stage.StageInfo:
    """Updates the checkout to its branch's newest commit, unless another cap is generating with it."""
    described = escape(describe_branch(checkout.branch, checkout.repo_url))
    with ui.spinner(f"Updating {described}…") as update:
        info = checkout.update(lambda what, _: update(what))
    ui.ok(f"{described} at {info.commit[:9]} {escape(info.subject)} [dim]({escape(str(info.path))})[/]")
    if info.behind:
        ui.warn(behind_warning(info, described))
    with ui.spinner("Checking Archipelago's dependencies…") as update:
        installed = checkout.ensure_env(on_line=update)
    ui.ok("Dependencies installed" if installed else "Dependencies up to date")
    return info


def _do_fetch(client: LobbyClient, room_id: str, run_dir: Path, staged: str | None) -> pipeline.RoomFiles:
    """Downloads the room into `run_dir`. `staged` is the Archipelago version it'll generate with."""
    info = client.room_info(room_id)
    ui.info(f"{escape(str(info.get('name', '?')))}: {len(info.get('yamls', []))} YAMLs, "
            f"AP {escape(str(info.get('ap_version', '?')))}")
    if staged and str(info.get("ap_version")) != staged:
        ui.warn(f"The room is on AP {escape(str(info.get('ap_version')))}, but the stage is on {escape(staged)}.")
    files = pipeline.fetch_room(client, room_id, run_dir)
    ui.ok(f"Downloaded {ui.plural(files.yaml_count, 'YAML')} and {ui.plural(len(files.apworlds), 'apworld')} "
          f"to {escape(str(files.run_dir))}")
    return files


def _staged(config: Config, no_stage: bool, repo: str | None, branch: str | None,
            held: contextlib.ExitStack) -> stage.StageInfo:
    """The checkout to generate with, updated unless --no-stage. It's held until `held` closes."""
    repo_url = repo or config.repo_url
    checkout = held.enter_context(stage.Checkout(Path(config.stages_dir), repo_url,
                                                 _branch_for_run(config, repo, branch) or config.branch))
    if no_stage:
        info = checkout.use_as_is()
        ui.info(f"Using {escape(describe_branch(info.branch, repo_url))} as it is: {info.commit[:9]} "
                f"{escape(info.subject)}")
        return info
    return _do_stage(checkout)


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
_HOST = click.option(
    "--host", "host_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Host settings to merge into Archipelago's default host.yaml, instead of the Community AP ones, "
         "which are downloaded.",
)
_NO_LIMITS = click.option("--no-limits", is_flag=True, help="Generate without the option limits.")


_PATCHES = click.option(
    "--patches", "patches_dir", type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Folder with a patches.yaml and its patches to use instead of the Community AP ones, which are "
         "downloaded: for testing a patch.",
)
_NO_PATCHES = click.option("--no-patches", is_flag=True,
                           help="Generate with the room's apworlds as they are, without the community's patches.")


def _community_files(meta_path: Path | None, limits_path: Path | None, no_limits: bool,
                     patches_dir: Path | None, no_patches: bool, host_path: Path | None) -> CommunityFiles:
    if limits_path and no_limits:
        raise click.UsageError("Use --limits or --no-limits, not both.")
    if patches_dir and no_patches:
        raise click.UsageError("Use --patches or --no-patches, not both.")
    return CommunityFiles(meta_path, limits_path, no_limits, patches_dir, no_patches, host_path)


@click.group("gen", invoke_without_command=True)
@_META
@_HOST
@_LIMITS
@_NO_LIMITS
@_PATCHES
@_NO_PATCHES
@click.option("--seed", type=int, help="Seed to generate with. Parallel generations use the seeds after it.")
@_PARALLEL
@_REPO_FOR_RUN
@click.option("--branch", help="Branch of Archipelago to generate with, instead of asking. Not saved.")
@_SPOILER
@_NO_BALANCING
@click.pass_context
def gen(ctx: click.Context, meta_path: Path | None, host_path: Path | None, limits_path: Path | None, no_limits: bool,
        patches_dir: Path | None, no_patches: bool, seed: int | None, parallel: int | None, repo: str | None, branch: str | None, spoiler: int,
        no_balancing: bool) -> None:
    """Generate a lobby room. Without a subcommand, walks you through it."""
    if ctx.invoked_subcommand is None:
        sys.exit(run_wizard(_community_files(meta_path, limits_path, no_limits, patches_dir, no_patches, host_path),
                            seed, parallel, branch, spoiler,
                            repo, progression_balancing=not no_balancing))


@gen.command("stage")
@click.option("--repo", help="Git URL of Archipelago to generate with. Saved for later runs.")
@click.option("--branch", help="Branch to generate with. Saved for later runs. With --repo alone, that "
                               "repository's default branch.")
def stage_cmd(repo: str | None, branch: str | None) -> None:
    """Clone or update the branch's checkout of Archipelago and install its dependencies."""
    config = Config.load()
    if repo or branch:
        branch = _branch_for_run(config, repo, branch)
        config.repo_url = repo or config.repo_url
        config.branch = branch or config.branch
    try:
        with stage.Checkout(Path(config.stages_dir), config.repo_url, config.branch) as checkout:
            _do_stage(checkout)
    except stage.StageError as e:
        raise _fail(e) from e
    if repo or branch:
        # Only once it's known to work, so a mistyped branch isn't saved
        config.save()


@gen.command("fetch")
@click.argument("room")
def fetch_cmd(room: str) -> None:
    """Download a room's YAMLs and the apworlds they use. ROOM is the room's URL or ID."""
    config = Config.load()
    ref = _room(room, config)
    room_id = ref.room_id
    try:
        with _client(ref.lobby_url or "") as client:
            checkout = stage.checkout_dir(Path(config.stages_dir), config.repo_url, config.branch)
            _do_fetch(client, room_id, pipeline.run_dir_for(Path(config.runs_dir), room_id),
                      pipeline.stage_version(checkout))
    except LobbyError as e:
        raise _fail(e) from e


def _check_roms(staged_path: Path, games: set[str], rom_dir: Path, user_dir: Path) -> None:
    needs = roms.check_roms(staged_path, games, rom_dir, user_dir)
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
@_HOST
@_LIMITS
@_NO_LIMITS
@_PATCHES
@_NO_PATCHES
@_SPOILER
@_NO_BALANCING
@_REPO_FOR_RUN
@click.option("--branch", help="Branch to generate with this time, instead of the saved one. Not saved. "
                               "With --repo alone, that repository's default branch.")
@click.option("--no-stage", is_flag=True, help="Use the branch's checkout as it is, without updating it.")
@click.option("--output", type=click.Path(file_okay=False, path_type=Path),
              help="Folder to make this run's folder in, which holds its files and generations. "
                   "Defaults to the room's generations folder.")
@click.option("--roms", "rom_dir", type=click.Path(file_okay=False, path_type=Path),
              help="Folder with the ROMs games like A Link to the Past need to generate. "
                   "Defaults to the roms folder in the tool's data folder.")
def run_cmd(room: str | None, yamls_zip: Path | None, apworlds_zip: Path | None, seed: int | None,
            parallel: int | None, meta_path: Path | None, host_path: Path | None,
            limits_path: Path | None, no_limits: bool, patches_dir: Path | None, no_patches: bool, spoiler: int, no_balancing: bool, repo: str | None,
            branch: str | None, no_stage: bool, output: Path | None, rom_dir: Path | None) -> None:
    """Update the stage, download ROOM, and generate it. ROOM is the room's URL or ID.

    Or instead of ROOM, give --yamls and --apworlds: the zips from the room's page, which need no login.

    With --parallel N, runs N generations at once, each with its own seed, and shows each one's
    progress, CPU and memory. The exit code is 0 if at least one succeeded.
    """
    parallel = parallel or 1
    asked = _community_files(meta_path, limits_path, no_limits, patches_dir, no_patches, host_path)
    if room and yamls_zip:
        raise click.UsageError("Give a room or --yamls, not both.")
    if not room and not yamls_zip:
        raise click.UsageError("Give the room's URL or ID, or --yamls with the zip of its YAMLs.")
    if apworlds_zip and not yamls_zip:
        raise click.UsageError("--apworlds goes with --yamls: a room's apworlds come from the lobby.")
    config = Config.load()
    ref = _room(room, config) if room else None
    batch = None
    work: Path | None = None
    # The checkout is held from picking it until the generations end; let go of on any way out
    held = contextlib.ExitStack()
    try:
        resolved = asked.resolve(config)
        for warning in resolved.warnings:
            ui.warn(escape(warning))
        ui.info(f"Meta file: {escape(resolved.meta.description)}")
        ui.info(f"Host settings: {escape(resolved.host.description)}")
        ui.info(f"Option limits: {escape(resolved.limits.description) if resolved.limits else 'none'}")
        ui.info(f"Patches: {escape(resolved.patches.description) if resolved.patches else 'none'}")
        if ref is None:
            assert yamls_zip is not None
            run_dir = pipeline.local_run_dir(Path(config.runs_dir), yamls_zip, apworlds_zip)
            staged = _staged(config, no_stage, repo, branch, held)
            work = pipeline.new_work_folder(output or run_dir / "generations")
            files = pipeline.unpack_local(yamls_zip, apworlds_zip, work)
            ui.ok(f"Unpacked {ui.plural(files.yaml_count, 'YAML')} and {ui.plural(len(files.apworlds), 'apworld')} "
                  f"to {escape(str(files.run_dir))}")
        else:
            # Open until the end too: preparing the generation may need more of the room's apworlds
            client = held.enter_context(_client(ref.lobby_url or ""))
            client.check_login()
            staged = _staged(config, no_stage, repo, branch, held)
            work = pipeline.new_work_folder(
                output or pipeline.run_dir_for(Path(config.runs_dir), ref.room_id) / "generations")
            files = _do_fetch(client, ref.room_id, work, pipeline.stage_version(staged.path))
        staged_path = staged.path

        prepared = pipeline.prepare_generation(
            staged_path, files, resolved.meta.path, resolved.limits_path, resolved.patches,
            on_fetch_all=lambda missing: ui.info(escape(pipeline.describe_fetch_all(missing))),
            host_path=resolved.host.path)
        ui.info(escape(pipeline.describe_apworlds(prepared.apworlds)))
        for warning in pipeline.preparation_warnings(prepared):
            ui.warn(escape(warning))
        for patch in prepared.patches.applied:
            ui.ok(escape(patch.describe()))
        filtered = prepared.meta
        for game, option in filtered.dropped_options:
            ui.warn(f"Left out meta option {escape(game)}: {escape(option)}, which this world doesn't have")
        for limit in prepared.limits.described:
            ui.info(f"Option limit: {escape(limit)}")
        _check_roms(staged_path, prepared.games, rom_dir or Path(config.rom_dir), files.user_dir)

        if no_balancing:
            ui.info("Progression balancing is off for these generations")
        batch = new_batch(staged_path, files.players_dir, files.run_dir, parallel, seed,
                          prepared.limits_path, spoiler, progression_balancing=not no_balancing,
                          user_dir=files.user_dir, commit=staged.commit,
                          patches=[p.to_dict() for p in prepared.patches.applied])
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
        if work is not None:
            pipeline.tidy_work_folder(work)

    view.print_summary(batch)
    for change in batch.limits_applied():
        ui.info(f"Option limit applied: {escape(change)}")
    for g in batch.succeeded:
        ui.ok(f"Generation {g.number}: seed {g.seed_name or '?'} in {view.duration(g.elapsed)}: "
              f"{escape(str(g.output_zip))}")
    ui.info(f"Record: {escape(str(batch.folder / 'generations.json'))}")
    if not batch.succeeded:
        raise click.ClickException(f"None of the {ui.plural(parallel, 'generation')} succeeded.")
