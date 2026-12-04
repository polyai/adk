---
title: CLI reference
description: Index of every command provided by the PolyAI ADK CLI, with the flags shared across all of them.
---

# CLI reference

<p class="lead">
The PolyAI ADK is accessed through the <code>poly</code> command.
Use the CLI help output as the first source of truth.
</p>

## Start with help

To see all available commands and options:

~~~bash
poly --help
~~~

Commands are listed under section headers so related ones stay together:

| Section | Commands |
|---|---|
| Getting started | `init`, `setup`, `login`, `apikey`, `studio`, `project` |
| Project sync | `pull`, `push`, `status`, `revert`, `format`, `validate`, `diff`, `review`, `branch`, `test`, `rtc`, `chat`, `call` |
| Builder API | `deployments`, `metrics`, `conversations`, `audio-cache`, `functions`, `campaign`, `library` |
| Other | `template`, `docs`, `completion` |

Each command also supports its own help output. For example:

~~~bash
poly push --help
~~~

!!! tip "Use help output as the source of truth"

    The installed CLI is the fastest way to confirm the commands and flags available in your local environment.

## Commands

### Setting up

| Command | Purpose |
|---|---|
| [`poly setup`](./cli/setup.md) | Set up everything in one command: auth, completion, AI skills, and a project |
| [`poly login`](./cli/login.md) | Sign in to, or sign up for, an Agent Studio account |
| [`poly apikey`](./cli/apikey.md) | Get an account-scoped API key for the PolyAI APIs / Dialog RSN and export `POLY_API_KEY` (`--type model` for a Models-only key in `POLY_MODEL_API_KEY`, `--expires-in` for its lifetime) |
| [`poly init`](./cli/init.md) | Connect a local folder to an existing project |
| [`poly project`](./cli/project.md) | Create and manage Agent Studio projects |
| [`poly template`](./cli/template.md) | Browse and load example project templates |
| [`poly completion`](./cli/completion.md) | Output a shell completion script |

### Editing and syncing

| Command | Purpose |
|---|---|
| [`poly pull`](./cli/pull.md) | Pull remote configuration into the local project |
| [`poly push`](./cli/push.md) | Push local changes to Agent Studio |
| [`poly status`](./cli/status.md) | List changed files |
| [`poly diff`](./cli/diff.md) | Show local changes in detail |
| [`poly revert`](./cli/revert.md) | Discard local changes |
| [`poly format`](./cli/format.md) | Format resource files |
| [`poly validate`](./cli/validate.md) | Validate the project locally |

### Branches and review

| Command | Purpose |
|---|---|
| [`poly branch`](./cli/branch.md) | Create, switch, inspect, and merge branches |
| [`poly review`](./cli/review.md) | Publish a diff for review |

### Testing and inspection

| Command | Purpose |
|---|---|
| [`poly chat`](./cli/chat.md) | Talk to the agent interactively |
| [`poly call`](./cli/call.md) | Voice-call the agent using your microphone and speaker |
| [`poly test`](./cli/test.md) | Run and inspect simulated conversation tests |
| [`poly conversations`](./cli/conversations.md) | List and inspect real conversations |
| [`poly metrics`](./cli/metrics.md) | Define and manage the project's custom metrics |
| [`poly docs`](./cli/docs.md) | Output resource documentation |

### Deployment and configuration

| Command | Purpose |
|---|---|
| [`poly deployments`](./cli/deployments.md) | List, promote, and roll back deployments |
| [`poly rtc`](./cli/rtc.md) | Manage per-environment Real-Time Configuration |
| [`poly audio-cache`](./cli/audio-cache.md) | Inspect and replace cached TTS audio |
| [`poly functions`](./cli/functions.md) | Run and validate Functions via the REST API |
| [`poly campaign`](./cli/campaign.md) | Validate, preview, test, publish, pause, resume and archive outbound campaigns |
| [`poly library`](./cli/library.md) | List the language and ASR models available in the region |
| [`poly studio`](./cli/studio.md) | Open the project in the Agent Studio web app |

## Shared flags

Most commands accept the same four flags:

| Flag | Description |
|---|---|
| `--path PATH` | Base path to the project. Defaults to the current working directory. |
| `--json` | Print a single JSON object on stdout, for scripting. See below. |
| `--verbose` | Show full error tracebacks. |
| `--debug` | Display debug logs. |

!!! tip "Run commands from the project folder"

    ADK commands are expected to be run from within your local project directory. If needed, use `--path` to point to a project explicitly.

## Regions

Every command that takes `--region` accepts the same names:

| Region | Description |
|---|---|
| `us` | US — enterprise workspaces |
| `eu` | EU West — enterprise workspaces |
| `uk` | UK — enterprise workspaces |
| `studio` | Agent Studio self-serve accounts |

Enterprise regions need an account provisioned by PolyAI; `studio` is where self-serve sign-up creates your workspace. The region is saved in the project's `project.yaml` and the ADK key for it in `~/.poly/credentials.json`, so you only pass `--region` when creating, connecting or logging in to a project. The older spellings `us-1`, `euw-1` and `uk-1` are still accepted.

## Machine-readable JSON output

All core subcommands accept a `--json` flag that switches stdout to a single JSON object. This is designed for scripting, CI pipelines, and any integration that needs stable, parseable output rather than human-readable console text.

~~~bash
poly status --json
poly push --json
poly pull --json
poly validate --json
poly diff --json
poly revert --json
poly branch list --json
poly branch create my-feature --json
poly branch switch my-feature --json
poly branch current --json
poly branch delete --json
poly branch delete my-feature --json
poly branch merge 'Merge message' --json
poly format --json
poly init --region us --account_id 123 --project_id my_project --json
poly project create --region us --account_id my-account --name my-project --json
poly chat --json -m 'Hello'
poly chat --json --input-file ./script.txt
poly deployments show abc123def --json
poly deployments list --json
poly deployments promote --from <id> --to pre-release --force --json
poly deployments rollback --to <id> --force --json
poly metrics list --json
poly metrics export --json
poly metrics add --name BOOKING_CONFIRMED --type bool --json
poly metrics edit BOOKING_CONFIRMED --active false --json
poly metrics import metrics.yaml --dry-run --json
poly conversations list --json
poly conversations get <conversation_id> --json
poly conversations get-audio <conversation_id> --json
poly audio-cache list --json
poly audio-cache get-file <entry_id> --json
poly audio-cache update-file <entry_id> --file replacement.wav --json
poly audio-cache delete <entry_id> --json
poly audio-cache bulk-delete --ids id1,id2 --json
poly audio-cache synthesize <entry_id> --text "Hello" --json
poly functions execute <function_name> --args '{"x": 1}' --json
poly functions validate --json
poly campaign validate 'Appointment reminders' --json
poly campaign preview 'Appointment reminders' --phone +15550100 --json
poly campaign test 'Appointment reminders' --phone +15550100 --json
poly campaign pause 'Appointment reminders' --json
poly apikey --region studio --json
~~~

### `--json` contract

When `--json` is used:

- stdout contains exactly one JSON object
- the process exits with code `0` on success and non-zero on failure
- human-readable console messages are suppressed
- error responses always include `{ "success": false, "error": "...", "traceback": "..." }`

The exact top-level keys vary by command — each command's page documents its own output shape.

!!! info "`--interactive` and `--json` cannot be used together"

    `poly branch merge --interactive` requires a terminal for its conflict-resolution prompts and is incompatible with `--json`.

!!! info "`--json` implies `--force` for deployments commands"

    When `--json` is used with `poly deployments promote` or `poly deployments rollback`, the confirmation prompt is automatically skipped (equivalent to passing `--force`).

### Advanced JSON-driven workflows

A few commands support extra flags for piping JSON between invocations instead of hitting the API each time:

| Flag | Commands | Description |
|---|---|---|
| `--from-projection <source>` | `pull`, `push`, `init`, `branch switch` | Supply a projection JSON directly (file path, inline string, or `-` for stdin) instead of fetching it from the API. Useful for offline workflows and integration testing. |
| `--output-json-projection` | `pull`, `init`, `branch switch` | Include the projection in the `--json` output, so it can be captured and fed into another command's `--from-projection`. |
| `--output-json-commands` | `push` | Add a `commands` array to the `--json` output, containing the serialized Agent Studio commands that were staged. Useful for dry-run review and integration testing. |

~~~bash
poly pull --from-projection - < projection.json
poly push --from-projection '{"topics": [...], ...}'
poly pull --json --output-json-projection | jq .projection > proj.json
poly push --json --dry-run --output-json-commands
~~~

## Usage data

Every `poly` command sends one usage event when it finishes: the command name, how long it took, and whether it succeeded, failed or was interrupted. A failure names the error's type (for example `HTTPError` and its status code), never its message. `poly login`, `poly setup` and `poly apikey` also report their steps, and whether the sign-in created a new studio account.

Each event carries your OS, Python and ADK versions, how the ADK was installed (`uv tool`, `pipx`, `pip`, ...), whether it runs in a terminal, and which coding agent started it, if any (Claude Code, Cursor or Codex, from the environment variables they set).

Once you sign in, events are tied to your PolyAI email and account, the same as your activity in Agent Studio. Before that they use a random id stored in `~/.poly/telemetry.json`, which is linked to your email the first time you sign in on that machine.

Never sent: API keys or tokens, command arguments, file paths or contents, project or agent data.

To turn it off, set `POLY_NO_TELEMETRY=1` or `DO_NOT_TRACK=1`. Nothing is sent while either is set.

Separately, each request a command makes to the PolyAI platform names that command (for example `pull` or `branch list`) in an `X-Poly-Command` header, next to the `X-Poly-Source: adk` header it already sends. Requests also send `User-Agent: polyai-adk/<version>`, the standard way a client names itself. The opt-out above also stops the `X-Poly-Command` header; `X-Poly-Source` and the `User-Agent` carry no usage detail and are always sent.

## Related pages

- [Working locally](../development/working-locally.md) — the edit, push, and test loop these commands fit into
- [Resource reference](./resources.md) — the resources these commands operate on
