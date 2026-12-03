---
title: poly push
description: Reference for the `poly push` command.
---

# `poly push`

Push local changes to Agent Studio to the current branch. If you are on the main branch, it will automatically create a new branch.

Before pushing, it will pull and merge the remote changes. If any merge conflicts appear it will stop you from pushing.

Examples:

~~~bash
poly push
poly push --dry-run
poly push --skip-validation
poly push --force
poly push --format
poly push --include-rtc --rtc-env live
~~~

If Agent Studio rejects the push, the command prints the reason it gave.

A field in a YAML file that the ADK does not read, such as a misspelt one, is not pushed. The command warns with the file and the field names.

| Flag | Description |
|---|---|
| `--force`, `-f` | Force push the project, overwriting remote changes. |
| `--skip-validation` | Skip validation of the project before pushing. |
| `--dry-run` | Perform a dry run of the push without actually sending changes. |
| `--format` | Run [`poly format`](./format.md) over the project before pushing. |
| `--include-rtc` | Also push [Real-Time Configuration](./rtc.md). Defaults to the `sandbox` environment; use `--rtc-env` to override. |
| `--rtc-env` | RTC environment to push to. Requires `--include-rtc`. Choices: `sandbox`, `pre-release`, `live`. Defaults to `sandbox`. |

!!! info "`--rtc-env` without `--include-rtc`"

    Passing `--rtc-env` without `--include-rtc` has no effect — the CLI prints a warning and pushes normally without touching RTC.

`--json` output shape:

~~~json
{
  "success": true,
  "code": "pushed",
  "message": "...",
  "dry_run": false
}
~~~

`"code"` names the outcome, so a script need not match on `"message"`:

| `"code"` | Meaning |
|---|---|
| `pushed` | The changes were pushed. |
| `dry_run` | `--dry-run` found changes and pushed nothing. |
| `no_changes` | There was nothing to push. `"success"` is `true` and `"message"` is `"No changes detected"`. |
| `merge_conflicts` | The pull before the push left merge conflicts. |
| `validation_failed` | Local validation failed. |
| `platform_error` | Agent Studio rejected the push. |

A failed push exits non-zero.

`"ignored_fields"` is added when a file has fields the ADK does not read. It maps each file, relative to the project root, to those fields. A field of an entry in a shared file is prefixed with where the entry sits, e.g. `entities.customer_name.typo`. It can accompany any code but `merge_conflicts`, so an edit that only adds an unknown field gives `no_changes` and names the field:

~~~json
{
  "success": true,
  "code": "no_changes",
  "message": "No changes detected",
  "dry_run": false,
  "ignored_fields": {
    "test_suite/greeting.yaml": ["simulatd_at"]
  }
}
~~~

`"switched_to"` and `"new_branch_id"` are added if pushing from `main` created and switched to a new branch. `"rtc"` is added when `--include-rtc` is passed, containing the result of the RTC push.
