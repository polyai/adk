# Context

## Overview

Project context can be provided via markdown files in the `context/` folder to provide background knowledge about the project. These do not affect the runtime of the Virtual Assistant and are used purely for documentation purposes. These are also used by Poly's Studio Assistant to provide a place for ongoing context. They are stored as Markdown files in the `context/` directory.

## File structure
These are read from the `context/` folder. Only Markdown files (`.md`, in any letter case) are discovered.

```
<account>/<project>/
  context/
    CONTEXT.MD
    FUNCTION_GUIDELINES.md
    SUCCESS_CRITERIA.md
```

## Validation

- The file name can contain only letters, digits, `_`, `-` and `.`, and cannot contain `..`.
- A file whose name matches `context.md` in any letter case must be named exactly `CONTEXT.MD`.
- A document is at most 256 KB.
- A project has at most 50 context documents.
