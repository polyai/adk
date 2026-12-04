"""Agent Development Kit (ADK) CLI for managing Agent Studio projects.

Copyright PolyAI Limited
"""

import logging
import os
import sys
import time
import traceback
from argparse import ArgumentParser

import argcomplete

from poly.cli_commands.apikey import ApiKeyCommand
from poly.cli_commands.audio_cache import AudioCacheCommand
from poly.cli_commands.auth import LoginCommand
from poly.cli_commands.base import (
    COMMAND_GROUP_ORDER,
    BaseCommand,
    GroupedHelpFormatter,
    Parents,
    add_grouped_subparsers,
    group_subcommands,
)
from poly.cli_commands.branch import BranchCommand
from poly.cli_commands.call import CallCommand
from poly.cli_commands.campaign import CampaignCommand
from poly.cli_commands.chat import ChatCommand
from poly.cli_commands.conversations import ConversationsCommand
from poly.cli_commands.deployments import DeploymentsCommand
from poly.cli_commands.functions import FunctionsCommand
from poly.cli_commands.library import LibraryCommand
from poly.cli_commands.metrics import MetricsCommand
from poly.cli_commands.project import InitCommand, ProjectCommand, StudioCommand
from poly.cli_commands.review import ReviewCommand
from poly.cli_commands.rtc import RTCCommand
from poly.cli_commands.secrets import SecretsCommand
from poly.cli_commands.setup import SetupCommand
from poly.cli_commands.shared import REGION_CHOICES, get_package_version, region_type
from poly.cli_commands.sync import (
    DiffCommand,
    FetchCommand,
    FormatCommand,
    PullCommand,
    PushCommand,
    RevertCommand,
    StatusCommand,
    ValidateCommand,
)
from poly.cli_commands.template import TemplateCommand
from poly.cli_commands.testing import TestingCommand
from poly.cli_commands.transcripts import TranscriptsCommand
from poly.cli_commands.update import UpdateCommand, display_update_message
from poly.cli_commands.utils import CompletionCommand, DocsCommand
from poly.output.json_output import json_print

logger = logging.getLogger(__name__)

COMMANDS = [
    InitCommand,
    SetupCommand,
    LoginCommand,
    ApiKeyCommand,
    StudioCommand,
    ProjectCommand,
    TemplateCommand,
    FetchCommand,
    PullCommand,
    PushCommand,
    StatusCommand,
    RevertCommand,
    FormatCommand,
    ValidateCommand,
    DiffCommand,
    ReviewCommand,
    BranchCommand,
    DeploymentsCommand,
    MetricsCommand,
    ConversationsCommand,
    TranscriptsCommand,
    AudioCacheCommand,
    FunctionsCommand,
    CampaignCommand,
    SecretsCommand,
    LibraryCommand,
    TestingCommand,
    RTCCommand,
    ChatCommand,
    CallCommand,
    DocsCommand,
    CompletionCommand,
    UpdateCommand,
]


def _command_outcome(exc: BaseException | None) -> dict:
    """The outcome properties for a command that ended with `exc` (None: returned)."""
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
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        outcome["http_status"] = status
    return outcome


def _run_and_report(command: type[BaseCommand], args) -> None:
    """Run a command, then send one ``cli_command_completed`` event with its outcome."""
    from poly.handlers.posthog import command_properties, reset_command_properties, track
    from poly.utils.request_context import clear_current_command, set_current_command

    reset_command_properties()
    subcommand = next(
        (v for k, v in vars(args).items() if k.endswith("_subcommand") and isinstance(v, str)),
        None,
    )
    # Every platform request the command makes names it in X-Poly-Command.
    set_current_command(args.command, subcommand)
    start = time.monotonic()
    ended: BaseException | None = None
    try:
        command.run(args)
    except BaseException as exc:
        ended = exc
        raise
    finally:
        clear_current_command()
        properties = {
            "command": args.command,
            "duration_ms": int((time.monotonic() - start) * 1000),
            **_command_outcome(ended),
            **command_properties(),
        }
        if subcommand:
            properties["subcommand"] = subcommand
        track(getattr(args, "region", None), "cli_command_completed", **properties)


class AgentStudioCLI:
    """Agent Development Kit (ADK) CLI for managing Agent Studio projects."""

    commands: list[type[BaseCommand]] = []

    def register_commands(self):
        """Register commands to the CLI."""
        self.commands = COMMANDS

    def _create_parser(self):
        try:
            _version = get_package_version()
        except Exception:
            _version = "unknown"
        parser = ArgumentParser(formatter_class=GroupedHelpFormatter)
        parser.add_argument(
            "-v",
            "--version",
            action="version",
            version=_version,
            help="show the version and exit",
        )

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

        parents = Parents(
            verbose=verbose_parent,
            json=json_parent,
            debug=debug_parent,
            path=path_parent,
            scope=scope_parent,
        )

        subparsers = add_grouped_subparsers(parser, dest="command", metavar="<command>")

        for command in self.commands:
            command.add_arguments(subparsers, parents=parents)

        # Split the (long) flat command list into titled sections for --help.
        group_subcommands(
            subparsers,
            {command.command: command.group for command in self.commands},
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
                    _run_and_report(command, args)
                    return
        except Exception as e:
            if getattr(args, "json", False) or getattr(args, "output_json_commands", False):
                json_print({"success": False, "error": str(e), "traceback": traceback.format_exc()})
                sys.exit(1)
            else:
                raise

        raise ValueError(f"Unknown command: {args.command}")

    def main(self, sys_args=None):
        """Main entry point for the CLI tool."""
        self.register_commands()
        parser = self._create_parser()
        argcomplete.autocomplete(parser, always_complete_options=False)

        try:
            if sys_args:
                args = parser.parse_args(args=sys_args)
            else:
                args = parser.parse_args()

            from poly.output.console import set_verbose

            set_verbose(getattr(args, "verbose", False))
            # 'poly update' does its own, more thorough check, so skip the passive one.
            if args.command != UpdateCommand.command:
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
