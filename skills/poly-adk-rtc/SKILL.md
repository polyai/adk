---
name: poly-adk-rtc
description: >
  This skill should be used when the user wants to "change real-time configuration",
  "update RTC", "edit per-environment config", or work with the real_time_configuration/
  directory of a PolyAI ADK project. Covers poly rtc pull/push/edit/diff/validate, drift
  protection, and the live-environment hazard. Part of the PolyAI ADK skills suite.
  Do NOT use for resources that deploy through branches (use poly-adk-workflow).
metadata:
  author: PolyAI
  license: Apache-2.0
  version: 0.99.1
  requires:
    bins:
      - poly
    install: "uv tool install polyai-adk --python 3.14"
---

# Real-Time Configuration (RTC)

Load `poly-adk-workflow` first for the resource workflow RTC sits *outside* of. RTC is per-environment configuration that takes effect **without a deployment** — it is not branched, not versioned with resources, and not deployed when a branch merges. You pull and push it per environment, and nothing copies values between environments: changing a value everywhere means pushing to each one.

**`poly rtc push --env live` writes straight to production, effective immediately — no branch or review step.** Never push to `live` (or `staging`) unless the user explicitly asks. Push to `draft` first and verify with `poly chat` on a branch, which reads the draft configuration.

## Local layout

Each environment holds a **schema** (`schema.json`, the shape) and **data** (`data.json`, the values):

```text
real_time_configuration/
├── draft_and_sandbox/     # draft: what branch chats and test runs read
│   ├── schema.json
│   └── data.json
├── pre_release/           # staging
└── live/
```

## The cycle

```bash
poly rtc pull                  # all environments by default (--env to narrow)
# edit schema.json / data.json
poly rtc diff                  # local vs remote, per environment
poly rtc validate              # data.json against schema.json
poly rtc push --env draft      # --env is REQUIRED on push — no default, so no wrong-env accidents
```

- `--schema` / `--data` on pull and push operate on just one half (mutually exclusive).
- `poly rtc push` runs the same validation as `poly rtc validate` unless `--skip-validation`. A `--schema` or `--data` push skips it too, since there's only one half to check, so run `poly rtc validate` first.
- `poly rtc edit --env <env>` does pull → open in `$EDITOR` → validate → push in one step. It is inherently interactive (no `--json`), so as an agent prefer the pull/edit-files/push cycle.

## Drift protection

Each `poly rtc pull` stores a base copy. On push, if the remote moved since your last pull (usually someone editing in the Dialog Studio UI), the config has **drifted**. Default behavior is a three-way merge — **per key**, unlike resource files which merge per line: a key changed on one side applies cleanly; a key changed differently on both sides is a conflict. In a terminal each conflicting file opens a resolver (local, remote, base, or edit in `$EDITOR`). With `--json` the push fails instead, with `"conflicts": true` and the error naming schema or data; nothing is pushed. Then show the user the conflicting values (`poly rtc diff --env <env>`), run `poly rtc pull --env <env>` (it overwrites the local files), re-apply the agreed changes and push again.

- `--no-merge` — fail on any drift instead of merging.
- `--force` — skip the drift check and overwrite the remote. It also skips the confirmation for `live`, and with `--json` a push to `live` is refused without `--force`, so an agent's `live` push never gets a drift check: pull `live` just before editing it. Ask the user before any `--force` and before every `live` push; someone's UI edits may be on the other side. `poly push --include-rtc --rtc-env <env>` pushes RTC after the resources, and its `--force` applies to the RTC push too.
- **Drift protection only works if you pulled first.** Without a prior pull the check is skipped with only an info line, which `--json` leaves out. Always `poly rtc pull` before editing.
