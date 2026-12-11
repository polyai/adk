---
title: poly diff
description: Reference for the `poly diff` command.
---

# `poly diff`

Show the changes made to the project. With no arguments, compares the local project against the last-synced remote version.

Examples:

~~~bash
poly diff
poly diff live
poly diff --before hash1 --after hash2
poly diff --files file1.yaml
~~~

The optional `hash` positional is a shorthand for `--after` and can't be combined with `--before` or `--after`. It takes `staging`, `live` or a version hash, and compares that version with the one before it: `poly diff live` shows what the current `live` deployment changed. Passing only `--before` compares that branch or version against the current local project; passing only `--after` works like the positional; passing both compares the two named branches or versions directly. A branch name works with `--before`, or with `--before` and `--after` together, but not as the positional or with `--after` alone.

| Argument | Description |
|---|---|
| `hash` | `staging`, `live` or a version hash, compared with the version before it. If not specified, it's inferred from `--before`/`--after`. |

| Flag | Description |
|---|---|
| `--files` | List of files to show changes for. If not specified, shows all changed files. |
| `--before` | Branch or version to compare from. If specified without `--after`, compares it against the current local project. |
| `--after` | Branch or version to compare to. If specified without `--before`, it takes `staging`, `live` or a version hash and compares it with the version before it. |

`--json` output shape:

~~~json
{
  "success": true,
  "diffs": {
    "path/to/file.yaml": "diff text..."
  }
}
~~~

When there are no changes to show, this becomes `{"success": true, "message": "No changes detected"}`.

See also [`poly status`](./status.md) for a summary of what changed, [`poly review`](./review.md) to generate a GitHub Gist of the changes and [`poly revert`](./revert.md) to discard changes.
