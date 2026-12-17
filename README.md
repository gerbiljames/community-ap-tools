# community-ap-tools

`cap` is a command line tool for generating Community APs. It downloads a Community AP's YAMLs and apworlds from its lobby room, generates it with any branch of Archipelago, and can run several generations at once.

![cap generating a room, with three generations running in parallel](docs/screenshot.png)

## Install

You need [uv](https://docs.astral.sh/uv/) and git.

```sh
uv tool install git+https://github.com/gerbiljames/community-ap-tools
```

To update:

```sh
uv tool upgrade community-ap-tools
```

## Generate a room

```sh
cap
```

`cap` walks you through it: paste the room's URL and log in with Discord in your browser (or give the zips from the room's page instead), pick a branch and how many generations to run, change the generation settings if you want to, and it does the rest. Each question has a default, so pressing Enter all the way through generates the room the usual way. Each generation's output zip, with the spoiler inside, goes in the room's folder in `cap`'s data folder ([where things go](docs/files.md)).

The same steps are available one at a time, for scripts:

```sh
cap login <room URL or lobby URL>           # log in with Discord, through the browser
cap gen stage                               # clone or update Archipelago, install its dependencies
cap gen fetch <room URL or ID>              # download the room's YAMLs and the apworlds they use
cap gen run <room URL or ID>                # all of the above, then generate
cap gen run --yamls Y.zip --apworlds A.zip  # generate from a room's zips, without logging in
cap logout                                  # log out, on the lobby too
```

`cap gen run --help` lists its options, such as `--parallel N`, `--seed N` and `--spoiler N`.

## More

- [Generating a room](docs/generating.md): the steps, parallel generations, ROMs, and what `cap` does before generating
- [The meta file and option limits](docs/meta-and-limits.md): the community settings every generation uses, kept in this repository
- [Patches for apworlds](docs/patches.md): fixes for games' apworlds that `cap` applies before generating, and how to add one
- [Logging in](docs/logging-in.md): how `cap` logs in to the lobby, and how to log it out
- [Where things go](docs/files.md): `cap`'s settings, downloads and generations on disk

## Development

```sh
uv sync
uv run pytest
```

CI runs the tests, and checks `meta.yaml`, `limits.yaml` and the patches [against the games' worlds](docs/meta-and-limits.md#checking-a-change).

To install your checkout as `cap`: `uv tool install --reinstall --from . community-ap-tools`, or run it with `uv run cap`.

New tools go in their own subpackage under `src/community_ap_tools/`, with a command group added in `cli.py`. They can reuse `lobby/` (login, lobby client), `config.py` and `ui.py`.
