---
title: Deploying from GitHub
description: Keep ADK projects in a GitHub repo that tests every change, deploys it to Dialog Studio when it merges, and syncs changes made in Dialog Studio back into git.
---

# Deploying from GitHub

<p class="lead">
The ADK repo template is a GitHub repository set up for ADK projects. Pull requests are linted, tested and pushed to a Dialog Studio branch. Merging a pull request deploys its projects to live, so a merge is a production release. Changes published in Dialog Studio come back into git.
</p>

[Use the template](https://github.com/new?template_name=adk-repo-template&template_owner=polyai){ target="_blank" rel="noopener" } · [Template repository](https://github.com/polyai/adk-repo-template){ target="_blank" rel="noopener" }

## How a change moves

Each git branch maps to a Dialog Studio branch with the same name. The workflows keep the two in step.

```mermaid
sequenceDiagram
    box GitHub
        participant PR as Pull request
        participant Main as main
    end
    box Dialog Studio
        participant Branch as Branch
        participant DSMain as main
    end
    PR->>Branch: CI pushes on every PR push
    Note over PR,DSMain: Merge queue or /poly-merge
    Branch->>DSMain: Deploy merges the branch, which deploys to live
    PR->>Main: The PR is squashed onto main
    Note over Main,DSMain: Later, in Dialog Studio
    DSMain->>Main: Publish or rollback: Sync Projects commits the change
```

| Step | In GitHub | In Dialog Studio |
|---|---|---|
| 1. Branch | Create a git branch. | Point the ADK at the Dialog Studio branch with the same name, creating it if needed. |
| 2. Pull request | CI lints, type-checks and tests the projects the PR changes. | CI pushes each changed project to its branch. |
| 3. Try it | | Test the branch with `poly chat` or in Dialog Studio. |
| 4. Merge | The merge queue, or a `/poly-merge` comment, squashes the PR onto `main`. | Each project's branch merges into `main`, which deploys to `live`. |
| 5. Edits in Dialog Studio | Sync Projects commits the change to `main`. | A publish or rollback tells the repo through a webhook. |

## What's in a repo

~~~
agents/
  <account>/
    <project>/            # One Dialog Studio project, as pulled by the ADK
.github/
  workflows/              # CI, Deploy (merge queue), /poly-merge, Sync Projects, branch cleanup
  scripts/                # Shared scripts the workflows and git hooks use
pyproject.toml            # Pins the polyai-adk version the workflows use
.pre-commit-config.yaml   # Git hooks that format projects the way a sync does
~~~

## Working on a project

Set up once per machine, from the repo:

~~~bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
pre-commit install
poly setup
~~~

Then, for each change:

1. Create a git branch. From the project directory, switch the ADK to the Dialog Studio branch with the same name. This creates the branch from `main` if it doesn't exist yet, and keeps your files:

    ~~~bash
    poly branch switch "$(git branch --show-current)" --create --from main --keep-files
    ~~~

    The ADK tracks its Dialog Studio branch separately from git, so run this again after every `git switch`. See [branches](../development/branches-push-pull.md#branches).

2. Make your changes and commit them. The git hooks format each project the way a sync from Dialog Studio would, so CI and the merge queue accept it. If a hook reformats files, add them and commit again.
3. Open a pull request. CI runs lint and tests, then pushes your changes to the Dialog Studio branch.
4. Merge through the merge queue, or comment `/poly-merge` if the repo uses it.

## Keeping Dialog Studio and git in step

**Before a merge**, Deploy checks that Dialog Studio's `main` matches git's `main` for each project. If Dialog Studio has changes the repo doesn't, the PR fails with `AS branch main is not in sync with git main`: run Sync Projects for that project, then add the PR to the queue again or comment `/poly-merge` again. To merge anyway and overwrite the Dialog Studio changes, add the `skip-as-sync-check` label to the PR first.

**After a change in Dialog Studio**, the Sync Projects workflow pulls it into the repo and pushes it to `main`. It runs:

- when a project's [webhook](../reference/resources/experimental_config.md#webhooks) reports a publish or rollback;
- nightly;
- when the `polyai-adk` version in `pyproject.toml` changes, to re-sync every project;
- manually, from the repo's Actions tab.

## Setting up a repo

The template's [SETUP.md](https://github.com/polyai/adk-repo-template/blob/main/SETUP.md){ target="_blank" rel="noopener" } covers each step. In outline:

1. Create a repo from the template.
2. Create a GitHub App, which Sync Projects uses to push to `main`.
3. Add your ADK API keys as repo secrets.
4. Protect `main` with a ruleset that requires the CI check, and either the merge queue or [`/poly-merge`](#merging-with-poly-merge)'s check.
5. Add a webhook to each project, so publishes and rollbacks start Sync Projects.


## Merging with `/poly-merge`

GitHub offers merge queues on public repos, and on private repos only in organisations on GitHub Enterprise Cloud. Without one, or instead of one, a repo can merge with a comment. Comment `/poly-merge` on a pull request that is approved and passing its checks. It then:

1. checks the PR's approvals, required checks and conflicts with `main`;
2. waits for any earlier `/poly-merge` on the same projects, while PRs on other projects go ahead at the same time;
3. lints and tests the PR merged into `main`;
4. pushes each changed project to its Dialog Studio branch, then merges each into Dialog Studio's `main`;
5. squash-merges the PR, and posts the result on it.

Each PR gets a `poly/deploy` check, which passes once its projects are deployed, so a PR that changes a project can only merge through `/poly-merge`. To turn it on, see the template's [SETUP.md](https://github.com/polyai/adk-repo-template/blob/main/SETUP.md){ target="_blank" rel="noopener" }.

## Keeping a repo up to date

- **The ADK version:** change the `polyai-adk` pin in `pyproject.toml` and merge it. Sync Projects then re-syncs every project with the new version. Check the [release notes](https://github.com/polyai/adk/releases){ target="_blank" rel="noopener" } first.
- **The workflows:** pull changes from the template with `.github/scripts/sync-from-template.sh`, which previews by default; add `--apply` to commit them.

## Next steps

<div class="grid cards" markdown>

-   **Branches, push, and pull**

    ---

    How Dialog Studio branches work with the ADK.
    [Open branches, push, and pull](../development/branches-push-pull.md)

-   **Environments and deployment**

    ---

    Where changes run, from branches through staging to live.
    [Open environments and deployment](../development/environments-and-deployment.md)

-   **Webhooks**

    ---

    Send deployment events from Dialog Studio to your repo.
    [Open the webhooks reference](../reference/resources/experimental_config.md#webhooks)

</div>
