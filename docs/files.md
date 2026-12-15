# Where things go

| What | Where (Linux) |
|---|---|
| Settings (`config.json`) | `~/.config/community-ap-tools/` |
| Login tokens, read-only (`credentials.json`, mode 600) | `~/.config/community-ap-tools/` |
| Archipelago checkout and its `.venv` | `~/.local/share/community-ap-tools/archipelago/` |
| Which `cap` is using the checkout | `~/.local/share/community-ap-tools/archipelago.lock` and `archipelago.lock.json` |
| Each room's YAMLs, apworlds and generations | `~/.local/share/community-ap-tools/runs/<room id>/`, or `runs/local-<YAMLs zip name>-<hash>/` for zips |
| ROMs | `~/.local/share/community-ap-tools/roms/` (`rom_dir` in `config.json`) |
| The last downloaded meta file and option limits | `~/.local/share/community-ap-tools/community/` (downloaded from `community_url` in `config.json`) |

The checkout belongs to the tool. Every update resets it to the branch on the remote, so anything edited in it by hand is lost. Set `CAP_CONFIG_DIR` and `CAP_DATA_DIR` to use other folders.
