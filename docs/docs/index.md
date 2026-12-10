---
title: PolyAI ADK Docs
description: Documentation for the PolyAI Agent Development Kit.
---

![PolyAI ADK](assets/poly-ai-adk.png)

Build and edit Dialog Studio projects locally with the **PolyAI ADK**, push your changes to a branch in Dialog Studio to try them, and merge the branch to deploy it.

The ADK gives you a local, Git-like workflow for Dialog Studio projects: pull, edit with standard tooling, validate, and push.

## Prerequisites

**Required**:

- [uv](https://docs.astral.sh/uv/getting-started/installation/) for package management

## Install

```bash
uv tool install polyai-adk --python 3.14
```

To place voice calls with [`poly call`](reference/cli/call.md), install the `call` extra, which adds the audio and WebRTC dependencies:

```bash
uv tool install "polyai-adk[call]" --python 3.14
```

## Set up

Run [`poly setup`](reference/cli/setup.md) to sign in to (or sign up for) a PolyAI Dialog Studio account, install shell completion and the ADK's AI agent skills, and create or connect a project:
```bash
poly setup
```

When asked for a region, choose `studio` if you have a self-serve account, or `us`, `eu` or `uk` if you are an enterprise user. Signing in can create a self-serve account; enterprise accounts are provisioned by PolyAI, so contact them if you need one. Each step is skipped if it is already done, so `poly setup` is safe to re-run.

To sign in without the other steps, run [`poly login`](reference/cli/login.md). You can also export your API key manually and set it as an environment variable. See [Getting started](get-started/get-started.md#manual-api-key-export).

## Start building

To add more projects later, create a new one with `poly project create` or connect an existing one with `poly init`.

Open your project:
```bash
cd <account_id>/<project_id>
```

Create a branch, make your changes, and use the CLI to push them to that branch in Dialog Studio:
```bash
poly branch create <name> # Work on a branch, not main
poly diff                 # See changes made
poly push                 # Push changes to your branch
poly chat                 # Test changes by chatting with your agent
```

When the branch works, `poly branch merge '<message>'` merges it into `main`, which deploys it to live.

See [Getting started](get-started/get-started.md) for the full walkthrough.

## Next steps

<div class="grid cards" markdown>

-   **What is the ADK?**

    ---

    Understand what the ADK does and where it fits in the Dialog Studio workflow.
    [Read the overview](get-started/what-is-the-adk.md)

-   **Getting started**

    ---

    The full walkthrough — both account types, the manual API key fallback, and multi-region setups.
    [Open getting started](get-started/get-started.md)

-   **Build an agent**

    ---

    Follow the end-to-end workflow from project setup to deployment.
    [Open the tutorial](tutorials/build-an-agent.md)


-   **CLI reference**

    ---

    See every `poly` command and its flags.
    [Open CLI reference](reference/cli.md)

-   **Resource reference**

    ---

    See ADK resources and how to use them.
    [Open resource reference](reference/resources.md)

</div>
