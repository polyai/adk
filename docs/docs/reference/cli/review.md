---
title: poly review
description: Reference for the `poly review` command.
---

# `poly review`

Create a GitHub Gist of Dialog Studio project changes to share for review. `poly review` requires a subcommand, and a GitHub personal access token with the `gist` scope in the `GITHUB_ACCESS_TOKEN` environment variable.

Examples:

~~~bash
poly review create
poly review create --before main --after feature-branch
poly review list
poly review delete
~~~

## `poly review create`

Create a review gist comparing project versions. With no arguments, it compares your local project against the remote version (local vs remote). Pass `staging`, `live` or a version hash as the positional argument to compare that version with the version before it. Pass `--before` and `--after` to compare two branches or versions directly. A branch name works only with `--before` and `--after`. The syntax matches the [`poly diff` command](diff.md).

Examples:

~~~bash
poly review create
poly review create version-hash-1
poly review create --before main --after feature-branch
poly review create --before live --after feature-branch
poly review create --before version-hash-1 --after version-hash-2
~~~

The gist is created privately on GitHub, with one `.diff` file per changed resource file.

| Argument | Description |
|---|---|
| `hash` | `staging`, `live` or a version hash, compared with the version before it. Omit to use `--before`/`--after` instead. |

| Flag | Description |
|---|---|
| `--before` | Name of the original branch or version to compare from. |
| `--after` | Name of the branch or version to compare to. |
| `--files` | List of specific files to show changes for. If omitted, shows all changed files. |

`--json` output shape:

~~~json
{ "success": true, "link": "https://gist.github.com/..." }
~~~

With no changes to review, it prints `{ "success": true, "message": "No changes to review." }`.

On a GitHub API/network error, the command exits non-zero:

~~~json
{ "success": false, "message": "..." }
~~~

## `poly review list`

Interactively select a review gist and open it in the browser.

Examples:

~~~bash
poly review list
~~~

With `--json`, the command prints the gists instead of opening the picker. The output is a JSON array (not an object) of gist entries:

~~~json
[
  {
    "id": "...",
    "description": "Poly ADK: account/project: local → remote",
    "created_at": "2024-01-01T00:00:00Z",
    "html_url": "https://gist.github.com/..."
  }
]
~~~

On a GitHub API/network error, it falls back to the standard `{ "success": false, "message": "..." }` object.

## `poly review delete`

Interactively select and delete one or more review gists. Use `--id` to delete a specific gist directly without an interactive prompt.

Examples:

~~~bash
poly review delete
poly review delete --id GIST_ID
poly review delete --id GIST_ID --json
~~~

| Flag | Description |
|---|---|
| `--id` | Gist ID (or its first 7 characters) to delete directly, skipping the interactive prompt. |

Without `--id`, an interactive checkbox prompt runs to select gists. With `--json`, `--id` is required.

`--json` output shape:

~~~json
{ "success": true }
~~~
