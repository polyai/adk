---
title: Build an agent with the ADK
description: The end-to-end workflow for building a voice agent with the PolyAI ADK, from connecting a project to merging changes into live, by hand or with a coding agent.
---

# Build an agent with the ADK

This guide walks through the loop for building an agent with the ADK: connect a project, change it on a branch, try it, and merge it into live. You can run each step yourself, or [hand the work to a coding agent](#build-with-a-coding-agent) and review what it pushes.

| Role | Responsibility |
|---|---|
| **You** | Provide requirements, project context, and business rules, and review changes before they go live |
| **PolyAI ADK** | Connect the local project to Dialog Studio and manage sync, validation, and tooling |
| **Coding agent** | Optionally generate and update files using the ADK |
| **Dialog Studio** | Host, preview, review, merge, and deploy the agent |

If you haven't installed the ADK yet, start with [Getting started](../get-started/get-started.md). Its `poly setup` command signs you in and can create or connect your first project.

## Step 1 — Connect a project

To create a new Dialog Studio project and pull it down locally:

~~~bash
poly project create
~~~

To connect a project that already exists:

~~~bash
poly init
~~~

`poly init` lets you pick from the projects you have access to, and `poly project create` asks for a name for the new one. Both then pull the project into a directory named after the account and project IDs. Change into it, and run every later command from there:

~~~bash
cd <account_id>/<project_id>
~~~

See [`poly project`](../reference/cli/project.md) and [`poly init`](../reference/cli/init.md) for their flags, and [Working locally](../development/working-locally.md#what-a-local-project-contains) for what the directory contains.

## Step 2 — Learn the resources

Each part of the agent is a resource: a YAML, text, or Python file with its own fields and rules. Before you change anything, read what each one holds:

~~~bash
poly docs --all
poly docs flows functions topics
~~~

`poly docs --all` prints the reference for every resource type, and `poly docs <type>` prints only the types you name. Add `--output <file>` to write it to a file. The same reference is on this site, starting from the [resource reference](../reference/resources.md). For how the resources fit together and where each kind of logic belongs, see [resource architecture](../development/resource-architecture.md).

`poly docs` covers the project files, not every method on the runtime `conv` object. For those, see the [conv object reference](https://docs.poly.ai/tools/classes/conv-object){ target="_blank" rel="noopener" }.

## Step 3 — Create a branch

~~~bash
poly branch create my-feature
~~~

Pushes now go to `my-feature`, and `main` stays as it is until you merge. Merging into `main` deploys to live, so make every change on a branch. You can't push to `main`: if you push while on it, `poly push` creates a branch with a generated name, such as `ADK-12345-ab12`, and switches you to it.

See [Branches, push, and pull](../development/branches-push-pull.md) for how branches work, and [`poly branch`](../reference/cli/branch.md) for every subcommand.

## Step 4 — Edit the agent

Edit the files in any editor. In VS Code or Cursor, the [PolyAI ADK extension](../tooling/editor-extension.md) adds resource-aware navigation and validation.

| To change | Edit | Reference |
|---|---|---|
| Who the agent is and its standing rules | `agent_settings/persona.txt`, `agent_settings/rules.txt` | [Agent settings](../reference/resources/agent_settings.md) |
| What the agent knows, and what it does for each subject | `topics/` | [Topics](../reference/resources/topics.md) |
| A guided, multi-step conversation | `flows/` | [Flows](../reference/resources/flows.md) |
| Deterministic logic, API calls, and call start and end hooks | `functions/`, plus `functions/` and `function_steps/` inside a flow | [Functions](../reference/resources/functions.md) |
| Values collected from the caller | `config/entities.yaml` | [Entities](../reference/resources/entities.md) |
| Values the agent keeps during a call | `conv.state` in your functions, discovered automatically | [Variables](../reference/resources/variables.md) |
| External APIs the agent calls | `config/api_integrations.yaml` | [API integrations](../reference/resources/api_integrations.md) |
| Tools from external MCP servers | `config/mcp.yaml` | [MCP servers](../reference/resources/mcp.md) |
| Transfers and escalation | `config/handoffs.yaml` | [Handoffs](../reference/resources/handoffs.md) |
| SMS messages | `config/sms_templates.yaml` | [SMS templates](../reference/resources/sms.md) |
| Outbound calls and texts | `outbound_campaigns/<campaign>/` | [Outbound campaigns](../reference/resources/outbound_campaigns.md) |
| Values that differ per site or location | `config/variant_attributes.yaml` | [Variants](../reference/resources/variants.md) |
| Greeting, disclaimers, and style for each channel | `voice/configuration.yaml`, `chat/configuration.yaml` | [Voice settings](../reference/resources/voice_settings.md), [chat settings](../reference/resources/chat_settings.md) |
| Speech recognition | `voice/speech_recognition/` | [Speech recognition](../reference/resources/speech_recognition.md) |
| Pronunciation and phrase filtering | `voice/response_control/` | [Response control](../reference/resources/response_control.md) |
| Content safety | `agent_settings/safety_filters.yaml`, with overrides in `voice/` and `chat/` | [Safety filters](../reference/resources/safety_filters.md) |
| Runtime checks on what the agent says and does | `agent_settings/guardrails.yaml` | [Guardrails](../reference/resources/guardrails.md) |
| Languages and translated text | `agent_settings/languages.yaml`, `config/translations.yaml` | [Languages](../reference/resources/languages.md), [translations](../reference/resources/translations.md) |
| Experimental features | `agent_settings/experimental_config.json` | [Experimental config](../reference/resources/experimental_config.md) |
| Simulated conversation tests | `test_suite/` | [Tests](../reference/resources/tests.md) |
| Background notes for your team and Studio Assistant | `context/` | [Context documents](../reference/resources/context.md) |

The [resource reference](../reference/resources.md) has the full rules for each one. Before you build flows or decide where logic belongs, read the common mistakes for [flows](../reference/resources/flows.md#common-mistakes) and for [resource architecture](../development/resource-architecture.md#common-mistakes).

## Step 5 — Check your changes

~~~bash
poly status      # list the changed files
poly diff        # show the changes in detail
poly validate    # check the project locally
poly format      # format Python, YAML, and JSON files
~~~

`poly push` validates the project too, and stops if anything fails, so fix what `poly validate` reports before you push. To throw away a change, `poly revert <file>` restores that file to its last pulled state.

## Step 6 — Push and try it

~~~bash
poly push
~~~

`poly push` sends your changes to the current branch in Dialog Studio. Add `--dry-run` to see what it would send without sending it. See [`poly push`](../reference/cli/push.md) for its other flags.

`poly chat` and `poly test run` run against Dialog Studio, not your local files. They use the last state you pushed to the current branch, so push first, or pass `--push` to either command.

~~~bash
poly chat
poly chat --channel webchat
poly chat --metadata    # show function calls, flow steps, and state each turn
poly test run
~~~

Make test calls, read the transcripts, adjust prompts, flows, and functions, then push and try again. See [Testing](../development/testing.md) for voice calls and simulated conversation tests.

## Step 7 — Review the changes

Merging deploys to live, so check everything on the branch before you merge, not only your latest edits:

~~~bash
poly branch status    # what changed on the branch, and whether main has moved on
poly branch diff      # those changes in detail
~~~

To have someone else review it, share the branch as a diff:

~~~bash
poly branch review
~~~

This creates a GitHub Gist of the branch's changes since it was created. To compare any two branches or versions, use [`poly review create`](../reference/cli/review.md), for example `poly review create --before main --after my-feature`. Reviewers can also open the branch in Dialog Studio.

## Step 8 — Optional: try it in staging

Staging runs one tagged branch, so you and others can test it end to end before it reaches live callers. A typical sequence:

1. Tag the branch, which deploys it to staging:

    ~~~bash
    poly branch tag
    ~~~

2. Test it. Chat with staging:

    ~~~bash
    poly chat --environment staging
    ~~~

    Staging also takes real calls. Set a phone number's environment to Staging in Dialog Studio, under **Integrations › Telephony**, and calls to it reach the tagged branch. See [manage numbers](https://docs.poly.ai/integrations/voice/manage-numbers){ target="_blank" rel="noopener" }.

3. To fix something, change it on a sub-branch. A tagged branch is read-only, so pushes to it are rejected. While on the tagged branch, run `poly branch create <name>`, push your fix to the new branch, then merge that into the tagged branch with `poly branch merge`. Each merge redeploys staging.
4. Merge the tagged branch into `main` with `poly branch merge '<message>'` to deploy it to live, as in Step 9.

Staging follows a few rules:

- Only a branch created directly from `main` can be tagged, and only one branch per project can have the tag. Tagging a branch takes the tag from whichever branch had it.
- To bring in newer changes from `main`, run `poly branch sync` on the tagged branch.
- Merging the tagged branch into `main` archives it. Merging it, or removing the tag with `poly branch untag`, leaves staging empty until you tag another branch, so numbers set to Staging have no agent behind them until then.

See [`poly branch tag`](../reference/cli/branch.md#poly-branch-tag) for the command, and [environments and deployment](../development/environments-and-deployment.md) for how the environments fit together.

## Step 9 — Merge, which deploys to live

~~~bash
poly branch merge 'Add booking flow'
~~~

Merging into `main` deploys the change straight to live, and the command asks you to confirm first. Afterwards, your local checkout switches back to `main`. If the merge has conflicts, see [`poly branch merge`](../reference/cli/branch.md#conflicts).

You can also merge in Dialog Studio: switch to the branch and click **Publish**. The merge is the same, but Dialog Studio makes you sync a branch that is behind `main` first, and while experiments are running it also syncs the change into each variant branch.

If a merge causes problems, roll live back to an earlier version. Find its version hash with `poly deployments list`, and check the rollback with `--dry-run` first:

~~~bash
poly deployments list
poly deployments rollback --to <version_hash> --dry-run
poly deployments rollback --to <version_hash>
~~~

A rollback sets `main` to that version too, so run `poly branch sync` on any branch you made before it. You can't roll back while an experiment is running. See [`poly deployments`](../reference/cli/deployments.md#poly-deployments-rollback) for the rollback flags.

## Step 10 — Monitor performance

Once the change is live, watch how calls go:

~~~bash
poly conversations list
poly conversations search --filter poly_score_v2 lt 3 --env live
poly metrics score
~~~

[`poly conversations`](../reference/cli/conversations.md) lists and searches conversations, and [`poly metrics`](../reference/cli/metrics.md) reports Poly Score and custom metrics. Dialog Studio analytics shows containment, CSAT, handle time, and flagged transcripts.

For the next change, start again from [Step 3](#step-3-create-a-branch) with a new branch.

## Build with a coding agent

A coding agent such as Claude Code, Cursor, or Codex can run the same loop for you. You write the brief, the agent edits the files and pushes them to a branch, and you review the branch before anything goes live.

### Install the skills

`poly setup` installs the ADK's skills into the coding agents it finds on your machine. The skills teach the agent the `poly` workflow on this page: branching, pushing, testing, and reading conversations. If you add a coding agent later, run `poly setup` again; it skips the steps already done. See [`poly setup`](../reference/cli/setup.md) for flags that target one agent.

### Write the brief

Gather everything before you start. Context given piecemeal produces piecemeal output. Include:

- what the agent is for, and the use cases it must handle
- business rules
- API endpoint URLs and links to the API documentation
- internal notes, emails, and other reference material
- patterns that worked well in earlier projects

The more complete the brief, the less you have to correct.

### Let it build, then review

1. Connect a project as in [Step 1](#step-1-connect-a-project), or have the agent do it, for example with `poly init --region <region> --account_id <account_id> --project_id <project_id>`.
2. Have the agent run `poly docs --all` before it writes any files. Without the resource reference, it guesses file structure and field names. Point it at the [conv object reference](https://docs.poly.ai/tools/classes/conv-object){ target="_blank" rel="noopener" } for the runtime methods `poly docs` doesn't cover.
3. The agent creates a branch, edits the files, validates them, and pushes. It can try its own work with `poly chat` and `poly test run`.
4. Review the branch yourself, as in [Step 7](#step-7-review-the-changes). Check the flows, functions, topics, and API integrations it wrote. Merge only when you're happy with it, because merging deploys to live.

## Next steps

<div class="grid cards" markdown>

-   **Restaurant booking agent**

    ---

    Apply the workflow to a real-world example with flows, functions, and variants.

    [Open restaurant booking tutorial](./restaurant-booking-agent.md)

-   **Core concepts**

    ---

    Understand resource architecture, local development patterns, and team workflows.

    [Open core concepts](../development/working-locally.md)

-   **CLI reference**

    ---

    Explore the available ADK commands and options.

    [Open CLI reference](../reference/cli.md)

</div>
