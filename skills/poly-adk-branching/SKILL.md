---
name: poly-adk-branching
description: >
  This skill should be used when the user wants to "resolve merge conflicts", "merge a branch",
  "fix conflict markers", "create a hotfix branch", "put a branch in staging", "share changes for review", or manage
  branches in a PolyAI ADK project — or when poly pull or poly branch merge reports conflicts.
  Covers branch management, the three-way merge model, non-interactive conflict resolution,
  and review gists. Part of the PolyAI ADK skills suite. Do NOT use for the everyday
  edit-push loop (use poly-adk-workflow).
metadata:
  author: PolyAI
  license: Apache-2.0
  version: 0.102.1
  requires:
    bins:
      - poly
    install: "uv tool install polyai-adk"
---

# Branching, Merging, and Conflicts

Load `poly-adk-workflow` first for where branching sits in the build loop. The one rule that shapes everything: **you cannot work on `main`**. `branch merge`, `sync`, `tag`, `untag` and `rename` refuse to run there, and `branch status`, `diff` and `review` need a branch name (`poly branch diff <name>`).

## Branch management

```bash
poly branch list                   # all branches (--archived for soft-deleted ones)
poly branch current                # current branch + its parent
poly branch create <name>          # create + switch; starts from the current branch (--from <branch> to choose)
poly branch switch <name>          # requires a clean tree (--force discards local changes)
poly branch switch <name> --keep-files  # track <name> without touching files; next push sends them there
poly branch switch <name> --create --from main --keep-files  # same, creating <name> from main if missing
poly branch rename <new-name>
poly branch delete [<name>]        # main cannot be deleted
poly branch restore <branch_id>    # un-archive; IDs from poly branch list --archived
poly branch history                # branches merged into the current branch
```

Semantics that matter:

- **A branch merges back into the branch it started from.** `create` starts from the current branch, so on a feature branch it makes a sub-branch whose merge lands there, not on `main`. For work meant for `main`, run `poly branch create <name> --from main`.
- **`create` carries uncommitted local work onto the new branch; `switch` refuses to move with uncommitted changes** and replaces local files with the target branch's state. `create --from` a branch other than the current one pulls that branch's files, so it refuses like `switch` (`--force` discards the changes). Started editing on `main` by accident? `branch create` alone recovers it — nothing is lost.
- Branches exist **on the platform**, not just locally — teammates can switch to yours, and the web UI can edit it while you work.
- `poly status`/`poly diff` show unpushed local edits; `poly branch status`/`poly branch diff` show everything since the branch was created. Use the branch-level pair before merging. `poly branch status` also says whether the branch has diverged: the parent has changed since the branch was created. Diverged doesn't mean it conflicts; `poly branch sync` shows that.

### Hotfix branches from a deployed environment

`poly branch create my-hotfix --env live` snapshots the deployed environment into a fresh branch (also `--env staging`). **Use with caution**: it overwrites your local project with the deployed state, and merging that branch back to main can roll back changes made after the snapshot. It fails on uncommitted local changes unless `--force`.

## How pull merges

`poly pull` never blind-overwrites. It three-way merges, line by line, between **base** (state at your last pull/push, tracked in `_gen/.agent_studio_config`), **local** (your disk, including uncommitted edits), and **incoming** (the remote branch). Files are re-serialized to canonical form first, so formatting and key-order differences never conflict — only real content changes do. A file deleted locally stays deleted.

Conflicts are written into files with **unlabelled** markers — unlike Git, there are no branch names:

```text
<<<<<<<
your local version
=======
the incoming remote version
>>>>>>>
```

**While any marker remains, `status`, `diff`, `validate`, and `push` all refuse to run.** `poly pull` lists every conflicted file; edit each to the content you want, delete the markers, then continue. Escape hatches: `poly pull -f` discards all local work and takes the remote (confirm with the user first — it also deletes local resources missing from the remote); `poly pull --format` formats all three sides first to reduce spurious conflicts.

## Merging a branch

```bash
poly branch merge 'Merge message'       # message required when merging into main
```

A clean merge completes immediately and switches your checkout to the parent branch. **Merging into `main` deploys to `live`** — never do it unless the user explicitly asks.

If the merge deploys to `live` while an experiment is running, `--force` and `--json` merges are blocked without `--acknowledge-experiment`. Ask the user before adding it: it changes the live version the experiment compares against.

### Resolving merge conflicts

On conflict the command exits non-zero and prints a table with one row per conflicting field: **Conflict** (the field's path, e.g. `topics/Booking/content`), **Status** (auto-mergeable, needs a decision, or resolution given) and **In resource** (how many conflicts that resource has). With `--json`, `conflicts` lists each one's `path` array with its `baseValue`, `oursValue` and `theirsValue`. Two resolution routes:

- `--interactive` / `-i` — walks each conflict: accept the auto-merge, pick ours (parent) / theirs (branch) / base, or edit in `$EDITOR`. Terminal-only; incompatible with `--json`.
- `--resolutions <source>` — **the non-interactive route, so the one to use as an agent.** A JSON array (file path, inline string, or `-` for stdin):

```json
[
  { "path": ["topics", "Booking", "content"], "strategy": "theirs" },
  { "path": ["agent_settings", "rules", "value"], "strategy": "theirs", "value": "Custom resolved content" },
  { "path": ["flows", "main_flow", "steps", "greet", "prompt"], "strategy": "ours" }
]
```

`path` is the conflict's `path` array from the `--json` output; `strategy` is `"ours"`, `"theirs"`, or `"base"`; a custom `value` is used whenever it's set, whatever the strategy. Confirm resolution choices with the user when the right answer isn't obvious — both sides are real work.

**Never run `poly branch merge` to find out whether it conflicts.** A clean merge completes at once, and `--json` skips the confirmation, so on a branch from `main` it deploys to live with nobody asked. To surface conflicts as an agent:

1. Run `poly branch sync --json` on the branch. It changes only this branch: a clean sync brings in the parent's changes, and a conflicting one exits non-zero, changes nothing and lists the conflicts.
2. Build a resolutions file covering each conflict's `path` and resolve them on the branch with `poly branch sync --resolutions <file>`.
3. Merge only once the user approves it: `poly branch merge '<message>' --json`, adding `--resolutions <file>` if the merge still reports conflicts.

## Syncing with the parent branch

```bash
poly branch sync                        # bring the parent's newer changes into this branch
```

Needs a checkout with no unpushed changes; a clean sync pulls the updated branch. On conflict it exits non-zero with the same table, changes nothing, and takes the same `--interactive` and `--resolutions` routes as a merge (`"ours"` is the parent, `"theirs"` the branch). As an agent: `poly branch sync --json`, then re-run with `--resolutions`.

## Staging a branch

```bash
poly branch tag                         # tag the current branch; deploys it to staging
poly branch untag                       # remove the tag
```

Only a branch created directly from `main` can be tagged, one per project, and never `main` itself. **A tagged branch is read-only**: pushes to it are rejected. To change it, create a branch from it, push there, and merge that branch into the tagged one; each merge redeploys staging, as does `poly branch sync`. Merging the tagged branch into `main` deploys it to live. `poly chat -e staging` chats with it. Tag or untag only when the user asks.

Tagging a branch takes the tag from whichever branch had it, and staging redeploys from the new one. Untagging, or merging the tagged branch into `main`, leaves staging empty until another branch is tagged.

## Sharing changes for review

Both review commands publish a private GitHub Gist (one `.diff` file per changed resource) so reviewers don't need filesystem access. Requires a GitHub personal access token with the `gist` scope in `GITHUB_ACCESS_TOKEN`.

```bash
poly branch review                                  # this branch since creation
poly review create                                  # local vs remote
poly review create --before main --after my-feature # any two branches/versions
poly review list                                    # open past gists
poly review delete --id <gist_id>
```

## Habits that avoid trouble

- Pull before starting work so your base is recent and conflicts stay small.
- Keep branches small and single-purpose — easier to review and merge.
- Keep resource names stable; references point at resources by name.
- Run `poly branch sync` before merging, so conflicts show up on the branch, not in the merge.
