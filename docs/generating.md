# Generating a room

```sh
cap
```

`cap` walks you through generating a room step by step. Each question has a default, so pressing Enter all the way through generates the room the usual way:

1. **Tools:** checks that git and uv are installed.
2. **Room:** asks whether to generate from a lobby room or from zips (see [Without logging in](#without-logging-in)). For a room, asks for its URL, copied from your browser on the room's page. The URL says which lobby the room is on, so there's no lobby question. Once a lobby has been used, the room's ID alone works too.
3. **Log in:** if you aren't logged in to that lobby, logs you in through your browser. Zips need no login.
4. **Check:**
   - Asks which branch of Archipelago to generate with, from the saved repository: `gerbiljames/Archipelago-Crystal` unless you changed it (see [Lobby, repository and branch](#lobby-repository-and-branch)). It defaults to `community-ap`, and branch names complete as you type. `cap` names the repository wherever it shows the branch.
   - Shows the room's games and YAML count, and warns about anything odd, such as the room being on a different AP version than the branch. Then it asks you to confirm.
   - Asks how many generations to run in parallel (see [Several generations at once](#several-generations-at-once)).
   - Shows the settings it will generate with: progression balancing, the spoiler level, the option limits, the patches, and the seed. Answer yes to "Change any of these?" to change them for this run. The command line flags (`--no-progression-balancing`, `--spoiler N`, `--no-limits`, `--no-patches`, `--seed N`) set what it starts from.
5. **Archipelago:** clones that branch into its own checkout the first time, or updates its checkout to the newest commit, and installs its dependencies into a Python env (see [Several runs at once](#several-runs-at-once)).
6. **Download:** downloads the room's YAMLs and the apworlds they use from the lobby. With zips, they were unpacked at step 2 instead.
7. **Generate:**
   - Puts the apworlds the room's games need in the run's own Archipelago folder, applies the [patches](patches.md) for them, writes the [meta file](meta-and-limits.md), and applies the [option limits](meta-and-limits.md#option-limits) while generating.
   - Checks the ROMs the room's games need (see [ROMs](#roms)), and asks for any it can't find.
   - Runs the generations, showing each one's progress, CPU and memory.
8. **Done:** shows where each output zip is. The spoiler is inside each zip.

## Without logging in

Instead of a room, `cap` can generate from the two zips on a lobby room's pages, so you don't need to log in. Someone who can see the room downloads them:

- **YAMLs:** on the room's page, **Download all YAMLs**.
- **apworlds:** on the room's apworlds page, **Download all apworlds**. **Download used apworlds** is smaller and nearly always enough, but `cap` can't get the rest from the lobby if a game turns out to need them. A room with only Archipelago's own games doesn't need this one.

In the wizard, pick "Zips downloaded from a lobby room" at the Room step and give the paths. On the command line:

```sh
cap gen run --yamls yamls.zip --apworlds apworlds.zip
```

Everything else works as for a room. The zips don't say the room's AP version or whether it's locked, so `cap` can't warn about those. Each pair of zips gets its own folder in `runs`, named after the YAMLs zip, so running the same zips again puts that run in the same folder's `generations/`. Any zip of apworlds works, not just the lobby's.

## Several generations at once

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
- `generations.json`: the record of the run, with the checkout and commit it generated with, and each generation's result, seed, time, peak memory and CPU. It's written even if the run is stopped early.
- `Players/`: the YAMLs and the meta file it generated with
- `limits.json`: the option limits it applied, if any did
- `archipelago/`: Archipelago's folder for the run, with the apworlds it loaded in `worlds/` (patched, if any were), its `host.yaml`, and Archipelago's own logs

So the folder has what's needed to generate the same seed again. The room's zips and the apworlds it didn't use are deleted when the run ends. A run that stops before generating, say on a missing ROM, leaves no folder.

To stop one generation while the others carry on, type its number and press Enter (Backspace and Esc correct a typo). It gets 5 seconds to exit before it's killed, and shows as cancelled. Pressing Ctrl-C twice within 5 seconds stops every generation and quits; a third Ctrl-C kills any still exiting. When `cap`'s output isn't a terminal, such as in a script, one Ctrl-C is enough. Either way, any processes a generation started are stopped with it. `cap gen run` exits with 0 if at least one generation succeeded.

## ROMs

A few games can't generate without their original ROM: on Archipelago 0.6.8 these are A Link to the Past, Lufia II, Mega Man Battle Network 3, Ocarina of Time, Super Mario World, Secret of Evermore, The Legend of Zelda and Yoshi's Island. Apworlds can need one too. Most other ROM games, such as Super Metroid or Pokemon Emerald, only need theirs when the player patches it, so generating needs nothing.

Keep your ROMs in `~/.local/share/community-ap-tools/roms/`, with any file names. Before generating, `cap`:

1. Works out which ROMs the room's games need. A game needs one when its world has a ROM setting and its own pre-generation check fails without that file.
2. Matches the files in the folder with Archipelago's own check for each ROM, which compares the file's MD5 with the versions it accepts.
3. Writes the matches into the run's `host.yaml`.

When a ROM is missing, the wizard says which game needs which ROM, and asks for the file. A file that matches is copied into the ROM folder for next time. `cap gen run` stops with the list of missing ROMs instead; `--roms DIR` uses another folder.

Generations run with Archipelago's file picker turned off, so a missing file fails straight away rather than opening a window for each generation.

## Lobby, repository and branch

The lobby comes from the room's URL. A bare room ID uses the last lobby used.

`cap` saves a repository and branch, by default `community-ap` from `https://github.com/gerbiljames/Archipelago-Crystal.git`. It names the repository wherever it shows the branch.

- **Any branch works:** the wizard asks for one each run, defaulting to the saved one. `cap gen --branch NAME` skips the question.
- **Changing the saved repository and branch:** `cap gen stage --repo URL --branch NAME` saves both, for the wizard and `cap gen run`. With `--repo` alone, it saves that repository's default branch. For example, to generate with main Archipelago from now on:

  ```sh
  cap gen stage --repo https://github.com/ArchipelagoMW/Archipelago.git
  ```

- **Another repository for one run:** `--repo URL` on `cap gen` or `cap gen run` uses it this time without saving it. The wizard then asks which of its branches to use, defaulting to its default branch. `cap gen run --repo URL` uses that default branch unless you add `--branch NAME`.

## Several runs at once

You can run several `cap`s at once, on the same room or different ones, and with the same branch or different ones. None changes anything another is using:

- **A checkout for each branch:** each branch you generate with gets its own checkout and Python env, in `stages/<owner>__<repository>/<branch>/`. A repository's history is downloaded once and shared by its branches' checkouts. The first run on a branch takes a few minutes to set it up.
- **Its own Archipelago folder for each run:** the room's apworlds, `host.yaml` with the ROM paths, and Archipelago's logs go in the run's folder rather than in the checkout, so one run's apworlds never reach another's generations.
- **A checkout in use isn't updated:** a run updates its branch's checkout to the newest commit only if no other `cap` is generating with it. Otherwise it generates with the commit the checkout has, and warns how many commits behind the branch that is. `cap gen stage` does the same. The next run once the others have finished updates it.
- **Windows:** there, only one `cap` at a time can use each branch's checkout: another run on the same branch refuses to start until the first ends. Runs on different branches still run together.

Older versions of `cap` kept one checkout in `~/.local/share/community-ap-tools/archipelago/`. It isn't used any more, and you can delete it, along with `archipelago.lock` and `archipelago.lock.json` beside it.

## How generation works

`cap` downloads the room from the lobby, then runs Archipelago's `Generate.py` on it with these:

- **YAMLs:** every YAML in the room, from `/room/<id>/yamls`.
- **apworlds:** the ones for the games the room's YAMLs can roll, from `/room/<id>/worlds/download_used`. Only the apworlds for the room's games go in the run's Archipelago folder, also when generating from a zip of all of them: loading the whole index makes each generation about 4 times slower and heavier on memory.
  - An apworld's game comes from its `archipelago.json`, a Manual world's `data/game.json`, or the `game = "..."` lines in its code. Ones that don't show it are installed anyway.
  - If a room game still has no world, every downloaded apworld is loaded once to find which one holds it, and only the ones holding room games are kept.
  - If that doesn't find it either, `cap` downloads every apworld the room enables, from `/room/<id>/worlds/download_all`, and looks again. Zips have no such second try.
  - Worlds already in the branch aren't in that zip, so the branch's own copy is used.
- **[Patches](patches.md):** the community's fixes for the room's apworlds, each for particular versions. One that can't be applied is left out with a warning.
- **[Meta file](meta-and-limits.md):** only the sections for the room's games are kept. `Generate.py` stops on a section for a game that isn't installed, and warns about every other game's section for every YAML. Options a world doesn't have are left out too, with a warning.
- **[Option limits](meta-and-limits.md#option-limits):** only the limits for the room's games apply. One naming an option the world doesn't have, or one that isn't a number, is left out with a warning.
- **Python's `-O`,** as Archipelago's release builds run: a few locations being out of reach then only gets a warning rather than failing the whole generation, which in a room this big is usually what you want. A game that can't be beaten still fails it. `cap` warns after the run when a seed has locations out of reach; the log lists them under "Could not access required locations". `-O` also skips Archipelago's internal `assert` checks.
- **Options:**
  - the basic spoiler, without the playthrough, which adds time on big rooms. `--spoiler N` on `cap gen` or `cap gen run` picks another level: 0 none, 1 basic, 2 with the playthrough, 3 with paths to the items too.
  - progression balancing as each YAML sets it. `--no-progression-balancing` on `cap gen` or `cap gen run` skips it for every player, which is faster on big rooms, but progression items can end up late.
  - plando for bosses, items, connections and texts: Archipelago's default, plus items, which YAMLs in lobby rooms can use
  - everything else from Archipelago's `host.yaml` defaults, with the community's [host settings](meta-and-limits.md#host-settings) merged in, plus the ROM paths
