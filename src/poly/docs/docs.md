# Poly ADK

## Overview

Poly-ADK is a CLI tool and Python package for managing PolyAI Dialog Studio projects locally. It provides a Git-like workflow for synchronizing agent configurations between your local filesystem and the Dialog Studio platform, so agent development fits into your existing build and review cycles.

Each project defines an AI voice or webchat agent. Resources in the project (flows, functions, topics, etc.) control the agent's runtime behavior.

## Project Structure

```
<account>/<project>/
├── _gen/                               # Generated stubs - do not edit
├── agent_settings/                     # Agent identity and behavior
│   ├── languages.yaml                  # Optional
│   ├── persona.txt                     # The Dialog Studio "Role" field
│   ├── rules.txt
│   ├── safety_filters.yaml
│   └── experimental_config.json        # Optional
├── config/                             # Configuration
│   ├── api_integrations.yaml           # Optional
│   ├── entities.yaml                   # Optional
│   ├── handoffs.yaml                   # Optional
│   ├── mcp.yaml                        # Optional
│   ├── sms_templates.yaml              # Optional
│   ├── translations.yaml               # Optional
│   └── variant_attributes.yaml         # Optional
├── voice/                              # Voice channel settings
│   ├── configuration.yaml              # Greeting, disclaimer, style prompt, filler phrases, ambience
│   ├── safety_filters.yaml             # Optional
│   ├── speech_recognition/
│   │   ├── asr_settings.yaml           # Turn-taking: speech end delay, barge-in
│   │   ├── keyphrase_boosting.yaml     # Optional
│   │   └── transcript_corrections.yaml # Optional
│   └── response_control/
│       ├── pronunciations.yaml         # Optional - TTS rules
│       └── phrase_filtering.yaml       # Optional - stop keywords
├── chat/                               # Chat channel settings
│   ├── configuration.yaml              # Greeting, style prompt
│   └── safety_filters.yaml             # Optional
├── context/                            # Optional - document context files
│   └── {document_name}.md
├── flows/                              # Optional - flow definitions
│   └── {flow_name}/
│       ├── flow_config.yaml
│       ├── steps/
│       │   └── {step_name}.yaml
│       ├── function_steps/
│       │   └── {function_step}.py
│       └── functions/
│           └── {function_name}.py
├── outbound_campaigns/                 # Optional - outbound campaign drafts
│   └── {campaign_name}/
│       ├── campaign.yaml
│       └── functions/
│           └── {node_name}.py
├── functions/                          # Global functions (shared across flows)
│   ├── start_function.py               # Optional - runs at call start
│   ├── end_function.py                 # Optional - runs at call end
│   └── {function_name}.py
├── topics/                             # Knowledge base topics
│   └── {topic_name}.yaml
├── test_suite/                         # Optional - simulated conversation tests
│   └── {test_name}.yaml
└── project.yaml                        # Project metadata (region, account_id, project_id)
```

## CLI Commands

| Command | Description |
|---------|-------------|
| `poly init` | Initialize a new project (interactive or with `--region`, `--account_id`, `--project_id`) |
| `poly pull` | Pull remote config into local project (`-f` to force overwrite) |
| `poly push` | Push local changes to Dialog Studio (`--dry-run` to preview; `-f` overwrites remote changes, including edits made in Dialog Studio; `--skip-validation` skips the local checks) |
| `poly status` | List changed files |
| `poly diff` | Show full diffs (optionally for specific files, deployment hashes or between versions with `--before`/`--after`) |
| `poly revert` | Revert local changes (all by default, or specific files) |
| `poly branch` | Branch management: `list`, `create`, `switch`, `current` |
| `poly format` | Format resource files (all or `--files` for specific files) |
| `poly validate` | Validate project configuration locally |
| `poly review` | Diff review page: `create` (local vs remote, version hash, or `--before`/`--after`), `list`, `delete` |
| `poly deployments` | Manage deployments (`list`, with `--env`, `--limit`, `--offset`, `--hash`, `--details`) |
| `poly campaign` | Outbound campaigns: `validate`, `preview`, `test`, and `publish`/`pause`/`resume`/`archive` on live |
| `poly chat` | Interactive chat session with the agent (`--environment`, `--channel`, `--sip-header`, `--functions`, `--flows`, `--state`) |
| `poly docs` | Output resource documentation (`poly docs flows functions topics`, or `--all` for everything) |

Use `poly -h` and `poly {command} -h` for more detailed information

## CLI Workflow

The standard CLI workflow is the following:
1. (If not already) Initialise the agent on the local machine using `poly init`. The Agent must exist on Dialog Studio first. This will create the project in `account_id/project_id`
2. Get latest version of project using `poly pull`. To override all local changes use the `--force` flag.
3. Start a new branch `poly branch create {name}`. The new branch starts from your current branch; use `--from {branch}` to start it from another one. You can navigate between branches using `poly branch switch {name}` and check your current branch using `poly branch current` and existing branches with `poly branch list`
4. Edit files locally, use `poly diff` and `poly status` to track changes.
5. Validate your changes are valid with Dialog Studio using `poly validate`
6. Push changes with `poly push`
7. Test and chat with your agent using `poly chat`
8. (Optional) Once ready, use `poly review` and compare your changes to `main`/`live` to generate a GitHub Gist to share with a reviewer. A GitHub environment token is required for this step.
9. Merge your changes with `poly branch merge '<message>'`. Merging into `main` deploys to live.

If work is done to your branch on the Dialog Studio UI that you wish to pull into your local version, you can use `poly pull`. This will merge those changes with yours and show merge markers if a merge conflict occurs.

Commands also must be run from within your project folder. If you are not within your project folder, you can specify where your project is using the `--path` flag

## Resource Reference Syntax

These placeholders can be used in prompts, rules, topics, and other text fields to reference project resources:

| Syntax | Resolves to | Usable in |
|--------|-------------|-----------|
| `{{fn:function_name}}` | Global function | Rules, topic actions, advanced step prompts |
| `{{ft:function_name}}` | Flow transition function | Advanced step prompts (same flow only) |
| `{{entity:entity_name}}` | Collected entity value | Flow step prompts |
| `{{attr:attribute_name}}` | Variant attribute | Rules, persona, flow step prompts, topics, greeting, disclaimer |
| `{{twilio_sms:template_name}}` | SMS template | Rules, topic actions, advanced step prompts |
| `{{ho:handoff_name}}` | Handoff destination | Rules, topic actions, advanced step prompts |
| `{{vrbl:variable_name}}` | State variable | Rules, persona, flow step prompts, topics, greeting, disclaimer, SMS templates, handoff wording |
| `{{tn:translation_key}}` | Translation | Rules, topics, greeting, disclaimer, SMS templates (not flow step prompts) |

## Documentation

Resource-specific documentation is available via `poly docs {resource} [resource ...]` or `poly docs --all`.

| Name | Description |
|------|-------------|
| `agent_settings` | Persona, rules |
| `api_integrations` | External HTTP API definitions |
| `chat_settings` | Chat greeting, style prompt |
| `context` | Context files for agent knowledge |
| `entities` | Structured data collection |
| `experimental_config` | Feature flags |
| `flows` | Multistep processes with steps, functions, conditions |
| `handoffs` | SIP call transfers, handoff reasons and the default transfer message |
| `functions` | Global and flow functions, decorators, state, metrics |
| `languages` | Default and additional language configuration |
| `mcp` | MCP servers the agent connects to |
| `outbound_campaigns` | Outbound campaign settings, node graph and node functions |
| `tests` | Simulated conversation test cases |
| `safety_filters` | Content moderation settings |
| `sms` | Text message templates |
| `speech_recognition` | ASR settings, keyphrase boosting, transcript corrections |
| `response_control` | Pronunciations, phrase filters |
| `topics` | Knowledge base for RAG |
| `translations` | Localized text strings per language |
| `variants` | Per-variant configuration |
| `voice_settings` | Voice greeting, disclaimer, style prompt |
| `variables` | State variables referenced in code |
