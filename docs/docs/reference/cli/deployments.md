---
title: poly deployments
description: Reference for the `poly deployments` command.
---

# `poly deployments`

Manage deployments for the project. `poly deployments` requires a subcommand.

## `poly deployments list`

List deployments for the project.

Examples:

~~~bash
poly deployments list
poly deployments list --env live
poly deployments list --details
poly deployments list --limit 10
~~~

By default shows all deployments. Pass `--limit` to cap the number of entries shown. Long listings are automatically paged through the system pager when stdout is a TTY; output piped to a file or another command is never paged.

| Flag | Description |
|---|---|
| `--env`, `-e` | Environment to list. Choices: `sandbox`, `pre-release`, `live`. Defaults to `live` for projects using simplified deployments, otherwise `sandbox`. |
| `--limit` | Maximum number of versions to show. Shows all by default. |
| `--offset` | Number of versions to skip. Defaults to `0`. |
| `--hash` | Hash of the version to start listing from. Overrides `--offset`. |
| `--details` | Output each deployment with detailed information, including its change summary when it has one (see [`poly deployments show`](#poly-deployments-show)). |

!!! tip "Use `--details` for readable output"

    The default tabular view may wrap long URLs across multiple rows, making it unreadable in narrow terminals. `--details` produces a vertical layout that is easier to read.

`--json` output shape:

~~~json
{
  "versions": [],
  "active_deployment_hashes": {}
}
~~~

## `poly deployments show`

Show detailed metadata and included deployments for a specific version.

Examples:

~~~bash
poly deployments show abc123def
poly deployments show abc123def --env live
~~~

| Argument | Description |
|---|---|
| `hash` | Version hash (or prefix) of the deployment to show. |

| Flag | Description |
|---|---|
| `--env`, `-e` | Environment to query. Choices: `sandbox`, `pre-release`, `live`. Defaults to `sandbox`|

Sandbox is the source of truth for the linear version history — pre-release and live promotions carry the same version hashes forward.

When Dialog Studio has written a change summary for the deployment, it is printed under the message: a one-line headline, then the changes grouped by area, such as Flows or Knowledge base. A summary covering one area lists its changes without the area. Dialog Studio writes the summary shortly after a publish or promotion, by comparing the version with the one the environment served before. First deployments, rollbacks and versions from before summaries have none. `poly deployments list --details` prints the same summary for each deployment. In `--json` output, it is `deployment.deployment_metadata.change_summary`.

When you set an `--env` other than sandbox, it shows the included deployments between that deployment and the previous one. Use this for auditing what changes were included.

`--json` output shape:

~~~json
{
  "success": true,
  "deployment": {},
  "active_deployment_hashes": {},
  "included_deployments": [],
  "is_rollback": false
}
~~~

## `poly deployments promote`

Promote a deployment to the next environment (`pre-release` or `live`).

Deployments must go up the chain. `sandbox` -> `pre-release` -> `live`

Examples:

~~~bash
poly deployments promote --from <deployment_id> --to pre-release
poly deployments promote --from sandbox --to live --message "Release notes here"
poly deployments promote --from <deployment_id> --to pre-release --dry-run
poly deployments promote --from <deployment_id> --to live --force
~~~

| Flag | Description |
|---|---|
| `--from` | ID or environment name of the deployment to promote. Required. |
| `--to` | Target environment. Choices: `pre-release`, `live`. Required. |
| `--message`, `-m` | Optional message to include with the promotion (e.g. release notes or changelog). If not specified, the existing deployment message is used. |
| `--force` | Skip the confirmation prompt. When used without `--message`, the existing deployment message is kept. This is the default in non-interactive mode (e.g. when `--json` is used). |
| `--dry-run` | Show what would be promoted without actually promoting. Displays the deployment hash, target environment, and included changes. |

When promoting to `live`, the command searches for the deployment in `pre-release` and uses sandbox as the linear history source for computing included changes. When promoting to `pre-release`, it searches sandbox.

Without `--force`, the command prompts for confirmation before proceeding and optionally allows you to enter or override the deployment message interactively.

`--json` output shape:

~~~json
{
  "success": true,
  "to_env": "pre-release",
  "from_hash": "abc123def...",
  "message": "",
  "included_deployments": []
}
~~~

Adds `"dry_run": true` instead of pushing changes when `--dry-run` is passed.

## `poly deployments rollback`

Roll back to a previous deployment version in the `sandbox` environment.

Examples:

~~~bash
poly deployments rollback --to <deployment_id>
poly deployments rollback --to <deployment_id> --message "Rolling back due to regression"
poly deployments rollback --to <deployment_id> --dry-run
poly deployments rollback --to <deployment_id> --force
~~~

| Flag | Description |
|---|---|
| `--to` | ID or environment name of the deployment to roll back to. Required. |
| `--message`, `-m` | Optional message to include with the rollback. If not specified, the existing deployment message is used. |
| `--force` | Skip the confirmation prompt. This is the default in non-interactive mode (e.g. when `--json` is used). |
| `--dry-run` | Show what would be rolled back without actually rolling back. Displays the target deployment and the deployments that would be reverted. |

Without `--force`, the command prompts for confirmation before proceeding.

`--json` output shape:

~~~json
{
  "success": true,
  "target_hash": "abc123def...",
  "message": "",
  "reverted_deployments": []
}
~~~

Adds `"dry_run": true` instead of rolling back when `--dry-run` is passed.

## `poly deployments experiment`

Manage experiments for projects using the simplified deployment model, testing a top-level branch against the current live version. Up to 8 experiments can run at once, each with a single variant. `poly deployments experiment` requires a subcommand.

Each conversation is assigned to at most one running experiment, so `live` traffic is split evenly between them, and an experiment's `--traffic` percentage applies within its own share. With one experiment running, `--traffic 50` routes 50% of `live` traffic to the variant; with two running, about 25%. Starting another experiment reduces the traffic the existing ones receive.

### `poly deployments experiment start`

Start a new experiment against the current live version. `main` is always the implicit control.

Examples:

~~~bash
poly deployments experiment start --name 'v2 test' --branch my-branch --traffic 50
~~~

The variant must be a top-level branch (a direct child of `main`) that isn't diverged from it — sync a stale branch with its parent first. A branch can be the variant of only one running experiment.

| Flag | Description |
|---|---|
| `--name`, `-n` | Name/label for the experiment. If omitted, prompts interactively. |
| `--branch` | Name of the top-level branch to test as the variant. If omitted, prompts interactively. |
| `--traffic` | Percentage of the experiment's traffic to route to the variant (1-99). Defaults to 50 interactively. |

!!! info "All flags are required with `--json`"

    `--name`, `--branch`, and `--traffic` must all be passed explicitly when using `--json`, since interactive prompts aren't available non-interactively.

`--json` output shape:

~~~json
{
  "success": true,
  "experiment": {}
}
~~~

### `poly deployments experiment list`

List experiments for the project.

Examples:

~~~bash
poly deployments experiment list
poly deployments experiment list --limit 20
poly deployments experiment list --offset 10
~~~

| Flag | Description |
|---|---|
| `--limit` | Number of experiments to show. Defaults to `10`. |
| `--offset` | Number of experiments to skip before showing results. |

`--json` output shape:

~~~json
{
  "success": true,
  "experiments": []
}
~~~

### `poly deployments experiment active`

Show the currently running experiments, if any.

Examples:

~~~bash
poly deployments experiment active
~~~

`--json` output shape:

~~~json
{
  "success": true,
  "experiments": []
}
~~~

### `poly deployments experiment update`

Update the name and/or traffic split for a running experiment. At least one of `--name` or `--traffic` must be given.

Examples:

~~~bash
poly deployments experiment update --traffic 30
poly deployments experiment update --name 'v3 test'
poly deployments experiment update --experiment 'v2 test' --traffic 30
~~~

| Flag | Description |
|---|---|
| `--experiment` | ID or name of the running experiment to update. If omitted, the only running experiment is used, or an interactive prompt lists them when several are running. A name shared by more than one running experiment is refused; pass the ID. |
| `--name`, `-n` | New name for the experiment. |
| `--traffic` | New percentage of the experiment's traffic to route to the variant (1-99). Prompts if omitted. |

!!! info "At least one of `--name` or `--traffic` is required with `--json`"

    One of them must be passed explicitly when using `--json`, since interactive prompts aren't available non-interactively. `--experiment` is also required with `--json` when more than one experiment is running.

`--json` output shape:

~~~json
{
  "success": true,
  "experiment": {}
}
~~~

### `poly deployments experiment end`

End a running experiment and choose which branch wins. The winner must be the experiment's control or variant, and it takes all `live` traffic immediately: the platform redeploys it to `live` itself, with no separate promotion step. Asks for confirmation unless `--force` or `--json` is passed.

If the variant wins while other experiments are running, deploying it to `live` changes the version they compare against. The confirmation prompt warns about this, and answering yes acknowledges it. With `--force` or `--json`, pass `--acknowledge-experiment` instead, or the command fails.

Examples:

~~~bash
poly deployments experiment end --chosen-branch my-branch
poly deployments experiment end
poly deployments experiment end --experiment 'v2 test' --chosen-branch my-branch
~~~

| Flag | Description |
|---|---|
| `--experiment` | ID or name of the running experiment to end. If omitted, the only running experiment is used, or an interactive prompt lists them when several are running. A name shared by more than one running experiment is refused; pass the ID. |
| `--chosen-branch` | Name of the branch to keep as winner: the experiment's control or variant. If omitted, an interactive prompt shows the control and variant branches for selection. |
| `--force` | End the experiment and redeploy the winner to `live` without confirmation. This is the default with `--json`. |
| `--acknowledge-experiment` | Allow the variant to win, which deploys to `live`, while other experiments are running. |

!!! info "`--chosen-branch` is required with `--json`"

    `--chosen-branch` must be passed explicitly when using `--json`, since interactive prompts aren't available non-interactively. `--experiment` is also required with `--json` when more than one experiment is running.

`--json` output shape:

~~~json
{
  "success": true,
  "experiment": {}
}
~~~

## Related pages

- [Environments and deployment](../../development/environments-and-deployment.md) — the sandbox → pre-release → live ladder these commands move a project through
