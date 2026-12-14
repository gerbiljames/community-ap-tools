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
3. **Room:** lobby admins pick the room from a list of open and recently closed rooms. Anyone else pastes the room's URL.
4. **Check:** shows the room's games and YAML count, and warns about anything odd, then asks you to confirm.
5. **Archipelago:** clones the `community-ap` branch, or updates it to its newest commit, and installs its dependencies into a Python env.
6. **Download:** downloads the room's YAMLs and apworlds from the lobby.
7. **Generate:** puts the apworlds in `custom_worlds`, writes the meta file, and runs `Generate.py`, showing its output as it goes.
8. **Done:** shows where the output zip is. The spoiler is inside the zip.

### Without the wizard

The same steps are available one at a time, for scripts:

```sh
cap login --lobby-url https://lobby.example.com   # log in with Discord, through the browser
cap gen stage                                     # clone or update Archipelago, install its dependencies
cap gen fetch <room URL or ID>                    # download the room's YAMLs and apworlds
cap gen run <room URL or ID> [--seed N] [--meta FILE] [--no-stage] [--output DIR]
cap logout
```

`cap gen stage --repo URL --branch NAME` changes which Archipelago is used and saves the choice. The default is the `community-ap` branch of `https://github.com/gerbiljames/Archipelago-Crystal.git`.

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
| Each room's YAMLs, apworlds, output and `generate.log` | `~/.local/share/community-ap-tools/runs/<room id>/` |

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
