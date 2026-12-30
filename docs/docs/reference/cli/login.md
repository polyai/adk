---
title: poly login
description: Reference for the `poly login` command.
---

# `poly login`

Sign in to an existing Dialog Studio account and save API key credentials for the CLI. Works against any region.

For first-time onboarding, [`poly setup`](./setup.md) runs this same sign-in flow plus shell completion, AI agent skills, and project setup in one command.

`poly login`:

1. Prompts for a region if `--region` is not supplied.
2. Opens a browser window for sign-in via the Auth0 device authorization flow.
3. Keeps the ADK key already saved in `~/.poly/credentials.json` for the chosen region if it is still one of your personal access tokens. Otherwise it creates a new one and saves it there.

Dialog Studio shows a personal access token's secret only when it is created, so signing in on another machine creates another token. Each user can hold ten per region. If you already have ten and `poly login` needs a new one, it stops and asks you to delete one in the **Personal Access Token** tab of your Dialog Studio account.

On an enterprise region (`us`, `eu`, `uk`) your account must already be provisioned by PolyAI. If it isn't, the command stops with a message saying so; `studio` is the self-serve region, where signing in creates your workspace.

Run `poly login` once per region you need access to — credentials for multiple regions are stored side by side in the credential file.

Examples:

~~~bash
poly login
poly login --region us
poly login --region eu
poly login --region uk
poly login --region studio
~~~

| Flag | Description |
|---|---|
| `--region` | Region to log in to. One of `us`, `eu`, `uk`, `studio` — see [Regions](../cli.md#regions). If omitted, you are prompted to pick one. |
| `--ref TAG` | Tag for where you started, e.g. the page with the setup prompt. Only used in [usage data](./telemetry.md#usage-data). Also read from `POLY_SIGNUP_REF`. |

## ADK key vs account API key

ADK commands authenticate with the ADK key that `poly login` saves to `~/.poly/credentials.json` for each region. CI or scripts can set `POLY_ADK_KEY`, or `POLY_ADK_KEY_<REGION>` (`POLY_ADK_KEY_US`, `POLY_ADK_KEY_EUW`, `POLY_ADK_KEY_UK`, `POLY_ADK_KEY_STUDIO`) instead.

The account API key in `POLY_API_KEY`, made by [`poly apikey`](./apikey.md) or the developer home, is for the PolyAI APIs. The ADK also uses it, last, when none of the above is set, so a developer with that key can run `poly init` and `poly pull` without `poly login`. It reaches only the one workspace it belongs to; `poly login` signs in as you, so it reaches every workspace you belong to. When no key is found for a region, the command says so and names any other regions you already hold a key for. When the platform refuses a key taken from `POLY_API_KEY` (401 or 403), the error says so, and that a key made for the Models API only can't run the ADK.
