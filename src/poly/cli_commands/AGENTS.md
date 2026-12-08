# CLI command layer

Rules for `src/poly/cli_commands/`. The repo-wide rules in the root `AGENTS.md` still apply.

- A command class subclasses `BaseCommand` (`base.py`), defines `add_arguments` and `run`, and has
  an entry in `COMMAND_REGISTRY` in `src/poly/cli.py`. The entry repeats the command's name, group
  and `add_parser` help line, so `poly --help` can list it without importing the module;
  `LazyCommandLoadingTest` checks they match. Subcommands dispatch from `run` to one classmethod
  per action.
- This layer handles user interaction only: parse arguments, prompt or confirm, call
  `AgentStudioProject` methods, and print the result or exit. Get the project with
  `load_project(args.path, output_json=args.json)` (`shared.py`).
- Logic and validation belong in the project method, not here, so `project.<method>()` behaves the
  same without the CLI. If a command needs data or an action the project doesn't expose, add a
  project method, even if it only forwards to the interface. Catch the `ValueError`s it raises
  only when the command needs its own message or `--json` shape; otherwise `handle_exception`
  in `cli.py` reports them.
- Only commands that run before a project exists (`login`, `apikey`, `setup`, `init`,
  `project list` / `create`) call `AgentStudioInterface` directly.
- Reuse the shared parent parsers in `Parents` (`base.py`) for `--path`, `--json`, `--verbose`
  and `--debug`. Don't redefine them per command.
- `--json`: print exactly one object with `json_print` (`output/json_output.py`), never prompt,
  and exit 1 on failure. Human output goes through `output/console.py` helpers (`success`,
  `error`, `info`, `paged_output` for long lists).
- `--json` shape, for every new or changed command:
  - Success includes `"success": true`.
  - A list goes under a key named for what it holds, never as a bare array:
    `{"success": true, "voices": [...]}`.
  - A single item goes under its own key, not spread over the top level:
    `{"success": true, "voice": {...}}`.
  - Report failures with `fail()` (`shared.py`), which prints `{"success": false, "error": "..."}`
    and exits 1. The message key is `error`, never `message`.
  - Older commands that print a bare array or skip `success` (`metrics list`, `branch list`) are
    not the pattern to copy.
- Failures exit non-zero in both modes. Unexpected exceptions reach `handle_exception` in
  `cli.py`; don't catch and swallow them here.
- Import heavy modules (console rendering, `requests`, call/WebRTC, YAML dumpers) inside the
  method that needs them, so every command, `poly --help` and completion stay fast.
  `StartupImportsTest.DEFERRED_MODULES` in `tests/cli_test.py` fails if one loads at startup.
- A new command or flag also needs a page in `docs/docs/reference/cli/` and, if a user skill
  covers the area, an update in `skills/`.
