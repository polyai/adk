---
title: poly validate
description: Reference for the `poly validate` command.
---

# `poly validate`

Validate the project's configuration locally.

Examples:

~~~bash
poly validate
poly validate --path /path/to/project
~~~

Returns a list of validation errors for the whole project. These indicate project misconfiguration that will either be rejected on [`poly push`](./push.md) or break the project's runtime behavior.

Function code is checked against the rest of the project: the functions it calls through `conv.functions` and `flow.functions`, the flows and steps it moves to with `conv.goto_flow` and `flow.goto_step`, and the entities it reads by name from `conv.entities` (`conv.entities.<name>`, `conv.entities["<name>"]` or `conv.entities.get("<name>")`) must all exist. A misspelt entity name would otherwise read as `None`, or raise `KeyError`, only when the function runs.

`--json` output shape:

~~~json
{
  "success": true,
  "valid": true,
  "errors": []
}
~~~

When there are validation errors the command exits non-zero, with or without `--json`.
