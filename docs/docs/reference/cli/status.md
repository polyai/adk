---
title: poly status
description: Reference for the `poly status` command.
---

# `poly status`

Check the changed files of the project, comparing the local working tree against the last-synced remote version.

Examples:

~~~bash
poly status
poly status --path /path/to/project
~~~

Prints the account/project panel followed by any of: files with merge conflicts, new files, modified files, and deleted files. If none of these are present, it reports that no changes were detected.

`poly status` reads the current branch name from the branch list saved in the project, instead of fetching it on every run. A branch renamed in Dialog Studio shows its new name, and a branch deleted there stops showing, after the next [`poly branch list`](./branch.md) or `poly branch current`.

`--json` output shape:

~~~json
{
  "account_name": "...",
  "project_name": "...",
  "files_with_conflicts": [],
  "modified_files": [],
  "new_files": [],
  "deleted_files": []
}
~~~

See also [`poly diff`](./diff.md) to inspect the actual content changes, and [`poly revert`](./revert.md) to discard them.
