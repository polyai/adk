"""Agent Development Kit (ADK) CLI for managing Dialog Studio projects.

Copyright PolyAI Limited
"""

import importlib
import logging
import os
import sys
import time
import traceback
from argparse import ArgumentParser
from collections.abc import Iterable
from typing import NamedTuple

import argcomplete

from poly.cli_commands.base import (
    BUILDER_API_GROUP,
    COMMAND_GROUP_ORDER,
    GETTING_STARTED_GROUP,
    OTHER_GROUP,
    PROJECT_SYNC_GROUP,
    BaseCommand,
    GroupedHelpFormatter,
    Parents,
    add_grouped_subparsers,
    group_subcommands,
)
from poly.version import __version__

logger = logging.getLogger(__name__)


class CommandEntry(NamedTuple):
    """A top-level command, described without importing its module."""

    command: str
    module: str
    class_name: str
    group: str
    help: str

    def load(self) -> type[BaseCommand]:
        """Import the command's module and return its class."""
        module = importlib.import_module(f"poly.cli_commands.{self.module}")
        return getattr(module, self.class_name)


# Every top-level command, in the order ``poly --help`` lists them. Only the invoked
# command's module is imported; the others get a placeholder subparser with the same
# name and help line, so ``poly --help`` and ``poly --version`` import no command.
# ``group`` and ``help`` must match the command class (checked in cli_test.py).
COMMAND_REGISTRY = [
    CommandEntry(
        "init",
        "project",
        "InitCommand",
        GETTING_STARTED_GROUP,
        "Initialize a new Dialog Studio project.",
    ),
    CommandEntry(
        "setup",
        "setup",
        "SetupCommand",
        GETTING_STARTED_GROUP,
        "Set up the ADK: auth, shell completion, AI skills, and a project",
    ),
    CommandEntry(
        "login",
        "auth",
        "LoginCommand",
        GETTING_STARTED_GROUP,
        "Log in to an existing Dialog Studio account",
    ),
    CommandEntry(
        "apikey",
        "apikey",
        "ApiKeyCommand",
        GETTING_STARTED_GROUP,
        "Create an account API key and export POLY_API_KEY for the PolyAI APIs.",
    ),
    CommandEntry(
        "studio",
        "project",
        "StudioCommand",
        GETTING_STARTED_GROUP,
        "Open the current project in Dialog Studio (web).",
    ),
    CommandEntry(
        "project",
        "project",
        "ProjectCommand",
        GETTING_STARTED_GROUP,
        "Manage Dialog Studio projects.",
    ),
    CommandEntry(
        "template",
        "template",
        "TemplateCommand",
        OTHER_GROUP,
        "Browse and load example project templates.",
    ),
    CommandEntry(
        "fetch",
        "sync",
        "FetchCommand",
        OTHER_GROUP,
        "Fetch the latest project state from Dialog Studio without modifying local files.",
    ),
    CommandEntry(
        "pull",
        "sync",
        "PullCommand",
        PROJECT_SYNC_GROUP,
        "Pull the latest project configuration from Dialog Studio.",
    ),
    CommandEntry(
        "push",
        "sync",
        "PushCommand",
        PROJECT_SYNC_GROUP,
        "Push the project configuration to Dialog Studio.",
    ),
    CommandEntry(
        "status",
        "sync",
        "StatusCommand",
        PROJECT_SYNC_GROUP,
        "Check the changed files of the project.",
    ),
    CommandEntry(
        "revert",
        "sync",
        "RevertCommand",
        PROJECT_SYNC_GROUP,
        "Revert changes in the project.",
    ),
    CommandEntry(
        "format",
        "sync",
        "FormatCommand",
        PROJECT_SYNC_GROUP,
        "Run ruff and YAML/JSON formatting on the project (optional ty with --ty).",
    ),
    CommandEntry(
        "validate",
        "sync",
        "ValidateCommand",
        PROJECT_SYNC_GROUP,
        "Validate the project configuration locally.",
    ),
    CommandEntry(
        "diff",
        "sync",
        "DiffCommand",
        PROJECT_SYNC_GROUP,
        "Show the changes made to the project.",
    ),
    CommandEntry(
        "review",
        "review",
        "ReviewCommand",
        PROJECT_SYNC_GROUP,
        "Create a GitHub Gist of Dialog Studio project changes to share changes.",
    ),
    CommandEntry(
        "branch",
        "branch",
        "BranchCommand",
        PROJECT_SYNC_GROUP,
        "Manage branches in the Dialog Studio project.",
    ),
    CommandEntry(
        "deployments",
        "deployments",
        "DeploymentsCommand",
        BUILDER_API_GROUP,
        "Manage deployments for the project.",
    ),
    CommandEntry(
        "metrics",
        "metrics",
        "MetricsCommand",
        BUILDER_API_GROUP,
        "Manage custom metrics in the Dialog Studio project.",
    ),
    CommandEntry(
        "conversations",
        "conversations",
        "ConversationsCommand",
        BUILDER_API_GROUP,
        "List and inspect conversations.",
    ),
    CommandEntry(
        "transcripts",
        "transcripts",
        "TranscriptsCommand",
        BUILDER_API_GROUP,
        "Search transcripts for a phrase, or read one conversation's transcript.",
    ),
    CommandEntry(
        "audio-cache",
        "audio_cache",
        "AudioCacheCommand",
        BUILDER_API_GROUP,
        "Manage cached TTS audio via the Audio Cache API.",
    ),
    CommandEntry(
        "functions",
        "functions",
        "FunctionsCommand",
        BUILDER_API_GROUP,
        "Manage Functions via the public Functions REST API.",
    ),
    CommandEntry(
        "campaign",
        "campaign",
        "CampaignCommand",
        BUILDER_API_GROUP,
        "Validate, preview, test and run outbound campaigns.",
    ),
    CommandEntry(
        "secrets",
        "secrets",
        "SecretsCommand",
        BUILDER_API_GROUP,
        "Manage account secrets",
    ),
    CommandEntry(
        "library",
        "library",
        "LibraryCommand",
        BUILDER_API_GROUP,
        "Browse the models available in Dialog Studio.",
    ),
    CommandEntry(
        "test",
        "testing",
        "TestingCommand",
        PROJECT_SYNC_GROUP,
        "Manage and run tests for the project.",
    ),
    CommandEntry(
        "rtc",
        "rtc",
        "RTCCommand",
        PROJECT_SYNC_GROUP,
        "Manage Real-Time Configuration.",
    ),
    CommandEntry(
        "chat",
        "chat",
        "ChatCommand",
        PROJECT_SYNC_GROUP,
        "Start an interactive chat session with the agent.",
    ),
    CommandEntry(
        "call",
        "call",
        "CallCommand",
        PROJECT_SYNC_GROUP,
        "Start an interactive voice call with the agent.",
    ),
    CommandEntry(
        "docs",
        "utils",
        "DocsCommand",
        OTHER_GROUP,
        "Outputs documentation for a given topic.",
    ),
    CommandEntry(
        "telemetry",
        "telemetry",
        "TelemetryCommand",
        OTHER_GROUP,
        "Show or change whether the CLI sends usage data",
    ),
    CommandEntry(
        "completion",
        "utils",
        "CompletionCommand",
        OTHER_GROUP,
        "Generate shell completion scripts",
    ),
    CommandEntry(
        "update",
        "update",
        "UpdateCommand",
        GETTING_STARTED_GROUP,
        "Update the Poly CLI and its AI agent skills to the latest version.",
    ),
]


def invoked_command(argv: list[str]) -> str | None:
    """The top-level command named in ``argv``, or None if there isn't one.

    The root parser's only options are ``--help`` and ``--version``, neither of which
    takes a value, so the first argument that isn't an option is the command.
    """
    names = {entry.command for entry in COMMAND_REGISTRY}
    first = next((arg for arg in argv if not arg.startswith("-")), None)
    return first if first in names else None


# Commands that send no usage event: shell rc files run `poly completion` on
# every new terminal, which isn't a use of the CLI.
_UNTRACKED_COMMANDS = frozenset({"completion"})


def _command_outcome(exc: BaseException | None) -> dict:
    """The outcome properties for a command that ended with ``exc`` (None: returned)."""
    if exc is None:
        return {"outcome": "success"}
    if isinstance(exc, KeyboardInterrupt):
        return {"outcome": "interrupted"}
    if isinstance(exc, SystemExit):
        if exc.code in (None, 0):
            return {"outcome": "success"}
        code = exc.code if isinstance(exc.code, int) else 1
        return {"outcome": "error", "error_type": "SystemExit", "exit_code": code}
    # The class name only: messages can carry paths, ids or tokens.
    outcome: dict = {"outcome": "error", "error_type": type(exc).__name__}
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        outcome["http_status"] = status
    return outcome


def _run(command: type[BaseCommand], args) -> None:
    """Run a command and report its outcome as one ``cli_command_completed`` event.

    Its platform requests name it in ``X-Poly-Command``. The event is sent by a
    detached process once the command ends, so the command never waits on it.
    """
    from poly.utils.request_context import running_command

    subcommand = next(
        (v for k, v in vars(args).items() if k.endswith("_subcommand") and isinstance(v, str)),
        None,
    )
    if args.command in _UNTRACKED_COMMANDS:
        with running_command(args.command, subcommand):
            command.run(args)
        return

    from poly.handlers import usage_data

    usage_data.set_signup_ref(getattr(args, "ref", None))
    if args.command != "telemetry" and usage_data.first_run_notice_due():
        from poly.output.console import err_console

        err_console.print(usage_data.FIRST_RUN_NOTICE, style="info", highlight=False)
    start = time.monotonic()
    ended: BaseException | None = None
    try:
        with running_command(args.command, subcommand):
            command.run(args)
    except BaseException as exc:
        ended = exc
        raise
    finally:
        usage_data.track(
            getattr(args, "region", None),
            "cli_command_completed",
            command=args.command,
            subcommand=subcommand,
            duration_ms=int((time.monotonic() - start) * 1000),
            **_command_outcome(ended),
        )
        usage_data.send_in_background()


class AgentStudioCLI:
    """Agent Development Kit (ADK) CLI for managing Dialog Studio projects."""

    commands: list[type[BaseCommand]] = []

    def register_commands(self, names: Iterable[str] | None = None) -> None:
        """Load the command classes named in ``names``, or every command if it is None."""
        self.commands = [
            entry.load() for entry in COMMAND_REGISTRY if names is None or entry.command in names
        ]

    def _create_parents(self) -> Parents:
        from poly.cli_commands.shared import REGION_CHOICES, region_type

        # Shared parent parser so --verbose works after any subcommand
        verbose_parent = ArgumentParser(add_help=False)
        verbose_parent.add_argument(
            "--verbose",
            action="store_true",
            default=False,
            help="Show full error tracebacks for debugging.",
        )

        json_parent = ArgumentParser(add_help=False)
        json_parent.add_argument(
            "--json",
            action="store_true",
            help="Print a single JSON object on stdout (machine-readable).",
        )

        debug_parent = ArgumentParser(add_help=False)
        debug_parent.add_argument(
            "--debug",
            action="store_true",
            help="Display debug logs.",
        )

        path_parent = ArgumentParser(add_help=False)
        path_parent.add_argument(
            "--path",
            type=str,
            default=os.getcwd(),
            help="Base path to the project. Defaults to current working directory.",
        )

        scope_parent = ArgumentParser(add_help=False)
        scope_parent.add_argument(
            "--region",
            type=region_type,
            choices=REGION_CHOICES,
            default=None,
            help="Region, for headless use without a local project. Requires "
            "--project_id and --branch_id.",
        )
        scope_parent.add_argument(
            "--project_id",
            type=str,
            default=None,
            help="Project ID (agent ID), for headless use without a local project. "
            "Requires --region and --branch_id.",
        )
        scope_parent.add_argument(
            "--branch_id",
            type=str,
            default=None,
            help="Branch ID, for headless use without a local project. Requires "
            "--region and --project_id.",
        )

        return Parents(
            verbose=verbose_parent,
            json=json_parent,
            debug=debug_parent,
            path=path_parent,
            scope=scope_parent,
        )

    def _create_parser(self):
        parser = ArgumentParser(formatter_class=GroupedHelpFormatter)
        parser.add_argument(
            "-v",
            "--version",
            action="version",
            version=__version__,
            help="show the version and exit",
        )

        subparsers = add_grouped_subparsers(parser, dest="command", metavar="<command>")

        loaded = {command.command: command for command in self.commands}
        parents = self._create_parents() if loaded else None
        for entry in COMMAND_REGISTRY:
            if entry.command in loaded:
                loaded[entry.command].add_arguments(subparsers, parents=parents)
            else:
                subparsers.add_parser(entry.command, help=entry.help)

        # Split the (long) flat command list into titled sections for --help.
        group_subcommands(
            subparsers,
            {entry.command: entry.group for entry in COMMAND_REGISTRY},
            COMMAND_GROUP_ORDER,
        )

        return parser

    def _run_command(self, args):
        """Run the command based on parsed arguments."""
        if hasattr(args, "debug") and args.debug:
            logging.basicConfig(level=logging.DEBUG)
        else:
            logging.basicConfig(level=logging.WARNING)

        try:
            for command in self.commands:
                if args.command == command.command:
                    _run(command, args)
                    return
        except Exception as e:
            if getattr(args, "json", False) or getattr(args, "output_json_commands", False):
                from poly.output.json_output import json_print

                json_print({"success": False, "error": str(e), "traceback": traceback.format_exc()})
                sys.exit(1)
            else:
                raise

        raise ValueError(f"Unknown command: {args.command}")

    def main(self, sys_args=None):
        """Main entry point for the CLI tool."""
        argv = sys_args or sys.argv[1:]
        if "_ARGCOMPLETE" in os.environ:
            comp_line = os.environ.get("COMP_LINE", "")
            comp_point = int(os.environ.get("COMP_POINT", len(comp_line)))
            command = invoked_command(comp_line[:comp_point].split()[1:])
        else:
            command = invoked_command(argv)
        self.register_commands([command] if command else [])
        parser = self._create_parser()
        argcomplete.autocomplete(parser, always_complete_options=False)

        try:
            args = parser.parse_args(args=argv)

            from poly.cli_commands.update import display_update_message
            from poly.output.console import set_verbose

            set_verbose(getattr(args, "verbose", False))
            # 'poly update' does its own, more thorough check, so skip the passive one.
            if args.command != "update":
                display_update_message(output_json=getattr(args, "json", False))
            self._run_command(args)
        except SystemExit:
            raise
        except KeyboardInterrupt:
            from poly.output.console import plain

            plain("\nAborted.")
            sys.exit(130)
        except Exception as e:
            from poly.output.console import handle_exception

            handle_exception(e)


def main():
    """Entry point for the CLI tool."""
    AgentStudioCLI().main()
