---
name: poly-adk-workflow
description: >
  This skill should be used when the user wants to "build an agent", "update an agent",
  "create a PolyAI project", "push changes to Dialog Studio", or work with the PolyAI ADK
  (`poly`) in any way. Entrypoint for the PolyAI ADK skills suite — covers setup, project
  structure, resource choice, and the core edit/validate/push/test/merge workflow, and
  routes to the task-specific skills (testing, branching, conversations, rtc).
metadata:
  author: PolyAI
  license: Apache-2.0
  version: 0.103.1
  requires:
    bins:
      - poly
    install: "uv tool install polyai-adk"
---

# PolyAI ADK workflow

The PolyAI ADK (`poly`) is a CLI for building dialog agents on the Dialog Studio platform. It gives you a Git-like local workflow: agent resources (flows, functions, topics, entities, settings) live on disk as YAML, text, and Python files, and you `pull`, `push`, `branch`, and `merge` them against the platform.

Use `poly <command> --help` as the source of truth for flags. Almost every command accepts `--json` (a single JSON object on stdout, exit code 0 on success) — prefer it when you need to parse output.

## Task-specific skills

This skill covers setup and the core loop. Load the matching skill when the task goes deeper:

| Task | Skill |
|---|---|
| Testing the agent — scripted chat, running the test suite, writing test cases | `poly-adk-testing` |
| Merge conflicts, branch management, sharing reviews | `poly-adk-branching` |
| Inspecting real conversations, reading Poly Score and metrics, searching transcripts, logging | `poly-adk-conversations` |
| Per-environment real-time configuration | `poly-adk-rtc` |

## 1. Installing and updating

Assume `poly` is installed. If a command fails because it isn't:

- **Install** → `uv tool install polyai-adk` (install `uv` first if needed: `curl -LsSf https://astral.sh/uv/install.sh | sh`)
- **Update to latest** → `uv tool upgrade polyai-adk`

## 2. Authentication

Assume the user is already logged in — do not check credentials up front. Only if a command fails with an authentication error, ask the user to run `poly login` — it opens a browser to sign in, so they must complete it themselves. Regions: `studio` for self-serve accounts, `us` / `eu` / `uk` for enterprise workspaces. On a fresh machine, `poly setup` runs sign-in plus shell completion, AI skills, and project setup in one command.

Credentials are resolved in this order: `~/.poly/credentials.json` (written by `poly login`), then a region-scoped env var (`POLY_ADK_KEY_US` / `POLY_ADK_KEY_EUW` / `POLY_ADK_KEY_UK` / `POLY_ADK_KEY_STUDIO`), then `POLY_ADK_KEY`, then `POLY_API_KEY` (the account API key from the developer home or `poly apikey`, which reaches only its own workspace) — useful when debugging why the CLI is using the wrong account or region. When no key resolves, the error names the region, any other regions that already hold a key, and `poly login --region <region>` or exporting `POLY_API_KEY` as the fix. A 401 or 403 on a key from `POLY_API_KEY` usually means a Models-only key or the wrong region; the error says so.

`poly apikey` ends with one Dialog-RSN-1 call on the new key and prints the model's reply, then the docs links; show the user that output. If they want the PolyAI docs in their coding agent, add the docs MCP server `https://docs.poly.ai/mcp` (Claude Code: `claude mcp add --transport http polyai-docs https://docs.poly.ai/mcp`), or read `https://docs.poly.ai/llms.txt` without MCP. A failed call still exits 0; `first_call.outcome` under `--json` says what happened.

## 3. Load the resource documentation

Before creating or editing any resource, load the built-in docs — they define each resource type's exact schema, valid values, and conventions:

```bash
poly docs # For the top level overview of all resource types
poly docs {resource name} # For a specific resource type, e.g. flows, functions, topics, etc.
poly docs flows functions topics # For multiple resource types at once
```

Read the relevant sections before writing files. Do not guess at resource schemas — `poly docs` is authoritative for the installed version.

### Choosing the right resource type

The three that overlap most are rules, topics, and functions. The test: if an instruction is **always true**, it belongs in `agent_settings/rules.txt`; if it's only relevant **when a subject comes up**, it belongs in a topic; if it needs a **comparison, calculation, or API call**, it belongs in a Python function. Prompts are for collecting and presenting information; Python is for branching, routing, and validation — never write "if X then Y" conditionals in prompt text.

Resources reference each other by name with `{{prefix:name}}` placeholders (`{{fn:}}` functions, `{{ft:}}` flow transition functions, `{{entity:}}` entities, `{{ho:}}` handoffs, `{{attr:}}` variant attributes, `{{vrbl:}}` state variables, `{{twilio_sms:}}` SMS templates, `{{tn:}}` translations). `poly validate` checks every reference resolves.

Handoffs live in `config/handoffs.yaml`: destinations (`handoffs`), reasons (`reasons`) and the default transfer message (`transfer_message`). When a project has reasons, the agent hands off by reason and the platform says the line and transfers, so describe *when* to hand off in each reason's `description` rather than in rules with `{{ho:}}`. Map each reason to a destination with `call: {transfer_to: ...}`, or give it a `message` or `not_offered` outcome; chat never transfers. Wording, messages and `transfer_message.call` reference state with `{{vrbl:}}`, like prompts. Projects without reasons keep using `{{ho:}}` and `conv.call_handoff`. Run `poly docs handoffs` for the full shape.

## 4. Set up or connect a project

```bash
poly project create   # create a new Dialog Studio project and pull it locally
poly init             # connect to an existing project (interactive pickers)
poly template list    # optional: start from a pre-built template
poly template load <name>
```

Projects land in a `<account_id>/<project_id>/` directory. **Run all `poly` commands from inside the project directory**, or pass `--path`.

A project looks like:

```text
<account>/<project>/
├── _gen/                    # Generated stubs — NEVER edit
├── agent_settings/          # persona.txt, rules.txt, guardrails, languages
├── config/                  # entities, handoffs, sms_templates, api_integrations, mcp, variants, translations
├── context/                 # background docs for Studio Assistant
├── voice/                   # voice channel config, speech_recognition/, response_control/
├── chat/                    # webchat channel config
├── flows/                   # multi-step guided conversations
├── functions/               # Python functions (deterministic logic, lifecycle hooks)
├── outbound_campaigns/      # outbound campaign drafts: campaign.yaml + functions/<node name>.py
├── topics/                  # knowledge base entries
├── test_suite/              # simulated conversation tests
├── real_time_configuration/ # per-environment RTC (see poly-adk-rtc)
└── project.yaml             # project metadata
```

## 5. The core development loop

**Never work on `main`.** Every change goes on a branch: create one before editing. If you push on `main`, `poly push` creates a branch with a generated name (`ADK-…`) and switches to it (`switched_to` in `--json`) rather than writing to `main`. The branch you are on determines what `poly push` writes to and what `poly chat` talks to.

```bash
poly pull                        # 1. start from the latest state on main
poly branch create <name> --from main  # 2. create + switch to a branch from main
# 3. edit resource files on disk
poly status                      # 4. see unpushed local changes
poly diff                        #    inspect them in detail
poly validate                    # 5. catch structural errors locally, before pushing
poly push                        # 6. push to the branch
poly chat --push                 # 7. test interactively (see poly-adk-testing)
poly test run                    #    and/or run the simulated test suite
# 8. iterate: repeat 3–7
poly branch diff                 # 9. review everything on the branch since creation
poly branch merge '<message>'    # 10. merge into main, which deploys to live (ask the user first)
```

Key distinctions:

- `poly status` / `poly diff` show **unpushed local edits**; `poly branch status` / `poly branch diff` show **everything on the branch** since it was created. Use the branch-level commands before merging.
- `poly revert` discards local changes; `poly format` normalizes resource files.
- `poly pull` three-way merges rather than overwriting, and `poly branch merge` can conflict — if either reports conflicts, load `poly-adk-branching` for the resolution workflow.

## 6. Testing

Four layers, catching different problems — load `poly-adk-testing` for the details of each:

| Command | Catches | Runs against |
|---|---|---|
| `poly validate` | Invalid resources, missing values, broken references, function imports that don't resolve | Local files |
| `poly chat` | Conversational behavior, judged by reading | Last **pushed** state |
| `poly test run` | Regressions, repeatably | Last **pushed** state |
| `poly conversations`, `poly transcripts`, `poly metrics score` | What happened on real calls, and how they scored | Live traffic |

`poly chat` and `poly test run` run against the last pushed state, **not** local files — push first, or use `poly chat --push` / `poly test run --push`.

## 7. Deployment

Merging into `main` deploys straight to `live`, which is production. There is no separate deploy or promote step, so test and review on the branch before merging.

```bash
poly deployments list             # what is deployed to live
poly deployments show <hash>      # one version, with a summary of what it changed
poly deployments rollback --to <deployment_id> --dry-run   # preview returning live to an earlier version
```

**Never merge into `main` or roll back unless the user explicitly asks** — both change what live callers get. `poly branch merge` prompts before merging into `main`, but `--force` and `--json` skip the prompt. Never run a merge to check for conflicts: a clean one completes at once. Use `poly branch sync` (see `poly-adk-branching`).

To check a change in staging first, the user can tag a branch made from `main` with `poly branch tag`. A tagged branch is read-only: make changes on a branch created from it and merge them in. `poly chat -e staging` chats with it. Load `poly-adk-branching` for the details.

**Never run `poly campaign publish`, `pause`, `resume`, `archive` or `test` unless the user explicitly asks** — they act on the live campaign, `test` calls or texts a real person, and `--json` skips the confirmation. `poly campaign validate` and `preview` are safe: nothing is sent.

## Account secrets

Use `poly secrets list` to discover account secret names and project access without reading values. `--current-project` filters the list to secrets the current project can use. The human list shows project names and IDs. Scripts receive IDs in JSON.

In a terminal, `poly secrets set` opens a picker. Supply a name to skip it. For a new secret, choose the type, optional description and projects with access. For an existing secret, choose **Value or type** to edit the value or convert its type. You can include description and project access changes in the same save. The key editor lists stored key names and supports adding, updating and deleting keys. Values come from hidden prompts or stdin. Review the key names and access changes before confirming the live save. Use `poly secrets delete` without names for a multi-select picker. Scripts must supply names and pass `--yes` or `--json` to confirm writes.

New secrets default to `single`. Use `--type single` or `--type key-value` to choose a type. Changing an existing secret’s type requires a complete replacement value. For a conversion to key-value, supply every key with a string value. Conversions reject JSON `null` entries and `--delete-key`, and preserve description and access unless explicitly changed.

Description and access changes alone preserve the stored value. New secrets default to the current project's access; use repeatable `--project`, `--no-projects`, or `--grant` / `--revoke` to change it. Existing key-value secrets update only the supplied keys and preserve omitted keys. A JSON `null` or repeatable `--delete-key KEY` deletes a key; at least one key must remain. New key-value secrets require string values. `--json` never prompts and requires stdin when supplying values; metadata-only updates and `--delete-key` need no value.

These commands change account storage directly across all environments, including live; they do not go through the branch/push/deployment workflow. Only write or delete secrets when the user requests it. Use `poly secrets --help` for the command reference.

## Rules and gotchas

- Never edit anything under `_gen/` — generated stubs.
- Never work on `main`; check `poly branch current` if unsure.
- Run `poly validate` before every push — push runs the same validation and rejects what validate rejects.
- Use `--force` or `--skip-validation` only when the user asks. `--force` overwrites remote changes on push and discards local work on pull.
- `config/handoffs.yaml` is the full list of destinations and reasons: anything missing from it is deleted on push. Pull before editing it, and edit it in place.
- Testing has real side effects:
  - `transfer_test_calls` on a handoff destination defaults to `true`, so test calls really transfer to that number.
  - Before testing functions that call real APIs, ask the user for a sandbox URL for the integration's `sandbox` environment, or use `api_mocks`. Mocks that run out fall through to the real API.
- `poly branch delete --json` skips its confirmation; delete a branch only when the user asks.
- Python functions callable by the model need `@func_description` and `@func_parameter` decorators; without them the platform creates the function with no parameters and calls fail at runtime. Lifecycle functions and function steps don't need them.
- Keep resource names stable — resources reference each other by name (`{{prefix:name}}` syntax).
- Keep branches small and focused; pull before starting work so conflicts stay small.
- The web UI edits the same branches — someone may change the branch in Dialog Studio while you work; `poly pull` reconciles.
