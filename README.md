# community-ap-tools

Command line tools for running Community AP. There's one command, `cap`, with a command group per tool. For now the only tool generates a lobby room.

## Install

You need [uv](https://docs.astral.sh/uv/) and git.

```sh
uv tool install git+https://github.com/gerbiljames/community-ap-tools
```

To update to the newest version, run the same command with `--reinstall`.

To install from a local checkout instead, for example while changing the code:

```sh
uv tool install --reinstall --from ~/code/community-ap-tools community-ap-tools
```

You can also run it from the checkout with `uv run cap`.

## Generate a room

```sh
cap
```

`cap` walks you through generating a room step by step. Each question has a default, so pressing Enter all the way through generates the room the usual way:

1. **Tools:** checks that git and uv are installed.
2. **Lobby:** asks for the lobby URL the first time. If you aren't logged in, it logs you in with Discord in your browser.
3. **Room:** asks for the room's URL (or just its ID), copied from the room's page on the lobby.
4. **Check:**
   - Asks which branch of Archipelago to generate with. It defaults to `community-ap`, and branch names complete as you type.
   - Shows the room's games and YAML count, and warns about anything odd, such as the room being on a different AP version than the branch. Then it asks you to confirm.
   - Asks how many generations to run in parallel (see below).
5. **Archipelago:** clones that branch, or updates or switches the checkout to its newest commit, and installs its dependencies into a Python env.
6. **Download:** downloads the room's YAMLs and apworlds from the lobby.
7. **Generate:** puts the apworlds in `custom_worlds`, writes the meta file, and runs the generations, showing each one's progress, CPU and memory.
8. **Done:** shows where each output zip is. The spoiler is inside each zip.

### Several generations at once

A big room can take a long time to generate, and some seeds fail. So `cap` can run several generations at once, each with its own seed, and you keep whichever you want. Answer the wizard's question, or pass `--parallel N` (`-j N`) to `cap gen` or `cap gen run`. With `--seed S`, the generations use seeds S, S+1, S+2, and so on. Otherwise each gets a random seed.

While they run, a live table shows each generation's:

- status and elapsed time
- current CPU and memory
- peak memory
- latest line of output

A line above the table shows the whole machine's CPU and RAM.

CPU is per core, as in `top`: 100% means one core fully used. The CPU and memory figures cover each generation's whole process tree.

When they finish, a summary shows each generation's result, time, peak memory, average and peak CPU, and CPU time. Without a terminal, for example in a script or CI, `cap gen run` prints a line when each generation finishes, and a progress line every 30 seconds.

Each run goes in its own folder, `runs/<room id>/generations/<date-time>/`, with this inside:

- `gen-N/`: each generation's output zip and `generate.log`
- `generations.json`: the record of the run, with each generation's result, seed, time, peak memory and CPU. It's written even if the run is stopped with Ctrl-C.

Ctrl-C stops every generation, along with any processes they started. `cap gen run` exits with 0 if at least one generation succeeded.

### Without the wizard

The same steps are available one at a time, for scripts:

```sh
cap login --lobby-url https://lobby.example.com   # log in with Discord, through the browser
cap gen stage                                     # clone or update Archipelago, install its dependencies
cap gen fetch <room URL or ID>                    # download the room's YAMLs and apworlds
cap gen run <room URL or ID> [--parallel N] [--seed N] [--meta FILE] [--no-stage] [--output DIR]
cap logout
```

The repository defaults to `https://github.com/gerbiljames/Archipelago-Crystal.git`.

- **Any branch works:** the wizard asks for one each run. `cap gen --branch NAME` skips the question.
- **Changing the saved repo and branch:** `cap gen stage --repo URL --branch NAME` changes the repository, and the branch that `cap gen stage` and `cap gen run` use, and saves both.
- **One checkout:** the tool keeps a single checkout, so moving to another branch switches it, and reinstalls dependencies if that branch needs different ones.

## How generation works

`cap` runs `Generate.py` the way the lobby's own generator does (`ap-worker/gen_wq.py` in Archipelago-lobby):

- **YAMLs:** every YAML in the room, from `/room/<id>/yamls`.
- **apworlds:** the ones the room's manifest resolves to, from `/room/<id>/worlds/download_all`. They go in the stage's `custom_worlds`, replacing the previous room's. Worlds already in the branch aren't in that zip, so the branch's own copy is used.
- **Meta file:** sections for games that aren't installed are left out, because `Generate.py` stops on them. Options a world doesn't have are left out too, with a warning.
- **Options:**
  - `--spoiler 1`
  - plando for bosses, items, connections and texts
  - allow-quantity off
  - server options from the stage's `host.yaml` defaults

### The meta file

`src/community_ap_tools/generate/meta.yaml` is the Community AP meta file, copied byte for byte from [gist Eijebong/2fb5aebac73d20a01b617d0e0f7e5531](https://gist.github.com/Eijebong/2fb5aebac73d20a01b617d0e0f7e5531), revision `5c2baea` (updated 2026-04-22). Keep it identical to the gist: `tests/test_meta.py` checks its hash. To update it, copy the new revision, then update the hash in the test and the revision here. `--meta FILE` uses another file for one run.

## Where things go

| What | Where (Linux) |
|---|---|
| Settings (`config.json`) | `~/.config/community-ap-tools/` |
| Login tokens (`credentials.json`, mode 600) | `~/.config/community-ap-tools/` |
| Archipelago checkout and its `.venv` | `~/.local/share/community-ap-tools/archipelago/` |
| Each room's YAMLs, apworlds and generations | `~/.local/share/community-ap-tools/runs/<room id>/` |

The checkout belongs to the tool. Every update resets it to the branch on the remote, so anything edited in it by hand is lost. Set `CAP_CONFIG_DIR` and `CAP_DATA_DIR` to use other folders.

## Logging in

The lobby only does Discord login in a browser, so `cap login` uses the same browser flow that `gh auth login` uses:

1. `cap` listens on `127.0.0.1` and opens the lobby's `/auth/cli` page.
2. You log in with Discord there if you aren't already, and confirm.
3. The lobby sends your browser back to `cap` with a token, which `cap` keeps in `credentials.json`.

The token lets `cap` do anything you can do on the lobby. `cap logout` deletes it.

This needs a lobby that has the `/auth/cli` route (the `cli-login` branch of Archipelago-lobby).

## Development

```sh
uv sync
uv run pytest
```

New tools go in their own subpackage under `src/community_ap_tools/`, with a command group added in `cli.py`. They can reuse `lobby/` (login, lobby client), `config.py` and `ui.py`.
