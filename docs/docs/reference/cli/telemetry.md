---
title: poly telemetry
description: Reference for the `poly telemetry` command.
---

# `poly telemetry`

Show or change whether the CLI sends usage data on this machine.

~~~bash
poly telemetry status
poly telemetry disable
poly telemetry enable
~~~

| Subcommand | Description |
|---|---|
| `status` | Show whether usage data is on, and why if it is off. |
| `enable` | Turn usage data on for this machine. |
| `disable` | Turn usage data off for this machine. |

All three take `--json`, which prints `{"success": true, "telemetry": {"enabled": ..., "reason": ...}}`.

## Usage data

Each `poly` command sends one event when it finishes: the command, how long it took, and whether it succeeded. A failure sends the error's type, never its message. Events also include your OS, Python and ADK versions, how the ADK was installed, and whether it ran in CI or from a coding agent. `poly login`, `poly setup` and `poly apikey` also send one sign-in event (whether it created a new account, and the `--ref` tag if you passed one), and `poly setup` and `poly apikey` report how far they got.

Events use a random id stored in `~/.poly/telemetry.json`, not your name or email, and are sent in the background so commands never wait on them. The one exception: when `poly apikey` creates a new account, it also sends one sign-up event under that account's id.

To turn it off, run `poly telemetry disable` or set `POLY_NO_TELEMETRY=1` or `DO_NOT_TRACK=1`. Either variable wins over `poly telemetry enable`.
