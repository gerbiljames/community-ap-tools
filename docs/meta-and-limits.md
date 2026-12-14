# The meta file and option limits

[`meta.yaml`](../meta.yaml) and [`limits.yaml`](../limits.yaml) at the root of this repository are the Community AP meta file and option limits. `cap` downloads both from `main` on each run, so a change to either reaches everyone's `cap` without a new release. The last downloads are kept in the data folder, and used if a download fails. `--meta FILE` and `--limits FILE` use other files for one run, and `--no-limits` generates with the worlds as they are.

## Option limits

Option limits set the lowest and highest value a number option may take while `cap` generates, which the meta file can't express:

```yaml
Jigsaw:
  number_of_pieces:
    max: 500
```

Each option takes a `min`, a `max` or both. Limits only work with number options; to fix the value of a yes/no, choice or list option, use the meta file. While generating, the option's range is narrowed to the limit, so random values roll within it, and a YAML asking for a value outside it gets the nearest allowed value instead of failing. `cap` lists each value it changed after the run, and so do each generation's log and `generations.json`. The lobby still checks YAMLs against the worlds' own ranges, so players can still ask for more.
