---
title: poly pull
description: Reference for the `poly pull` command.
---

# `poly pull`

Pull the latest project configuration from Dialog Studio.

Examples:

~~~bash
poly pull
poly pull --force
poly pull --format
poly pull --include-rtc
~~~

Without `--force`, `poly pull` merges what changed in Dialog Studio into your files. When every resource of a type has been deleted in Dialog Studio, the ones you haven't changed are deleted locally, and the ones you have changed are kept, so your next `poly push` sends them back.

If the branch you are currently on no longer exists in Dialog Studio, `poly pull` automatically switches to the `main` branch and displays a warning message with the new branch name.

`poly pull` also refreshes the saved list of the region's language and ASR models when it's more than a day old. See [`poly library`](./library.md).

| Flag | Description |
|---|---|
| `--force`, `-f` | Force pull the project, overwriting all local changes. |
| `--format` | Format the files this pull writes. Files the pull leaves alone aren't formatted; run [`poly format`](./format.md) to format the whole project. |
| `--include-rtc` | Also pull [Real-Time Configuration](./rtc.md) for all environments. |

`--json` output shape:

~~~json
{
  "success": true,
  "files_with_conflicts": []
}
~~~

If the pull leaves merge conflicts, `"success"` is `false` and the command exits non-zero.

`"new_branch_name"` and `"new_branch_id"` are added if the current branch no longer existed and the CLI switched to `main`. `"rtc"` is added when `--include-rtc` is passed, containing the result of the RTC pull.
