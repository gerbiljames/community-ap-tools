# Patches for apworlds

[`patches/`](../patches) holds fixes for games' apworlds that a Community AP needs before the game itself has them, such as a world that takes minutes to generate in a big room. `cap` downloads them from `main` on each run, as it does the [meta file](meta-and-limits.md), and applies the ones for the room's games to the run's own copy of the apworlds. The checkout, the room's files and other runs aren't changed.

`cap` says which patches it applied, and `generations.json` records them in `patches_applied`. To generate with the room's apworlds as they are, pass `--no-patches` to `cap gen` or `cap gen run`, or turn them off in the wizard's settings.

## When a patch can't be applied

The world generates without it, and `cap` warns and says why:

- the room has a different version of the apworld than the patch is for
- the diff doesn't fit the apworld's files
- this branch of Archipelago has its own copy of the game, since patches are only for apworlds
- the patch couldn't be downloaded, and no earlier download was saved

Patches for games that nobody in the room plays aren't mentioned.

## Adding a patch

`patches/patches.yaml` lists them:

```yaml
Skyward Sword:
  - name: skip unused hint calculations
    versions: ["0.5.6"]
    file: skyward-sword-0.5.6-pr57.patch
    source: https://github.com/Battlecats59/SSArchipelago/pull/57
```

- **`name`:** what the patch does, shown when it's applied.
- **`versions`:** the apworld versions it's for: the `world_version` in their `archipelago.json`, in quotes. Many apworlds don't have one. For those, use `sha256` instead, with a list of the hashes of the whole `.apworld` files. An entry can have both.
- **`file`:** the diff, in the same folder.
- **`source`:** optional, where the patch came from.

The diff is an ordinary unified diff, with paths like `ss/rando/HintPlacement.py` inside the apworld. One from the game's own repository, with `worlds/` before that, works as it is, so you can save an upstream pull request with `gh pr diff`. Line endings don't matter. Binary files can't be patched.

When a new version of the apworld comes out:

- If the same diff still fits, add the version to `versions`.
- If it needs a different diff, add another entry with the same `name`.
- If the fix is in the new version, leave the entry alone until nobody uses the old one. Until then, `cap` warns that the patch isn't for the new version.

Give a changed diff a new file name. GitHub can take about 5 minutes to serve a changed file, and the list and the diffs don't change over together.

CI checks that each patch fits the versions it lists and that the patched world loads, for versions in the [Archipelago index](https://github.com/ionium-ap/Archipelago-index), but not that it generates. Test a patch before pushing it, with a room or zips that have the game:

```sh
cap gen run --yamls Y.zip --apworlds A.zip --patches patches
```

## What belongs here

- **A patch should change how a world generates, not what it generates.** Players still use the apworld without the patch.
- **Patches are code that runs on the computer of everyone who uses `cap`,** as soon as they're on `main`, so review one as you would a change to `cap`.
- **Send the fix to the game's own repository too,** so the patch can go once a version with the fix is out.
