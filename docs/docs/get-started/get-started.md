---
title: Getting started with PolyAI
description: Go from zero to a working local agent project in minutes using the ADK CLI.
---

# Getting started

Three steps — install the ADK, run `poly setup`, and create or connect a project — take you from an empty machine to a local project you can edit, push, and deploy. `poly setup` can do the third step for you.

---

## Step 1 — Install the ADK

It is recommended to use **uv** to manage the Python environment. If you already have it, skip the first line.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # or: brew install uv
```

Then install the ADK as a tool:

```bash
uv tool install polyai-adk
```

Or with pip:

```bash
pip install polyai-adk   # needs Python 3.14 or newer
```

Confirm it worked:

```bash
poly --help
```

To call your agent with [`poly call`](../reference/cli/call.md), install the `call` extra instead. It adds the audio and WebRTC dependencies, which are left out of the default install to keep it small:

```bash
uv tool install "polyai-adk[call]"
```

If you work in **VS Code** or **Cursor**, you can also install the [PolyAI ADK extension](../tooling/editor-extension.md) for resource-aware editing on top of the CLI.

## Step 2 — Run `poly setup`

One command handles the rest of onboarding:

```bash
poly setup
```

It runs five steps, skipping any that are already done — so it is safe to re-run at any time:

1. **Sign in** — opens a browser window, fetches (or creates) an API key for your user, and saves it to `~/.poly/credentials.json` so future `poly` commands pick it up automatically — no environment variables to manage. The browser step can happen on any device, not just the machine running the CLI.
2. **Account API key (optional)** — asks whether to also create an account API key for the PolyAI APIs, as [`poly apikey`](../reference/cli/apikey.md) does. The ADK does not need it, so you can say no.
3. **Shell completion** — installs tab completion for bash, zsh, or fish.
4. **AI agent skills** — installs the ADK's skills into coding agents detected on your machine (Claude Code, Cursor, Codex, and others), so they know the `poly` workflow. Requires Node.js 18+ and is skipped with a warning otherwise.
5. **Project** — offers to create a new Dialog Studio project or connect an existing one, covered in Step 3 below.

You are asked to pick a region when signing in. Choose based on your account type:

| Region | Account type |
|---|---|
| `studio` | Self-serve — signed up at [studio.poly.ai](https://studio.poly.ai) |
| `us`, `eu`, `uk` | Enterprise — a workspace provisioned by PolyAI |

To skip the prompt, pass the region directly:

```bash
poly setup --region studio   # or us, eu, uk
```

Signing in can create a self-serve account; enterprise workspaces are provisioned by PolyAI. If you're not sure which account type you have, or need an enterprise workspace, your PolyAI contact can help.

See [`poly setup`](../reference/cli/setup.md) for the flags that skip or target individual steps.

### Sign in only — `poly login`

To set up credentials without the rest, `poly login` runs the sign-in step on its own:

```bash
poly login
poly login --region us
```

To sign in to more than one region from the same machine, re-run `poly login` for each — the credential file stores them side by side.

### Need an API key for the PolyAI APIs or Dialog RSN? — `poly apikey`

`poly apikey --region studio` signs you in, creates an account-scoped API key, exports `POLY_API_KEY` into your shell profile for use in your own code, and ends with one Dialog-RSN-1 call on the key so you see the model's reply, then links to the docs to go to next (`--no-call` skips the call). An AI coding assistant can run it for you with `--json`; at a terminal, if you belong to more than one workspace, it asks which one to use. The ADK uses the same key when no ADK key is set, so `poly init` and `poly pull` work for that workspace without `poly login`. Use `poly setup`/`poly login` above to reach every workspace you belong to.

```bash
poly apikey --region studio
```

### Manual API key export { #manual-api-key-export }

If you would rather store your credentials in an environment variable - in a CI for example - create the key yourself in the Dialog Studio UI:

1. Log in to Dialog Studio and go to your account.
2. In the **Personal Access Token** tab (next to the **Profile** tab), click **+ Token**.

![Dialog Studio account page with the Personal Access Token tab selected, showing the + Token button](../assets/personal-access-token.png)

Then export the key:

```bash
export POLY_ADK_KEY=<your-api-key>
```

To make it permanent, add the export line to your shell profile (`~/.zshrc` or `~/.bashrc`).

Personal Access Tokens, including the ones `poly login` creates, are scoped to your user. For a workspace-scoped API key, use the API keys tab in your workspace settings.

### Per-region API keys

If you work across multiple regions, you can set region-scoped environment variables. The ADK checks the credential file first, then region-scoped env vars, then `POLY_ADK_KEY`, then `POLY_API_KEY`.

| Region | Environment variable |
|---|---|
| `us` | `POLY_ADK_KEY_US` |
| `eu` | `POLY_ADK_KEY_EUW` |
| `uk` | `POLY_ADK_KEY_UK` |
| `studio` | `POLY_ADK_KEY_STUDIO` |

```bash
export POLY_ADK_KEY_US=<your-us-api-key>
export POLY_ADK_KEY=<your-fallback-api-key>   # used for any other region
```

## Step 3 — Create or connect a project

`poly setup` offers this as its final step. To do it separately, or to add more projects later — to create a new Dialog Studio project and pull it down locally:

```bash
poly project create
```

To connect an existing project:

```bash
poly init
```

[`poly init`](../reference/cli/init.md) walks you through interactive dropdowns to pick a region, account, and project, then pulls the configuration locally.

Either command places the project in a directory named after your account and project IDs:

```bash
cd <account_id>/<project_id>
```

From inside your project directory, the core workflow is:

```bash
poly branch create my-feature          # work on a branch
poly status                            # see what's changed
poly diff                              # inspect changes in detail
poly push                              # push changes to your branch
poly chat                              # talk to your agent
poly branch merge 'Describe the change'  # merge into main, which deploys to live
```

Create the branch before you edit. Then edit flows, functions, topics, and other resources in your editor of choice — they're just YAML and Python files — and push when you're ready to test. Merging into `main` needs a message and deploys the change to live, so test on the branch first.

---

## Start an agent from a template

If you want a pre-built starting point, `poly template` lets you browse and load one.

```bash
poly template list          # see available templates
poly template load          # opens a picker
poly template load <name>   # load a specific template
```

You can also load a template when you first create a project — `poly project create` offers it once the project exists.

!!! warning "Loading a template overwrites local resources"
    `poly template load` replaces your local project resources with the template contents. Push your work or copy the project folder before loading if you want to keep it. The next `poly push` then replaces what's on your branch with the template.

---

## Next steps

<div class="grid cards" markdown>

-   **Watch the walkthrough**

    ---

    See a practical demonstration of the ADK in use.
    [Open the walkthrough video](./walkthrough-video.md)

-   **Build an agent with the ADK**

    ---

    Follow the full step-by-step tutorial for local development.
    [Open the tutorial](../tutorials/build-an-agent.md)

-   **CLI reference**

    ---

    Explore the full set of `poly` commands and their flags.
    [Open CLI reference](../reference/cli.md)

</div>
