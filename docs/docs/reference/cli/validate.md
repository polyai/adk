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

Imports between function files are checked across the whole project with [ty](https://docs.astral.sh/ty/), which ships with the ADK. Each import of another function file in the project must resolve to a file and a name that exist. In a flow's functions, `from ..helper import x` resolves to the global `functions/helper.py`, as it does on the platform. Imports of packages the platform provides aren't checked, since they aren't installed locally, and neither are imports inside a `try` that catches `ImportError`, inside `with contextlib.suppress(ImportError):`, or under `if TYPE_CHECKING:`. To accept a single import that doesn't resolve, end its line with `# ty: ignore[import-not-found]` when the module doesn't exist, or `# ty: ignore[missing-module-member]` when the module doesn't define the name. The older `# ty: ignore[unresolved-import]` comment is also accepted.

If ty can't run, validation fails with an error saying why, so an import check that didn't run never reads as a pass.

`--json` output shape:

~~~json
{
  "success": true,
  "valid": true,
  "errors": []
}
~~~

When there are validation errors the command exits non-zero, with or without `--json`.
