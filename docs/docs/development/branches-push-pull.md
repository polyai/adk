---
title: Branches, push, and pull
description: How the PolyAI ADK handles branches, diffs, reviews, and merging when several people work on the same project.
---

# Branches, push, and pull

Several people can work on the same Dialog Studio project at once, from their own machines, without overwriting each other. Local edits, edits made by teammates, and edits made directly in the Dialog Studio UI all affect the same branch state, so the ADK is built around branching, inspecting, and merging rather than straight overwrites.

## Branches

**Make every change on a branch.** `main` is the state everything branches off from and merges back into, not somewhere you edit. You can't push to `main`: if you run `poly push` while on it, the push creates a branch with a generated name, such as `ADK-12345-ab12`, switches you to it and pushes there. To choose the name, create the branch yourself first with `poly branch create <branch_name>`.

```bash
poly branch create <branch_name>   # create and switch to a new branch
poly branch switch <branch_name>   # move to an existing branch
poly branch current                # which branch am I on?
poly branch list                   # all branches
```

A new branch starts from the branch you are on, or from the branch you name with `--from`. The source must be `main` or a branch made directly from `main`. The branch is created on the platform from the source's current state, so you don't need to pull first.

`poly branch create` leaves your local files alone, so any unpushed work you had carries over to the new branch. If you started editing on `main` before realizing you needed a branch, creating one is enough — nothing is lost.

`poly branch switch` behaves differently: it refuses to move while you have unpushed changes, then replaces your local files with the target branch's state. So creating carries your work forward, and switching requires a clean tree.

To switch while keeping your files, use `poly branch switch <branch_name> --keep-files`; your next `poly push` sends them to that branch. This is useful when the project lives in a git repo and each git branch maps to a Dialog Studio branch of the same name: after `git switch`, run

```bash
poly branch switch "$(git branch --show-current)" --create --from main --keep-files
```

to track the matching branch, creating it from `main` if it doesn't exist yet.

The ADK reflects the no-`main` rule throughout — `poly branch diff`, `merge`, `sync`, `tag`, and `untag` all refuse to run while you are on `main`. If a command tells you it does not support `main`, the fix is to switch to a branch.

Branches exist on the platform, not just locally — `poly branch create` creates the branch in Dialog Studio, so a teammate can switch to it, and you can inspect it in the web UI. This also means the branch you are on determines what `poly push` writes to and what `poly chat` talks to. It also means your local work is not isolated from the web UI: if someone edits the same branch in Dialog Studio while you have local changes, the next `poly pull` merges both, as described [below](#how-poly-pull-merges).

## Diffs and reviews

There are two levels of inspection, and they answer different questions.

| Command | Shows |
|---|---|
| `poly status`, `poly diff` | Your local edits that have not been pushed yet |
| `poly branch status`, `poly branch diff` | Everything on the branch since it was created, including changes you already pushed |

Use the first while you are working, and the second before you merge.

To share changes with someone else, both review commands publish a GitHub Gist:

```bash
poly branch review           # this branch's changes since it was created
poly review create           # local vs remote
poly review create --before main --after my-feature
```

`poly branch review` is scoped to the branch. `poly review create` is the general form — with no arguments it compares your local project against the remote version, and with `--before`/`--after` it compares any two branches or versions. Both need a GitHub personal access token with the `gist` scope in the `GITHUB_ACCESS_TOKEN` environment variable, and both let reviewers read the changes without access to your filesystem.

## How `poly pull` merges

`poly pull` does not overwrite your local files. It performs a **three-way merge**, line by line, between:

| Side | What it is |
|---|---|
| **Base** | The project state as of your last pull or push, tracked in `_gen/.agent_studio_config` |
| **Local** | The file as it currently exists on disk, including your unpushed edits |
| **Incoming** | The state now on the remote branch |

Comparing against the base is what lets the ADK tell your edits apart from someone else's. A region changed on only one side is applied cleanly. A region changed on both sides, differently, is a conflict.

Before merging, the ADK re-serializes your local file into its canonical form, so differences in formatting, key order, or whitespace do not register as changes. Only real content differences can conflict.

### Resolving conflicts

Conflicts are written into the file with markers. Note that they are unlabelled, unlike Git — your version is always above the divider and the incoming version below:

```text
<<<<<<<
your local version
=======
the incoming remote version
>>>>>>>
```

`poly pull` lists every file it left conflicted. **Until you resolve them, other commands fail** — reading a resource file that still contains markers raises a merge-conflict error, so `poly status`, `poly diff`, `poly validate`, and `poly push` will all refuse to run. Edit each file to the version you want, delete the markers, then carry on.

!!! warning "`poly push` can leave conflict markers too"

    Unless you pass `--force`, `poly push` pulls and merges the remote branch before it pushes, and so do `poly chat --push` and `poly test run --push`. If the branch has changed in a way that conflicts with your local edits, the push stops, lists the conflicted files, and leaves markers in them. Resolve them as above and push again.

Two escape hatches:

```bash
poly pull -f          # discard local changes entirely, no merge
poly pull --format    # format all three sides before merging
```

`poly pull -f` overwrites local files with the remote state and deletes local resources that are not on the remote, so use it only when you are willing to lose local work. `--format` can reduce spurious conflicts on files whose formatting has drifted.

!!! info "A deleted local file stays deleted"

    If a file is missing locally but present in the tracked state, `poly pull` treats that as an intentional deletion and does not restore it. Files that are new on the remote are written directly, since there is no local version to merge against.

## Syncing with the parent branch

When the parent branch has moved on, bring its changes into your branch without merging back:

```bash
poly branch sync
```

Conflicts are resolved the same way as for a merge, with `--interactive` or `--resolutions` — see [`poly branch sync`](../reference/cli/branch.md#poly-branch-sync).

## Merging changes

Once the branch is reviewed, merge it into its parent:

```bash
poly branch merge '<commit message>'
```

`poly branch status` shows whether the parent has moved on since you branched. If it has, run `poly branch sync` first: it brings in the parent's changes and shows any conflicts, which you resolve on the branch before anything goes live. For conflict resolution options — `--interactive` and `--resolutions` — see [`poly branch merge`](../reference/cli/branch.md#conflicts).

You can also merge from Dialog Studio. Switch to the branch and click **Publish** ("Publish to live") for a branch made from `main`, or **Merge** for a branch made from another branch. The merge is the same as `poly branch merge`, but Dialog Studio makes you sync a branch that is behind `main` first, and while experiments are running it also syncs the change into each variant branch.

Merging into `main` also deploys the result to `live`, so `poly branch merge` asks you to confirm first. See [environments and deployment](./environments-and-deployment.md).

If the merge deploys straight to `live` while an experiment is running, [`poly branch merge`](../reference/cli/branch.md#poly-branch-merge) asks you to acknowledge it first.

## Habits that avoid trouble

Most collaboration problems come from process rather than tooling:

- create a branch before making substantial changes, and check `poly branch current` if you are unsure where you are
- pull before you start work, so your base is recent and conflicts stay small
- run `poly validate` before pushing — it catches invalid resource structures, missing required values, and broken references between resources
- keep branches small and focused; a branch mixing several unrelated changes is much harder to review and to merge
- use `poly branch diff` before merging, not just `poly diff`
- keep resource names stable, since references point at resources by name
