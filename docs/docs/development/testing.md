---
title: Testing
description: The ways to verify an agent with the PolyAI ADK — validation, interactive chat, simulated conversation tests, and inspecting real conversations.
---

# Testing

There are five ways to check an agent, and they catch different kinds of problem. Most of the time you want more than one.

| Approach | Catches | Runs against |
|---|---|---|
| `poly validate` | Structural mistakes — invalid resources, missing values, broken references | Local files |
| `poly chat` | Conversational behavior you need to judge by reading | Your branch's last pushed state, or staging or live |
| `poly call` | Voice behavior — speech, timing, barge-in — judged by listening | Your branch's last pushed state |
| `poly test run` | Regressions, repeatably | Your branch's last pushed state |
| `poly conversations` | What actually happened on real calls | Live traffic |

## Validate before anything else

`poly validate` checks the project on disk without contacting the platform. It is the fastest feedback you can get, and it catches the errors that would otherwise block a push — malformed resources, missing required values, and references that point at something that does not exist.

Run it while you edit, not just before pushing. `poly push` runs the same validation, so anything validate rejects would have stopped the push anyway.

## Chat with the agent

`poly chat` opens an interactive session. Use it when the question is "does this conversation feel right?" — a judgement you have to make by reading, not something an assertion can capture.

Chat runs against the **last pushed state**, not your working directory, so push before you chat or pass `--push` to do both. By default it targets your current branch; `--environment staging` or `--environment live` chats with those instead.

This is the right tool for exploring a change and the wrong tool for confirming it stays working. Anything you find worth checking twice should become a test case.

## Call the agent (voice)

`poly call` is the spoken counterpart to `poly chat`: it places a real WebRTC voice call to the agent using your microphone and speaker, so you can judge speech, timing, and barge-in by ear — things reading a transcript can't tell you. Press `Ctrl+C` to hang up; the command prints a link to the conversation in Dialog Studio to review afterwards.

Unlike chat, calling only targets the current branch's last pushed state, so you must be on a branch other than `main` — push first, or pass `--push`. Echo cancellation is on by default so the agent doesn't hear itself on a laptop speaker. See the [`poly call` reference](../reference/cli/call.md).

## Simulated conversation tests

Test cases live in `test_suite/` and describe a conversation along with assertions about what the agent should say and which functions it should call. They are the only approach here that is repeatable, so they are what stops a fixed bug coming back.

~~~bash
poly test run
poly test list
poly test show <run_id>
~~~

Like `poly chat`, tests run against the last pushed state rather than your local files.

For the test-case format, the available assertions, and worked examples, see the [tests reference](../reference/resources/tests.md). For every `poly test` flag, see the [CLI reference](../reference/cli/test.md).

Test cases are most useful for the paths that are tedious to reach in chat, such as an unavailable API, a caller who changes their mind, or a variant that applies to one site. For an API, `api_mocks` makes a test case force a named [API integration](../reference/resources/api_integrations.md) operation to return a given response, so a flow that branches on it runs deterministically. See [API mocks](../reference/resources/tests.md#api-mocks).

## How this fits the workflow

Validation, chat, and voice calls belong in the edit loop, tests belong before you merge, and conversation inspection happens after release and feeds back into the next change.

`poly test run` always runs against the current branch, so run your tests before you merge, because merging deploys to live. `poly chat --environment` can also chat with `staging` or `live`. See [environments and deployment](./environments-and-deployment.md).

Every flag for these commands is in the [CLI reference](../reference/cli.md).
