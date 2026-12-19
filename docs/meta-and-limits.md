# The meta file and option limits

[`meta.yaml`](../meta.yaml) and [`limits.yaml`](../limits.yaml) at the root of this repository are the Community AP meta file and option limits. `cap` downloads both from `main` on each run, so a change to either reaches everyone's `cap` without a new release. The last downloads are kept in the data folder, and used if a download fails. `--meta FILE` and `--limits FILE` use other files for one run, and `--no-limits` generates with the worlds as they are.

## Triggers in the meta file

A trigger in the meta file changes an option only when a player's YAML rolls a particular value, so it can make "clear" hints ambiguous while leaving "obscure" alone:

```yaml
Ship of Harkinian:
  triggers:
  - option_category: Ship of Harkinian
    option_name: hint_clarity
    option_result: clear
    options:
      Ship of Harkinian:
        hint_clarity: ambiguous
```

Archipelago on its own fails any YAML that leaves out the option a trigger checks. While generating, `cap` gives that option the game's default first, so the trigger works as if the YAML had set it, and the generation's log says so.

## Option limits

Option limits set the lowest and highest value a number option may take while `cap` generates, which the meta file can't express:

```yaml
Jigsaw:
  number_of_pieces:
    max: 500
```

Each option takes a `min`, a `max` or both. Limits only work with number options; to fix the value of a yes/no, choice or list option, use the meta file. While generating, the option's range is narrowed to the limit, so random values roll within it, and a YAML asking for a value outside it gets the nearest allowed value instead of failing. `cap` lists each value it changed after the run, and so do each generation's log and `generations.json`. The lobby still checks YAMLs against the worlds' own ranges, so players can still ask for more.

## Host settings

[`host.yaml`](../host.yaml) at the root of this repository has the Archipelago host settings for Community APs. `cap` downloads it on each run as it does the meta file, and merges it into the default `host.yaml` in the run's folder: settings it names replace the defaults, and the rest stay as they are. `--host FILE` uses another file for one run.

```yaml
server_options:
  hint_cost: 1
```

Archipelago saves `server_options` in the generated multiworld, for the server that hosts it to use. The options `cap` passes to `Generate.py` itself, such as the spoiler level, win over the ones here.

## Checking a change

CI checks every pull request and every push to `main`. To run the same check yourself, which takes a few minutes the first time:

```sh
uv run python scripts/check_worlds.py
```

It loads the newest version of each game from the [Archipelago index](https://github.com/ionium-ap/Archipelago-index), or from the branch of Archipelago `cap` generates with, and fails if:

- a game's name is wrong, or its world doesn't load
- no version of the game has an option. An option that only older versions have is fine, and is listed
- Archipelago wouldn't accept a value in the meta file, including the ones a trigger sets
- a limit isn't for a number option, or leaves no values
- a [patch](patches.md) doesn't fit a version it lists, or the patched world doesn't load

It doesn't generate anything, so it can't tell whether a room with these settings will.
