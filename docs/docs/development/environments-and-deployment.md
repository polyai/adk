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

- Only a branch made directly from `main` can be tagged, and only one branch per project holds the tag at a time.
- A tagged branch is read-only, so you can't push to it. Make your changes on a branch created from it, and merge that branch in. Each merge redeploys staging.
- `poly branch sync` brings changes from `main` into the tagged branch, and also redeploys staging.
- When you are happy, merge the tagged branch into `main` to deploy it to live. `poly branch untag` removes the tag without merging.

Staging may also be referenced as `pre-release`.

## See what is deployed and roll back

`poly deployments list` and `poly deployments show` tell you what is deployed, and both default to live. `poly deployments show` also prints a plain-language summary of what a version changed, when Dialog Studio has written one.

`poly deployments rollback` returns live to an earlier version:

~~~bash
poly deployments list
poly deployments rollback --to <deployment_id> --dry-run
~~~

`--dry-run` shows the target version and the deployments it reverts, without rolling anything back.

## Sandbox

You may see `sandbox` in some files and outputs, such as an API integration's `sandbox` settings, an SMS template's `sandbox` number or the `draft_and_sandbox/` real-time configuration. It is the configuration your branches use when you chat with or test them.

## Real-time configuration

Some configuration is set per environment and takes effect without a deployment. That is handled by `poly rtc`. See [real-time configuration](./real-time-configuration.md).

Every flag for these commands is in the [CLI reference](../reference/cli/deployments.md).
