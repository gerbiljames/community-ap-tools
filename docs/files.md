# Where things go

| What | Where (Linux) |
|---|---|
| Settings (`config.json`) | `~/.config/community-ap-tools/` |
| Login tokens, read-only (`credentials.json`, mode 600) | `~/.config/community-ap-tools/` |
| Each branch's Archipelago checkout and its `.venv` | `~/.local/share/community-ap-tools/stages/<owner>__<repository>/<branch>/` |
| Each repository's git history, shared by its checkouts | `stages/<owner>__<repository>/.repo.git/` |
| Which `cap`s are using a checkout | `stages/<owner>__<repository>/<branch>.lock` |
| Each run's files and generations | `~/.local/share/community-ap-tools/runs/<room id>/generations/<date-time>/`, or `runs/local-<YAMLs zip name>-<hash>/generations/<date-time>/` for zips (see [what's inside](generating.md#several-generations-at-once)) |
| What `cap gen fetch` downloads | `~/.local/share/community-ap-tools/runs/<room id>/` |
| ROMs | `~/.local/share/community-ap-tools/roms/` (`rom_dir` in `config.json`) |
| The last downloaded meta file, host settings, option limits and patches | `~/.local/share/community-ap-tools/community/` (downloaded from `community_url` in `config.json`) |

The checkouts belong to the tool. Every update resets one to its branch on the remote, so anything edited in it by hand is lost. Nothing a run changes goes in a checkout. `~/.local/share/community-ap-tools/archipelago/` and its `archipelago.lock` files are from older versions, which kept one checkout, and can be deleted. Set `CAP_CONFIG_DIR` and `CAP_DATA_DIR` to use other folders.
