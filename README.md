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
2. **Room:** asks for the room's URL, copied from your browser on the room's page. The URL says which lobby the room is on, so there's no lobby question. Once a lobby has been used, the room's ID alone works too.
3. **Log in:** if you aren't logged in to that lobby, logs you in with Discord in your browser.
4. **Check:**
   - Asks which branch of Archipelago to generate with. It defaults to `community-ap`, and branch names complete as you type.
   - Shows the room's games and YAML count, and warns about anything odd, such as the room being on a different AP version than the branch. Then it asks you to confirm.
   - Asks how many generations to run in parallel (see below).
5. **Archipelago:** clones that branch, or updates or switches the checkout to its newest commit, and installs its dependencies into a Python env.
6. **Download:** downloads the room's YAMLs and apworlds from the lobby.
7. **Generate:**
   - Installs the apworlds the room's games need into `custom_worlds`, writes the meta file, and applies the option limits while generating.
   - Checks the ROMs the room's games need (see below), and asks for any it can't find.
   - Runs the generations, showing each one's progress, CPU and memory.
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

To stop one generation while the others carry on, type its number and press Enter (Backspace and Esc correct a typo). It gets 5 seconds to exit before it's killed, and shows as cancelled. Ctrl-C stops every generation. Either way, any processes a generation started are stopped with it. `cap gen run` exits with 0 if at least one generation succeeded.

### ROMs

A few games can't generate without their original ROM: on Archipelago 0.6.8 these are A Link to the Past, Lufia II, Mega Man Battle Network 3, Ocarina of Time, Super Mario World, Secret of Evermore, The Legend of Zelda and Yoshi's Island. Apworlds can need one too. Most other ROM games, such as Super Metroid or Pokemon Emerald, only need theirs when the player patches it, so generating needs nothing.

Keep your ROMs in `~/.local/share/community-ap-tools/roms/`, with any file names. Before generating, `cap`:

1. Works out which ROMs the room's games need. A game needs one when its world has a ROM setting and its own pre-generation check fails without that file.
2. Matches the files in the folder with Archipelago's own check for each ROM, which compares the file's MD5 with the versions it accepts.
3. Writes the matches into the stage's `host.yaml`.

When a ROM is missing, the wizard says which game needs which ROM, and asks for the file. A file that matches is copied into the ROM folder for next time. `cap gen run` stops with the list of missing ROMs instead; `--roms DIR` uses another folder.

Generations run with Archipelago's file picker turned off, so a missing file fails straight away rather than opening a window for each generation.

### Without the wizard

The same steps are available one at a time, for scripts:

```sh
cap login <room URL or lobby URL>                 # log in with Discord, through the browser
cap gen stage                                     # clone or update Archipelago, install its dependencies
cap gen fetch <room URL or ID>                    # download the room's YAMLs and apworlds
cap gen run <room URL or ID> [--parallel N] [--seed N] [--meta FILE] [--limits FILE | --no-limits] [--roms DIR] [--no-stage] [--output DIR]
cap logout                                        # log out on the lobby too
```

The lobby comes from the room's URL. A bare room ID uses the last lobby used.

The repository defaults to `https://github.com/gerbiljames/Archipelago-Crystal.git`.

- **Any branch works:** the wizard asks for one each run. `cap gen --branch NAME` skips the question.
- **Changing the saved repo and branch:** `cap gen stage --repo URL --branch NAME` changes the repository, and the branch that `cap gen stage` and `cap gen run` use, and saves both.
- **One checkout:** the tool keeps a single checkout, so moving to another branch switches it, and reinstalls dependencies if that branch needs different ones.

## How generation works

`cap` runs `Generate.py` the way the lobby's own generator does (`ap-worker/gen_wq.py` in Archipelago-lobby):

- **YAMLs:** every YAML in the room, from `/room/<id>/yamls`.
- **apworlds:** the ones the room's manifest resolves to, from `/room/<id>/worlds/download_all`. That's usually the whole index, so only the apworlds for the room's games are installed in the stage's `custom_worlds`, replacing the previous room's: loading all of them makes each generation about 4 times slower and heavier on memory.
  - An apworld's game comes from its `archipelago.json`, a Manual world's `data/game.json`, or the `game = "..."` lines in its code. Ones that don't show it are installed anyway.
  - If a room game still has no world, every apworld is installed after all.
  - Worlds already in the branch aren't in that zip, so the branch's own copy is used.
- **Meta file:** only the sections for the room's games are kept. `Generate.py` stops on a section for a game that isn't installed, and warns about every other game's section for every YAML. Options a world doesn't have are left out too, with a warning.
- **Option limits:** only the limits for the room's games apply. One naming an option the world doesn't have, or one that isn't a number, is left out with a warning.
- **Options:**
  - `--spoiler 1`
  - plando for bosses, items, connections and texts
  - allow-quantity off
  - server options from the stage's `host.yaml` defaults, plus the ROM paths

### The meta file and option limits

[`meta.yaml`](meta.yaml) and [`limits.yaml`](limits.yaml) at the root of this repository are the Community AP meta file and option limits. `cap` downloads both from `main` on each run, so a change to either reaches everyone's `cap` without a new release. The last downloads are kept in the data folder, and used if a download fails. `--meta FILE` and `--limits FILE` use other files for one run, and `--no-limits` generates with the worlds as they are.

Option limits set the lowest and highest value a number option may take while `cap` generates, which the meta file can't express:

```yaml
Jigsaw:
  number_of_pieces:
    max: 500
```

Each option takes a `min`, a `max` or both. While generating, the option's range is narrowed to the limit, so random values roll within it, and a YAML asking for a value outside it gets the nearest allowed value instead of failing. `cap` lists each value it changed after the run, and so do each generation's log and `generations.json`. The lobby still checks YAMLs against the worlds' own ranges, so players can still ask for more.

## Where things go

| What | Where (Linux) |
|---|---|
| Settings (`config.json`) | `~/.config/community-ap-tools/` |
| Login tokens, read-only (`credentials.json`, mode 600) | `~/.config/community-ap-tools/` |
| Archipelago checkout and its `.venv` | `~/.local/share/community-ap-tools/archipelago/` |
| Each room's YAMLs, apworlds and generations | `~/.local/share/community-ap-tools/runs/<room id>/` |
| ROMs | `~/.local/share/community-ap-tools/roms/` (`rom_dir` in `config.json`) |
| The last downloaded meta file and option limits | `~/.local/share/community-ap-tools/community/` (downloaded from `community_url` in `config.json`) |

The checkout belongs to the tool. Every update resets it to the branch on the remote, so anything edited in it by hand is lost. Set `CAP_CONFIG_DIR` and `CAP_DATA_DIR` to use other folders.

## Logging in

The lobby only does Discord login in a browser, so `cap login` uses the browser flow other command line tools use: OAuth 2.0 for native apps (RFC 8252) with PKCE, done with [Authlib](https://authlib.org):

1. `cap` listens on `127.0.0.1` and opens the lobby's `/auth/tool/authorize` page.
2. You log in with Discord there if you aren't already. The page names the login ("cap on <your computer>") and you confirm.
3. The lobby sends your browser back to `cap` with a one-time code, valid for two minutes.
4. `cap` exchanges the code for a token, with a secret that never went through the browser, and keeps the token in `credentials.json`.

The token can only read: `cap` can see the rooms, YAMLs and apworlds you can see, but can't change anything on the lobby. It stops working once it hasn't been used for 90 days. To end it sooner:

- `cap logout` revokes it on the lobby (RFC 7009) and deletes it here. Logging in again also logs out the login it replaces.
- The lobby's **Tool logins** page (`/auth/tokens`, in the menu) lists your tools' logins and can log any of them out, for example one on a computer you no longer have.

This needs a lobby with these routes (the `cli-login` branch of Archipelago-lobby).

## Development

```sh
uv sync
uv run pytest
```

New tools go in their own subpackage under `src/community_ap_tools/`, with a command group added in `cli.py`. They can reuse `lobby/` (login, lobby client), `config.py` and `ui.py`.
