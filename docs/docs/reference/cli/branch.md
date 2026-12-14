---
title: poly branch
description: Reference for the `poly branch` command.
---

# `poly branch`

Manage project branches. `poly branch` requires a subcommand:

Examples:

~~~bash
poly branch list
poly branch create my-feature
poly branch switch my-feature
poly branch current
poly branch merge 'Merge feature branch'
poly branch delete
~~~

## `poly branch list`

List all branches in the project.

Examples:

~~~bash
poly branch list
poly branch list --archived
~~~

| Flag | Description |
|---|---|
| `--archived` | Show soft-deleted (archived) branches instead of active ones. |

`--json` output shape:

~~~json
{
  "current_branch": "my-feature",
  "branches": {
    "main": { "branchId": "..." },
    "my-feature": { "branchId": "...", "parentBranchId": "..." }
  }
}
~~~

With `--archived`, the shape is `{ "archived_branches": [...] }` instead.

## `poly branch current`

Show the current branch, and its parent branch if it isn't `main`.

Examples:

~~~bash
poly branch current
~~~

`--json` output shape:

~~~json
{ "current_branch": "my-feature", "parent_branch": "main" }
~~~

If your local checkout doesn't match a branch that still exists in Dialog Studio (it may have been deleted or merged), both fields are `null`.

## `poly branch create`

Create a new branch, sourced from your current branch by default. The source must be `main` or a branch made directly from `main`, such as a tagged staging branch; from anywhere deeper, switch first or pass `--from main`.

Examples:

~~~bash
poly branch create my-feature
poly branch create my-hotfix --env live
poly branch create my-hotfix --env live --force
poly branch create my-feature --from other-branch
~~~

| Argument | Description |
|---|---|
| `branch_name` | Name of the branch to create. Prompted for if omitted — required when `--json` is used. |

| Flag | Description |
|---|---|
| `--env`, `--environment` | Fill the new branch with a deployed environment's snapshot, replacing the state of the branch it was created from. Choices: `staging`, `live`. |
| `--from BRANCH` | Source the new branch from a different existing branch instead of your current one: `main`, or a branch made directly from `main`. Your files are pulled from that branch. |
| `--force`, `-f` | With `--env`, or `--from` a branch other than your current one, create the branch even if you have unpushed local changes. The pulled files replace them. |

When `--env live` or `--env staging` is specified:

- if you have unpushed local changes, the command fails unless `--force` is also passed
- the new branch is created from your current branch, or from the branch given with `--from`
- the version of the deployed environment is pulled into your local files
- that version is immediately pushed to the new branch, leaving a clean slate for hotfix changes

Created from your current branch, the new branch keeps your unpushed changes. Created `--from` a different branch, it holds that branch's content, so your files are pulled from it, as [`poly branch switch`](#poly-branch-switch) does: with unpushed changes the command fails unless `--force` is passed, which discards them.

!!! warning "Merging an `--env` branch can roll back `main`"

    With `--env staging` or `--env live`, the new branch holds the environment's snapshot, force-pushed over the state of the branch it was created from. Merging it back into `main` undoes any change made on `main` since that snapshot, and the merge goes live.

`--json` output shape:

~~~json
{
  "success": true,
  "base_branch_id": "...",
  "base_branch_name": "main",
  "new_branch_id": "...",
  "branch_name": "my-feature"
}
~~~

## `poly branch switch`

Switch to a different branch. Omit `branch_name` for an interactive picker.

Examples:

~~~bash
poly branch switch my-feature
poly branch switch my-feature --force
poly branch switch my-feature --format
poly branch switch my-feature --keep-files
poly branch switch "$(git branch --show-current)" --create --from main --keep-files
~~~

By default, switching replaces your project files with the target branch's state, and refuses if you have unpushed changes. `--keep-files` switches without touching your files, so the next `poly push` sends your working copy to the target branch. `--create` creates the branch if it doesn't exist, sourced the same way as [`poly branch create`](#poly-branch-create): from your current branch, or from the branch given with `--from`.

Together, they keep a project in a git repo on the Dialog Studio branch matching the git branch: after `git switch`, the last example tracks the branch of the same name, creating it from `main` if needed, without overwriting what git checked out.

| Argument | Description |
|---|---|
| `branch_name` | Name of the branch to switch to. Shown as an interactive picker if omitted — required when `--json` is used. |

| Flag | Description |
|---|---|
| `--force`, `-f` | Switch even if there are unpushed local changes, discarding them. |
| `--format` | Format the project after switching. |
| `--keep-files` | Switch without pulling the branch's state into your project files. Can't be combined with `--force` or `--format`. |
| `--create`, `-c` | Create the branch if it doesn't exist. |
| `--from BRANCH` | With `--create`, create a missing branch from this branch instead of the current one. |
| `--output-json-projection` | Include the full post-switch projection in the `--json` output. |

`--json` output shape:

~~~json
{ "success": true, "branch_name": "my-feature", "created": false }
~~~

`"created"` is `true` when `--create` made a new branch.

With `--output-json-projection`, a `"projection"` key containing the full project projection is added.

## `poly branch rename`

Rename the current branch. `main` cannot be renamed.

Examples:

~~~bash
poly branch rename new-name
~~~

| Argument | Description |
|---|---|
| `new_branch_name` | New name for the current branch. Prompted for if omitted — required when `--json` is used. |

`--json` output shape:

~~~json
{ "success": true, "old_branch_name": "my-feature", "new_branch_name": "renamed-feature" }
~~~

## `poly branch delete`

Interactively select and delete one or more branches. `main` cannot be deleted.

- Run without arguments to open an interactive checkbox prompt for selecting branches to delete.
- Pass a branch name directly to skip the interactive prompt and delete that branch after confirmation.

Examples:

~~~bash
poly branch delete
poly branch delete my-feature
~~~

| Argument | Description |
|---|---|
| `branch_name` | Name of the branch to delete directly, skipping the interactive picker. Deleting still asks for confirmation unless `--json` is used. |

`--json` output shape — single branch:

~~~json
{ "success": true, "switched_to": "main" }
~~~

`"switched_to"` is only present when the deleted branch was your current branch. Multi-select delete (no `branch_name`) reports a count instead:

~~~json
{ "success": true, "deleted": 2, "switched_to": "main" }
~~~

## `poly branch restore`

Restore a soft-deleted branch from the archive. Archived branch names aren't unique, so restoring by ID is required in non-interactive use — find IDs with [`poly branch list --archived`](#poly-branch-list).

Examples:

~~~bash
poly branch restore
poly branch restore <branch_id>
~~~

| Argument | Description |
|---|---|
| `branch_id` | ID of the archived branch to restore. Shown as an interactive picker if omitted — required when `--json` is used. |

`--json` output shape:

~~~json
{ "success": true, "branch_id": "..." }
~~~

## `poly branch merge`

Merge the current branch into its parent (`main`, unless you branched from another branch). A message is required when merging into `main`.

Examples:

~~~bash
poly branch merge 'Merge message'
poly branch merge 'Merge message' --interactive
poly branch merge 'Merge message' --resolutions resolutions.json
poly branch merge 'Merge message' --acknowledge-experiment
~~~

If the merge has no conflicts, it completes immediately and the CLI switches your local checkout to the parent branch.

If merging into `main` deploys to `live` while an [experiment](./deployments.md#poly-deployments-experiment) is running, it changes the live version the experiment compares against. The confirmation prompt names the running experiments, and answering yes acknowledges them. With `--force` or `--json`, pass `--acknowledge-experiment` instead, or the merge is blocked.

| Argument | Description |
|---|---|
| `message` | Merge commit message. Required when merging into `main`; quote it if it contains spaces. |

| Flag | Description |
|---|---|
| `--interactive`, `-i` | Resolve conflicts in an interactive prompt. Set `$EDITOR` or `$VISUAL` for free-form edits during resolution. Cannot be combined with `--json`. |
| `--resolutions <source>` | Pre-defined resolutions as a JSON file path, inline JSON string, or `-` for stdin. |
| `--force`, `-f` | Skip the confirmation prompt shown when merging to `main` would deploy directly to a live environment. |
| `--acknowledge-experiment` | Allow merging into `main`, which deploys to `live`, while an experiment is running. |

`--json` output shape:

~~~json
{ "success": true }
~~~

On conflict or error, `"conflicts"` and/or `"errors"` arrays are added and the process exits non-zero.

### Conflicts

If the merge has conflicts, the command prints a conflict table and exits non-zero. The table has a row per conflicting field:

- **Conflict** — the resource and field that conflicts, as a path such as `topics/Booking/content`
- **Status** — `Auto-mergeable` when line-merging both sides gives a clean result, `Needs decision` when it doesn't, or `Resolution given` when `--resolutions` covers the conflict
- **In resource** — how many conflicts the same resource has

With `--json`, the `conflicts` array holds each conflict's `path` with the base, parent and branch values.

If every conflict is auto-mergeable and you want to accept the results, re-run with `--interactive` and accept the suggestions.

#### `--interactive` / `-i`

Interactive mode walks through each conflict and asks how to resolve it. For every conflict you can:

- accept the auto-merge (when available)
- pick the parent branch (`ours`): `main`, unless you branched from another branch
- pick the branch (`theirs`)
- pick `base` (revert to the original value)
- open the value in `$EDITOR`/`$VISUAL` for free-form editing

After every conflict is answered, the merge is re-attempted automatically. Long or multiline values open in `$VISUAL` or `$EDITOR`, or `vi` if neither is set; for VS Code, set `EDITOR="code --wait"`.

#### `--resolutions <source>`

Supply pre-defined resolutions non-interactively. The source can be a JSON file path, a literal JSON string, or `-` to read from stdin. Combine with `--interactive` to seed a session: the merge is first tried with your resolutions, and if conflicts remain, the prompt offers each supplied resolution as the first choice for its conflict. You still pick it.

Resolution file format — a JSON array of objects:

~~~json
[
  { "path": ["topics", "Booking", "content"], "strategy": "theirs" },
  { "path": ["agent_settings", "rules", "value"], "strategy": "theirs", "value": "Custom resolved content here" },
  { "path": ["flows", "main_flow", "steps", "greet", "prompt"], "strategy": "ours" }
]
~~~

| Field | Description |
|---|---|
| `path` | List of strings identifying the conflicted field: the `Conflict` column split at each `/`, or the conflict's `path` in `--json` output. |
| `strategy` | One of `"ours"` (keep parent), `"theirs"` (keep the branch), or `"base"` (revert to the original). |
| `value` | Optional custom value. When it is set, it is used whatever the strategy. |

Don't run `poly branch merge` just to see the conflicts: a clean merge into `main` deploys to live as soon as you confirm, and with `--force` or `--json` it doesn't ask. Check first with `poly branch status`. If the branch hasn't diverged, its parent hasn't changed since you branched, so there is nothing to conflict. If it has, run [`poly branch sync`](#poly-branch-sync) on the branch: it hits the same conflicts and takes the same `--interactive` and `--resolutions` options, and resolving them there changes only the branch. Once the sync completes, the merge has nothing left to conflict.

### Merging through the Dialog Studio web UI

In Dialog Studio, switch to the branch and click **Publish** ("Publish to live") for a branch made from `main`, or **Merge** for a branch made from another branch. It runs the same merge as `poly branch merge`, with two differences: Dialog Studio makes you sync a branch that is behind `main` first, and while experiments are running it also syncs the change into each variant branch.

## `poly branch sync`

Bring the latest changes from the current branch's parent (`main`, unless you branched from another branch) into the branch, without merging the branch back.

Examples:

~~~bash
poly branch sync
poly branch sync --interactive
poly branch sync --resolutions resolutions.json
~~~

The checkout must have no unpushed changes. If the sync has no conflicts, it completes immediately and the CLI pulls the updated branch into your checkout.

| Flag | Description |
|---|---|
| `--interactive`, `-i` | Resolve conflicts in an interactive prompt. Set `$EDITOR` or `$VISUAL` for free-form edits during resolution. Cannot be combined with `--json`. |
| `--resolutions <source>` | Pre-defined resolutions as a JSON file path, inline JSON string, or `-` for stdin. |

`--json` output shape:

~~~json
{ "success": true }
~~~

On conflict or error, `"conflicts"` and/or `"errors"` arrays are added and the process exits non-zero.

If the parent and the branch changed the same fields, the command prints the conflict table and exits non-zero. Resolve the conflicts the same way as for [`poly branch merge`](#conflicts): `"ours"` keeps the parent's value and `"theirs"` keeps the branch's.

## `poly branch tag`

Tag the current branch with the `staging` tag, which deploys it to the staging environment.

Examples:

~~~bash
poly branch switch release-candidate
poly branch tag
~~~

- Only a branch created directly from `main` can be tagged, and only one branch per project holds the tag at a time. `main` itself can't be tagged. Tagging a branch takes the tag from whichever branch had it, and staging then runs the newly tagged branch.
- A tagged branch is read-only: pushes to it are rejected. To change it, create a branch from it, push there, and merge that branch in. Each merge redeploys staging.
- [`poly branch sync`](#poly-branch-sync) on the tagged branch brings in changes from `main` and redeploys staging.
- Merging the tagged branch into `main` deploys it to live and archives the branch. Staging is then empty until you tag another branch.

`poly chat --environment staging` chats with the tagged branch.

`--json` output shape:

~~~json
{ "success": true }
~~~

## `poly branch untag`

Remove the tag from the current branch. The branch stays, and becomes writable again. Staging is empty until you tag another branch, so phone numbers set to Staging have no agent behind them until then.

Examples:

~~~bash
poly branch untag
~~~

`--json` output shape:

~~~json
{ "success": true }
~~~

## `poly branch diff`

Show changes made on a branch since it was created — its own local-vs-remote analogue is [`poly diff`](./diff.md).

Examples:

~~~bash
poly branch diff
poly branch diff my-feature
poly branch diff --files topics/booking.yaml
~~~

| Argument | Description |
|---|---|
| `branch_name` | Branch to diff. Defaults to the current branch. |

| Flag | Description |
|---|---|
| `--files [FILES ...]` | Only show changes for these files. |

`--json` output shape:

~~~json
{ "success": true, "diffs": { "topics/booking.yaml": "..." } }
~~~

## `poly branch review`

Create a GitHub Gist of the changes on a branch since it was created — the branch-scoped analogue of [`poly review create`](./review.md).

Examples:

~~~bash
poly branch review
poly branch review my-feature
poly branch review --files topics/booking.yaml
~~~

| Argument | Description |
|---|---|
| `branch_name` | Branch to review. Defaults to the current branch. |

| Flag | Description |
|---|---|
| `--files [FILES ...]` | Only include changes for these files. |

`--json` output shape:

~~~json
{ "success": true, "link": "https://gist.github.com/..." }
~~~

## `poly branch status`

Show a branch's status relative to its fork point — parent branch, who created it, whether it's diverged, and its changed files. The branch-scoped analogue of [`poly status`](./status.md).

Examples:

~~~bash
poly branch status
poly branch status my-feature
~~~

| Argument | Description |
|---|---|
| `branch_name` | Branch to check. Defaults to the current branch. |

`--json` output shape:

~~~json
{
  "branch": "my-feature",
  "parent_branch": "main",
  "created_by": "user@example.com",
  "is_diverged": false,
  "new_files": [],
  "modified_files": ["topics/booking.yaml"],
  "deleted_files": []
}
~~~

## `poly branch history`

Show the branches that has been merged into the current branch. Long listings are automatically paged through the system pager when stdout is a TTY; output piped to a file or another command is never paged.

Examples:

~~~bash
poly branch history
poly branch history --branch-name my-feature
poly branch history --limit 20
~~~

| Flag | Description |
|---|---|
| `--branch-name`, `-b` | Branch to show history for. Defaults to the current branch. |
| `--limit` | Maximum number of history entries to show. Shows all by default. |

`--json` output shape:

~~~json
{ "branch_name": "my-feature", "branch_id": "...", "history": [] }
~~~

## Related pages

- [Working locally](../../development/working-locally.md) — where branching fits in the edit → push → merge loop
- [Branches, push, and pull](../../development/branches-push-pull.md) — the merge conflict model and team habits around branching
