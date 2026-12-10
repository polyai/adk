"""Rich console output helpers for the ADK CLI.

Provides consistent, colorful terminal output with clean error formatting.

Copyright PolyAI Limited
"""

import functools
import json
import logging
import os
import pydoc
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.padding import Padding
from rich.pager import Pager, SystemPager
from rich.panel import Panel
from rich.spinner import Spinner
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme
from rich.tree import Tree

from poly.constants import DATA_AGGS

if TYPE_CHECKING:
    from poly.library import TTSVoice
    from poly.project import SecretUpdate


# Global verbose flag — set by CLI before commands run
_verbose = False

_theme = Theme(
    {
        "info": "cyan",
        "success": "green",
        "warning": "yellow",
        "error": "red bold",
        "filename.new": "green",
        "filename.modified": "green",
        "filename.deleted": "red",
        "filename.conflict": "red bold",
        "label": "bold",
        "muted": "dim",
    }
)

console = Console(theme=_theme, stderr=False)
err_console = Console(theme=_theme, stderr=True)

logger = logging.getLogger(__name__)


def set_verbose(verbose: bool) -> None:
    """Enable or disable verbose (traceback) output."""
    global _verbose
    _verbose = verbose


@functools.cache
def _less_version(command: str) -> int | None:
    """The version of ``less`` that ``command`` runs, or None if it doesn't run ``less``."""
    try:
        result = subprocess.run(
            [command, "--version"], capture_output=True, text=True, timeout=2, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.match(r"less (\d+)", result.stdout)
    return int(match.group(1)) if match else None


def _less_command(header_lines: int) -> str | None:
    """The command that runs the reader's pager as ``less`` with search options added.

    Returns None when the pager isn't ``less``, so the caller leaves it to pydoc. Searches
    ignore case unless they contain a capital letter (``-i``), and the first
    ``header_lines`` lines stay on screen while scrolling and filtering (``--header``,
    less 600 and later).
    """
    if sys.platform == "win32" or os.environ.get("TERM") in ("dumb", "emacs"):
        return None
    pager = os.environ.get("MANPAGER") or os.environ.get("PAGER")
    if pager:
        words = shlex.split(pager)
        if not words or os.path.basename(words[0]) != "less":
            return None
        executable = words[0]
    else:
        executable = shutil.which("less")
        if executable is None:
            return None
        pager = shlex.quote(executable)
    version = _less_version(executable)
    if version is None:
        return None
    command = f"{pager} -i"
    if header_lines and version >= 600:
        command += f" --header={header_lines}"
    return command


class _OverflowPager(Pager):
    """Pager that only engages when the content overflows the screen.

    Rich's default pager sends everything to ``less``, so even a three-row table
    would open the pager and demand ``q``. git avoids that with ``less -F``
    (quit-if-one-screen); deciding it here instead means it also holds for a
    reader whose ``PAGER`` is ``bat`` or ``more``, or whose ``LESS`` has no
    ``F``. Spawning the pager, colour passthrough, ctrl-c and quitting early are
    all left to Rich and pydoc, which already handle them.

    When the pager is ``less``, the prompt says how to search and filter, searches
    ignore case, and the first ``header_lines`` lines (a table's column names) stay
    on screen. pydoc sets ``LESS`` itself, so these go on the command line.
    """

    def __init__(self, title: str = "", header_lines: int = 0) -> None:
        self.title = title
        self.header_lines = header_lines

    def show(self, content: str) -> None:
        """Write content straight out if it fits, otherwise hand it to the pager."""
        # Rich has already wrapped to the console width, so newlines are rows.
        if content.count("\n") < console.size.height:
            console.file.write(content)
            return
        command = _less_command(self.header_lines)
        if command is None:
            SystemPager().show(content)
            return
        hint = "/ to search, & to filter ·"
        pydoc.pipe_pager(content, command, f"{self.title} · {hint}" if self.title else hint)


@contextmanager
def paged_output(enabled: bool = True, title: str = "", header_lines: int = 0) -> Iterator[None]:
    """Pipe output through the system pager when enabled and stdout is a TTY.

    Args:
        enabled: Whether to page at all.
        title: Shown in the pager's prompt.
        header_lines: How many lines at the top stay on screen while scrolling.
    """
    if enabled and console.is_terminal:
        pager = _OverflowPager(title=title, header_lines=header_lines)
        with console.pager(pager=pager, styles=True):
            yield
    else:
        yield


# ── Helpers ──────────────────────────────────────────────────────────


def success(message: str) -> None:
    console.print(f"[success]{message}[/success]")


def error(message: str) -> None:
    err_console.print(f"[error]Error:[/error] {message}")


def warning(message: str, soft_wrap: bool = False) -> None:
    console.print(f"[warning]Warning:[/warning] {message}", soft_wrap=soft_wrap)


def info(message: str) -> None:
    console.print(f"[info]{message}[/info]")


def project_label(project_id: str, projects: dict[str, str]) -> str:
    """Label a project by name and ID, falling back to the stored ID."""
    name = projects.get(project_id)
    return f"{name} ({project_id})" if name and name != project_id else project_id


def print_secrets(secrets: list[dict], projects: dict[str, str]) -> None:
    """Display account secret metadata without reading or rendering stored values."""
    if not secrets:
        info("No matching account secrets.")
        return
    table = Table(title="Account secrets", box=box.SIMPLE)
    table.add_column("Name", min_width=12, overflow="fold")
    for heading in ("Description", "Type", "Project access", "Created", "Updated"):
        table.add_column(heading, overflow="fold")
    for secret in secrets:
        table.add_row(
            *[
                Text(str(value or ""))
                for value in (
                    secret.get("display_name"),
                    secret.get("description"),
                    secret.get("value_type"),
                    "\n".join(
                        project_label(pid, projects) for pid in secret.get("access_config") or []
                    )
                    or "None",
                    secret.get("created_at"),
                    secret.get("last_updated"),
                )
            ]
        )
    with paged_output():
        console.print(table)


def print_secret_summary(
    update: "SecretUpdate", value: str | dict | None, projects: dict[str, str]
) -> None:
    """Show pending metadata and key names before saving, without rendering values."""
    before = update.existing or {}
    secret_type = update.value_type
    if update.type_changed:
        secret_type = f"{before['value_type']} → {secret_type}"
    lines = [f"Secret: {update.name}", f"Type: {secret_type}"]
    if update.description is not None:
        lines.append(f"Description: {update.description or '(empty)'}")
    old_keys = set(before.get("keys") or [])
    supplied = {k for k, v in value.items() if v is not None} if isinstance(value, dict) else set()
    removed = set(update.delete_keys)
    if isinstance(value, dict):
        removed.update(k for k, v in value.items() if v is None)
    if update.type_changed:
        removed.update(old_keys)
    if isinstance(value, str):
        lines.append("Value: supplied")
    for label, keys in (
        ("Keys added", supplied - old_keys),
        ("Keys updated", supplied & old_keys),
        ("Keys removed", removed),
    ):
        if keys:
            lines.append(f"{label}: {', '.join(sorted(keys))}")

    def labels(ids: list[str]) -> str:
        return ", ".join(project_label(pid, projects) for pid in ids) or "None"

    previous_access = before.get("access_config") or []
    access_label = labels(update.access)
    if set(previous_access) != set(update.access):
        access_label = f"{labels(previous_access)} → {access_label}"
    lines.append(f"Project access: {access_label}")
    console.print(Text("\n".join(lines)))


def plain(message: str) -> None:
    console.print(message)


# ── Structured output ─────────────────────────────────────────────────


def print_status(
    region: str,
    account_id: str,
    project_id: str,
    last_updated: str,
    branch: str,
    account_name: str = None,
    project_name: str = None,
    parent_branch: str = None,
    created_by: str = None,
    is_diverged: bool = None,
    title: str = "Project Status",
) -> None:
    """Print project status in a styled panel."""
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("Key", style="label", no_wrap=True)
    table.add_column("Value")
    table.add_row("Region", region)
    table.add_row("Workspace", f"{account_name} ({account_id})" if account_name else account_id)
    table.add_row("Project", f"{project_name} ({project_id})" if project_name else project_id)
    table.add_row("Last Pulled", last_updated)
    table.add_row("Current Branch", branch)
    if parent_branch is not None:
        table.add_row("Parent Branch", parent_branch)
    if created_by is not None:
        table.add_row("Created By", created_by)
    if is_diverged is not None:
        diverged_text = "Yes (parent has advanced past fork point)" if is_diverged else "No"
        table.add_row("Diverged", diverged_text)

    console.print(Panel(table, title=f"[bold]{title}[/bold]", border_style="cyan"))


def print_file_list(title: str, files: list[str], style: str) -> None:
    """Print a labeled list of files in a given style."""
    if not files:
        return
    console.print(f"\n[label]{title}:[/label]")
    for f in files:
        console.print(f"  [{style}]{f}[/{style}]")


def print_diff(diff: str) -> None:
    """Print a unified diff with syntax highlighting."""
    console.print(Syntax(diff, "diff", theme="ansi_dark", line_numbers=False))


def print_agents(agents: list[dict[str, Any]]) -> None:
    """Print a table of agents.

    Args:
        agents: List of agent record dicts from the API.
    """
    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Agent ID", style="bold yellow", no_wrap=True)
    table.add_column("Name", no_wrap=True)
    table.add_column("Updated", no_wrap=True)
    table.add_column("Branches", justify="right", no_wrap=True)
    for agent in agents:
        updated = _format_iso_timestamp(agent.get("updatedAt", ""))
        branches = str(agent.get("branchCount", 0))
        table.add_row(
            agent.get("agentId", "—"),
            agent.get("agentName", "—"),
            updated,
            branches,
        )
    console.print(table)


def print_metrics(metrics: list[dict[str, Any]]) -> None:
    """Print a table of custom metrics.

    Args:
        metrics: List of metric dicts from the API.
    """
    if not metrics:
        plain("No metrics found.")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Name", style="bold yellow", no_wrap=True)
    table.add_column("Type", no_wrap=True)
    table.add_column("Active", no_wrap=True)
    table.add_column("API", no_wrap=True)
    table.add_column("Description", max_width=50)

    active_count = 0
    inactive_count = 0
    for m in metrics:
        is_active = m.get("active", True)
        if is_active:
            active_count += 1
        else:
            inactive_count += 1

        desc = m.get("description", "") or ""

        table.add_row(
            m.get("name", "—"),
            m.get("type", "—"),
            "✓" if is_active else "✗",
            "✓" if m.get("api", False) else "✗",
            desc,
        )

    console.print(table)
    console.print(f"\n{len(metrics)} metrics ({active_count} active, {inactive_count} inactive)")


def _convert_flat_branches_to_tree(branches: dict[str, Any]) -> list[dict[str, Any]]:
    """Group a flat branches dict into a forest of nodes linked by parentBranchId.

    Two passes are required: branches can be listed in any order — including a
    child appearing before its own parent — so every node must exist before any
    parent lookup runs.
    """
    nodes = {
        meta.get("branchId"): {"name": name, "meta": meta, "children": []}
        for name, meta in branches.items()
    }

    roots = []
    for node in nodes.values():
        parent = nodes.get(node["meta"].get("parentBranchId"))
        (parent["children"] if parent is not None else roots).append(node)
    return roots


def print_releases_branches(branches: dict[str, Any], current_branch: str | None) -> None:
    """Print branches as a tree reflecting parent/child (branch-from-branch) relationships."""

    def label(node: dict[str, Any]) -> str:
        name = node["name"]
        text = f"[success]{name}[/success]" if name == current_branch else name
        if tag := node["meta"].get("tag"):
            text += f" [info]({tag})[/info]"
        if name == current_branch:
            text += " [muted](current)[/muted]"
        return text

    def add(parent_tree: Tree, node: dict[str, Any]) -> None:
        branch_tree = parent_tree.add(label(node))
        for child in sorted(node["children"], key=lambda n: n["name"]):
            add(branch_tree, child)

    console.print("[label]Branches:[/label]")
    tree = Tree("", hide_root=True, guide_style="dim")
    for root in sorted(_convert_flat_branches_to_tree(branches), key=lambda n: n["name"]):
        add(tree, root)
    console.print(tree)


def flatten_branch_tree(
    branches: dict[str, Any], current_branch: str | None
) -> list[tuple[str, str]]:
    """Flatten the parent/child branch tree into (display_title, branch_name) pairs.

    For use in flat pickers (e.g. questionary) that have no native tree rendering —
    hierarchy is conveyed via indentation and connector characters in the title,
    while the value stays the plain branch name.
    """

    def label(name: str) -> str:
        return f"{name} (current)" if name == current_branch else name

    def walk(nodes: list[dict[str, Any]], indent: str) -> list[tuple[str, str]]:
        lines = []
        nodes = sorted(nodes, key=lambda n: n["name"])
        for i, node in enumerate(nodes):
            is_last = i == len(nodes) - 1
            connector = "└─ " if is_last else "├─ "
            lines.append((indent + connector + label(node["name"]), node["name"]))
            extension = "   " if is_last else "│  "
            lines.extend(walk(node["children"], indent + extension))
        return lines

    lines = []
    for root in sorted(_convert_flat_branches_to_tree(branches), key=lambda n: n["name"]):
        lines.append((label(root["name"]), root["name"]))
        lines.extend(walk(root["children"], ""))
    return lines


def print_branches(branches: dict[str, Any] | list[str], current_branch: str | None) -> None:
    """Print branch list with current branch highlighted."""
    console.print("[label]Branches:[/label]")
    items = branches.keys() if isinstance(branches, dict) else branches
    for name in items:
        if name == current_branch:
            console.print(f"  [success]* {name}[/success] [muted](current)[/muted]")
        else:
            console.print(f"    {name}")


def resolve_parent_branch_label(
    branch: dict[str, Any],
    name_by_branch_id: dict[str, str] | None = None,
    archived_branch_ids: set[str] | None = None,
) -> str:
    """Describe an archived branch's parent for display.

    Archived branches carry only a ``parentBranchId``, which is meaningless to a
    user. Resolve it to a name where possible: ``main`` stands for itself, other
    ids are looked up in ``name_by_branch_id`` (built from the archive itself and,
    where needed, the active branches). An id with no known name falls back to the
    id so the row is never silently blank.

    A parent that is itself archived is marked ``(archived)`` — restoring a child
    does not bring its parent back, so that distinction is load-bearing.

    Returns plain text, not markup: this also labels the interactive restore
    picker, which renders literally.
    """
    parent_branch_id = branch.get("parentBranchId")
    if not parent_branch_id:
        return "—"
    if parent_branch_id == "main":
        return "main"

    label = (name_by_branch_id or {}).get(parent_branch_id, parent_branch_id)
    if parent_branch_id in (archived_branch_ids or set()):
        return f"{label} (archived)"
    return label


def print_archived_branches(
    branches: list[dict[str, Any]], name_by_branch_id: dict[str, str] | None = None
) -> None:
    """Print a table of archived (soft-deleted) branches.

    Args:
        branches: Archived branch entries as returned by the platform.
        name_by_branch_id: Branch id to name, used to render each row's parent.
    """
    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Branch", no_wrap=True)
    table.add_column("ID", style="muted", no_wrap=True)
    table.add_column("Parent", no_wrap=True)
    table.add_column("Archived", no_wrap=True)
    table.add_column("Expires", no_wrap=True)

    # Derived here rather than passed in so it cannot drift from the rows shown.
    archived_branch_ids = {b["branchId"] for b in branches if b.get("branchId")}

    for branch in branches:
        archived_at = _format_iso_timestamp(branch.get("archivedAt", ""))
        days_left = branch.get("daysLeft")
        expires = f"{days_left} days left" if days_left is not None else "—"
        table.add_row(
            branch.get("name", "—"),
            branch.get("branchId", "—"),
            resolve_parent_branch_label(branch, name_by_branch_id, archived_branch_ids),
            archived_at,
            expires,
        )

    console.print(table)


def print_branch_history(commits: list[dict[str, Any]]) -> None:
    """Print a table of branch history commits."""
    if not commits:
        console.print("[muted]No commits found for this branch.[/muted]")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Merged At", no_wrap=True)
    table.add_column("Branch", no_wrap=True)
    table.add_column("Merged By", no_wrap=True)

    for commit in commits:
        merged_at = _format_iso_timestamp(commit.get("mergedAt", ""))
        table.add_row(
            merged_at,
            commit.get("branchName", "—"),
            commit.get("mergedBy", "—"),
        )

    console.print(table)


def print_validation_errors(errors: list[str]) -> None:
    """Print validation errors in a styled list."""
    console.print("[error]Project configuration is invalid.[/error]")
    for e in errors:
        console.print(f"  [error]-[/error] {e}")


def print_turn_metadata(
    response: dict,
    show_functions: bool = False,
    show_flow: bool = False,
    show_state: bool = False,
) -> None:
    """Print per-turn metadata above the agent response.

    Each section is opt-in via its corresponding flag:
      - show_functions: tool/function calls made this turn with their arguments
      - show_flow: the active flow and step name when the agent is inside a flow
      - show_state: variables added, updated, or removed this turn
    """
    if not (show_functions or show_flow or show_state):
        return

    metadata = response.get("metadata") or {}
    if not metadata:
        return

    function_events: list[dict] = metadata.get("function_events") or []
    in_flow: str | None = metadata.get("in_flow")
    in_step: str | None = metadata.get("in_step")

    # Aggregate state changes across every function event in this turn
    # (only needed when the state panel is enabled).
    all_added: dict = {}
    all_updated: dict = {}
    all_removed: list = []
    if show_state:
        for event in function_events:
            sc = event.get("state_changes") or {}
            all_added.update(sc.get("added") or {})
            all_updated.update(sc.get("updated") or {})
            all_removed.extend(sc.get("removed") or [])

    # ── FUNCTIONS ───────────────────────────────────────────────────────
    if show_functions and function_events:
        fn_table = Table(show_header=False, box=None, padding=(0, 0), expand=False)
        fn_table.add_column("call", overflow="fold")
        for event in function_events:
            name = event.get("name") or ""
            args = event.get("arguments") or {}
            if args:
                args_str = ", ".join(
                    f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in args.items()
                )
            else:
                args_str = ""
            fn_table.add_row(f"[bold cyan]{name}[/bold cyan]({args_str})")
        console.print(
            Panel(
                fn_table,
                title="[bold]Functions[/bold]",
                border_style="cyan",
                padding=(0, 1),
            )
        )

    # ── STATE CHANGES ───────────────────────────────────────────────────
    state_rows: list[tuple[str, str]] = []
    if show_state:
        for k, v in all_added.items():
            raw = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            if len(raw) > 120:
                raw = raw[:117] + "..."
            state_rows.append((f"[green]+ {k}[/green]", raw))
        for k, v in all_updated.items():
            value = v[-1] if isinstance(v, list) and v else v
            raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if len(raw) > 120:
                raw = raw[:117] + "..."
            state_rows.append((f"[yellow]~ {k}[/yellow]", raw))
        for k in all_removed:
            state_rows.append((f"[red]- {k}[/red]", ""))

    if state_rows:
        state_table = Table(show_header=False, box=None, padding=(0, 1), expand=False)
        state_table.add_column("key", no_wrap=True)
        state_table.add_column("value", overflow="fold")
        for key_cell, val_cell in state_rows:
            state_table.add_row(key_cell, val_cell)
        console.print(
            Panel(
                state_table,
                title="[bold]State Changes[/bold]",
                border_style="yellow",
                padding=(0, 1),
            )
        )

    # ── FLOW / STEP ─────────────────────────────────────────────────────
    if show_flow and (in_flow or in_step):
        parts = []
        if in_flow:
            parts.append(f"Flow: [bold]{in_flow}[/bold]")
        if in_step:
            parts.append(f"Step: [bold]{in_step}[/bold]")
        console.print(
            Panel(
                "  |  ".join(parts),
                title="[bold]Flow / Step[/bold]",
                border_style="bright_magenta",
                padding=(0, 1),
            )
        )


# ── Merge ─────────────────────────────────────────────────────────────


# Server-stamped fields. They differ on every independently-created copy of a
# resource and no side of the merge can act on them, so they are excluded from
# the field-level comparison below.
_MERGE_AUDIT_FIELDS = frozenset({"createdAt", "createdBy", "updatedAt", "updatedBy"})
_MERGE_MAX_DIFF_ROWS = 12


def _merge_preview_cell(value: str) -> str:
    """Format a side value for display; empty string shows a dim placeholder."""
    if value == "":
        return "[dim italic](empty)[/dim italic]"
    return value


def _merge_leaf_diffs(
    main: Any, branch: Any, path: tuple[str, ...] = ()
) -> list[tuple[str, Any, Any]]:
    """Leaves where the two sides differ, as (dotted path, main, branch)."""
    if isinstance(main, dict) and isinstance(branch, dict):
        diffs: list[tuple[str, Any, Any]] = []
        for key in dict.fromkeys([*main, *branch]):
            if key in _MERGE_AUDIT_FIELDS:
                continue
            diffs.extend(_merge_leaf_diffs(main.get(key), branch.get(key), (*path, key)))
        return diffs
    if main == branch:
        return []
    return [(".".join(path), main, branch)]


def _merge_field_diff_rows(
    rows: Table,
    parent: dict[str, Any],
    branch: dict[str, Any],
    parent_label: str,
    branch_label: str,
) -> None:
    """Add one row per differing field instead of dumping both whole resources."""
    diffs = _merge_leaf_diffs(parent, branch)

    if not diffs:
        rows.add_row("", "")
        rows.add_row(
            "Differences",
            Text(
                "None outside createdAt/createdBy/updatedAt/updatedBy — either side can be taken.",
                style="muted",
            ),
        )
        return

    shown = diffs[:_MERGE_MAX_DIFF_ROWS]
    for field, parent_value, branch_value in shown:
        rows.add_row("", "")
        rows.add_row("Field differs", Text(field or "(whole value)", style="bright_cyan"))
        rows.add_row(
            f"Parent ({parent_label})",
            _merge_preview_cell("" if parent_value is None else str(parent_value)),
        )
        rows.add_row(
            f"Branch ({branch_label})",
            _merge_preview_cell("" if branch_value is None else str(branch_value)),
        )

    if len(diffs) > len(shown):
        rows.add_row("", "")
        rows.add_row(
            "",
            Text(f"and {len(diffs) - len(shown)} more differing fields", style="muted"),
        )


def print_merge_conflict_interactive_header(
    *,
    field_path: str,
    resource_key: str,
    conflict_index: int,
    conflict_total: int,
    auto_mergeable: bool,
    heavy: bool,
    base_value: Any,
    branch_label: str,
    branch_value: Any,
    parent_label: str,
    parent_value: Any,
    existing_resolution: dict[str, Any] | None = None,
) -> None:
    """Rich panel for one interactive merge conflict (metadata + optional three-way preview)."""
    rows = Table(show_header=False, box=None, pad_edge=False, padding=(0, 1))
    rows.add_column(
        "Label", style="dim", justify="right", min_width=16, overflow="fold", no_wrap=False
    )
    rows.add_column("Value", overflow="fold")

    rows.add_row("Field", Text(field_path, style="bright_cyan"))
    # Only show resource when several fields conflict under the same parent (avoids repeating the path).
    if conflict_total > 1:
        rows.add_row(
            "Resource",
            Text.assemble(
                (resource_key, "default"),
                ("  ·  ", "dim"),
                (f"conflict {conflict_index} of {conflict_total} here", "muted"),
            ),
        )
    status_markup = (
        "[success]Auto-mergeable[/success]"
        if auto_mergeable
        else "[warning]Needs decision[/warning]"
    )
    rows.add_row("Status", status_markup)

    if existing_resolution:
        strategy = existing_resolution.get("strategy", "")
        value = existing_resolution.get("value")
        if value is not None:
            display = value if isinstance(value, str) and "\n" not in value else "value"
        else:
            display = strategy
        rows.add_row("Resolution", Text(display, style="bright_green"))

    body: Table | Group
    if heavy:
        note = Text(
            "Multiline or long values — choose a side, accept auto-merge, or use Edit to open your editor.",
            style="dim",
        )
        body = Group(rows, Text(""), note)
    elif isinstance(parent_value, dict) and isinstance(branch_value, dict):
        # A whole resource conflicted (both sides created it, so there is no base
        # to diff against field by field). Printing both dicts buries the one
        # field that actually differs, so show the differing fields instead.
        _merge_field_diff_rows(rows, parent_value, branch_value, parent_label, branch_label)
        body = rows
    else:
        rows.add_row("", "")
        # Same order as the CLI resolution menu: parent, branch, original (edit is menu-only).
        rows.add_row(f"Parent ({parent_label})", _merge_preview_cell(str(parent_value)))
        rows.add_row(f"Branch ({branch_label})", _merge_preview_cell(str(branch_value)))
        rows.add_row("Original (base)", _merge_preview_cell(str(base_value)))
        body = rows

    console.print()
    console.print(
        Panel(
            body,
            title="[bold]Resolve conflict[/bold]",
            title_align="left",
            border_style="bright_blue",
            padding=(0, 1),
        )
    )


def output_merge_conflict_table(
    conflicts: list[dict],
    show_type: bool,
    resolutions: list[dict[str, str]] | None = None,
    panel_title: str = "Merge conflicts",
) -> None:
    """Print merge conflicts in a bordered table (optionally inside a titled panel).

    When ``show_type`` is True, expect enriched rows from ``enrich_branch_merge_conflicts``.
    """
    table = Table(
        show_header=True,
        header_style="bold dim",
        box=box.ROUNDED,
        border_style="yellow",
        padding=(0, 1),
        expand=True,
    )
    table.add_column("Conflict", style="bright_cyan", overflow="fold", no_wrap=False, min_width=20)
    if show_type:
        table.add_column("Status", width=18, no_wrap=True)
        table.add_column("In resource", justify="right", width=14)

    current_resolution_paths = (
        {os.sep.join(r["path"]) for r in resolutions} if resolutions else set()
    )

    for conflict in conflicts:
        visual = conflict.get("visual_path")
        if not visual and conflict.get("path"):
            visual = os.sep.join(conflict["path"])
        if show_type:
            if conflict.get("visual_path") in current_resolution_paths:
                status_cell = "[success]Resolution given[/success]"
            else:
                auto = conflict.get("can_auto_merge")
                status_cell = (
                    "[success]Auto-mergeable[/success]"
                    if auto
                    else "[warning]Needs decision[/warning]"
                )
            n = int(conflict.get("conflicts_in_resource") or 1)
            in_res = f"{n} conflict" + ("" if n == 1 else "s")
            table.add_row(visual, status_cell, in_res)
        else:
            table.add_row(visual)

    wrapped = Panel(
        table,
        title=f"[bold]{panel_title}[/bold]",
        title_align="left",
        border_style="bright_yellow",
        padding=(0, 1),
    )
    console.print()
    console.print(wrapped)


def edit_in_editor(initial_content: str, extension: str = ".txt", filename: str = "edit") -> str:
    """Open the user's editor with initial content and return the edited result.

    Uses $VISUAL, $EDITOR, or falls back to ``vi``.
    """
    import shlex
    import subprocess
    import tempfile

    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"

    safe_name = filename.replace(os.sep, "_").replace("/", "_")
    with tempfile.NamedTemporaryFile(
        prefix=f"{safe_name}_", suffix=extension, mode="w", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(initial_content)
        tmp_path = tmp.name

    try:
        subprocess.run([*shlex.split(editor), tmp_path], check=True)
        with open(tmp_path, encoding="utf-8") as f:
            edited = f.read()
    finally:
        os.unlink(tmp_path)

    if edited == initial_content:
        raise ValueError("No changes were made.")
    return edited


# ── TYPED MERGE EDITING ──────────────────────────────────────────────


def _validate_int(v: str) -> bool | str:
    """Questionary validator for integer input."""
    return True if v.lstrip("-").isdigit() else "Please enter a valid integer"


def _validate_float(v: str) -> bool | str:
    """Questionary validator for float input."""
    try:
        float(v)
        return True
    except ValueError:
        return "Please enter a valid number"


def _validate_json_list(v: str) -> bool | str:
    """Questionary validator for JSON list input."""
    try:
        return True if isinstance(json.loads(v), list) else "Please enter a valid JSON list"
    except json.JSONDecodeError:
        return "Please enter valid JSON"


def prompt_typed_edit(original: Any) -> Any | None:
    """Prompt the user for a custom value, using a type-appropriate questionary widget.

    Returns the edited value cast to the original type, or ``None`` if the user cancels.
    """
    import questionary

    if isinstance(original, bool):
        return questionary.confirm("Custom resolution (true/false)", default=original).ask()
    if isinstance(original, int):
        raw = questionary.text(
            "Custom resolution (integer)", default=str(original), validate=_validate_int
        ).ask()
        return int(raw) if raw is not None else None
    if isinstance(original, float):
        raw = questionary.text(
            "Custom resolution (number)", default=str(original), validate=_validate_float
        ).ask()
        return float(raw) if raw is not None else None
    if isinstance(original, list):
        raw = questionary.text(
            "Custom resolution (JSON list)",
            default=json.dumps(original),
            validate=_validate_json_list,
        ).ask()
        return json.loads(raw) if raw is not None else None
    return None


# ── DEPLOYMENTS ───────────────────────────────────────────────────────


def _format_deployment_timestamp(created_at: str) -> str:
    """Format a deployment timestamp into a compact string."""
    if not created_at:
        return "-"
    try:
        tz_str = created_at.split()[-1]  # "GMT"
        dt = datetime.strptime(created_at, "%a, %d %b %Y %H:%M:%S %Z")
        try:
            dt = dt.replace(tzinfo=ZoneInfo(tz_str))
        except ZoneInfoNotFoundError:
            dt = dt.replace(tzinfo=ZoneInfo("UTC"))
        dt = dt.astimezone()
        return dt.strftime("%d %b %y %H:%M %Z")
    except (TypeError, ValueError):
        return "-"


def _print_change_summary(meta: dict[str, Any]) -> None:
    """Print the change summary Agent Studio stored on a deployment, if it has one.

    Changes are grouped by area, and a summary covering one area leaves the area out.
    The text is model-written, so it is printed as plain text rather than parsed as markup.

    Args:
        meta: The deployment's ``deployment_metadata``.
    """
    summary = meta.get("change_summary") or {}
    groups = [group for group in summary.get("groups") or [] if group.get("changes")]
    if not groups:
        return

    console.print(Text.assemble("Summary: ", summary.get("headline") or "-"))
    show_areas = len(groups) > 1
    for group in groups:
        if show_areas:
            area = Text(group.get("area") or "Other", style="label")
            console.print(Padding(area, (0, 0, 0, 2), expand=False))
        changes = Table.grid(padding=(0, 1, 0, 0))
        changes.add_column(no_wrap=True)
        changes.add_column()
        for change in group["changes"]:
            changes.add_row("•", Text(change.get("text") or ""))
        console.print(Padding(changes, (0, 0, 0, 4 if show_areas else 2), expand=False))


def print_deployments(
    versions: list[dict[str, Any]], active_deployment_hashes: dict[str, str], details: bool = False
) -> None:
    """Print deployments for the project.

    Args:
        versions: A list of deployment versions.
        active_deployment_hashes: A dictionary mapping deployment types to active version hashes.
        details: Whether to print detailed information for each deployment.
    """
    table = None
    if not details:
        table = Table(
            box=None,
            show_header=True,
            header_style="bold",
            padding=(0, 1),
        )
        table.add_column("Type", style="cyan", no_wrap=True)
        table.add_column("Hash", style="bold yellow", no_wrap=True, max_width=11)
        table.add_column("When", no_wrap=True)
        table.add_column("By", overflow="ellipsis", no_wrap=True)
        table.add_column("Message", overflow="fold")
        table.add_column("Active", overflow="fold")
    for version in versions:
        meta = version.get("deployment_metadata", {})
        deployment_message = meta.get("deployment_message") or "-"
        deployment_type = meta.get("deployment_type")
        created_at = version.get("created_at", "")
        created_by = version.get("created_by", "")
        version_hash = version.get("version_hash")

        badges = []
        if active_deployment_hashes.get("sandbox") == version_hash:
            badges.append("[bold bright blue]sandbox[/bold bright blue]")
        if active_deployment_hashes.get("pre-release") == version_hash:
            badges.append("[bold yellow]pre-release[/bold yellow]")
        if active_deployment_hashes.get("live") == version_hash:
            badges.append("[bold green]live[/bold green]")

        badges_str = " ".join(badges) if badges else ""
        if not details:
            date_compact = _format_deployment_timestamp(created_at)
            table.add_row(
                str(deployment_type or "—"),
                (version_hash or "")[:9],
                date_compact,
                str(created_by or "—"),
                deployment_message,
                badges_str,
            )
        else:
            deployment_id = version.get("id")
            client_env = version.get("client_env")
            artifact_version = version.get("artifact_version")
            lambda_deployment_version = version.get("function_deployment_version")
            console.print(
                f"([cyan]{deployment_type or '—'}[/cyan]) [bold][yellow]{(version_hash or '')[:9]}[/yellow][/bold] {badges_str}"
            )
            console.print(f"Date: {created_at}")
            console.print(f"By: {created_by or '—'}")
            console.print(f"Deployment ID: {deployment_id or '—'}")
            console.print(f"Artifact Version: {artifact_version or '—'}")
            console.print(f"Lambda Deployment Version: {lambda_deployment_version or '—'}")
            console.print(f"Client Environment: {client_env or '—'}")
            console.print(f"Message: {deployment_message}")
            _print_change_summary(meta)
            console.print()

    if table:
        console.print(table)
        return


def print_deployment_show(
    deployment: dict[str, Any],
    active_deployment_hashes: dict[str, str],
    included_deployments: list[dict[str, Any]],
    is_rollback: bool = False,
) -> None:
    """Print detailed deployment metadata and included deployments.

    Args:
        deployment: Single deployment record dict.
        active_deployment_hashes: Mapping of env names to active version hashes.
        included_deployments: List of deployment versions included since predecessor.
        is_rollback: Whether this deployment is a rollback to an older version.
    """
    meta = deployment.get("deployment_metadata", {})
    version_hash = deployment.get("version_hash")
    deployment_type = meta.get("deployment_type")
    deployment_message = meta.get("deployment_message") or "-"
    created_at = deployment.get("created_at", "")
    created_by = deployment.get("created_by", "")
    deployment_id = deployment.get("id")
    client_env = deployment.get("client_env")
    artifact_version = deployment.get("artifact_version")
    lambda_deployment_version = deployment.get("function_deployment_version")

    badges = []
    if active_deployment_hashes.get("sandbox") == version_hash:
        badges.append("[bold bright blue]sandbox[/bold bright blue]")
    if active_deployment_hashes.get("pre-release") == version_hash:
        badges.append("[bold yellow]pre-release[/bold yellow]")
    if active_deployment_hashes.get("live") == version_hash:
        badges.append("[bold green]live[/bold green]")
    badges_str = " ".join(badges) if badges else ""

    console.print(
        f"([cyan]{deployment_type or '—'}[/cyan]) "
        f"[bold][yellow]{(version_hash or '')[:9]}[/yellow][/bold] {badges_str}"
    )
    console.print(f"Date: {created_at}")
    console.print(f"By: {created_by or '—'}")
    console.print(f"Deployment ID: {deployment_id or '—'}")
    console.print(f"Artifact Version: {artifact_version or '—'}")
    console.print(f"Lambda Deployment Version: {lambda_deployment_version or '—'}")
    console.print(f"Client Environment: {client_env or '—'}")
    console.print(f"Message: {deployment_message}")
    _print_change_summary(meta)
    console.print()

    if included_deployments:
        count = len(included_deployments)
        label = "Reverted deployments" if is_rollback else "Included deployments"
        console.print(f"[label]{label} ({count}):[/label]")
        print_deployments(included_deployments, {})


# ── Experiments ──────────────────────────────────────────────────────


def _experiment_status(experiment: dict[str, Any]) -> str:
    """Derive a styled status string from an experiment record."""
    if experiment.get("ended_at"):
        return "[dim]ended[/dim]"
    return "[bold green]active[/bold green]"


def _format_branch_label(branch: dict[str, Any] | None, branch_id: str) -> str:
    """Build a human-readable label for a branch."""
    if not branch:
        return branch_id
    return branch.get("name", branch_id)


def print_experiments(
    experiments: list[dict[str, Any]],
    branches: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Print a table of experiments.

    Args:
        experiments: List of experiment records.
        branches: Optional mapping of branch ID to branch dict (with a
            ``name`` key) for enriched display.
    """
    if not experiments:
        info("No experiments found.")
        return
    branch_map = branches or {}
    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("ID", style="bold yellow", no_wrap=True)
    table.add_column("Name", overflow="fold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Traffic %", justify="right", no_wrap=True)
    table.add_column("Variant Branch", no_wrap=True)
    table.add_column("Created", no_wrap=True)
    for e in experiments:
        versions = e.get("versions", [])
        variant = next((v for v in versions if v.get("kind") != "control"), None)
        variant_branch_id = (variant or {}).get("branch_id") or "—"
        traffic = (variant or {}).get("traffic_percentage")
        table.add_row(
            e.get("id", "—"),
            e.get("name", "—"),
            _experiment_status(e),
            str(traffic) if traffic is not None else "—",
            _format_branch_label(branch_map.get(variant_branch_id), variant_branch_id),
            _format_iso_timestamp(e.get("created_at", "")),
        )
    console.print(table)


def print_experiment_detail(
    experiment: dict[str, Any] | None,
    branches: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Print detailed information for a single experiment.

    Args:
        experiment: A single experiment record, or None.
        branches: Optional mapping of branch ID to branch dict (with a
            ``name`` key) for enriched display.
    """
    if not experiment:
        info("No active experiment.")
        return

    branch_map = branches or {}
    versions = experiment.get("versions", [])
    control = next((v for v in versions if v.get("kind") == "control"), None)
    variant = next((v for v in versions if v.get("kind") != "control"), None)

    control_id = (control or {}).get("branch_id", "—")
    variant_id = (variant or {}).get("branch_id", "—")
    control_label = _format_branch_label(branch_map.get(control_id), control_id)
    variant_label = _format_branch_label(branch_map.get(variant_id), variant_id)

    control_traffic_pct = (control or {}).get("traffic_percentage")
    variant_traffic_pct = (variant or {}).get("traffic_percentage")
    control_traffic = f"{control_traffic_pct}%" if control_traffic_pct is not None else "—"
    variant_traffic = f"{variant_traffic_pct}%" if variant_traffic_pct is not None else "—"

    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("Key", style="cyan", no_wrap=True)
    table.add_column("Value")
    table.add_row("Name", experiment.get("name", "—"))
    table.add_row("Status", _experiment_status(experiment))
    table.add_row(
        "Control",
        f"[dim]({control_traffic} traffic)[/dim]  {control_label}",
    )
    table.add_row(
        "Variant",
        f"[dim]({variant_traffic} traffic)[/dim]  {variant_label}",
    )
    table.add_row("Created By", experiment.get("created_by", "—"))
    table.add_row("Created", _format_iso_timestamp(experiment.get("created_at", "")))
    if experiment.get("ended_at"):
        table.add_row("Ended", _format_iso_timestamp(experiment["ended_at"]))
    chosen_version = experiment.get("chosen_version")
    if chosen_version:
        winner_id = chosen_version.get("branch_id", "—")
        winner_label = _format_branch_label(branch_map.get(winner_id), winner_id)
        table.add_row("Winner", winner_label)
    console.print(Panel(table, title="[bold]Experiment[/bold]", border_style="cyan"))


# ── Conversations ────────────────────────────────────────────────────


def _format_iso_timestamp(ts: str) -> str:
    """Format an ISO 8601 timestamp into a compact local-time string."""
    try:
        dt = datetime.fromisoformat(ts).astimezone()
        return dt.strftime("%d %b %y %H:%M %Z")
    except (TypeError, ValueError):
        return ts


def _extract_summary_heading(short_summary: Any) -> str:
    """Extract the heading from a shortSummary field (may be a JSON string, dict, or plain string)."""
    if not short_summary:
        return "—"
    if isinstance(short_summary, dict):
        return short_summary.get("heading") or "—"
    text = str(short_summary)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed.get("heading") or "—"
    except (json.JSONDecodeError, TypeError):
        pass
    return text


def _format_duration(seconds: int | None) -> str:
    """Format duration in seconds to a human-readable string."""
    if seconds is None:
        return "—"
    m, s = divmod(seconds, 60)
    return f"{m}m{s:02d}s" if m else f"{s}s"


def print_conversations(
    conversations: list[dict[str, Any]],
    url_builder: Callable[[str], str] | None = None,
) -> None:
    """Print a table of conversation summaries.

    Args:
        conversations: List of conversation summary dicts.
        url_builder: Optional callable(conversation_id) -> str that returns a Studio URL.
    """
    show_variant = any(c.get("variantId") for c in conversations)

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Conversation ID", style="bold yellow", no_wrap=True)
    table.add_column("Started", no_wrap=True)
    table.add_column("Duration", no_wrap=True, justify="right")
    table.add_column("From", no_wrap=True)
    table.add_column("Channel", no_wrap=True)
    if show_variant:
        table.add_column("Variant", no_wrap=True)
    table.add_column("Handoff", no_wrap=True)
    table.add_column("Summary", overflow="fold")

    for c in conversations:
        started = c.get("startedAt") or "—"
        if started != "—":
            started = _format_iso_timestamp(started)
        duration = _format_duration(c.get("duration"))
        from_number = c.get("fromNumber") or "—"
        channel = c.get("channel") or "—"
        handoff = ""
        if c.get("handoff"):
            dest = c.get("handoffDestination") or ""
            handoff = f"[yellow]{dest}[/yellow]" if dest else "[yellow]yes[/yellow]"
        summary = _extract_summary_heading(c.get("shortSummary"))

        cid = c.get("conversationId", "—")
        if url_builder and cid != "—":
            url = url_builder(cid)
            cid_display = f"[link={url}]{cid}[/link]"
        else:
            cid_display = cid

        row = [cid_display, started, duration, from_number, channel]
        if show_variant:
            row.append(c.get("variantId") or "—")
        row.extend([handoff, summary])
        table.add_row(*row)

    console.print(table)


def print_audio_cache_entries(entries: list[dict[str, Any]]) -> None:
    """Print a table of audio cache entry summaries.

    Args:
        entries: List of audio cache entry dicts (as returned by the
            audio cache list API).
    """
    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("ID", style="bold yellow", no_wrap=True)
    table.add_column("Transcript", overflow="fold")
    table.add_column("Provider", no_wrap=True)
    table.add_column("Voice", no_wrap=True)
    table.add_column("Duration", no_wrap=True, justify="right")
    table.add_column("Hits", no_wrap=True, justify="right")
    table.add_column("Cached At", no_wrap=True)

    for e in entries:
        cached_at = e.get("cached_at") or "—"
        if cached_at != "—":
            cached_at = _format_iso_timestamp(cached_at)
        duration = f"{e.get('duration', 0):.1f}s"
        table.add_row(
            str(e.get("id", "—")),
            e.get("transcript", "—"),
            e.get("provider", "—"),
            e.get("provider_voice_id", "—"),
            duration,
            str(e.get("hit_count", 0)),
            cached_at,
        )

    console.print(table)


def print_function_validation_issues(valid: bool, issues: list[dict[str, Any]]) -> None:
    """Print the result of validating a branch's functions.

    Args:
        valid: Whether the branch's functions passed validation.
        issues: The reported issue dicts, if any.
    """
    if valid:
        success("Functions are valid.")
        return

    error("Functions failed validation.")
    for issue in issues:
        name = issue.get("function_name")
        location = f" ({name})" if name else ""
        detail = {
            k: v for k, v in issue.items() if k not in ("type", "function_id", "function_name")
        }
        console.print(f"  [error]-[/error] {issue.get('type', 'unknown')}{location}: {detail}")


def print_conversation_detail(conversation: dict[str, Any], studio_url: str | None = None) -> None:
    """Print detailed conversation information including turns.

    Args:
        conversation: The conversation detail dict from the API.
        studio_url: Optional Agent Studio URL for the conversation.
    """
    cid = conversation.get("conversationId", "—")
    if studio_url:
        cid_display = f"[link={studio_url}]{cid}[/link]"
    else:
        cid_display = cid
    console.print(f"[bold]Conversation[/bold] [yellow]{cid_display}[/yellow]")
    console.print()

    fields = [
        ("Channel", "channel"),
        ("Direction", "direction"),
        ("Language", "language"),
        ("From", "fromNumber"),
        ("To", "toNumber"),
        ("Started", "startedAt"),
        ("Finished", "finishedAt"),
        ("Duration", None),
        ("In Progress", "inProgress"),
        ("Variant", "variantId"),
        ("Deployment", "deploymentId"),
    ]
    for label, key in fields:
        if key is None:
            val = _format_duration(conversation.get("duration"))
        else:
            val = conversation.get(key)
            if val is None:
                continue
            if isinstance(val, bool):
                val = "yes" if val else "no"
            elif key in ("startedAt", "finishedAt"):
                val = _format_iso_timestamp(str(val))
            else:
                val = str(val)
        console.print(f"  [bold]{label}:[/bold] {val}")

    if conversation.get("handoff"):
        dest = conversation.get("handoffDestination") or "—"
        reason = conversation.get("handoffReason") or "—"
        console.print(f"  [bold]Handoff:[/bold] {dest} ({reason})")

    tags = conversation.get("tags")
    if tags:
        console.print(f"  [bold]Tags:[/bold] {', '.join(tags)}")

    score = conversation.get("polyScore")
    if score is not None:
        console.print(f"  [bold]PolyScore:[/bold] {score}")

    summary_heading = _extract_summary_heading(conversation.get("shortSummary"))
    if summary_heading != "—":
        console.print(f"\n  [bold]Summary:[/bold] {summary_heading}")

    note = conversation.get("note")
    if note:
        console.print(f"  [bold]Note:[/bold] {note}")

    turns = conversation.get("turns")
    if turns:
        console.print(f"\n[bold]Turns ({len(turns)}):[/bold]")
        for turn in turns:
            user_input = turn.get("user_input", "")
            agent_response = turn.get("agent_response", "")
            if user_input:
                console.print(f"  [green]user:[/green] {user_input}")
            if agent_response:
                console.print(f"  [cyan]agent:[/cyan] {agent_response}")

    console.print()


# ── Error handling ───────────────────────────────────────────────────

# Maps exception types to user-friendly prefixes
_ERROR_MESSAGES: dict[type, str] = {
    FileNotFoundError: "File not found",
    ValueError: "Invalid value",
    OSError: "System error",
    ConnectionError: "Connection failed",
    TimeoutError: "Request timed out",
    ImportError: "Missing dependency",
}


_POLY_LOGO = """\
        ●
    ●   ●   ●      ██████   ██████  ██   ██    ██   █████  ██
      ●   ●        ██   ██ ██    ██ ██    ██  ██   ██   ██ ██
    ●   ●   ●      ██████  ██    ██ ██     ████    ███████ ██
      ●   ●        ██      ██    ██ ██      ██     ██   ██ ██
    ●   ●   ●      ██       ██████  ██████  ██     ██   ██ ██
        ●\
"""


def print_welcome_message() -> None:
    """Display a welcome banner for the ADK onboarding flow."""
    console.print()
    console.print(
        Panel(
            f"[bold #D9EE50]{_POLY_LOGO}[/bold #D9EE50]",
            style="on black",
            border_style="#D9EE50",
            padding=(1, 6),
        )
    )
    console.print("[bold]Welcome to the PolyAI Agent Development Kit (ADK)![/bold]")
    console.print("Build and edit Agent Studio projects locally with the PolyAI ADK")
    console.print("Documentation: https://polyai.github.io/adk/")
    console.print()


def mask_secret(key: str) -> str:
    """Mask a secret for safe display, with no markup - e.g. for JSON output or an exception message."""
    return key[:4] + "****" + key[-4:] if len(key) > 8 else "****"


def mask_api_key(key: str) -> str:
    """Display masked API key, coloured for the console."""
    return f"[yellow]{mask_secret(key)}[/yellow]"


def handle_exception(exc: Exception) -> None:
    """Print a clean error message, or full traceback in verbose mode."""
    if _verbose:
        err_console.print_exception(show_locals=False)
    else:
        # Try to find a user-friendly prefix
        prefix = None
        for exc_type, msg in _ERROR_MESSAGES.items():
            if isinstance(exc, exc_type):
                prefix = msg
                break

        # MergeConflictError subclasses ValueError, so override the generic prefix.
        from poly.resources.resource_utils import MergeConflictError

        if isinstance(exc, MergeConflictError):
            prefix = "Merge conflict"

        # requests.HTTPError
        try:
            import requests

            if isinstance(exc, requests.HTTPError):
                prefix = "API request failed"
        except ImportError:
            pass

        if prefix:
            error(f"{prefix}: {exc}")
        else:
            error(str(exc))

        err_console.print("[muted]Run with --verbose for the full traceback.[/muted]")

    sys.exit(1)


# TESTING


_COMPACT_THRESHOLD = 20
_RECENT_COUNT = 10

_TEST_STATUS_STYLES = {
    "passed": ("Passed", "green"),
    "failed": ("Failed", "red"),
    "error": ("Error", "red"),
    "errored": ("Error", "red"),
    "timed_out": ("Timed Out", "red"),
}

_PENDING_STATUSES = {"pending", "running", "in_progress"}
_FAILURE_STATUSES = {"failed", "error", "errored", "timed_out"}
_ERROR_STATUSES = {"error", "errored", "timed_out"}


def test_run_passed(result: dict) -> bool:
    """Whether a test run finished with no failed or errored tests."""
    return (
        result.get("status", "pending") not in _PENDING_STATUSES
        and not result.get("failedCount")
        and not result.get("errorCount")
    )


def _build_test_table(
    test_results: list[dict],
    test_names: dict[str, str],
    finished: bool = False,
) -> Table:
    """Build a Rich table for test run results (full mode, ≤ 20 tests)."""
    table = Table(show_header=False, show_edge=False, pad_edge=False)
    table.add_column("test", no_wrap=True)
    table.add_column("status", no_wrap=True)
    for entry in test_results:
        case_id = entry.get("testCaseId", "")
        name = test_names.get(case_id, case_id)
        status = entry.get("status", "pending")
        if finished and status in _PENDING_STATUSES:
            status = "error"
        label, style = _TEST_STATUS_STYLES.get(status, ("Pending", "yellow"))
        if status in _PENDING_STATUSES:
            status_cell = Spinner(
                "dots",
                text=f"[{style}]{label}[/{style}]",
                style=style,
            )
        else:
            status_cell = Text(f"{label}", style=style)
        table.add_row(name, status_cell)
    return table


def _build_compact_display(
    completed: list[dict],
    total: int,
    test_names: dict[str, str],
) -> Group:
    """Build the compact rolling display (> 20 tests)."""
    done = len(completed)
    passed = sum(1 for e in completed if e.get("status") not in _FAILURE_STATUSES)
    failed = sum(1 for e in completed if e.get("status") in _FAILURE_STATUSES)
    pending = total - done
    header = Spinner(
        "dots",
        text=(
            "Running tests: "
            f"Passed: [green]{passed}[/green]  "
            f"Failed: [red]{failed}[/red]  "
            f"Pending: [yellow]{pending}[/yellow]"
        ),
        style="info",
    )
    recent = completed[-_RECENT_COUNT:]
    lines: list[Text] = []
    if len(completed) > _RECENT_COUNT:
        lines.append(Text("  ...", style="dim"))
    for entry in recent:
        case_id = entry.get("testCaseId", "")
        name = test_names.get(case_id, case_id)
        status = entry.get("status", "")
        if status in _FAILURE_STATUSES:
            lines.append(Text(f"  ✗ {name}", style="red"))
        else:
            lines.append(Text(f"  ✓ {name}", style="green"))
    return Group(header, *lines)


def _print_test_failures(
    merged: list[dict],
    test_names: dict[str, str],
) -> None:
    """Print failed test details with assertion reasons."""
    failures = [e for e in merged if e.get("status") == "failed"]
    errors = [e for e in merged if e.get("status") in _ERROR_STATUSES]
    if not failures and not errors:
        return

    if errors:
        console.print()
        console.print("[error]Errors:[/error]")
        for entry in errors:
            case_id = entry.get("testCaseId", "")
            name = test_names.get(case_id, case_id)
            console.print(
                f"  [red]✗ {name}[/red] [muted]({case_id})[/muted]"
                f" - [muted]{entry.get('status')}[/muted]"
            )
            conv_id = entry.get("rawConversation", {}).get("id", "")
            console.print(f"    [muted]Conversation ID: {conv_id}[/muted]")

    if not failures:
        return

    console.print()
    console.print("[error]Failed:[/error]")
    for entry in failures:
        case_id = entry.get("testCaseId", "")
        name = test_names.get(case_id, case_id)
        console.print(f"  [red]✗ {name}[/red] [muted]({case_id})[/muted]")

        results = entry.get("results") or {}
        prompt_assertions = results.get("prompt_assertion_results") or []
        for assertion in prompt_assertions:
            if assertion.get("is_pass"):
                continue
            prompt = assertion.get("prompt", "")
            reason = assertion.get("reason", "")
            console.print(f"    {prompt}")
            console.print(f"    [muted]→ {reason}[/muted]")

        function_assertions = results.get("function_call_failures") or []
        for assertion in function_assertions:
            if assertion.get("is_pass"):
                continue
            function_name = assertion.get("name", "")
            failure_reason = assertion.get("failure_reason", "")
            function_error = assertion.get("error", "")
            console.print(f"    {function_name}()")
            console.print(f"    [muted]→ {failure_reason}[/muted]")
            if function_error:
                console.print(f"    [muted]→ {function_error}[/muted]")

        conv_id = entry.get("rawConversation", {}).get("id", "")
        console.print(f"    [muted]Conversation ID: {conv_id}[/muted]")

        console.print()


def print_test_run_list(result: dict) -> None:
    """Print a table of test runs.

    Args:
        result: API response dict with a 'testRuns' key.
    """
    runs = result.get("testRuns") or []
    if not runs:
        warning("No test runs found.")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Run ID", style="bold yellow", no_wrap=True)
    table.add_column("Started", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Total", no_wrap=True, justify="right")
    table.add_column("Passed", no_wrap=True, justify="right")
    table.add_column("Failed", no_wrap=True, justify="right")
    table.add_column("Errors", no_wrap=True, justify="right")
    table.add_column("Run", no_wrap=True)

    for run in runs:
        status = run.get("status", "unknown")
        passed = run.get("passedCount", 0)
        failed = run.get("failedCount", 0)
        errors = run.get("errorCount", 0)

        if status == "completed" and failed == 0 and errors == 0:
            status_display = "[green]completed[/green]"
        elif status == "completed":
            status_display = "[yellow]completed[/yellow]"
        elif status in _PENDING_STATUSES:
            status_display = f"[cyan]{status}[/cyan]"
        else:
            status_display = status

        started = run.get("startedAt") or "—"
        if started != "—":
            started = _format_iso_timestamp(started)

        table.add_row(
            run.get("id", "—"),
            started,
            status_display,
            str(run.get("testCaseCount", "—")),
            f"[green]{passed}[/green]",
            f"[red]{failed}[/red]" if failed else str(failed),
            f"[red]{errors}[/red]" if errors else str(errors),
            run.get("startedBy") or "—",
        )

    console.print(table)


def print_test_run_summary(result: dict) -> None:
    """Print a summary of a test run."""
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("key", style="label", no_wrap=True)
    table.add_column("value")
    table.add_row("Run ID", result.get("id", "—"))
    table.add_row("Status", result.get("status", "—"))
    table.add_row("Tests", str(result.get("testCaseCount", "—")))
    table.add_row(
        "Results",
        f"[green]{result.get('passedCount', 0)} passed[/green], "
        f"[red]{result.get('failedCount', 0)} failed[/red], "
        f"[red]{result.get('errorCount', 0)} errors[/red]",
    )
    table.add_row("Started", result.get("startedAt", "—"))
    table.add_row("Started By", result.get("startedBy", "—"))
    console.print(table)

    test_history = result.get("testHistory") or []
    if not test_history:
        return

    console.print()
    results_table = Table(
        show_header=True,
        header_style="bold",
        box=None,
        padding=(0, 1),
    )
    results_table.add_column("Test", no_wrap=True)
    results_table.add_column("Status", no_wrap=True)
    results_table.add_column("Test Case ID", style="muted", no_wrap=True)
    for entry in test_history:
        case_id = entry.get("testCaseId", "")
        snapshot = entry.get("testCaseSnapshot") or {}
        name = snapshot.get("name", case_id)
        status = entry.get("status", "unknown")
        _, style = _TEST_STATUS_STYLES.get(status, ("", "yellow"))
        results_table.add_row(name, Text(status, style=style), case_id)
    console.print(results_table)


def print_test_detail(entry: dict) -> None:
    """Print detailed results for a single test."""
    snapshot = entry.get("testCaseSnapshot") or {}
    name = snapshot.get("name", entry.get("testCaseId", "—"))
    status = entry.get("status", "unknown")
    _, style = _TEST_STATUS_STYLES.get(status, ("", "yellow"))

    console.print(f"[bold]{name}[/bold] [{style}]{status}[/{style}]")
    console.print()

    results = entry.get("results") or {}

    prompt_assertions = results.get("prompt_assertion_results") or []
    if prompt_assertions:
        console.print("[label]Assertions:[/label]")
        for a in prompt_assertions:
            passed = a.get("is_pass", False)
            mark = "[green]✓[/green]" if passed else "[red]✗[/red]"
            console.print(f"  {mark} {a.get('prompt', '')}")
            reason = a.get("reason", "")
            if reason:
                console.print(f"    [muted]→ {reason}[/muted]")
        console.print()

    fn_failures = results.get("function_call_failures") or []
    if fn_failures:
        console.print("[label]Function Call Failures:[/label]")
        for f in fn_failures:
            console.print(f"  [red]✗ {f.get('name', '')}()[/red]")
            if f.get("failure_reason"):
                console.print(f"    [muted]→ {f['failure_reason']}[/muted]")
            if f.get("error"):
                console.print(f"    [muted]→ {f['error']}[/muted]")
        console.print()

    raw_conv = entry.get("rawConversation") or {}
    turns = raw_conv.get("turns") or []
    if turns:
        console.print("[label]Conversation:[/label]")
        for turn in turns:
            user_input = turn.get("user_input", "")
            agent_response = turn.get("agent_response", "")
            if user_input:
                console.print(f"  [cyan]User:[/cyan] {user_input}")
            if agent_response:
                console.print(f"  [yellow]Agent:[/yellow] {agent_response}")
            fns = turn.get("function_calls") or []
            for fn in fns:
                fn_name = fn.get("name", "")
                fn_args = fn.get("arguments") or {}
                args_str = ", ".join(f"{k}={v}" for k, v in fn_args.items() if v)
                console.print(f"  [muted]→ {fn_name}({args_str})[/muted]")
            console.print()


def poll_test_run_live(
    get_test_run: Callable[[str], dict],
    test_run_id: str,
    matched_tests: list,
    poll_interval: int = 5,
    max_consecutive_errors: int = 5,
) -> dict:
    """Poll a test run with a live-updating display.

    Transient errors from `get_test_run` (e.g. a 500 while the run is still
    in progress on the platform) are tolerated up to `max_consecutive_errors`
    in a row before giving up, since the run itself keeps going server-side
    even if a status poll fails.

    Args:
        get_test_run: Callable that takes a test run ID and returns the run dict.
        test_run_id: The test run ID to poll.
        matched_tests: List of TestCase objects (must have resource_id and name).
        poll_interval: Seconds between polls.
        max_consecutive_errors: Consecutive failed polls tolerated before giving up.

    Returns:
        dict: The final test run response, or {} if polling was abandoned
        without ever receiving a successful response.
    """
    import time

    from poly.handlers.platform_api import PlatformAPIError

    total = len(matched_tests)
    test_names = {t.resource_id: t.name for t in matched_tests}
    pending_results = [{"testCaseId": t.resource_id, "status": "pending"} for t in matched_tests]
    compact = total > _COMPACT_THRESHOLD

    seen_done: set[str] = set()
    completed_ordered: list[dict] = []

    merged = pending_results
    result: dict = {}
    consecutive_errors = 0
    initial = (
        _build_compact_display([], total, test_names)
        if compact
        else _build_test_table(merged, test_names)
    )
    with Live(initial, console=console, refresh_per_second=10) as live:
        while True:
            time.sleep(poll_interval)

            try:
                result = get_test_run(test_run_id)
            except PlatformAPIError as exc:
                consecutive_errors += 1
                logger.warning(
                    f"Poll {consecutive_errors}/{max_consecutive_errors} for test run "
                    f"{test_run_id} failed: {exc}"
                )
                if consecutive_errors >= max_consecutive_errors:
                    warning(
                        f"Lost contact with the platform while polling test run "
                        f"{test_run_id} ({consecutive_errors} consecutive failures). "
                        f"The run may still be in progress — check its status with "
                        f"[bold]poly test show {test_run_id}[/bold]."
                    )
                    return result
                continue

            consecutive_errors = 0
            test_results = result.get("testHistory", [])

            actual_by_id = {r.get("testCaseId"): r for r in test_results}
            merged = [actual_by_id.get(p.get("testCaseId"), p) for p in pending_results]

            for entry in merged:
                cid = entry.get("testCaseId", "")
                st = entry.get("status", "pending")
                if st not in _PENDING_STATUSES and cid not in seen_done:
                    seen_done.add(cid)
                    completed_ordered.append(entry)

            if compact:
                live.update(_build_compact_display(completed_ordered, total, test_names))
            else:
                live.update(_build_test_table(merged, test_names))

            status = result.get("status", "")
            if status not in _PENDING_STATUSES:
                for entry in merged:
                    if entry.get("status") in _PENDING_STATUSES:
                        entry["status"] = "error"
                if compact:
                    for entry in merged:
                        cid = entry.get("testCaseId", "")
                        if cid not in seen_done:
                            seen_done.add(cid)
                            completed_ordered.append(entry)
                    live.update(_build_compact_display(completed_ordered, total, test_names))
                else:
                    live.update(_build_test_table(merged, test_names, finished=True))
                break

    _print_test_failures(merged, test_names)

    passed = result.get("passedCount", 0)
    failed = result.get("failedCount", 0)
    error_count = result.get("errorCount", 0)
    total_count = result.get("testCaseCount", total)

    if failed or error_count:
        error(
            f"Test run {result.get('status', 'unknown')}: "
            f"{passed}/{total_count} passed, "
            f"{failed} failed, {error_count} errors"
        )
    else:
        success(f"Test run {result.get('status', 'unknown')}: {passed}/{total_count} passed")

    return result


def print_available_metrics(metrics: list[dict[str, Any]]) -> None:
    """Print the metrics a project can query, built-in metrics included.

    Args:
        metrics: Metric dicts from the Data API catalog: name, type,
            description, and ``values`` (expected values for string metrics).
    """
    if not metrics:
        plain("No metrics available for this project.")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Name", style="bold yellow", no_wrap=True)
    table.add_column("Type", no_wrap=True)
    table.add_column("Values", max_width=30)
    table.add_column("Description", max_width=60)

    for m in sorted(metrics, key=lambda m: str(m.get("name", "")).lower()):
        values = m.get("values") or []
        table.add_row(
            str(m.get("name", "—")),
            str(m.get("type", "—")),
            ", ".join(str(v) for v in values) if values else "—",
            m.get("description") or "",
        )

    console.print(table)
    console.print(f"\n{len(metrics)} metrics. Query one with: poly metrics query <name>")


def _format_bucket(value: str, interval: str | None, timezone: str | None) -> str:
    """Label a time bucket in the timezone the query bucketed in.

    Buckets are UTC unless the query gave a timezone, which the Data API
    applies to hourly and daily buckets only. The label stays in that
    timezone, not the machine's, so a day's bucket reads as that day wherever
    it is printed. Daily, weekly and monthly buckets show the date alone.
    Hourly buckets name the zone too, which tells apart the two 01:00 hours
    on the day the clocks go back.
    """
    try:
        start = datetime.fromisoformat(value)
    except ValueError:
        return value
    if start.tzinfo is not None:
        local = timezone and interval in ("hourly", "daily")
        start = start.astimezone(ZoneInfo(timezone) if local else UTC)
    return start.strftime("%Y-%m-%d %H:%M %Z" if interval == "hourly" else "%Y-%m-%d")


def _format_aggregate_cell(
    column: str, value: Any, interval: str | None = None, timezone: str | None = None
) -> str:
    """Format one cell of an aggregate result for the terminal."""
    if value is None:
        return "—"
    if column == "bucket" and isinstance(value, str):
        return _format_bucket(value, interval, timezone)
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    return str(value)


def print_aggregate(
    result: dict[str, Any],
    headline: str | None = None,
    note: str | None = None,
    interval: str | None = None,
    timezone: str | None = None,
) -> None:
    """Print a tabular aggregate result from the Data API.

    Args:
        result: ``{"columns": [...], "rows": [[...]], "limit", "offset"}``.
        headline: Optional one-line summary printed above the table.
        note: Optional remark about the query, printed dimmed above the table.
        interval: The query's time bucket, which decides how buckets are labelled.
        timezone: The query's timezone, which the bucket labels stay in.
    """
    columns = result.get("columns") or []
    rows = result.get("rows") or []

    if headline:
        console.print(f"[bold]{headline}[/bold]")
    if note:
        console.print(f"[dim]{note}[/dim]")
    if headline or note:
        console.print()

    if not rows:
        plain("No data in this window.")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    for column in columns:
        justify = "right" if column in DATA_AGGS else "left"
        table.add_column(column, justify=justify, no_wrap=True)

    for row in rows:
        table.add_row(
            *[_format_aggregate_cell(c, v, interval, timezone) for c, v in zip(columns, row)]
        )

    console.print(table)
    limit = result.get("limit")
    if limit is not None and len(rows) >= limit:
        next_offset = result.get("offset", 0) + limit
        console.print(
            f"\nShowing {len(rows)} rows (limit {limit}). "
            f"Use --offset {next_offset} for the next page."
        )


# ── Data API: conversation search and transcripts ───────────────────


def _format_metric_value(value: Any) -> str:
    """Format one metric value from a conversation search row."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) if value else "—"
    return str(value)


def print_conversation_search(
    result: dict[str, Any],
    fields: list[str],
    url_builder: Callable[[str], str] | None = None,
) -> None:
    """Print conversation search results with one column per requested metric field.

    Args:
        result: ``{"conversations": [...], "total", "limit", "offset"}`` from the
            Data API. Each conversation carries ``conversation_id``,
            ``started_at``, ``duration_seconds`` and a ``metrics`` map.
        fields: Metric fields that were requested; each becomes a column.
            ``duration`` is skipped because the Duration column already shows it.
        url_builder: Optional callable(conversation_id) -> Studio URL.
    """
    conversations = result.get("conversations") or []
    metric_columns = [f for f in fields if f.lower() != "duration"]

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Conversation ID", style="bold yellow", no_wrap=True)
    table.add_column("Started", no_wrap=True)
    table.add_column("Duration", no_wrap=True, justify="right")
    for column in metric_columns:
        table.add_column(column, overflow="fold", max_width=48)

    missing: set[str] = set()
    for c in conversations:
        cid = c.get("conversation_id", "—")
        if url_builder and cid != "—":
            cid_display = f"[link={url_builder(cid)}]{cid}[/link]"
        else:
            cid_display = cid
        started = c.get("started_at")
        metrics = c.get("metrics") or {}
        lookup = {str(k).lower(): v for k, v in metrics.items()}
        row = [
            cid_display,
            _format_iso_timestamp(started) if started else "—",
            _format_duration(c.get("duration_seconds")),
        ]
        for column in metric_columns:
            key = column.lower()
            if key not in lookup:
                missing.add(column)
            row.append(_format_metric_value(lookup.get(key)))
        table.add_row(*row)

    console.print(table)

    total = result.get("total")
    shown = len(conversations)
    offset = result.get("offset", 0) or 0
    if total is not None and total > offset + shown:
        console.print(
            f"\nShowing {offset + 1}-{offset + shown} of {total:,}. "
            f"Use --offset {offset + shown} for the next page."
        )
    pii_fields = {
        "call_summary",
        "call_summary_heading",
        "email_subject",
        "poly_score_agent_quality_summary",
        "poly_score_task_success_summary",
        "poly_score_v2_agent_quality_summary",
        "poly_score_v2_task_success_summary",
    }
    missing_pii = sorted(f for f in missing if f.lower() in pii_fields)
    if missing_pii:
        warning(
            f"{', '.join(missing_pii)} not returned: these are PII fields, so the API key "
            "needs PII read permission on the project to see them."
        )


def _turn_text(turn: dict[str, Any], side: str, english: bool) -> str | None:
    """Pick the original or English text for one side of a turn."""
    key = "user_input" if side == "user" else "agent_response"
    if english:
        translated = turn.get(f"english_{key}")
        if translated:
            return translated
    return turn.get(key) or None


def _turn_time(turn: dict[str, Any], side: str) -> str:
    """Format the timestamp for one side of a turn as HH:MM:SS, or blank."""
    key = "user_input_datetime" if side == "user" else "agent_response_datetime"
    ts = turn.get(key)
    if not ts:
        return "        "
    try:
        return datetime.fromisoformat(str(ts)).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return "        "


def _print_turn(
    turn: dict[str, Any],
    *,
    english: bool,
    highlight: str | None = None,
    dim: bool = False,
    indent: str = "  ",
) -> None:
    """Print one transcript turn as user and agent lines with timestamps."""
    for side, label, colour in (("user", "user: ", "green"), ("agent", "agent:", "cyan")):
        text_value = _turn_text(turn, side, english)
        if text_value is None:
            continue
        line = Text(f"{indent}{_turn_time(turn, side)} ")
        line.append(label, style="dim" if dim else colour)
        line.append(" ")
        body = Text(text_value, style="dim" if dim else "")
        if highlight:
            body.highlight_words([highlight], style="bold yellow", case_sensitive=False)
        line.append_text(body)
        console.print(line)


def print_transcript_matches(
    result: dict[str, Any],
    query: str,
    *,
    english: bool = False,
    url_builder: Callable[[str], str] | None = None,
) -> None:
    """Print transcript search results: each conversation, its matched turns and context.

    Args:
        result: ``{"results": [...], "total", "limit", "offset"}`` from the Data API.
        query: The search phrase, highlighted where it appears.
        english: Prefer the English translation of each turn when available.
        url_builder: Optional callable(conversation_id) -> Studio URL.
    """
    results = result.get("results") or []
    for i, conv in enumerate(results):
        cid = conv.get("conversation_id", "—")
        matched = conv.get("matched_turns") or []
        first_ts = next(
            (t.get("user_input_datetime") or t.get("agent_response_datetime") for t in matched),
            None,
        )
        when = f"  {_format_iso_timestamp(str(first_ts))}" if first_ts else ""
        cid_display = f"[link={url_builder(cid)}]{cid}[/link]" if url_builder else cid
        if i:
            console.print()
        console.print(
            f"[bold yellow]{cid_display}[/bold yellow]{when}  "
            f"[dim]{len(matched)} match{'es' if len(matched) != 1 else ''}[/dim]"
        )
        for j, turn in enumerate(matched):
            context = turn.get("context") or {}
            if j:
                console.print("  [dim]…[/dim]")
            for before in context.get("before") or []:
                _print_turn(before, english=english, dim=True)
            _print_turn(turn, english=english, highlight=query)
            for after in context.get("after") or []:
                _print_turn(after, english=english, dim=True)

    total = result.get("total")
    shown = len(results)
    offset = result.get("offset", 0) or 0
    if total is not None and total > offset + shown:
        console.print(
            f"\nShowing {offset + 1}-{offset + shown} of {total:,} conversations. "
            f"Use --offset {offset + shown} for the next page."
        )


def print_transcript(
    transcript: dict[str, Any],
    *,
    english: bool = False,
    studio_url: str | None = None,
) -> None:
    """Print a full conversation transcript, one timestamped line per side of each turn.

    Args:
        transcript: ``{"conversation_id", "project_id", "turns": [...], "total_turns"}``.
        english: Prefer the English translation of each turn when available.
        studio_url: Optional Agent Studio URL for the conversation.
    """
    cid = transcript.get("conversation_id", "—")
    cid_display = f"[link={studio_url}]{cid}[/link]" if studio_url else cid
    turns = transcript.get("turns") or []
    total = transcript.get("total_turns", len(turns))
    console.print(
        f"[bold]Conversation[/bold] [yellow]{cid_display}[/yellow]  [dim]{total} turns[/dim]"
    )
    console.print()
    if not turns:
        plain("No turns recorded for this conversation.")
        return
    for turn in turns:
        _print_turn(turn, english=english)
    console.print()


# ── Model library ─────────────────────────────────────────────────────


def _flag(value: Any) -> str:
    return "[success]✓[/success]" if value else "[muted]✗[/muted]"


def _voice_tag(voice: "TTSVoice") -> str:
    """The label beside a voice's name: PolyAI's own, or imported into the account."""
    if voice.poly_ai_voice:
        return _poly_tag(True)
    if voice.is_imported:
        return "[muted]Imported[/muted]"
    return ""


def _poly_tag(is_poly: bool) -> str:
    return "[magenta]PolyAI[/magenta]" if is_poly else ""


def print_llm_models(
    llm_models: list[dict[str, Any]], is_poly: Callable[[dict[str, Any]], bool]
) -> None:
    """Print a table of the language models available in the region.

    Args:
        llm_models: List of language model dicts from the API.
        is_poly: Whether a model is PolyAI's own, which tags its row.
    """
    if not llm_models:
        plain("No language models available.")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Name", style="bold yellow", no_wrap=True)
    table.add_column("", no_wrap=True)
    table.add_column("Model ID", style="muted", no_wrap=True)
    table.add_column("Provider model ID", style="muted", no_wrap=True)
    table.add_column("Speech-native", justify="center")
    table.add_column("Web chat", justify="center")

    for m in llm_models:
        table.add_row(
            m.get("name") or "—",
            _poly_tag(is_poly(m)),
            m.get("id") or "—",
            m.get("providerModelId") or "—",
            _flag(m.get("endToEnd")),
            _flag(m.get("supportsWebchat")),
        )

    console.print(table)
    console.print(f"\n{len(llm_models)} language models")


def print_asr_models(
    asr_models: list[dict[str, Any]], is_poly: Callable[[dict[str, Any]], bool]
) -> None:
    """Print a table of the ASR models available in the region.

    Args:
        asr_models: List of ASR model dicts from the API.
        is_poly: Whether a model is PolyAI's own, which tags its row.
    """
    if not asr_models:
        plain("No ASR models available.")
        return

    table = Table(box=None, show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Name", style="bold yellow", no_wrap=True)
    table.add_column("", no_wrap=True)
    table.add_column("Provider", style="cyan", no_wrap=True)
    table.add_column("Model", no_wrap=True)

    for m in asr_models:
        table.add_row(
            m.get("name") or "—",
            _poly_tag(is_poly(m)),
            m.get("provider") or "—",
            m.get("model") or "—",
        )

    console.print(table)
    console.print(f"\n{len(asr_models)} ASR models")


_TTS_PROVIDER_NAMES = {
    "CARTESIA": "Cartesia",
    "ELEVEN_LABS": "ElevenLabs",
    "GOOGLE_GEMINI": "Gemini",
    "HUME": "Hume",
}


def _tts_provider_name(provider: str | None) -> str:
    if not provider:
        return "—"
    return _TTS_PROVIDER_NAMES.get(provider, provider.replace("_", " ").title())


def _voice_language(voice: dict[str, Any]) -> str:
    metadata = voice.get("metadata") or {}
    return metadata.get("accent") or metadata.get("language_code") or "—"


def print_tts_voices(tts_voices: "list[TTSVoice]") -> None:
    """Print a table of the TTS voices the project can use, in the order given.

    A voice is picked by its name, provider and language. When those three are shared by
    more than one voice, its vendor voice ID is shown too, since that's what tells them
    apart. Tags leave out the ones Agent Studio hides.

    Args:
        tts_voices: The voices, as the library holds them.
    """
    if not tts_voices:
        plain("No voices available.")
        return

    def language(voice: "TTSVoice") -> str:
        return _voice_language({"metadata": voice.metadata})

    def identity(voice: "TTSVoice") -> tuple:
        return ((voice.name or "").lower(), voice.provider, language(voice).lower())

    identity_counts: dict[tuple, int] = {}
    for voice in tts_voices:
        identity_counts[identity(voice)] = identity_counts.get(identity(voice), 0) + 1
    shows_vendor_id = any(count > 1 for count in identity_counts.values())

    def widest(values: list[str], header: str) -> int:
        return max([len(header), *(len(value) for value in values)])

    names = [voice.name or "—" for voice in tts_voices]
    providers = [_tts_provider_name(voice.provider) for voice in tts_voices]
    voice_ids = [voice.voice_id or "—" for voice in tts_voices]

    tag_width = max(
        (
            len(label)
            for voice in tts_voices
            if (label := Text.from_markup(_voice_tag(voice)).plain)
        ),
        default=0,
    )
    fixed_columns = [
        ("Name", "bold yellow", widest(names, "Name")),
        ("", None, tag_width),
        ("Language", None, 8),
        ("Gender", None, 6),
        ("Provider", "cyan", widest(providers, "Provider")),
        ("Voice ID", "muted", widest(voice_ids, "Voice ID")),
    ]
    if shows_vendor_id:
        fixed_columns.append(("Vendor voice ID", "muted", 20))

    # The columns that identify a voice keep their full width; tags get what's left, and are
    # left out when that's too little to read. The header is underlined to match how less
    # draws it once it's pinned at the top of the pager.
    table = Table(box=None, show_header=True, header_style="bold underline", padding=(0, 1))
    for header, style, width in fixed_columns:
        table.add_column(
            header,
            style=style,
            no_wrap=header != "Vendor voice ID",
            overflow="fold",
            min_width=width,
            max_width=width,
        )
    tags_width = console.width - sum(width + 2 for _, _, width in fixed_columns) - 2
    shows_tags = tags_width >= 10
    if shows_tags:
        table.add_column(
            "Tags", style="muted", no_wrap=True, overflow="ellipsis", max_width=tags_width
        )

    for voice in tts_voices:
        metadata = voice.metadata or {}
        row = [
            voice.name or "—",
            _voice_tag(voice),
            language(voice),
            (metadata.get("gender") or "—").capitalize(),
            _tts_provider_name(voice.provider),
            voice.voice_id or "—",
        ]
        if shows_vendor_id:
            shared = identity_counts[identity(voice)] > 1
            row.append(voice.provider_voice_id or "—" if shared else "")
        if shows_tags:
            row.append(", ".join(voice.display_tags))
        table.add_row(*row)

    console.print(table)
    console.print(f"\n{len(tts_voices)} voices")
    if shows_vendor_id:
        console.print(
            "[muted]A vendor voice ID is shown where voices share a name, provider and "
            "language.[/muted]"
        )


def _humanise(value: str) -> str:
    """Turn an API value such as ``informative_educational`` into ``Informative educational``."""
    return value.replace("_", " ").capitalize()


def print_tts_voice(voice: "TTSVoice") -> None:
    """Print one TTS voice's details in a panel.

    Shows what identifies the voice (its ID, provider, vendor voice ID, owner and language), its tags,
    the recording to listen to, and the default settings the library gives it. A project's own
    tuning overrides those settings field by field.

    Args:
        voice: The voice, as the library holds it.
    """
    metadata = voice.metadata or {}

    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("Key", style="label", no_wrap=True)
    table.add_column("Value", overflow="fold")

    table.add_row("Voice ID", voice.voice_id or "—")
    table.add_row("Provider", _tts_provider_name(voice.provider))
    table.add_row("Vendor voice ID", voice.provider_voice_id or "—")
    table.add_row("Owner", "account" if voice.is_imported else "global")

    language = _voice_language({"metadata": metadata})
    language_name = metadata.get("language")
    if language_name and language_name != language:
        language = f"{language} ({language_name})"
    table.add_row("Language", language)
    table.add_row("Gender", (metadata.get("gender") or "—").capitalize())

    if voice.display_tags:
        table.add_row("Tags", ", ".join(voice.display_tags))
    if metadata.get("suggested_use"):
        table.add_row("Suggested use", _humanise(metadata["suggested_use"]))
    if metadata.get("live_projects") is not None:
        table.add_row("Live projects", str(metadata["live_projects"]))

    samples = metadata.get("sample_voice") or []
    table.add_row("Sample", samples[0] if samples else "[muted]No recording[/muted]")

    if metadata.get("archived"):
        archived = "[warning]Yes[/warning]"
        details = [
            _format_iso_timestamp(metadata["archived_at"]) if metadata.get("archived_at") else "",
            f"by {metadata['archived_by']}" if metadata.get("archived_by") else "",
        ]
        details_text = " ".join(detail for detail in details if detail)
        if details_text:
            archived += f", {details_text}"
        if metadata.get("archive_reason"):
            archived += f": {metadata['archive_reason']}"
        table.add_row("Archived", archived)

    body: list[Any] = [table]
    if voice.config:
        settings = Table(show_header=False, box=None, padding=(0, 1))
        settings.add_column("Setting", style="muted", no_wrap=True)
        settings.add_column("Value")
        for key in sorted(voice.config):
            settings.add_row(key, str(voice.config[key]))
        body += [Text(""), Text(" Default settings", style="label"), settings]

    title = f"[bold]{voice.name or voice.voice_id}[/bold]"
    if _voice_tag(voice):
        title += f" {_voice_tag(voice)}"
    console.print(Panel(Group(*body), title=title, title_align="left", border_style="cyan"))
