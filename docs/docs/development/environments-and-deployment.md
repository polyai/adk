---
title: Environments and deployment
description: Where your changes run, from branch drafts through staging to live, and how merging, tagging and rollback work with the PolyAI ADK.
---

# Environments and deployment

You make changes on a branch, and they reach callers when you merge that branch into `main`. Merging into `main` deploys straight to live.

| Where | What runs there | How a change gets there |
|---|---|---|
| Your branch (draft) | The branch's last pushed state | `poly push` |
| Staging | A branch you have tagged | `poly branch tag`, then merge into that branch |
| Live | `main` | `poly branch merge` into `main` |

## Try changes on your branch

Every branch has its own draft. `poly push` updates it, and `poly chat` and `poly test run` run against it by default, so you can try a change before anyone else sees it. See [branches, push and pull](./branches-push-pull.md) and [testing](./testing.md).

## Deploy to live by merging

Merging your branch into `main` is the deployment. There is no separate deploy or promote step:

~~~bash
poly branch merge 'Add the booking flow'
~~~

`poly branch merge` asks you to confirm before it merges into `main`, because the change goes live as soon as it does. `--force` skips the prompt. See [merging changes](./branches-push-pull.md#merging-changes) for conflicts and the merge itself.

Test and review on the branch before you merge, not after.

## Staging

Staging gives one branch a stable environment of its own, for checks that need more than a chat with your draft, or that other people run before a release. To put a branch in staging, switch to it and tag it:

~~~bash
poly branch switch release-candidate
poly branch tag
~~~

- Only a branch made directly from `main` can be tagged, and only one branch per project holds the tag at a time. Tagging a branch takes the tag from whichever branch had it, and staging then runs the newly tagged branch.
- A tagged branch is read-only, so you can't push to it. Make your changes on a branch created from it, and merge that branch in. Each merge redeploys staging.
- `poly branch sync` brings changes from `main` into the tagged branch, and also redeploys staging.
- When you are happy, merge the tagged branch into `main` to deploy it to live. The merge archives the tagged branch.
- Untagging the branch with `poly branch untag`, or merging it into `main`, leaves staging empty until you tag another branch.

To call staging by phone, set a phone number's environment to Staging in Dialog Studio, under **Integrations › Telephony**. While staging is empty, numbers set to Staging have no agent behind them. See [manage numbers](https://docs.poly.ai/integrations/voice/manage-numbers){ target="_blank" rel="noopener" }.

## Environment names

Each environment has a few names, depending on where you meet it:

| Environment | CLI flag value | In `--json` output | Dialog Studio label |
|---|---|---|---|
| Your branch | `branch` for `poly chat`; `draft` for `poly call` and `poly rtc` | `sandbox` | Sandbox |
| Staging | `staging` | `pre-release` | Staging |
| Live | `live` | `live` | Live |

`poly conversations` and `poly metrics` take `sandbox`, `staging` and `live` for `--env`. Project files use `sandbox` for the branch environment too, for example an API integration's `sandbox` settings, an SMS template's `sandbox` number and the `draft_and_sandbox/` real-time configuration folder.

## See what is deployed and roll back

`poly deployments list` and `poly deployments show` tell you what is deployed, and both default to live. Each deployment has a version hash, and `poly deployments show` also prints a plain-language summary of what a version changed, when Dialog Studio has written one.

`poly deployments rollback` returns live to an earlier version. Find the version hash with `poly deployments list`, then check the rollback with `--dry-run` before you run it:

~~~bash
poly deployments list
poly deployments rollback --to <version_hash> --dry-run
poly deployments rollback --to <version_hash>
~~~

`--dry-run` shows the target version and the deployments it reverts, without rolling anything back.

- Only live can be rolled back.
- A rollback sets `main` to that version as well. Branches created before the rollback are then behind `main`, so run `poly branch sync` on each before you merge it.
- You can't roll back while an experiment is running. End the experiment first.
- The rollback keeps the target version's deployment message.

## Experiments

An experiment sends part of live traffic to a top-level branch, the variant, and the rest to `main`, so you can compare the two on real calls. While a branch is a running experiment's variant, pushes straight to it are rejected and it can't be deleted. Merging or syncing into it redeploys the variant, so the change reaches the callers in the variant's share of live traffic.

You end an experiment by choosing a winner. If the variant wins, Dialog Studio merges its branch into `main`, deploys `main` to live and archives the branch. If the control wins, live doesn't change. See [`poly deployments experiment`](../reference/cli/deployments.md#poly-deployments-experiment) for the commands.

## Real-time configuration

Some configuration is set per environment and takes effect without a deployment. That is handled by `poly rtc`. See [real-time configuration](./real-time-configuration.md).

Every flag for these commands is in the [CLI reference](../reference/cli/deployments.md).
