---
title: poly apikey
description: Reference for the `poly apikey` command.
---

# `poly apikey`

`poly apikey` is the narrower cousin of [`poly login`](./login.md): it gets you an account-scoped API key for the PolyAI APIs and Dialog RSN, not an ADK setup. It signs you in, creates that key (or reuses the one already in your shell profile), exports it as `POLY_API_KEY` into your shell profile, and ends with one Dialog-RSN-1 call on the key so you see the model answer.

It is designed for AI coding assistants: with `--json` (or no terminal) it never prompts, so an agent can run it unattended. The one prompt it has is the account picker, shown only at a terminal without `--json` when you belong to more than one account. To set up the ADK itself, use [`poly setup`](./setup.md) or [`poly login`](./login.md) instead — those are the interactive path for a human at the keyboard, and the ADK reads `~/.poly/credentials.json` first, using `POLY_API_KEY` only when no ADK key is set.

Examples:

~~~bash
poly apikey --region studio
poly apikey --region studio --account-id acc-123
poly apikey --region studio --key-name my-key --force
poly apikey --region us
poly apikey --region studio --no-session-cache
poly apikey --region studio --expires-in 365d --force
poly apikey --region studio --type model --expires-in 30d
poly apikey --region studio --no-call
~~~

### Key types and expiry

`--type` picks what the key can call. It maps to the two choices on Dialog Studio's API keys page:

| `--type` | Can call | Dialog Studio shows | Exported as |
|---|---|---|---|
| `agent` (default) | Every API: ADK work, the Data API, the Builder and Data MCP servers, and the Models API | All APIs | `POLY_API_KEY`, and saved to `~/.poly/credentials.json` |
| `model` | Only the Models / realtime API | Model API | `POLY_MODEL_API_KEY` only |

Each type has its own variable, so the two keys live side by side: creating, reusing or replacing a `model` key never touches `POLY_API_KEY` or the ADK credential, since a model key can't run the ADK. A model key gets its own default name (`cli-generated-key-model`) so it never collides with your agent key. Read it from `POLY_MODEL_API_KEY` in your realtime code.

`--expires-in` sets how long a new key lasts: `30d`, `90d` (the default), `365d`, or `never`. The expiry is worked out on your machine as an absolute UTC time. When you re-run and the key is reused, the summary shows its type and expiry, and warns you when it expires within 14 days. Once it has expired, the run stops with exit code `2`, says when it expired, and tells you to re-run with `--force` to create a new one. A key that was revoked (it is no longer in the account's key list) is reported the same way.

`poly apikey`:

1. Signs in via the Auth0 device authorization flow. For `--region studio`, this is a dedicated client whose login page shows only "Continue with GitHub". For any other `--region`, it's the same standard sign-in page (email/SSO) that [`poly login`](./login.md) uses. The sign-in is kept in `~/.poly/apikey_session` (readable only by you) until it expires, so a re-run does not sign you in again; `--no-session-cache` skips this.
2. Calls the authorise endpoint. On `studio`, this creates your workspace if you don't already have one. On an enterprise region (`us`, `uk`, `eu`), your account must already be provisioned by PolyAI — the command stops with a clear message if it isn't.
3. Resolves your account id — by default, polls for up to 20 seconds for the newly created account to appear; pass `--account-id` to skip this. With more than one account, a terminal shows a picker; otherwise the command stops and lists them so you can re-run with `--account-id`.
4. Reuses the key already in your shell profile for that `--type` (`POLY_API_KEY`, or `POLY_MODEL_API_KEY` for `--type model`) if it works for the account, otherwise creates a new key of the `--type` and `--expires-in` you asked for. A reused key keeps the expiry it was created with: if you pass `--expires-in` and the key is reused, the command says it didn't apply and that `--force` creates a fresh key. It never re-creates a key on its own. It looks the reused key up in the account's key list (by its first and last four characters) to show its type and expiry, and warns if it expires within 14 days or isn't the `--type` you asked for. If the platform doesn't accept your profile's key for the account (for example because it expired), the command stops without creating anything and tells you to re-run with `--force`, which creates a new key and replaces it. Unlike [`poly login`](./login.md)'s Personal Access Token, this key is **account-scoped**.
5. Saves an `agent` key to `~/.poly/credentials.json` under `--region` — but only if no entry for that region already exists there. A `model` key is never saved there. An existing ADK credential is never overwritten, and credentials for different regions coexist independently.
6. Writes `export POLY_API_KEY="..."` (`POLY_MODEL_API_KEY` for `--type model`; or, on Windows, sets the variable in your user environment) into your detected shell profile, so new shells and processes pick it up automatically. It's exported for the PolyAI SDKs and other tools that read `POLY_API_KEY` directly. The ADK reads `~/.poly/credentials.json` first, and uses this variable when no ADK key is set.
7. Makes one Dialog-RSN-1 call on the key: the platform sends a fixed message on it and the command prints the model's reply (text only; no audio is played). The key goes to the platform in the request body and is never printed or logged. The call goes through the same route as the developer home's first-call button, and takes a few seconds of connected time from your credit. `--no-call` skips it; `poly setup` never makes it. If the call doesn't answer (the key was refused, it took too long, the cluster has no realtime endpoint, the model couldn't answer, or another call on the account is still running), the command says why and still exits `0`: the key is created and saved, and a re-run tries the call again.
8. Prints a summary with the key masked, the model's reply (or why there is none), then where to go next: the ADK's [Working locally](https://docs.poly.ai/adk/concepts/working-locally) and [Build an agent](https://docs.poly.ai/adk/tutorials/build-an-agent) pages, and the PolyAI docs MCP server (`https://docs.poly.ai/mcp`, with the `claude mcp add` line for Claude Code, and `https://docs.poly.ai/llms.txt` for agents without MCP). Nothing is printed after that. Your sign-in token is never printed or logged.

Exit codes: `0` on success, including when the final call doesn't answer, `1` on a sign-in, account, or API failure, `2` when the platform doesn't accept the `POLY_API_KEY` in your profile for the account and `--force` was not passed.

### Windows

Install [uv](https://docs.astral.sh/uv/) with `winget install astral-sh.uv`. If `poly` is not found after installing, run `uv tool update-shell` and open a new terminal. `POLY_API_KEY` is written to your user environment (`HKCU\Environment`) rather than a shell profile file — it is visible in new terminals and under System Properties → Environment Variables → User variables.

| Flag | Description |
|---|---|
| `--region REGION` | Region/cluster to create the key for. Required. One of `us`, `eu`, `uk`, `studio` — see [Regions](../cli.md#regions). |
| `--key-name NAME` | Name for the account-scoped API key. Defaults to `cli-generated-key` for `studio`, or `cli-generated-key-<region>` for any other region, with `-model` added for a model key. |
| `--type {agent,model}` | What the key can call. `agent` (default) is every API ("All APIs" in Dialog Studio); `model` is the Models / realtime API only ("Model API"), exported as `POLY_MODEL_API_KEY` instead. See [Key types and expiry](#key-types-and-expiry). |
| `--expires-in {30d,90d,365d,never}` | How long until a new key expires. Defaults to `90d`. Doesn't change a key reused from your profile. |
| `--account-id ID` | Account ID to scope the key to. Skips polling for a newly created account. With more than one account and no `--account-id`, a terminal shows a picker; otherwise the command stops and lists the accounts. |
| `--force`, `-f` | Create a new key and overwrite any `POLY_API_KEY` already in your profile, even one that still works. |
| `--no-session-cache` | Sign in fresh and do not keep the sign-in for later runs. |
| `--no-call` | Don't make the final Dialog-RSN-1 call. For CI and scripts that shouldn't spend credit. |
| `--ref TAG` | Tag for where you started, e.g. the page with the setup prompt. Only used in [usage data](./telemetry.md#usage-data). Also read from `POLY_SIGNUP_REF`. |

`--json` output shape:

~~~json
{
  "success": true,
  "account_id": "acc-123",
  "key_name": "cli-generated-key",
  "key_reused": false,
  "key_type": "agent",
  "env_var": "POLY_API_KEY",
  "expires_at": "2027-02-13T10:00:00+00:00",
  "api_key_masked": "sk-n****7890",
  "credentials_file": "/home/user/.poly/credentials.json (studio)",
  "profile_path": "/home/user/.zshrc",
  "profile_shell": "zsh",
  "key_active": true,
  "warnings": [],
  "next_step_url": "https://docs.poly.ai/dialog-rsn-1",
  "first_call": {
    "outcome": "success",
    "first_token_ms": 412,
    "reply": "Hello! I'm Dialog-RSN-1. How can I help?"
  },
  "docs": {
    "working_locally": "https://docs.poly.ai/adk/concepts/working-locally",
    "build_an_agent": "https://docs.poly.ai/adk/tutorials/build-an-agent",
    "mcp": "https://docs.poly.ai/mcp",
    "llms_txt": "https://docs.poly.ai/llms.txt"
  }
}
~~~

`key_type` and `expires_at` come from the platform: the create response for a new key, or the account's key list for a reused one, falling back to what was asked for. `expires_at` is `null` for a key that never expires. When the key is reused from your profile, `key_reused` is `true` and `key_name` is `null`; `key_type` and `expires_at` are `null` only if the key isn't found in the account's key list. `env_var` is the variable the key was exported as. `warnings` lists, as sentences, anything the human output would have warned about: the reused key expires within 14 days, it isn't the `--type` you asked for, `--expires-in` didn't apply, or the key isn't active yet. It is empty when there is nothing to say. For `--type model`, `credentials_file` is `null`. The key itself is only ever masked, for both types. `first_call` is the final call: `outcome` is `success`, `invalid_key`, `timeout`, `unavailable`, `model_error`, or `error` when the request itself failed; `first_token_ms` is how long the first word took (`null` unless it succeeded); `reply` is the model's text. `first_call` is `null` with `--no-call`. `docs` holds the links the summary ends with.

On failure, stdout is `{"success": false, "error": "...", "step": "..."}`. `step` is one of `start`, `signin`, `authorise`, `account`, `key`, `credentials`, `activation`, `env`. A failed final call is not a failure: it is reported in `first_call`. When the failure is more than one account, the object also has `accounts`:

~~~json
{
  "success": false,
  "error": "Multiple accounts found for studio: acc-1 (Team), acc-2 (Other). Re-run with --account-id <id> to pick one. Your sign-in is kept, so the re-run will not ask you to sign in again.",
  "step": "account",
  "accounts": [
    {"id": "acc-1", "name": "Team", "role": "Member", "created_by": "lead@example.com"},
    {"id": "acc-2", "name": "Other", "role": "Admin", "created_by": "someone@example.com"}
  ]
}
~~~

With `--json`, the sign-in URL and code are printed to stderr instead of being suppressed, since the JSON contract only constrains stdout and an agent that can't open a browser still needs them to complete sign-in. `key_active` is `false` if the key never finished activating within the poll window — the human-readable warning that would normally say so is suppressed in `--json` mode, so this is how an agent detects it.
