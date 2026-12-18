"""Tests for the poly/las CLI.

Copyright PolyAI Limited
"""

import dataclasses
import importlib
import json
import os
import pkgutil
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import ArgumentParser, Namespace, _SubParsersAction
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

import argcomplete
import requests
from rich.console import Console

import poly.cli_commands
from poly.cli import COMMAND_REGISTRY, AgentStudioCLI, _command_outcome, _run, invoked_command
from poly.cli_commands import testing as testing_cli
from poly.cli_commands.audio_cache import AudioCacheCommand
from poly.cli_commands.base import (
    BUILDER_API_GROUP,
    COMMAND_GROUP_ORDER,
    OTHER_GROUP,
    BaseCommand,
    GroupedHelpFormatter,
    add_grouped_subparsers,
    group_subcommands,
)
from poly.cli_commands.branch import (
    BRANCH_INSPECT_GROUP,
    BRANCH_LIFECYCLE_GROUP,
    BRANCH_SUBCOMMAND_GROUPS,
    BranchCommand,
)
from poly.cli_commands.campaign import CampaignCommand
from poly.cli_commands.chat import ChatCommand
from poly.cli_commands.conversations import ConversationsCommand
from poly.cli_commands.deployments import DeploymentsCommand
from poly.cli_commands.functions import (
    FUNCTIONS_SUBCOMMAND_GROUP_ORDER,
    FUNCTIONS_SUBCOMMAND_GROUPS,
    FunctionsCommand,
)
from poly.cli_commands.library import LibraryCommand
from poly.cli_commands.project import InitCommand, ProjectCommand
from poly.cli_commands.shared import (
    compute_diff,
    get_available_versions,
    is_newer_version,
    parse_from_projection_json,
    require_deployment_simplification,
    require_experiments_enabled,
    resolve_project_scope,
)
from poly.cli_commands.sync import (
    DiffCommand,
    FormatCommand,
    PullCommand,
    PushCommand,
    RevertCommand,
    ValidateCommand,
)
from poly.cli_commands.update import (
    UpdateCommand,
    _record_update_check,
    _update_check_is_due,
    _update_check_suppressed,
    display_update_message,
)
from poly.cli_commands.utils import CompletionCommand
from poly.handlers import usage_data
from poly.handlers.platform_api import PlatformAPIError
from poly.handlers.posthog import TELEMETRY_OPT_OUT_ENV_VARS
from poly.handlers.protobuf.commands_pb2 import CommandBatch
from poly.library import Library
from poly.output.console import console, err_console
from poly.project import DeploymentMode
from poly.tests.project_test import TEST_DIR
from poly.tests.testing_utils import make_mock_response
from poly.utils import install_method


def _run_result(returncode: int, stdout: str = "", stderr: str = ""):
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


class FormatCommandTest(unittest.TestCase):
    """Tests for the format command (uses project.format_files and resources)."""

    CLI_COMMANDS = {
        "test_format_check_calls_project_format_files": "poly format --check --path <project>",
        "test_format_with_fix_calls_project_format_files": "poly format --path <project>",
        "test_format_with_files_passes_targets_to_project": (
            "poly format --check --path <project> functions/test_function.py config/entities.yaml"
        ),
        "test_format_check_exits_when_files_would_change": "poly format --check --path <project>",
        "test_format_check_exits_when_format_errors": "poly format --check --path <project>",
        "test_format_check_exits_when_ty_check_fails": "poly format --check --ty --path <project>",
        "test_format_with_fix_exits_when_format_errors": "poly format --path <project>",
        "test_format_fix_succeeds_and_reports_fixed_files": "poly format --path <project>",
        "test_format_identifies_issue_fixes_it_and_shows_summary": "poly format --path <project>",
    }

    def setUp(self):
        cmd = self.CLI_COMMANDS.get(self._testMethodName, "")
        print("\n" + "─" * 60 + f"\n  {self._testMethodName}\n  $ {cmd}\n" + "─" * 60)

    def tearDown(self):
        print("─" * 60 + "\n")

    @patch("poly.cli_commands.sync.load_project")
    def test_format_check_calls_project_format_files(self, mock_load):
        """format --check calls project.format_files with check_only=True."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([], [])

        FormatCommand.format(TEST_DIR, [], check_only=True)

        proj.format_files.assert_called_once()
        call_kw = proj.format_files.call_args[1]
        self.assertTrue(call_kw["check_only"])
        self.assertIsNone(call_kw["files"])

    @patch("poly.cli_commands.sync.load_project")
    def test_format_with_fix_calls_project_format_files(self, mock_load):
        """format without --check calls project.format_files with check_only=False."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([], [])

        FormatCommand.format(TEST_DIR, [], check_only=False)

        proj.format_files.assert_called_once()
        call_kw = proj.format_files.call_args[1]
        self.assertFalse(call_kw["check_only"])

    @patch("poly.cli_commands.sync.load_project")
    def test_format_with_files_passes_targets_to_project(self, mock_load):
        """format with file list passes resolved absolute paths to format_files."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([], [])

        FormatCommand.format(
            TEST_DIR,
            ["functions/test_function.py", "config/entities.yaml"],
            check_only=True,
        )

        proj.format_files.assert_called_once()
        files_arg = proj.format_files.call_args[1]["files"]
        self.assertIsNotNone(files_arg)
        self.assertEqual(len(files_arg), 2)
        self.assertIn("test_function.py", files_arg[0])
        self.assertIn("entities.yaml", files_arg[1])
        self.assertTrue(os.path.isabs(files_arg[0]))

    @patch("poly.cli_commands.sync.sys.exit")
    @patch("poly.cli_commands.sync.load_project")
    def test_format_check_exits_when_files_would_change(self, mock_load, mock_exit):
        """When check_only and format_files returns would-change paths, format exits with 1."""
        proj = mock_load.return_value
        some_path = os.path.join(TEST_DIR, "functions", "test_function.py")
        proj.format_files.return_value = ([some_path], [])

        FormatCommand.format(TEST_DIR, [], check_only=True)

        mock_exit.assert_called_once_with(1)

    @patch("poly.cli_commands.sync.sys.exit")
    @patch("poly.cli_commands.sync.load_project")
    def test_format_check_exits_when_format_errors(self, mock_load, mock_exit):
        """When format_files returns errors, format exits with 1."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([], ["path/to/file: something failed"])

        FormatCommand.format(TEST_DIR, [], check_only=True)

        mock_exit.assert_called_once_with(1)

    @patch("poly.cli_commands.sync.sys.exit")
    @patch("poly.cli_commands.sync.subprocess.run")
    @patch("poly.cli_commands.sync.load_project")
    def test_format_check_exits_when_ty_check_fails(self, mock_load, mock_run, mock_exit):
        """When ty check reports type errors, format exits with 1."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([], [])
        mock_run.return_value = MagicMock(returncode=2, stdout="", stderr="type error")

        FormatCommand.format(TEST_DIR, [], check_only=True, run_ty=True)

        mock_exit.assert_called_once_with(1)

    @patch("poly.cli_commands.sync.sys.exit")
    @patch("poly.cli_commands.sync.load_project")
    def test_format_with_fix_exits_when_format_errors(self, mock_load, mock_exit):
        """When format (fix mode) returns errors, format exits with 1."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([], ["syntax error in file"])

        FormatCommand.format(TEST_DIR, [], check_only=False)

        mock_exit.assert_called_once_with(1)

    @patch("poly.cli_commands.sync.load_project")
    def test_format_fix_succeeds_and_reports_fixed_files(self, mock_load):
        """poly format (fix mode) reports formatted paths and success."""
        proj = mock_load.return_value
        formatted_path = os.path.join(TEST_DIR, "config", "entities.yaml")
        proj.format_files.return_value = ([formatted_path], [])

        FormatCommand.format(TEST_DIR, [], check_only=False)

        proj.format_files.assert_called_once_with(files=None, check_only=False)

    @patch("poly.cli_commands.sync.load_project")
    def test_format_identifies_issue_fixes_it_and_shows_summary(self, mock_load):
        """Format (fix mode) with affected files shows summary."""
        proj = mock_load.return_value
        proj.format_files.return_value = ([os.path.join(TEST_DIR, "functions", "f.py")], [])

        FormatCommand.format(TEST_DIR, [], check_only=False)

        proj.format_files.assert_called_once_with(files=None, check_only=False)


class BranchNameCompletionTest(unittest.TestCase):
    """Tab-completion of branch names reads the saved names through the project."""

    def test_completes_from_the_project_and_leaves_out_main(self):
        project = MagicMock()
        project.branch_names_starting_with.return_value = ["my-feature"]

        with patch("poly.cli_commands.branch.read_project_config", return_value=project):
            names = BranchCommand._branch_name_completer("my", parsed_args=MagicMock(path=TEST_DIR))

        self.assertEqual(names, ["my-feature"])
        project.branch_names_starting_with.assert_called_once_with("my", exclude=("main",))


class BranchCreateFromEnvTest(unittest.TestCase):
    """Tests for branch_create with --env flag.

    Test cases for the AgentStudioCLI.branch_create method when using the --env flag.

    These tests confirm correct behavior creating a branch from a specified environment:
    - Blocks creation if there are uncommitted local changes (unless --force is used).
    - Proceeds with creation if --force is specified, bypassing local changes check.
    - Pulls resources from the specified environment and creates a branch as expected.

    Additionally handles cases such as:
    - No resources are returned from the environment.
    - Skips pulling from the environment if the environment is "sandbox" or not specified.
    - Does not skip environment pull when a supported environment (e.g., "live") is specified.
    - Does not push changes if branch creation fails.

    """

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.branch_id = "main"
        self.proj.account_id = "test_account"
        self.proj.project_id = "test_project"
        self.proj.get_diffs.return_value = {}
        self.proj.pull_project_from_env = MagicMock()
        self.proj.push_project = MagicMock(return_value=(True, "Push successful", []))
        self.proj.create_branch.return_value = "new-branch-id"
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def test_branch_create_env_blocks_on_local_changes_without_force(self):
        """branch create --env live raises ValueError if local changes exist."""
        self.proj.get_diffs.return_value = {"file.py": " diff"}

        with self.assertRaises(ValueError) as ctx:
            BranchCommand.branch_create(TEST_DIR, "my-branch", env="live", force=False)

        self.assertIn("Uncommitted changes", str(ctx.exception))
        self.proj.pull_project_from_env.assert_not_called()
        self.proj.create_branch.assert_not_called()
        self.proj.push_project.assert_not_called()

    def test_branch_create_env_creates_branch_before_pulling(self):
        """The branch must exist before env state is pulled into it.

        Regression test pinning the call order explicitly: the branch is created
        first, then env resources are pulled into it, then pushed. Checking call
        counts/args alone wouldn't catch a reorder of these two calls.
        """
        manager = MagicMock()
        manager.attach_mock(self.proj.create_branch, "create_branch")
        manager.attach_mock(self.proj.pull_project_from_env, "pull_project_from_env")

        BranchCommand.branch_create(TEST_DIR, "my-branch", env="live", force=False)

        self.assertEqual(
            [call[0] for call in manager.mock_calls],
            ["create_branch", "pull_project_from_env"],
        )

    def test_branch_create_env_force_bypasses_check(self):
        """branch create --env live --force proceeds despite local changes."""
        self.proj.get_diffs.return_value = {"file.py": "example diff"}

        BranchCommand.branch_create(TEST_DIR, "my-branch", env="live", force=True)

        self.proj.pull_project_from_env.assert_called_once()
        call_kwargs = self.proj.pull_project_from_env.call_args[1]
        self.assertEqual(call_kwargs["env"], "live")
        self.assertIs(call_kwargs["format"], False)
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=True
        )
        self.proj.push_project.assert_called_once_with(
            force=True,
            skip_validation=True,
            dry_run=False,
            format=False,
        )

    def test_branch_create_env_pulls_from_specified_env(self):
        """branch create --env pre-release pulls resources from pre-release."""
        self.proj.get_diffs.return_value = {}

        BranchCommand.branch_create(TEST_DIR, "my-branch", env="pre-release", force=False)

        self.proj.pull_project_from_env.assert_called_once()
        call_kwargs = self.proj.pull_project_from_env.call_args[1]
        self.assertEqual(call_kwargs["env"], "pre-release")
        self.assertIs(call_kwargs["format"], False)
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=False
        )
        self.proj.push_project.assert_called_once_with(
            force=True,
            skip_validation=True,
            dry_run=False,
            format=False,
        )

    def test_branch_create_env_raises_when_live_deployment_missing(self):
        """If live (or pre-release) has no active deployment, pull_project_from_env raises.

        The branch has already been created by this point (pull happens after
        creation), so the raise leaves a branch behind with no env state pushed.
        """
        self.proj.get_diffs.return_value = {}
        self.proj.pull_project_from_env.side_effect = ValueError(
            "No resources returned from environment 'live'."
        )

        with self.assertRaises(ValueError) as ctx:
            BranchCommand.branch_create(TEST_DIR, "my-branch", env="live", force=False)

        self.assertIn("No resources returned from environment 'live'", str(ctx.exception))
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=False
        )
        self.proj.pull_project_from_env.assert_called_once()
        pull_kwargs = self.proj.pull_project_from_env.call_args[1]
        self.assertEqual(pull_kwargs["env"], "live")
        self.assertIs(pull_kwargs["format"], False)
        self.proj.push_project.assert_not_called()

    def test_branch_create_env_sandbox_skips_env_pull(self):
        """branch create --env sandbox behaves like normal branch create (no env pull)."""
        BranchCommand.branch_create(TEST_DIR, "my-branch", env="sandbox", force=False)

        self.proj.pull_project_from_env.assert_not_called()
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=False
        )
        self.proj.push_project.assert_not_called()

    @patch("poly.output.console.error")
    def test_branch_create_surfaces_deployment_mode_rejection(self, mock_error):
        """A deployment-mode guard failure raised by the project is shown cleanly, not crashed.

        The "which branches may be created from where" rules live in
        AgentStudioProject.create_branch (they depend on the project's deployment
        mode); the CLI catches that ValueError and reports it via error()/exit(1)
        instead of letting it propagate as an unhandled exception.
        """
        self.proj.branch_id = "example-feature-branch"
        self.proj.create_branch.side_effect = ValueError(
            "Cannot create a new branch from a non-main branch in releases deployment mode."
        )

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_create(TEST_DIR, "my-branch", env=None, force=False)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("non-main branch", mock_error.call_args[0][0])
        self.proj.push_project.assert_not_called()

    @patch("poly.cli_commands.branch.json_print")
    def test_branch_create_json_mode_surfaces_deployment_mode_rejection(self, mock_json):
        """In --json mode, a deployment-mode guard failure is reported as JSON, not a crash."""
        self.proj.branch_id = "example-feature-branch"
        self.proj.create_branch.side_effect = ValueError(
            "Cannot create a new branch from a non-main branch in releases deployment mode."
        )

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_create(
                TEST_DIR, "my-branch", output_json=True, env=None, force=False
            )

        self.assertEqual(ctx.exception.code, 1)
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("non-main branch", payload["error"])

    @patch("poly.output.console.success")
    def test_branch_create_reports_branch_it_was_created_from(self, mock_success):
        """The success message names the branch that was current before creation."""
        self.proj.branch_id = "branch-a-id"
        self.proj.get_current_branch.return_value = "feature-a"

        BranchCommand.branch_create(TEST_DIR, "my-branch", env=None, force=False)

        # No source branch is passed: the CLI relies on the project's own branch state.
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=False
        )
        message = mock_success.call_args[0][0]
        self.assertIn("my-branch", message)
        self.assertIn("feature-a", message)

    @patch("poly.cli_commands.branch.json_print")
    def test_branch_create_json_reports_base_branch_from_before_the_switch(self, mock_json):
        """JSON output describes the base branch as it was before create_branch switched."""
        self.proj.branch_id = "branch-a-id"
        self.proj.get_current_branch.return_value = "feature-a"

        def create_and_switch(_branch_name, source_branch_name=None, force=False):
            self.proj.branch_id = "new-branch-id"
            return "new-branch-id"

        self.proj.create_branch.side_effect = create_and_switch

        BranchCommand.branch_create(TEST_DIR, "my-branch", output_json=True)

        self.assertEqual(
            mock_json.call_args[0][0],
            {
                "success": True,
                "base_branch_id": "branch-a-id",
                "base_branch_name": "feature-a",
                "new_branch_id": "new-branch-id",
                "branch_name": "my-branch",
            },
        )

    def test_branch_create_env_none_behaves_like_normal(self):
        """branch create with env=None skips env pull (default behavior)."""
        BranchCommand.branch_create(TEST_DIR, "my-branch", env=None, force=False)

        self.proj.pull_project_from_env.assert_not_called()
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=False
        )
        self.proj.push_project.assert_not_called()

    def test_branch_create_env_does_not_push_when_create_branch_fails(self):
        """After failed branch creation, neither the env pull nor push happen."""
        self.proj.get_diffs.return_value = {}
        self.proj.create_branch.return_value = None

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_create(TEST_DIR, "my-branch", env="live", force=False)

        self.assertEqual(ctx.exception.code, 1)
        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name=None, force=False
        )
        self.proj.pull_project_from_env.assert_not_called()
        self.proj.push_project.assert_not_called()

    @patch("poly.output.console.plain")
    @patch("poly.output.console.error")
    def test_branch_create_env_exits_1_when_the_push_is_rejected(self, mock_error, mock_plain):
        """A rejected push of the environment's state is reported and exits 1."""
        self.proj.push_project.return_value = (False, "Rejected by the platform", [])

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_create(TEST_DIR, "my-branch", env="live", force=False)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Failed to push the live state", mock_error.call_args[0][0])
        mock_plain.assert_called_once_with("Rejected by the platform")


class BranchCreateFromSourceBranchTest(unittest.TestCase):
    """Tests for ``poly branch create --from <branch>``."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        # The user is on feature-a, but creates from feature-b via --from.
        self.proj.branch_id = "branch-feature-a"
        self.proj.get_current_branch.return_value = "feature-a"
        self.proj.get_diffs.return_value = {}
        self.proj.create_branch.return_value = "new-branch-id"
        self.proj.get_branches.return_value = (
            "feature-a",
            {
                "main": {"branchId": "main"},
                "feature-a": {"branchId": "branch-feature-a", "parentBranchId": "main"},
                "feature-b": {"branchId": "branch-feature-b", "parentBranchId": "main"},
            },
        )
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.success")
    def test_from_flag_is_parsed_and_forwarded_as_the_source_branch(self, _mock_success):
        """'branch create <name> --from <branch>' reaches create_branch as source_branch_name."""
        cli = AgentStudioCLI()
        cli.register_commands()
        args = cli._create_parser().parse_args(
            ["branch", "create", "my-branch", "--from", "feature-b"]
        )

        BranchCommand.run(args)

        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name="feature-b", force=False
        )

    @patch("poly.cli_commands.branch.json_print")
    def test_json_output_reports_the_source_branch_as_the_base(self, mock_json):
        """JSON base_branch_name/base_branch_id describe the --from branch, not the current one."""
        BranchCommand.branch_create(
            TEST_DIR, "my-branch", output_json=True, source_branch="feature-b"
        )

        self.assertEqual(
            mock_json.call_args[0][0],
            {
                "success": True,
                "base_branch_id": "branch-feature-b",
                "base_branch_name": "feature-b",
                "new_branch_id": "new-branch-id",
                "branch_name": "my-branch",
            },
        )

    @patch("poly.output.console.success")
    def test_force_is_forwarded_to_discard_changes(self, _mock_success):
        """--force lets create --from replace uncommitted changes, as switch --force does."""
        BranchCommand.branch_create(TEST_DIR, "my-branch", force=True, source_branch="feature-b")

        self.proj.create_branch.assert_called_once_with(
            "my-branch", source_branch_name="feature-b", force=True
        )

    @patch("poly.cli_commands.branch.json_print")
    def test_unknown_source_branch_is_reported_as_a_json_error(self, mock_json):
        """An unknown --from branch is rejected by the project and reported as an error."""
        self.proj.create_branch.side_effect = ValueError("Branch 'ghost' does not exist.")

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_create(
                TEST_DIR, "my-branch", output_json=True, source_branch="ghost"
            )

        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(
            mock_json.call_args[0][0],
            {"success": False, "error": "Branch 'ghost' does not exist."},
        )


class BranchDeleteTest(unittest.TestCase):
    """Tests for BranchCommand.branch_delete interactive and direct deletion flow."""

    SAMPLE_BRANCHES = {"main": "main-id", "feature-a": "branch-a-id", "feature-b": "branch-b-id"}

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.get_branches.return_value = ("main", dict(self.SAMPLE_BRANCHES))
        self.proj.delete_branch.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    # -- Direct deletion (branch_name provided) --

    @patch("questionary.confirm")
    @patch("poly.output.console.success")
    def test_direct_delete_existing_branch_shows_success(self, mock_success, mock_confirm):
        """Deleting an existing branch by name prints a success message."""
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_delete(TEST_DIR, branch_name="feature-a")

        self.proj.delete_branch.assert_called_once_with("feature-a")
        mock_success.assert_called_once()
        self.assertIn("feature-a", mock_success.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_direct_delete_existing_branch_json_mode(self, mock_json):
        """Deleting a branch with output_json=True prints JSON with success=True."""
        BranchCommand.branch_delete(TEST_DIR, branch_name="feature-a", output_json=True)

        self.proj.delete_branch.assert_called_once_with("feature-a")
        mock_json.assert_called_once_with({"success": True})

    @patch("poly.output.console.error")
    def test_direct_delete_nonexistent_branch_shows_error(self, mock_error):
        """Attempting to delete a branch that doesn't exist shows an error."""
        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR, branch_name="no-such-branch")

        self.proj.delete_branch.assert_not_called()
        mock_error.assert_called_once()
        self.assertIn("does not exist", mock_error.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_direct_delete_nonexistent_branch_json_mode(self, mock_json):
        """Non-existent branch with output_json=True prints JSON with success=False."""
        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR, branch_name="no-such-branch", output_json=True)

        self.proj.delete_branch.assert_not_called()
        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("does not exist", payload["message"])

    @patch("poly.output.console.error")
    def test_direct_delete_main_branch_shows_error(self, mock_error):
        """Attempting to delete 'main' shows an error because main is not deletable."""
        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR, branch_name="main")

        self.proj.delete_branch.assert_not_called()
        mock_error.assert_called_once()
        self.assertIn("does not exist or cannot be deleted", mock_error.call_args[0][0])

    @patch("questionary.confirm")
    @patch("poly.output.console.error")
    def test_direct_delete_when_project_raises_shows_error(self, mock_error, mock_confirm):
        """If project.delete_branch raises, the error is shown to the user and the command exits 1."""
        mock_confirm.return_value.ask.return_value = True
        self.proj.delete_branch.side_effect = PlatformAPIError("API failure")

        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR, branch_name="feature-a")

        mock_error.assert_called_once()
        self.assertIn("API failure", mock_error.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_direct_delete_when_project_raises_json_mode(self, mock_json):
        """If project.delete_branch raises in JSON mode, error is printed as JSON and exits 1."""
        self.proj.delete_branch.side_effect = PlatformAPIError("API failure")

        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR, branch_name="feature-a", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("API failure", payload["message"])

    @patch("questionary.confirm")
    @patch("poly.output.console.error")
    def test_direct_delete_returns_false_shows_failure(self, mock_error, mock_confirm):
        """If project.delete_branch returns False, a failure message is shown."""
        mock_confirm.return_value.ask.return_value = True
        self.proj.delete_branch.return_value = False

        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR, branch_name="feature-a")

        mock_error.assert_called_once()
        self.assertIn("Failed to delete", mock_error.call_args[0][0])

    # -- Interactive mode (no branch_name) --

    @patch("poly.output.console.plain")
    def test_interactive_no_deletable_branches_shows_message(self, mock_plain):
        """When only 'main' exists, a 'no deletable branches' message is shown."""
        self.proj.get_branches.return_value = ("main", {"main": "main-id"})

        BranchCommand.branch_delete(TEST_DIR)

        mock_plain.assert_called_once()
        self.assertIn("[muted]No deletable branches found.[/muted]", mock_plain.call_args[0][0])
        self.proj.delete_branch.assert_not_called()

    @patch("questionary.checkbox")
    @patch("poly.output.console.warning")
    def test_interactive_user_selects_nothing_shows_warning(self, mock_warning, mock_checkbox):
        """When user cancels the checkbox, a warning is shown and nothing is deleted."""
        mock_checkbox.return_value.ask.return_value = []

        BranchCommand.branch_delete(TEST_DIR)

        mock_warning.assert_called_once()
        self.assertIn("No branches selected", mock_warning.call_args[0][0])
        self.proj.delete_branch.assert_not_called()

    @patch("questionary.checkbox")
    @patch("poly.output.console.warning")
    def test_interactive_user_returns_none_shows_warning(self, mock_warning, mock_checkbox):
        """When questionary returns None (Ctrl+C), a warning is shown."""
        mock_checkbox.return_value.ask.return_value = None

        BranchCommand.branch_delete(TEST_DIR)

        mock_warning.assert_called_once()
        self.proj.delete_branch.assert_not_called()

    @patch("questionary.confirm")
    @patch("questionary.checkbox")
    @patch("poly.output.console.success")
    def test_interactive_single_branch_deleted(self, mock_success, mock_checkbox, mock_confirm):
        """Selecting one branch in the checkbox deletes it and reports success."""
        mock_checkbox.return_value.ask.return_value = ["feature-a"]
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_delete(TEST_DIR)

        self.proj.delete_branch.assert_called_once_with("feature-a")
        mock_success.assert_called_once()
        self.assertIn("1 branch(es)", mock_success.call_args[0][0])

    @patch("questionary.confirm")
    @patch("questionary.checkbox")
    @patch("poly.output.console.success")
    def test_interactive_multiple_branches_deleted(self, mock_success, mock_checkbox, mock_confirm):
        """Selecting multiple branches deletes each and reports total count."""
        mock_checkbox.return_value.ask.return_value = ["feature-a", "feature-b"]
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_delete(TEST_DIR)

        self.assertEqual(self.proj.delete_branch.call_count, 2)
        mock_success.assert_called_once()
        self.assertIn("2 branch(es)", mock_success.call_args[0][0])

    @patch("questionary.confirm")
    @patch("questionary.checkbox")
    @patch("poly.output.console.success")
    def test_interactive_current_branch_uses_choice_value(
        self, mock_success, mock_checkbox, mock_confirm
    ):
        """Selecting the current branch calls delete_branch with the plain Choice value."""
        self.proj.get_branches.return_value = ("feature-a", dict(self.SAMPLE_BRANCHES))
        # questionary.checkbox resolves selected Choices to their .value — mocked directly here.
        mock_checkbox.return_value.ask.return_value = ["feature-a"]
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_delete(TEST_DIR)

        self.proj.delete_branch.assert_called_once_with("feature-a")

    @patch("questionary.confirm")
    @patch("questionary.checkbox")
    @patch("poly.cli_commands.branch.json_print")
    def test_interactive_json_mode_reports_deleted_count(
        self, mock_json, mock_checkbox, mock_confirm
    ):
        """In JSON mode, interactive deletion prints success and deleted count."""
        mock_checkbox.return_value.ask.return_value = ["feature-a", "feature-b"]
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_delete(TEST_DIR, output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["deleted"], 2)

    @patch("questionary.confirm")
    @patch("questionary.checkbox")
    @patch("poly.output.console.error")
    @patch("poly.output.console.success")
    def test_interactive_error_on_one_branch_continues_others(
        self, mock_success, mock_error, mock_checkbox, mock_confirm
    ):
        """If one branch fails to delete, others still proceed."""
        self.proj.delete_branch.side_effect = [ValueError("oops"), True]
        mock_checkbox.return_value.ask.return_value = ["feature-a", "feature-b"]
        mock_confirm.return_value.ask.return_value = True

        with self.assertRaises(SystemExit):
            BranchCommand.branch_delete(TEST_DIR)

        self.assertEqual(self.proj.delete_branch.call_count, 2)
        mock_error.assert_called_once()
        mock_success.assert_called_once()
        self.assertIn("1 branch(es)", mock_success.call_args[0][0])


class BranchCurrentTest(unittest.TestCase):
    """Tests for BranchCommand.get_current_branch."""

    BRANCH_TREE = {
        "main": {"branchId": "main"},
        "feature-a": {"branchId": "id-a", "parentBranchId": "main"},
        "feature-b": {"branchId": "id-b", "parentBranchId": "feature-a"},
    }

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def _set_current_branch(self, branch_name: str | None) -> None:
        self.proj.get_branches.return_value = (branch_name, dict(self.BRANCH_TREE))

    @patch("poly.output.console.plain")
    def test_does_not_show_parent_branch_when_parent_is_main(self, mock_plain):
        """A branch with a parent shows both the current and parent branch."""
        self._set_current_branch("feature-a")

        BranchCommand.get_current_branch(TEST_DIR)

        lines = [call.args[0] for call in mock_plain.call_args_list]
        self.assertTrue(any("feature-a" in line for line in lines))
        self.assertFalse(any("main" in line for line in lines))

    @patch("poly.output.console.plain")
    def test_shows_parent_branch_when_present_and_not_main(self, mock_plain):
        """A branch with a parent shows both the current and parent branch."""
        self._set_current_branch("feature-b")

        BranchCommand.get_current_branch(TEST_DIR)

        lines = [call.args[0] for call in mock_plain.call_args_list]
        self.assertTrue(any("feature-b" in line for line in lines))
        self.assertTrue(any("feature-a" in line for line in lines))

    @patch("poly.output.console.plain")
    def test_main_has_no_parent_branch_line(self, mock_plain):
        """main has no parent, so only the current branch is shown."""
        self._set_current_branch("main")

        BranchCommand.get_current_branch(TEST_DIR)

        mock_plain.assert_called_once()
        self.assertIn("main", mock_plain.call_args[0][0])

    @patch("poly.output.console.warning")
    def test_no_current_branch_shows_warning(self, mock_warning):
        """When the local branch no longer exists remotely, a warning is shown."""
        self._set_current_branch(None)

        BranchCommand.get_current_branch(TEST_DIR)

        mock_warning.assert_called_once()

    @patch("poly.cli_commands.branch.json_print")
    def test_json_mode_includes_parent_branch(self, mock_json_print):
        """JSON mode includes both current_branch and parent_branch."""
        self._set_current_branch("feature-a")

        BranchCommand.get_current_branch(TEST_DIR, output_json=True)

        mock_json_print.assert_called_once_with(
            {"current_branch": "feature-a", "parent_branch": "main"}
        )

    @patch("poly.cli_commands.branch.json_print")
    def test_json_mode_main_has_null_parent(self, mock_json_print):
        """JSON mode for main reports a null parent_branch."""
        self._set_current_branch("main")

        BranchCommand.get_current_branch(TEST_DIR, output_json=True)

        mock_json_print.assert_called_once_with({"current_branch": "main", "parent_branch": None})


class BranchSwitchTest(unittest.TestCase):
    """Tests for 'poly branch switch <name>' and its --keep-files / --create / --from flags."""

    def setUp(self):
        self.mock_load = patch("poly.cli_commands.branch.load_project").start()
        self.proj = MagicMock()
        self.proj.get_branches.return_value = ("main", {"main": {"branchId": "main"}})
        self.proj.switch_branch.return_value = (True, {})
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.plain")
    @patch("poly.output.console.success")
    def test_flags_are_parsed_and_forwarded(self, mock_success, mock_plain):
        cli = AgentStudioCLI()
        cli.register_commands()
        args = cli._create_parser().parse_args(
            ["branch", "switch", "feature-b", "--create", "--from", "main", "--keep-files"]
        )

        BranchCommand.run(args)

        kwargs = self.proj.switch_branch.call_args.kwargs
        self.assertEqual(self.proj.switch_branch.call_args[0][0], "feature-b")
        self.assertTrue(kwargs["keep_files"])
        self.assertTrue(kwargs["create"])
        self.assertEqual(kwargs["source_branch_name"], "main")
        self.assertIn("Created branch 'feature-b'", mock_success.call_args[0][0])
        self.assertIn("poly push", mock_plain.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_json_output_reports_whether_the_branch_was_created(self, mock_json):
        BranchCommand.branch_switch(
            TEST_DIR, "feature-b", output_json=True, keep_files=True, create=True
        )

        mock_json.assert_called_once_with(
            {"success": True, "branch_name": "feature-b", "created": True}
        )

    @patch("poly.cli_commands.branch.json_print")
    def test_json_output_reports_an_existing_branch_as_not_created(self, mock_json):
        self.proj.get_branches.return_value = ("main", {"feature-b": {"branchId": "id-b"}})

        BranchCommand.branch_switch(TEST_DIR, "feature-b", output_json=True, create=True)

        mock_json.assert_called_once_with(
            {"success": True, "branch_name": "feature-b", "created": False}
        )

    @patch("poly.cli_commands.branch.json_print")
    def test_json_output_reports_validation_errors(self, mock_json):
        self.proj.switch_branch.side_effect = ValueError("Branch feature-b does not exist.")

        with self.assertRaises(SystemExit) as exit_ctx:
            BranchCommand.branch_switch(TEST_DIR, "feature-b", output_json=True)

        self.assertEqual(exit_ctx.exception.code, 1)
        mock_json.assert_called_once_with(
            {"success": False, "error": "Branch feature-b does not exist."}
        )


class BranchSwitchInteractiveTest(unittest.TestCase):
    """Tests for BranchCommand.branch_switch's interactive picker (no branch_name given)."""

    # Branch metadata as returned by the platform: 'feature-a' was branched off 'main'.
    BRANCH_TREE = {
        "main": {"branchId": "id-main", "parentBranchId": None},
        "feature-a": {"branchId": "id-a", "parentBranchId": "id-main"},
    }

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.get_branches.return_value = ("main", dict(self.BRANCH_TREE))
        self.proj.switch_branch.return_value = (True, None)
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def _choices(self, mock_select) -> list[tuple[str, str]]:
        """Return the (title, value) pairs of the choices passed to questionary.select."""
        choices = mock_select.call_args.kwargs["choices"]
        return [(choice.title, choice.value) for choice in choices]

    @patch("questionary.select")
    @patch("poly.output.console.success")
    def test_releases_branches_mode_offers_tree_indented_choices(self, mock_success, mock_select):
        """In releases_branches mode, choices show branch lineage but keep plain name values."""
        self.proj.deployment_mode = DeploymentMode.RELEASES_BRANCHES
        mock_select.return_value.ask.return_value = "feature-a"

        BranchCommand.branch_switch(TEST_DIR)

        self.assertEqual(
            self._choices(mock_select),
            [("main (current)", "main"), ("└─ feature-a", "feature-a")],
        )
        self.proj.switch_branch.assert_called_once()
        self.assertEqual(self.proj.switch_branch.call_args[0][0], "feature-a")
        self.assertIn("feature-a", mock_success.call_args[0][0])

    @patch("questionary.select")
    @patch("poly.output.console.success")
    def test_simple_mode_offers_flat_choices(self, mock_success, mock_select):
        """Outside releases_branches mode, choices are a flat list with no tree connectors."""
        self.proj.deployment_mode = DeploymentMode.SIMPLE
        self.proj.get_branches.return_value = (
            "main",
            {"main": "id-main", "feature-a": "id-a"},
        )
        mock_select.return_value.ask.return_value = "feature-a"

        BranchCommand.branch_switch(TEST_DIR)

        self.assertEqual(
            self._choices(mock_select),
            [("main (current)", "main"), ("feature-a", "feature-a")],
        )
        self.proj.switch_branch.assert_called_once()
        self.assertEqual(self.proj.switch_branch.call_args[0][0], "feature-a")
        self.assertIn("feature-a", mock_success.call_args[0][0])

    @patch("questionary.select")
    @patch("poly.output.console.warning")
    def test_nothing_selected_shows_warning_and_does_not_switch(self, mock_warning, mock_select):
        """Cancelling the picker warns the user and leaves the current branch alone."""
        self.proj.deployment_mode = DeploymentMode.RELEASES_BRANCHES
        mock_select.return_value.ask.return_value = None

        BranchCommand.branch_switch(TEST_DIR)

        self.proj.switch_branch.assert_not_called()
        mock_warning.assert_called_once()
        self.assertIn("No branch selected", mock_warning.call_args[0][0])

    @patch("poly.output.console.plain")
    def test_no_branches_shows_message_and_does_not_switch(self, mock_plain):
        """When the project has no branches, a message is shown instead of a picker."""
        self.proj.deployment_mode = DeploymentMode.RELEASES_BRANCHES
        self.proj.get_branches.return_value = (None, {})

        BranchCommand.branch_switch(TEST_DIR)

        self.proj.switch_branch.assert_not_called()
        self.assertIn("No branches found", mock_plain.call_args[0][0])


# One field that both the parent and the branch changed.
_GREETING_CONFLICT = {
    "path": ["topics", "greeting", "content"],
    "baseValue": "Hello",
    "oursValue": "Hello from the parent",
    "theirsValue": "Hello from the branch",
}


class BranchMergeTest(unittest.TestCase):
    """Tests for BranchCommand.branch_merge's deploy confirmation and success messaging."""

    # 'feature-a' sits directly under main; 'feature-a-child' sits under the 'Release 1' branch.
    BRANCH_TREE = {
        "main": {"branchId": "main", "name": "main"},
        "Release 1": {"branchId": "id-release-1", "name": "Release 1", "parentBranchId": "main"},
        "feature-a": {"branchId": "id-a", "name": "feature-a", "parentBranchId": "main"},
        "feature-a-child": {
            "branchId": "id-a-child",
            "name": "feature-a-child",
            "parentBranchId": "id-release-1",
        },
    }

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.using_simplified_deployments = True
        self.proj.experiments_enabled = True
        self.proj.get_running_experiments.return_value = []
        self.proj.merge_branch.return_value = (True, [], [])
        self._set_current_branch("feature-a")
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def _set_current_branch(self, branch_name: str) -> None:
        """Make the project report the given branch as checked out."""
        self.proj.get_branches.return_value = (branch_name, dict(self.BRANCH_TREE))

    @patch("questionary.confirm")
    @patch("poly.output.console.success")
    def test_merging_into_main_merges_after_deploy_confirmation(self, mock_success, mock_confirm):
        """Merging into main warns about live deployment and proceeds once confirmed."""
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_merge(TEST_DIR, message="ship it")

        mock_confirm.assert_called_once()
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=False
        )
        self.assertIn("now live", mock_success.call_args[0][0])

    @patch("questionary.confirm")
    def test_declining_deploy_confirmation_aborts_without_merging(self, mock_confirm):
        """Answering no to the deployment prompt exits cleanly and leaves the branch unmerged."""
        mock_confirm.return_value.ask.return_value = False

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_merge(TEST_DIR, message="ship it")

        self.assertEqual(ctx.exception.code, 0)
        self.proj.merge_branch.assert_not_called()

    @patch("questionary.confirm")
    @patch("poly.output.console.success")
    def test_force_skips_deploy_confirmation(self, mock_success, mock_confirm):
        """--force merges into main without asking for deployment confirmation."""
        BranchCommand.branch_merge(TEST_DIR, message="ship it", force=True)

        mock_confirm.assert_not_called()
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=False
        )
        self.assertIn("now live", mock_success.call_args[0][0])

    @patch("questionary.confirm")
    @patch("poly.output.console.info")
    def test_simplified_deployments_off_skips_confirmation_for_main(self, mock_info, mock_confirm):
        """With simplified deployments off, merging into main skips the deploy prompt too."""
        self.proj.using_simplified_deployments = False

        BranchCommand.branch_merge(TEST_DIR, message="ship it")

        mock_confirm.assert_not_called()
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=False
        )
        self.assertIn("main", mock_info.call_args[0][0])

    @patch("questionary.confirm")
    @patch("poly.output.console.info")
    def test_merging_into_non_main_parent_skips_confirmation_and_names_parent(
        self, mock_info, mock_confirm
    ):
        """Merging into a release branch deploys nothing live, so no prompt is shown."""
        self._set_current_branch("feature-a-child")

        BranchCommand.branch_merge(TEST_DIR, message="ship it")

        mock_confirm.assert_not_called()
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=False
        )
        self.assertIn("Release 1", mock_info.call_args[0][0])

    @patch("questionary.confirm")
    @patch("poly.cli_commands.branch.json_print")
    def test_json_mode_merges_without_confirmation(self, mock_json_print, mock_confirm):
        """JSON mode is non-interactive, so it merges without prompting and reports success."""
        BranchCommand.branch_merge(TEST_DIR, message="ship it", output_json=True)

        mock_confirm.assert_not_called()
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=False
        )
        self.assertEqual(mock_json_print.call_args[0][0], {"success": True})

    @patch("questionary.select")
    def test_conflict_prompt_names_the_parent_branch(self, mock_select):
        """The conflict menu offers the branch's parent, which for a sub-branch is its release."""
        mock_select.return_value.ask.return_value = None
        self.proj.merge_branch.return_value = (False, [_GREETING_CONFLICT], [])

        for branch, parent in [("feature-a-child", "Release 1"), ("feature-a", "main")]:
            with self.subTest(branch=branch):
                self._set_current_branch(branch)

                with self.assertRaises(SystemExit):
                    BranchCommand.branch_merge(
                        TEST_DIR, message="ship it", interactive=True, force=True
                    )

                choices = [c["name"] for c in mock_select.call_args.kwargs["choices"]]
                self.assertIn(f"Use parent — {parent}", choices)

    def _start_experiment(self) -> None:
        """Make the project report a running experiment."""
        self.proj.get_running_experiments.return_value = [{"id": "exp-1", "name": "Greeting test"}]

    @patch("questionary.confirm")
    @patch("poly.output.console.warning")
    def test_running_experiment_is_named_and_confirming_acknowledges_it(
        self, mock_warning, mock_confirm
    ):
        """With an experiment running, the prompt names it and a yes acknowledges it."""
        self._start_experiment()
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_merge(TEST_DIR, message="ship it")

        self.assertIn("Greeting test", mock_warning.call_args_list[0][0][0])
        self.assertIn("experiment", mock_confirm.call_args[0][0])
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=True
        )

    @patch("questionary.confirm")
    @patch("poly.output.console.warning")
    def test_several_running_experiments_are_all_named(self, mock_warning, mock_confirm):
        """With several experiments running, the prompt names each of them."""
        self.proj.get_running_experiments.return_value = [
            {"id": "exp-2", "name": "Closing test"},
            {"id": "exp-1", "name": "Greeting test"},
        ]
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_merge(TEST_DIR, message="ship it")

        warning_text = mock_warning.call_args_list[0][0][0]
        self.assertIn("Closing test", warning_text)
        self.assertIn("Greeting test", warning_text)
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=True
        )

    @patch("questionary.confirm")
    def test_declining_while_experiment_runs_aborts_without_merging(self, mock_confirm):
        """Answering no while an experiment runs leaves the branch unmerged."""
        self._start_experiment()
        mock_confirm.return_value.ask.return_value = False

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_merge(TEST_DIR, message="ship it")

        self.assertEqual(ctx.exception.code, 0)
        self.proj.merge_branch.assert_not_called()

    @patch("questionary.confirm")
    def test_acknowledge_flag_skips_the_experiment_lookup(self, mock_confirm):
        """--acknowledge-experiment keeps the deploy prompt but needs no experiment lookup."""
        mock_confirm.return_value.ask.return_value = True

        BranchCommand.branch_merge(TEST_DIR, message="ship it", acknowledge_experiment=True)

        self.proj.get_running_experiments.assert_not_called()
        self.assertEqual(mock_confirm.call_args[0][0], "Confirm Deployment?")
        self.proj.merge_branch.assert_called_once_with(
            message="ship it", conflict_resolutions=None, acknowledge_active_experiment=True
        )

    @patch("questionary.confirm")
    @patch("poly.cli_commands.branch.json_print")
    def test_non_interactive_merges_acknowledge_only_with_the_flag(
        self, mock_json_print, mock_confirm
    ):
        """--force and --json never prompt, so only the flag acknowledges the experiment."""
        self._start_experiment()
        modes = [{"force": True}, {"output_json": True}]
        for mode in modes:
            for acknowledge in (False, True):
                with self.subTest(mode=mode, acknowledge=acknowledge):
                    self.proj.merge_branch.reset_mock()

                    BranchCommand.branch_merge(
                        TEST_DIR, message="ship it", acknowledge_experiment=acknowledge, **mode
                    )

                    self.proj.merge_branch.assert_called_once_with(
                        message="ship it",
                        conflict_resolutions=None,
                        acknowledge_active_experiment=acknowledge,
                    )
        mock_confirm.assert_not_called()

    @patch("poly.output.console.success")
    def test_conflict_retry_keeps_the_acknowledgement(self, mock_success):
        """The merge re-sent after resolving conflicts still acknowledges the experiment."""
        resolutions = [{"path": _GREETING_CONFLICT["path"], "strategy": "theirs"}]
        self.proj.merge_branch.side_effect = [(False, [_GREETING_CONFLICT], []), (True, [], [])]

        with patch.object(BranchCommand, "_merge_interactively", return_value=resolutions):
            BranchCommand.branch_merge(
                TEST_DIR,
                message="ship it",
                interactive=True,
                force=True,
                acknowledge_experiment=True,
            )

        retry = self.proj.merge_branch.call_args_list[1].kwargs
        self.assertEqual(retry["conflict_resolutions"], resolutions)
        self.assertTrue(retry["acknowledge_active_experiment"])
        mock_success.assert_called_once()


class BranchSyncTest(unittest.TestCase):
    """Tests for BranchCommand.branch_sync."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.using_simplified_deployments = True
        self.proj.get_current_branch.return_value = "feature-a"
        self.proj.sync_branch.return_value = (True, [], [])
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.error")
    def test_sync_blocked_without_simplified_deployments(self, mock_error):
        """Sync is refused locally rather than surfacing the platform's 404."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("simplified deployments", mock_error.call_args[0][0])
        self.proj.sync_branch.assert_not_called()
        self.proj.get_current_branch.assert_not_called()

    @patch("poly.cli_commands.shared.json_print")
    def test_sync_blocked_without_simplified_deployments_json(self, mock_json_print):
        """The refusal is reported as JSON when --json is set."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR, output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        self.assertFalse(mock_json_print.call_args[0][0]["success"])
        self.proj.sync_branch.assert_not_called()

    @patch("poly.output.console.success")
    def test_sync_success_reports_branch_name(self, mock_success):
        """A successful sync reports the current branch name."""
        BranchCommand.branch_sync(TEST_DIR)

        self.proj.sync_branch.assert_called_once_with(conflict_resolutions=None)
        self.assertIn("feature-a", mock_success.call_args[0][0])
        self.assertIn("synced successfully", mock_success.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_json_mode_reports_success(self, mock_json_print):
        """JSON mode reports success without conflicts/errors keys."""
        BranchCommand.branch_sync(TEST_DIR, output_json=True)

        self.assertEqual(mock_json_print.call_args[0][0], {"success": True})

    @patch("poly.cli_commands.branch.json_print")
    def test_json_mode_reports_failure_and_exits(self, mock_json_print):
        """JSON mode reports conflicts/errors and exits non-zero on failure."""
        conflicts = [{"path": ["a"], "type": "modify"}]
        self.proj.sync_branch.return_value = (False, conflicts, [])

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR, output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        output = mock_json_print.call_args[0][0]
        self.assertEqual(output["success"], False)
        self.assertEqual(output["conflicts"], conflicts)

    @patch("poly.cli_commands.branch.json_print")
    def test_interactive_and_json_together_is_rejected(self, mock_json_print):
        """--interactive and --json cannot be combined."""
        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR, output_json=True, interactive=True)

        self.assertEqual(ctx.exception.code, 1)
        self.proj.sync_branch.assert_not_called()
        self.assertFalse(mock_json_print.call_args[0][0]["success"])

    @patch("poly.output.console.error")
    def test_non_interactive_conflicts_exit_with_guidance(self, mock_error):
        """Non-interactive conflicts print guidance and exit non-zero, without merging further."""
        conflicts = [{"path": ["a"], "type": "modify"}]
        self.proj.sync_branch.return_value = (False, conflicts, [])

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        self.proj.sync_branch.assert_called_once_with(conflict_resolutions=None)
        mock_error.assert_any_call("Failed to sync branch 'feature-a'.")

    @patch("poly.output.console.error")
    def test_errors_exit_before_conflict_prompt(self, mock_error):
        """A hard error (not just conflicts) exits immediately, even without --interactive."""
        self.proj.sync_branch.return_value = (
            False,
            [],
            [{"path": "x", "message": "boom"}],
        )

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        mock_error.assert_any_call("- x: boom")

    def test_invalid_resolutions_json_exits(self):
        """An unparseable --resolutions value exits with an error before syncing."""
        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_sync(TEST_DIR, resolutions_file="not-json")

        self.assertEqual(ctx.exception.code, 1)
        self.proj.sync_branch.assert_not_called()

    @patch("poly.output.console.success")
    def test_inline_resolutions_json_is_parsed_and_forwarded(self, mock_success):
        """An inline JSON array passed via --resolutions is forwarded to project.sync_branch."""
        resolutions = [{"path": ["a"], "strategy": "ours"}]

        BranchCommand.branch_sync(TEST_DIR, resolutions_file=str(resolutions).replace("'", '"'))

        self.proj.sync_branch.assert_called_once_with(conflict_resolutions=resolutions)
        mock_success.assert_called_once()

    @patch("questionary.select")
    def test_conflict_prompt_names_the_parent_branch(self, mock_select):
        """Syncing a sub-branch offers its release as the parent side, not main."""
        mock_select.return_value.ask.return_value = None
        self.proj.get_current_branch.return_value = "feature-a-child"
        self.proj.get_branches.return_value = (
            "feature-a-child",
            dict(BranchMergeTest.BRANCH_TREE),
        )
        self.proj.sync_branch.return_value = (False, [_GREETING_CONFLICT], [])

        with self.assertRaises(SystemExit):
            BranchCommand.branch_sync(TEST_DIR, interactive=True)

        choices = [c["name"] for c in mock_select.call_args.kwargs["choices"]]
        self.assertIn("Use parent — Release 1", choices)

    @patch("poly.output.console.success")
    def test_sync_without_conflicts_does_not_look_up_the_parent(self, mock_success):
        """Only the conflict prompt needs the parent's name, so a clean sync skips the lookup."""
        BranchCommand.branch_sync(TEST_DIR)

        mock_success.assert_called_once()
        self.proj.get_branches.assert_not_called()


class BranchMergeConflictHelpersTest(unittest.TestCase):
    """Branch merge conflict enrichment, resolution payload, and conflict table layout."""

    def test_branch_merge_conflict_file_key(self):
        from poly.cli_commands.branch import _branch_merge_conflict_file_key

        self.assertEqual(_branch_merge_conflict_file_key([]), "")
        self.assertEqual(_branch_merge_conflict_file_key(["a"]), "a")
        self.assertEqual(_branch_merge_conflict_file_key(["a", "b", "c"]), os.path.join("a", "b"))

    def test_enrich_branch_merge_conflicts_counts_and_merged_value(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["kb", "t1", "f1"],
                "baseValue": "same",
                "theirsValue": "same",
                "oursValue": "same",
            },
            {
                "path": ["kb", "t1", "f2"],
                "baseValue": "x",
                "theirsValue": "y",
                "oursValue": "z",
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        fk = os.path.join("kb", "t1")
        self.assertEqual(out[0]["visual_path"], os.path.join("kb", "t1", "f1"))
        self.assertEqual(out[0]["file_key"], fk)
        self.assertEqual(out[0]["conflicts_in_resource"], 2)
        self.assertTrue(out[0]["can_auto_merge"])
        self.assertEqual(out[0]["merged_value"], "same")
        self.assertFalse(out[1]["can_auto_merge"])

    def test_enrich_skips_timestamp_paths_without_merge_metadata(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["x", "updatedAt"],
                "baseValue": "",
                "theirsValue": "",
                "oursValue": "",
            }
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertNotIn("merged_value", out[0])

    def test_enrich_dict_values_skips_merge_and_marks_not_auto_mergeable(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["entities", "TOPIC-1", "content"],
                "baseValue": {"id": 1, "name": "base"},
                "theirsValue": {"id": 1, "name": "theirs"},
                "oursValue": {"id": 1, "name": "ours"},
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])
        self.assertEqual(out[0]["visual_path"], os.path.join("entities", "TOPIC-1", "content"))

    def test_enrich_none_base_with_string_theirs_ours_auto_merges(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["user", "city"],
                "baseValue": None,
                "theirsValue": "NYC",
                "oursValue": "Boston",
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNotNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])

    def test_enrich_numeric_values_skips_merge(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["products", "0", "price"],
                "baseValue": 10,
                "theirsValue": 12,
                "oursValue": 15,
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])

    def test_enrich_array_values_skips_merge(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["tags", "list"],
                "baseValue": ["javascript", "react"],
                "theirsValue": ["javascript", "vue"],
                "oursValue": ["javascript", "typescript"],
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])

    def test_enrich_missing_base_with_string_theirs_ours_auto_merges(self):
        """Add conflicts where baseValue is absent but theirs/ours are strings."""
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["user", "name"],
                "theirsValue": "Alice",
                "oursValue": "Bob",
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNotNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])

    def test_enrich_none_base_with_non_string_theirs_ours_skips_merge(self):
        """Delete-vs-update where the surviving values are dicts, not strings."""
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["user"],
                "baseValue": {"id": 1, "name": "John"},
                "oursValue": None,
                "theirsValue": {"id": 1, "name": "John", "age": 35},
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])

    def test_enrich_mixed_string_and_non_string_conflicts(self):
        from poly.cli_commands.branch import enrich_branch_merge_conflicts

        conflicts = [
            {
                "path": ["kb", "t1", "name"],
                "baseValue": "old",
                "theirsValue": "new-theirs",
                "oursValue": "new-ours",
            },
            {
                "path": ["kb", "t1", "metadata"],
                "baseValue": {"key": "val"},
                "theirsValue": {"key": "val2"},
                "oursValue": {"key": "val3"},
            },
        ]
        out = enrich_branch_merge_conflicts(conflicts)
        self.assertIsNotNone(out[0]["merged_value"])
        self.assertFalse(out[0]["can_auto_merge"])
        self.assertIsNone(out[1]["merged_value"])
        self.assertFalse(out[1]["can_auto_merge"])
        fk = os.path.join("kb", "t1")
        self.assertEqual(out[0]["conflicts_in_resource"], 2)
        self.assertEqual(out[1]["conflicts_in_resource"], 2)
        self.assertEqual(out[0]["file_key"], fk)
        self.assertEqual(out[1]["file_key"], fk)

    def test_auto_merge_resolution_payload(self):
        from poly.cli_commands.branch import _auto_merge_resolution

        path = ["topics", "actions"]
        r = _auto_merge_resolution(path, "line1\nline2\n")
        self.assertEqual(r["path"], path)
        self.assertEqual(r["value"], "line1\nline2\n")
        self.assertEqual(r["strategy"], "theirs")

    @patch("poly.output.console.console.print")
    def test_output_merge_conflict_table_one_row_per_conflict_when_show_type(self, mock_print):
        from rich.panel import Panel
        from rich.table import Table

        from poly.output.console import output_merge_conflict_table

        conflicts = [
            {
                "visual_path": os.path.join("a", "b", "f1"),
                "can_auto_merge": True,
                "conflicts_in_resource": 2,
                "path": ["a", "b", "f1"],
            },
            {
                "visual_path": os.path.join("a", "b", "f2"),
                "can_auto_merge": False,
                "conflicts_in_resource": 2,
                "path": ["a", "b", "f2"],
            },
        ]
        output_merge_conflict_table(conflicts, show_type=True)
        rendered = mock_print.call_args_list[-1][0][0]
        table = rendered.renderable if isinstance(rendered, Panel) else rendered
        self.assertIsInstance(table, Table)
        self.assertEqual(len(table.rows), 2)

    @patch("poly.output.console.console.print")
    def test_output_merge_conflict_table_without_show_type_single_column(self, mock_print):
        from rich.panel import Panel

        from poly.output.console import output_merge_conflict_table

        conflicts = [{"visual_path": "p1", "path": ["p1"]}]
        output_merge_conflict_table(conflicts, show_type=False)
        rendered = mock_print.call_args_list[-1][0][0]
        table = rendered.renderable if isinstance(rendered, Panel) else rendered
        self.assertEqual(len(table.columns), 1)
        self.assertEqual(len(table.rows), 1)


class PollTestRunLiveTest(unittest.TestCase):
    """Tests for poll_test_run_live error resilience (used by TestingCommand.testing_run)."""

    @staticmethod
    def _completed_run(test_id: str) -> dict:
        """A fully-completed test run response for a single passing test."""
        return {
            "status": "completed",
            "testHistory": [{"testCaseId": test_id, "status": "passed"}],
            "passedCount": 1,
            "failedCount": 0,
            "errorCount": 0,
            "testCaseCount": 1,
        }

    def setUp(self):
        from collections import namedtuple

        # Minimal stand-in for the TestCase objects poll_test_run_live expects:
        # it only reads `.resource_id` and `.name`.
        FakeTest = namedtuple("FakeTest", ["resource_id", "name"])
        # All tests pass poll_interval=0 so the loop's time.sleep is a no-op
        # and tests run instantly.
        self.matched_tests = [FakeTest(resource_id="tc-1", name="My Test")]

    def test_transient_errors_then_success_returns_completed_run(self):
        """Recovers from a few consecutive transient errors and returns the run."""

        from poly.output.console import poll_test_run_live

        completed = self._completed_run("tc-1")
        # First 2 polls fail transiently, the 3rd succeeds with a completed run.
        get_test_run = MagicMock(
            side_effect=[
                PlatformAPIError("500 Server Error"),
                PlatformAPIError("connection reset"),
                completed,
            ]
        )

        result = poll_test_run_live(
            get_test_run,
            test_run_id="run-123",
            matched_tests=self.matched_tests,
            poll_interval=0,
            max_consecutive_errors=5,
        )

        self.assertEqual(result, completed)
        self.assertEqual(get_test_run.call_count, 3)

    def test_error_counter_resets_after_successful_poll(self):
        """A successful poll resets the counter so later errors are tolerated again."""

        from poly.output.console import poll_test_run_live

        completed = self._completed_run("tc-1")
        # Pattern: fail, fail, succeed(pending), fail, fail, succeed(done).
        # With max_consecutive_errors=3 this only completes if the counter
        # resets after the pending success in the middle.
        pending = {"status": "running", "testHistory": []}
        get_test_run = MagicMock(
            side_effect=[
                PlatformAPIError("boom"),
                PlatformAPIError("boom"),
                pending,
                PlatformAPIError("boom"),
                PlatformAPIError("boom"),
                completed,
            ]
        )

        result = poll_test_run_live(
            get_test_run,
            test_run_id="run-123",
            matched_tests=self.matched_tests,
            poll_interval=0,
            max_consecutive_errors=3,
        )

        self.assertEqual(result, completed)
        self.assertEqual(get_test_run.call_count, 6)

    def test_persistent_errors_give_up_and_return_empty_dict(self):
        """After max_consecutive_errors failures it gives up without raising."""

        from poly.output.console import poll_test_run_live

        get_test_run = MagicMock(side_effect=PlatformAPIError("platform down"))

        result = poll_test_run_live(
            get_test_run,
            test_run_id="run-123",
            matched_tests=self.matched_tests,
            poll_interval=0,
            max_consecutive_errors=2,
        )

        # No successful poll ever happened, so the abandoned run returns {}.
        self.assertEqual(result, {})
        self.assertEqual(get_test_run.call_count, 2)

    def test_happy_path_no_errors_returns_completed_run(self):
        """A clean run with no errors returns the completed response on first poll."""
        from poly.output.console import poll_test_run_live

        completed = self._completed_run("tc-1")
        get_test_run = MagicMock(return_value=completed)

        result = poll_test_run_live(
            get_test_run,
            test_run_id="run-123",
            matched_tests=self.matched_tests,
            poll_interval=0,
        )

        self.assertEqual(result, completed)
        self.assertEqual(get_test_run.call_count, 1)


class ChatLoopTest(unittest.TestCase):
    """Tests for AgentStudioCLI._run_chat_loop.

    Covers scripted (non-interactive) message delivery, JSON output accumulation,
    slash-command handling, and HTTP error behaviour.
    """

    def setUp(self):
        self.proj = MagicMock()
        self.proj.send_message.return_value = {
            "response": "Agent reply",
            "conversation_ended": False,
        }
        self.proj.end_chat.return_value = None
        self.proj.get_conversation_url.return_value = "https://example.com/conv-123"

    def test_scripted_messages_sent_in_order(self):
        """Each scripted message is forwarded to project.send_message in order."""
        ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello", "Goodbye"],
        )

        self.assertEqual(self.proj.send_message.call_count, 2)
        self.assertEqual(self.proj.send_message.call_args_list[0][0][1], "Hello")
        self.assertEqual(self.proj.send_message.call_args_list[1][0][1], "Goodbye")

    def test_language_returned_by_a_turn_is_sent_on_the_next_turn(self):
        """A mid-conversation language switch is echoed back so it persists."""
        self.proj.send_message.side_effect = [
            {
                "response": "Por supuesto.",
                "conversation_ended": False,
                "metadata": {"asr_lang_code": "es-US", "tts_lang_code": "es-US"},
            },
            {"response": "Perfecto.", "conversation_ended": False},
        ]

        ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Sí, por favor", "Una reserva"],
        )

        first, second = self.proj.send_message.call_args_list
        self.assertEqual(first[0][3:], (None, None))
        self.assertEqual(second[0][3:], ("es-US", "es-US"))

    def test_first_turn_uses_language_from_initial_response(self):
        """The session's starting language is sent instead of the server-side default."""
        ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello"],
            initial_response={
                "response": "Hi",
                "conversation_ended": False,
                "metadata": {"asr_lang_code": "en-US", "tts_lang_code": "en-US"},
            },
        )

        self.assertEqual(self.proj.send_message.call_args[0][3:], ("en-US", "en-US"))

    def test_cli_language_kept_when_reply_has_no_language(self):
        """Explicit --input-lang/--output-lang are kept when replies don't carry codes."""
        ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_lang="fr-FR",
            output_lang="fr-FR",
            input_messages=["Bonjour", "Merci"],
        )

        for call in self.proj.send_message.call_args_list:
            self.assertEqual(call[0][3:], ("fr-FR", "fr-FR"))

    def test_session_is_ended_when_scripted_messages_run_out(self):
        """Without --keep-open, running out of messages ends the conversation."""
        ChatCommand._run_chat_loop(self.proj, "conv-123", "sandbox", input_messages=["Hello"])

        self.proj.end_chat.assert_called_once_with("conv-123", "sandbox")

    def test_keep_open_leaves_the_conversation_open_when_messages_run_out(self):
        """--keep-open leaves the conversation open so it can be resumed with --conv-id."""
        ChatCommand._run_chat_loop(
            self.proj, "conv-123", "sandbox", input_messages=["Hello"], keep_open=True
        )

        self.proj.end_chat.assert_not_called()

    def test_keep_open_still_ends_the_conversation_on_exit(self):
        """/exit ends the conversation even with --keep-open."""
        ChatCommand._run_chat_loop(
            self.proj, "conv-123", "sandbox", input_messages=["Hello", "/exit"], keep_open=True
        )

        self.proj.end_chat.assert_called_once_with("conv-123", "sandbox")

    def test_scripted_messages_exits_cleanly_when_exhausted(self):
        """Loop returns restart=False once all scripted messages are consumed."""
        restart, _ = ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello"],
        )

        self.assertFalse(restart)

    def test_stream_json_prints_one_line_per_turn(self):
        """--jsonl prints the greeting and each turn as its own line of JSON, as it completes."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=["Hello", "Goodbye"],
                output_json=True,
                stream_json=True,
                initial_response={"response": "Hi there", "conversation_ended": False},
            )

        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([line["input"] for line in lines], [None, "Hello", "Goodbye"])
        self.assertEqual(lines[0]["response"], "Hi there")
        self.assertTrue(all(line["conversation_id"] == "conv-123" for line in lines))

    def test_stream_json_reads_each_message_after_the_previous_reply(self):
        """--jsonl reads the next message only once the previous turn has been sent."""
        sent_before_read = []

        def messages():
            for text in ["Hello", "Goodbye"]:
                sent_before_read.append(self.proj.send_message.call_count)
                yield text

        with patch("sys.stdout", new_callable=StringIO):
            ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=messages(),
                output_json=True,
                stream_json=True,
            )

        self.assertEqual(sent_before_read, [0, 1])

    def test_stream_json_stops_reading_once_the_agent_ends_the_conversation(self):
        """--jsonl exits when the agent ends the call instead of waiting on more input."""
        self.proj.send_message.return_value = {"response": "Goodbye!", "conversation_ended": True}
        read = []

        def messages():
            for text in ["Bye", "/restart", "Hello again"]:
                read.append(text)
                yield text

        with patch("sys.stdout", new_callable=StringIO):
            restart, _ = ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=messages(),
                output_json=True,
                stream_json=True,
                streaming_input=True,
            )

        self.assertFalse(restart)
        self.assertEqual(read, ["Bye"])

    def test_stream_json_ends_the_conversation_at_end_of_input(self):
        """A --jsonl session ends the conversation when input runs out, like text mode."""
        with patch("sys.stdout", new_callable=StringIO):
            ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=["Hello"],
                output_json=True,
                stream_json=True,
            )

        self.proj.end_chat.assert_called_once_with("conv-123", "sandbox")

    def test_stream_json_keep_open_leaves_the_conversation_open_at_end_of_input(self):
        """--jsonl --keep-open leaves it open and prints nothing but the JSON turns."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=["Hello"],
                output_json=True,
                stream_json=True,
                keep_open=True,
            )

        self.proj.end_chat.assert_not_called()
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([line["input"] for line in lines], ["Hello"])

    def test_stream_json_ctrl_c_while_waiting_ends_the_conversation(self):
        """Ctrl+C while --jsonl waits for the next line ends the chat instead of aborting."""

        def messages():
            yield "Hello"
            raise KeyboardInterrupt

        with patch("sys.stdout", new_callable=StringIO):
            ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=messages(),
                output_json=True,
                stream_json=True,
            )

        self.proj.end_chat.assert_called_once_with("conv-123", "sandbox")

    def test_ctrl_c_while_waiting_on_a_reply_ends_the_conversation_cleanly(self):
        """Ctrl+C during send_message stops the loop and ends the chat, without a traceback."""
        self.proj.send_message.side_effect = KeyboardInterrupt

        with patch("sys.stdout", new_callable=StringIO):
            restart, _ = ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=["Hello", "/restart"],
                output_json=True,
                stream_json=True,
            )

        self.assertFalse(restart)
        self.proj.end_chat.assert_called_once_with("conv-123", "sandbox")

    def test_stream_json_skips_ahead_to_a_queued_restart_in_m_messages(self):
        """--jsonl with -m messages restarts like --json when the agent ends the conversation."""
        self.proj.send_message.return_value = {"response": "Goodbye!", "conversation_ended": True}

        with patch("sys.stdout", new_callable=StringIO):
            restart, _ = ChatCommand._run_chat_loop(
                self.proj,
                "conv-123",
                "sandbox",
                input_messages=["Bye", "/restart", "Hello again"],
                output_json=True,
                stream_json=True,
            )

        self.assertTrue(restart)

    def test_exit_command_breaks_loop_without_sending(self):
        """/exit in scripted messages stops the loop; subsequent messages are not sent."""
        ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello", "/exit", "Never sent"],
        )

        self.assertEqual(self.proj.send_message.call_count, 1)

    def test_restart_command_returns_true_without_sending(self):
        """/restart returns True so the caller can create a new session."""
        restart, _ = ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["/restart"],
        )

        self.assertTrue(restart)
        self.proj.send_message.assert_not_called()

    def test_json_output_returns_all_turns(self):
        """output_json=True returns a conversation dict with all turns."""
        _, conversation = ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello", "Goodbye"],
            output_json=True,
        )

        self.assertEqual(len(conversation["turns"]), 2)
        self.assertEqual(conversation["turns"][0]["input"], "Hello")
        self.assertEqual(conversation["turns"][1]["input"], "Goodbye")

    def test_json_output_includes_conversation_id_and_url(self):
        """The returned conversation dict includes conversation_id and url."""
        _, conversation = ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=[],
            output_json=True,
        )

        self.assertEqual(conversation["conversation_id"], "conv-123")
        self.assertIn("url", conversation)

    def test_json_output_initial_response_is_first_turn(self):
        """initial_response is prepended as the first turn with input=None."""
        initial = {"response": "Welcome!", "conversation_ended": False}

        _, conversation = ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello"],
            output_json=True,
            initial_response=initial,
        )

        self.assertEqual(len(conversation["turns"]), 2)
        self.assertIsNone(conversation["turns"][0]["input"])
        self.assertEqual(conversation["turns"][0]["response"], "Welcome!")
        self.assertEqual(conversation["turns"][1]["input"], "Hello")

    def test_api_error_is_skipped_and_loop_continues(self):
        """An API error on one turn is absorbed; the next message still sends."""

        self.proj.send_message.side_effect = [
            PlatformAPIError("500"),
            {"response": "Fine now", "conversation_ended": False},
        ]

        ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Bad", "Good"],
        )

        self.assertEqual(self.proj.send_message.call_count, 2)

    def test_json_output_records_error_turn(self):
        """API errors in JSON mode are stored as turns with an 'error' key."""

        self.proj.send_message.side_effect = PlatformAPIError("500 Internal Server Error")

        _, conversation = ChatCommand._run_chat_loop(
            self.proj,
            "conv-123",
            "sandbox",
            input_messages=["Hello"],
            output_json=True,
        )

        self.assertEqual(len(conversation["turns"]), 1)
        self.assertEqual(conversation["turns"][0]["input"], "Hello")
        self.assertIn("error", conversation["turns"][0])


class ChatArgumentsTest(unittest.TestCase):
    """Tests for chat-specific CLI argument parsing."""

    @patch("poly.cli_commands.chat.ChatCommand.chat")
    def test_sip_headers_are_parsed_and_forwarded(self, mock_chat):
        AgentStudioCLI().main(
            [
                "chat",
                "--sip-header",
                "X-Customer-ID=12345",
                "--sip-header",
                "X-Token=part=two",
            ]
        )

        self.assertEqual(
            mock_chat.call_args.kwargs["sip_headers"],
            {"X-Customer-ID": "12345", "X-Token": "part=two"},
        )

    def test_invalid_sip_header_is_rejected(self):
        with self.assertRaises(SystemExit):
            AgentStudioCLI().main(["chat", "--sip-header", "X-Customer-ID"])

    @patch("poly.cli_commands.chat.ChatCommand.chat")
    def test_input_file_lines_are_sent_as_messages(self, mock_chat):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, newline="") as f:
            f.write("Hello\r\nI'd like to book a table\n/exit\n")
        self.addCleanup(os.remove, f.name)

        AgentStudioCLI().main(["chat", "--input-file", f.name])

        self.assertEqual(
            mock_chat.call_args.kwargs["input_messages"],
            ["Hello", "I'd like to book a table", "/exit"],
        )

    @patch("poly.cli_commands.chat.ChatCommand.chat")
    def test_jsonl_reads_stdin_a_line_at_a_time(self, mock_chat):
        received = []
        mock_chat.side_effect = lambda *a, **kw: received.extend(kw["input_messages"])
        with patch("sys.stdin", StringIO("Hello\nWhat time do you open?\n")):
            AgentStudioCLI().main(["chat", "--jsonl"])

        kwargs = mock_chat.call_args.kwargs
        self.assertNotIsInstance(kwargs["input_messages"], list)
        self.assertEqual(received, ["Hello", "What time do you open?"])
        self.assertTrue(kwargs["output_json"] and kwargs["stream_json"])

    def test_jsonl_missing_input_file_prints_one_json_line(self):
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            with self.assertRaises(SystemExit):
                AgentStudioCLI().main(["chat", "--jsonl", "--input-file", "/no/such/file.txt"])

        (line,) = stdout.getvalue().splitlines()
        self.assertFalse(json.loads(line)["success"])

    @patch("poly.cli_commands.chat.ChatCommand.chat")
    def test_keep_open_is_forwarded(self, mock_chat):
        AgentStudioCLI().main(["chat", "--keep-open", "-m", "Hello"])

        self.assertTrue(mock_chat.call_args.kwargs["keep_open"])

    @patch("poly.cli_commands.chat.ChatCommand.chat")
    def test_json_and_jsonl_together_are_refused(self, mock_chat):
        with self.assertRaises(SystemExit) as raised:
            AgentStudioCLI().main(["chat", "--json", "--jsonl", "-m", "Hello"])

        self.assertEqual(raised.exception.code, 2)
        mock_chat.assert_not_called()

    @patch("poly.cli_commands.chat.ChatCommand.chat")
    def test_input_file_dash_reads_stdin(self, mock_chat):
        with patch("sys.stdin", StringIO("Hello\nWhat time do you open?\n")):
            AgentStudioCLI().main(["chat", "--input-file", "-"])

        self.assertEqual(
            mock_chat.call_args.kwargs["input_messages"],
            ["Hello", "What time do you open?"],
        )


class ChatCommandTest(unittest.TestCase):
    """Tests for ChatCommand.chat.

    Covers conversation-id shortcut, JSON session events, and scripted input threading.
    """

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.chat.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.branch_id = "main"
        self.proj.account_id = "test_account"
        self.proj.project_id = "test_project"
        self.proj.create_chat_session.return_value = {
            "conversation_id": "conv-123",
            "response": "Hello!",
            "conversation_ended": False,
        }
        self.proj.send_message.return_value = {"response": "Reply", "conversation_ended": False}
        self.proj.end_chat.return_value = None
        self.proj.get_conversation_url.return_value = "https://example.com/conv-123"
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def test_conversation_id_skips_session_creation(self):
        """When conversation_id is provided, create_chat_session is not called."""
        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            conversation_id="existing-conv",
            input_messages=[],
        )

        self.proj.create_chat_session.assert_not_called()

    def test_no_conversation_id_creates_new_session(self):
        """Without conversation_id, create_chat_session is called to start a session."""
        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            input_messages=[],
        )

        self.proj.create_chat_session.assert_called_once()

    def test_stream_json_prints_greeting_that_ends_the_conversation(self):
        """--jsonl still prints the greeting line when the agent ends the chat on it."""
        self.proj.create_chat_session.return_value = {
            "conversation_id": "conv-123",
            "response": "We're closed, goodbye.",
            "conversation_ended": True,
        }
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            ChatCommand.chat(
                TEST_DIR,
                environment="sandbox",
                input_messages=[],
                output_json=True,
                stream_json=True,
            )

        (line,) = stdout.getvalue().splitlines()
        self.assertEqual(
            json.loads(line),
            {
                "conversation_id": "conv-123",
                "input": None,
                "response": "We're closed, goodbye.",
                "conversation_ended": True,
            },
        )

    def test_sip_headers_are_forwarded_when_creating_session(self):
        sip_headers = {"X-Customer-ID": "12345"}

        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            sip_headers=sip_headers,
            input_messages=[],
        )

        self.proj.create_chat_session.assert_called_once_with(
            "sandbox",
            "chat.polyai",
            None,
            None,
            None,
            sip_headers=sip_headers,
        )

    @patch("poly.cli_commands.chat.json_print")
    def test_json_conv_id_emits_conversations_list(self, mock_json):
        """output_json + conversation_id emits one JSON object with a conversations list."""
        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            conversation_id="existing-conv",
            input_messages=[],
            output_json=True,
        )

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertIn("conversations", payload)
        self.assertEqual(len(payload["conversations"]), 1)
        self.assertEqual(payload["conversations"][0]["conversation_id"], "existing-conv")

    @patch("poly.cli_commands.chat.json_print")
    def test_json_no_conv_id_greeting_is_first_turn_in_conversations(self, mock_json):
        """output_json emits one object; greeting appears as turns[0] inside conversations[0]."""
        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            input_messages=[],
            output_json=True,
        )

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        conv = payload["conversations"][0]
        self.assertEqual(conv["conversation_id"], "conv-123")
        self.assertIsNone(conv["turns"][0]["input"])
        self.assertEqual(conv["turns"][0]["response"], "Hello!")

    def test_scripted_messages_forwarded_to_loop(self):
        """input_messages are forwarded and each one is sent via project.send_message."""
        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            input_messages=["Hi", "Bye"],
        )

        self.assertEqual(self.proj.send_message.call_count, 2)

    def test_only_input_read_as_it_arrives_counts_as_streamed(self):
        """A list (-m, a whole file) can be read ahead for a /restart; a stream can't."""
        for messages, streamed in ((["Hi"], False), (iter(["Hi"]), True)):
            with patch.object(ChatCommand, "_run_chat_loop", return_value=(False, {})) as loop:
                ChatCommand.chat(TEST_DIR, environment="sandbox", input_messages=messages)
            self.assertIs(loop.call_args.kwargs["streaming_input"], streamed)

    def test_push_before_chat_calls_push_project(self):
        """push_before_chat=True calls push_project before creating the chat session."""
        self.proj.push_project.return_value = (True, "Pushed successfully", None)

        ChatCommand.chat(
            TEST_DIR,
            environment="sandbox",
            push_before_chat=True,
            input_messages=[],
        )

        self.proj.push_project.assert_called_once_with(
            force=False,
            skip_validation=False,
            dry_run=False,
            format=False,
        )
        self.proj.create_chat_session.assert_called_once()

    def test_push_failure_exits_without_starting_chat(self):
        """push_before_chat=True exits with code 1 when push fails, without creating a session."""
        self.proj.push_project.return_value = (False, "Something went wrong", None)

        with self.assertRaises(SystemExit) as ctx:
            ChatCommand.chat(
                TEST_DIR,
                environment="sandbox",
                push_before_chat=True,
                input_messages=[],
            )

        self.assertEqual(ctx.exception.code, 1)
        self.proj.create_chat_session.assert_not_called()

    @patch("poly.cli_commands.chat.json_print")
    def test_push_failure_json_emits_error_and_exits(self, mock_json):
        """In JSON mode, a push failure emits an error payload before exiting."""
        self.proj.push_project.return_value = (False, "Something went wrong", None)

        with self.assertRaises(SystemExit):
            ChatCommand.chat(
                TEST_DIR,
                environment="sandbox",
                push_before_chat=True,
                input_messages=[],
                output_json=True,
            )

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertEqual(payload["push"]["success"], False)
        self.assertIn("error", payload["push"])


class _InProcessCompletionFinder(argcomplete.CompletionFinder):
    """argcomplete's finder without its debug stream on fd 9, which pytest's capture uses."""

    def _init_debug_stream(self):
        pass


class CompletionCommandTest(unittest.TestCase):
    """Tests for the completion command."""

    def test_completion_bash_outputs_script(self):
        """poly completion bash prints a non-empty bash completion script."""
        with patch("sys.stdout", new_callable=StringIO) as mock_out:
            CompletionCommand.print_completion("bash")
            output = mock_out.getvalue()
        self.assertTrue(len(output) > 0)

    def test_completion_zsh_outputs_script(self):
        """poly completion zsh prints a non-empty zsh completion script."""
        with patch("sys.stdout", new_callable=StringIO) as mock_out:
            CompletionCommand.print_completion("zsh")
            output = mock_out.getvalue()
        self.assertTrue(len(output) > 0)

    def test_completion_fish_outputs_script(self):
        """poly completion fish prints a non-empty fish completion script."""
        with patch("sys.stdout", new_callable=StringIO) as mock_out:
            CompletionCommand.print_completion("fish")
            output = mock_out.getvalue()
        self.assertTrue(len(output) > 0)

    def test_completion_bash_references_poly(self):
        """bash completion script references the poly command."""
        with patch("sys.stdout", new_callable=StringIO) as mock_out:
            CompletionCommand.print_completion("bash")
            output = mock_out.getvalue()
        self.assertIn("poly", output)

    def test_completion_invalid_shell_rejected_by_parser(self):
        """Parser rejects shell choices outside bash/zsh/fish."""
        with self.assertRaises(SystemExit):
            AgentStudioCLI().main(sys_args=["completion", "powershell"])

    def _complete(self, line: str) -> list[str]:
        """Return what the shell would offer for `line`, as argcomplete computes it."""
        completion_env = {
            "_ARGCOMPLETE": "1",
            "COMP_LINE": line,
            "COMP_POINT": str(len(line)),
            "_ARGCOMPLETE_IFS": "\013",
        }
        with patch.dict(os.environ, completion_env):
            cli = AgentStudioCLI()
            cli.register_commands()
            parser = cli._create_parser()
            output = StringIO()
            _InProcessCompletionFinder()(
                parser,
                output_stream=output,
                exit_method=lambda code: None,
                always_complete_options=False,
            )
        return [completion.strip() for completion in output.getvalue().split("\013")]

    def test_completes_command_names(self):
        """The grouped --help sections must not break completion of command names."""
        self.assertEqual(self._complete("poly sta"), ["status"])

    def test_completes_grouped_subcommand_names(self):
        """branch and functions group their subcommands in --help too."""
        self.assertIn("create", self._complete("poly branch "))
        self.assertIn("execute", self._complete("poly functions "))


class ResolveProjectScopeTest(unittest.TestCase):
    """Tests for resolve_project_scope, used by headless-friendly commands."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.shared.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.region = "us-1"
        self.proj.project_id = "local-project"
        self.proj.branch_id = "local-branch"
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def test_all_explicit_bypasses_local_project(self):
        """When all three are given, the local project is never read."""
        result = resolve_project_scope(TEST_DIR, "eu-1", "explicit-project", "explicit-branch")

        self.assertEqual(result, ("eu-1", "explicit-project", "explicit-branch"))
        self.mock_load.assert_not_called()

    def test_none_given_falls_back_to_local_project(self):
        """With nothing explicit, falls back to the local project config."""
        result = resolve_project_scope(TEST_DIR, None, None, None)

        self.assertEqual(result, ("us-1", "local-project", "local-branch"))
        self.mock_load.assert_called_once_with(TEST_DIR, output_json=False)

    def test_partial_args_exits_with_clear_error(self):
        """Giving only some of the three exits rather than silently mixing sources."""
        with patch("poly.output.console.error") as mock_error:
            with self.assertRaises(SystemExit):
                resolve_project_scope(TEST_DIR, "eu-1", None, None)
            mock_error.assert_called_once()
        self.mock_load.assert_not_called()

    def test_partial_args_json_mode_exits_with_json_error(self):
        """The JSON-output path reports the same error as a JSON payload."""
        with patch("poly.cli_commands.shared.json_print") as mock_json:
            with self.assertRaises(SystemExit):
                resolve_project_scope(TEST_DIR, "eu-1", "explicit-project", None, output_json=True)
            mock_json.assert_called_once()
            self.assertFalse(mock_json.call_args[0][0]["success"])
        self.mock_load.assert_not_called()


class ComputeDiffTest(unittest.TestCase):
    """Tests for the _compute_diff method."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.shared.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def test_no_before_no_after_returns_local_diffs(self):
        """Without before/after, calls get_diffs with empty file_paths."""
        expected = {"file.py": "some diff"}
        self.proj.get_diffs.return_value = expected

        result = compute_diff(TEST_DIR)

        self.proj.get_diffs.assert_called_once_with(file_paths=[])
        self.assertEqual(result, expected)

    def test_no_before_no_after_with_files(self):
        """Without before/after but with files, calls get_diffs with file_paths."""
        expected = {"file.py": "diff"}
        self.proj.get_diffs.return_value = expected

        compute_diff(TEST_DIR, files=["file.py"])

        self.proj.get_diffs.assert_called_once()
        call_kwargs = self.proj.get_diffs.call_args[1]
        self.assertEqual(len(call_kwargs["file_paths"]), 1)

    def test_only_after_finds_previous_version(self):
        """With only after, resolves to previous version and diffs remote versions."""
        versions = [
            {"version_hash": "abc123456xyz"},
            {"version_hash": "def789012xyz"},
        ]
        self.proj.get_deployments.return_value = (versions, {})

        compute_diff(TEST_DIR, after="abc123456")

        self.proj.diff_remote_named_versions.assert_called_once_with(
            before_name="def789012", after_name="abc123456"
        )
        # before is truncated to [:9], after is passed as given by the caller

    def test_only_after_resolves_deployment_hash(self):
        """With only after matching a deployment key, resolves to its hash value."""
        versions = [
            {"version_hash": "abc123456xyz"},
            {"version_hash": "def789012xyz"},
        ]
        deployment_hashes = {"live": "abc123456xyz"}
        self.proj.get_deployments.return_value = (versions, deployment_hashes)

        compute_diff(TEST_DIR, after="live")

        self.proj.diff_remote_named_versions.assert_called_once()
        call_kwargs = self.proj.diff_remote_named_versions.call_args[1]
        # after is resolved from deployment_hashes (full hash), before is truncated to [:9]
        self.assertEqual(call_kwargs["after_name"], "abc123456xyz")
        self.assertEqual(call_kwargs["before_name"], "def789012")

    @patch("poly.output.console.error")
    def test_only_after_version_not_found_exits(self, mock_error):
        """With only after and hash not in versions, reports the error and exits 1."""
        versions = [{"version_hash": "abc123456xyz"}]
        self.proj.get_deployments.return_value = (versions, {})

        with self.assertRaises(SystemExit):
            compute_diff(TEST_DIR, after="zzz999999")

        mock_error.assert_called_once()
        self.assertIn("not found", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_only_after_no_previous_version_exits(self, mock_error):
        """With only after matching the last version, reports the error and exits 1."""
        versions = [{"version_hash": "abc123456xyz"}]
        self.proj.get_deployments.return_value = (versions, {})

        with self.assertRaises(SystemExit):
            compute_diff(TEST_DIR, after="abc123456")

        mock_error.assert_called_once()
        self.assertIn("No previous version", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_only_after_no_versions_exits(self, mock_error):
        """With only after but no versions at all, reports the error and exits 1."""
        self.proj.get_deployments.return_value = ([], {})

        with self.assertRaises(SystemExit):
            compute_diff(TEST_DIR, after="abc123456")

        mock_error.assert_called_once()
        self.assertIn("No versions found", mock_error.call_args[0][0])

    def test_only_before_sets_after_to_local(self):
        """With only before, sets after='local' and diffs remote named versions."""
        compute_diff(TEST_DIR, before="abc123456")

        self.proj.diff_remote_named_versions.assert_called_once_with(
            before_name="abc123456", after_name="local"
        )

    def test_both_before_and_after(self):
        """With both before and after, diffs between the two remote versions."""
        compute_diff(TEST_DIR, before="abc123456", after="def789012")

        self.proj.diff_remote_named_versions.assert_called_once_with(
            before_name="abc123456", after_name="def789012"
        )

    def test_only_after_environment_name_queries_correct_env(self):
        """after='live' should fetch deployments for the live environment, not sandbox."""
        versions = [
            {"version_hash": "abc123456xyz"},
            {"version_hash": "def789012xyz"},
        ]
        deployment_hashes = {"live": "abc123456xyz"}
        self.proj.get_deployments.return_value = (versions, deployment_hashes)

        compute_diff(TEST_DIR, after="live")

        self.proj.get_deployments.assert_called_once_with(client_env="live")

    def test_only_after_staging_queries_pre_release(self):
        """after='staging' reads the pre-release deployments and resolves its active hash."""
        versions = [
            {"version_hash": "abc123456xyz"},
            {"version_hash": "def789012xyz"},
        ]
        self.proj.get_deployments.return_value = (versions, {"pre-release": "abc123456xyz"})

        compute_diff(TEST_DIR, after="staging")

        self.proj.get_deployments.assert_called_once_with(client_env="pre-release")
        self.proj.diff_remote_named_versions.assert_called_once_with(
            before_name="def789012", after_name="abc123456xyz"
        )

    def test_before_and_after_map_staging_and_keep_branch_names(self):
        """--before staging becomes pre-release; branch names keep their case."""
        compute_diff(TEST_DIR, before="Staging", after="My-Feature")

        self.proj.diff_remote_named_versions.assert_called_once_with(
            before_name="pre-release", after_name="My-Feature"
        )


class RevertTest(unittest.TestCase):
    """Tests for the revert CLI method."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.sync.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def test_revert_no_files_reverts_all(self):
        """Calling revert with no files should revert all changes (new default behaviour)."""
        self.proj.revert_changes.return_value = ["file1.yaml"]

        RevertCommand.revert(TEST_DIR, files=[])

        self.proj.revert_changes.assert_called_once_with(file_paths=[])


class ParseFromProjectionJsonTest(unittest.TestCase):
    """Tests for parse_from_projection_json, shared by every projection-carrying flag."""

    def test_bare_projection_object_is_returned_unchanged(self):
        """A plain projection object is already what callers want."""
        self.assertEqual(
            parse_from_projection_json('{"knowledgeBase": {}}', json_errors=False),
            {"knowledgeBase": {}},
        )

    def test_envelope_is_unwrapped_to_the_projection_it_carries(self):
        """API responses wrap the projection in a `projection` key; both forms are accepted."""
        self.assertEqual(
            parse_from_projection_json('{"projection": {"a": 1}}', json_errors=False), {"a": 1}
        )

    def test_no_value_means_no_projection(self):
        """An unset flag leaves the caller to fetch the projection itself."""
        self.assertIsNone(parse_from_projection_json(None, json_errors=False))

    @patch("poly.output.console.error")
    def test_invalid_json_error_names_the_flag_it_came_from(self, mock_error):
        """push takes two projection flags, so the error has to say which one was bad."""
        with self.assertRaises(SystemExit) as ctx:
            parse_from_projection_json(
                "not json", json_errors=False, flag_name="--parent-projection"
            )

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("--parent-projection", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_non_object_json_error_names_the_flag_it_came_from(self, mock_error):
        """Valid JSON that is not an object is rejected against the same flag."""
        with self.assertRaises(SystemExit) as ctx:
            parse_from_projection_json("[1, 2]", json_errors=False, flag_name="--parent-projection")

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("--parent-projection", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_flag_name_defaults_to_from_projection(self, mock_error):
        """Callers that pass no flag name still get an error naming a real flag."""
        with self.assertRaises(SystemExit):
            parse_from_projection_json("not json", json_errors=False)

        self.assertIn("--from-projection", mock_error.call_args[0][0])

    @patch("poly.cli_commands.shared.json_print")
    def test_failure_is_reported_as_json_when_json_errors_is_set(self, mock_json_print):
        """Machine callers get the same message as a JSON failure, not console output."""
        with self.assertRaises(SystemExit):
            parse_from_projection_json(
                "not json", json_errors=True, flag_name="--parent-projection"
            )

        output = mock_json_print.call_args[0][0]
        self.assertFalse(output["success"])
        self.assertIn("--parent-projection", output["error"])


class UnreadableStdin:
    """A stdin that fails the test if anything reads it."""

    def read(self, *args, **kwargs) -> str:
        """Reading is the mistake this stands guard against."""
        raise AssertionError("stdin was read")


class PushStdinProjectionGuardTest(unittest.TestCase):
    """Tests for `poly push` refusing to read two projections from one stdin.

    --from-projection and --parent-projection both accept `-`. Reading both would have
    the first consume the whole stream and the second see EOF, so the combination is
    refused up front instead of failing as unparseable JSON.
    """

    def setUp(self):
        self.mock_load = patch("poly.cli_commands.sync.load_project").start()
        self.project = MagicMock()
        self.project.account_id = "test_account"
        self.project.project_id = "test_project"
        self.mock_load.return_value = self.project
        self.addCleanup(patch.stopall)

    @patch("poly.output.console.error")
    def test_both_projection_flags_reading_stdin_is_refused(self, mock_error):
        """The refusal comes before stdin is touched and before anything is pushed."""
        with patch("sys.stdin", UnreadableStdin()):
            with self.assertRaises(SystemExit) as ctx:
                PushCommand.push(TEST_DIR, from_projection="-", parent_projection="-")

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn(
            "Only one of --from-projection and --parent-projection may read from stdin.",
            mock_error.call_args[0][0],
        )
        self.project.push_project.assert_not_called()

    @patch("poly.cli_commands.sync.json_print")
    def test_the_refusal_is_reported_as_json_in_json_mode(self, mock_json_print):
        """Machine callers get the refusal as a JSON failure."""
        with patch("sys.stdin", UnreadableStdin()):
            with self.assertRaises(SystemExit) as ctx:
                PushCommand.push(
                    TEST_DIR, from_projection="-", parent_projection="-", output_json=True
                )

        self.assertEqual(ctx.exception.code, 1)
        self.assertFalse(mock_json_print.call_args[0][0]["success"])
        self.project.push_project.assert_not_called()

    def test_a_single_flag_may_still_read_stdin(self):
        """One flag reading stdin is fine: the projection is parsed and handed to push."""
        self.project.push_project.return_value = (True, "Dry run completed.", [])

        with patch("sys.stdin", StringIO('{"knowledgeBase": {}}')):
            PushCommand.push(TEST_DIR, dry_run=True, parent_projection="-")

        self.assertEqual(
            self.project.push_project.call_args.kwargs["parent_projection_json"],
            {"knowledgeBase": {}},
        )


class SyncExitCodeTest(unittest.TestCase):
    """Tests that push, pull and diff exit 1 on failure and 0 when there is nothing to do."""

    def setUp(self):
        self.project = MagicMock()
        self.project.account_id = "test_account"
        self.project.project_id = "test_project"
        self.project.branch_id = "BRANCH-1"
        patch("poly.cli_commands.sync.load_project", return_value=self.project).start()
        patch("poly.cli_commands.shared.load_project", return_value=self.project).start()
        self.addCleanup(patch.stopall)

    @patch("poly.output.console.plain")
    @patch("poly.output.console.error")
    def test_failed_push_exits_1(self, mock_error, mock_plain):
        """A push the platform or validation refuses exits 1 without --json."""
        self.project.push_project.return_value = (False, "Validation errors detected", [])

        with self.assertRaises(SystemExit) as ctx:
            PushCommand.push(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Failed to push", mock_error.call_args[0][0])

    @patch("poly.output.console.plain")
    @patch("poly.output.console.error")
    def test_push_with_no_changes_exits_0(self, mock_error, mock_plain):
        """A push with nothing to send says so and is not a failure."""
        self.project.push_project.return_value = (True, "No changes detected", [])

        PushCommand.push(TEST_DIR)

        mock_error.assert_not_called()
        self.assertIn("No changes detected", mock_plain.call_args[0][0])

    @patch("poly.cli_commands.sync.json_print")
    def test_push_with_no_changes_is_a_json_success(self, mock_json_print):
        """JSON mode reports a push with nothing to send as a success."""
        self.project.push_project.return_value = (True, "No changes detected", [])

        PushCommand.push(TEST_DIR, output_json=True)

        self.assertTrue(mock_json_print.call_args[0][0]["success"])

    @patch("poly.output.console.print_file_list")
    def test_pull_with_conflicts_exits_1(self, mock_print_file_list):
        """A pull that leaves merge conflicts lists them and exits 1."""
        self.project.pull_project.return_value = (["topics/a.yaml"], {})

        with self.assertRaises(SystemExit) as ctx:
            PullCommand.pull(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        mock_print_file_list.assert_called_once()

    @patch("poly.cli_commands.sync.json_print")
    def test_diff_with_no_changes_is_a_json_success(self, mock_json_print):
        """JSON mode reports an empty diff as a success."""
        self.project.get_diffs.return_value = {}

        DiffCommand.diff(TEST_DIR, output_json=True)

        self.assertEqual(
            mock_json_print.call_args[0][0], {"success": True, "message": "No changes detected"}
        )

    @patch("poly.cli_commands.sync.json_print")
    def test_validate_json_with_errors_exits_1(self, mock_json_print):
        """JSON mode reports validation errors as a failure and exits 1."""
        self.project.validate_project.return_value = ["topics/a.yaml: name cannot be empty"]

        with self.assertRaises(SystemExit) as ctx:
            ValidateCommand.validate_project(TEST_DIR, output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(
            mock_json_print.call_args[0][0],
            {
                "success": False,
                "valid": False,
                "errors": ["topics/a.yaml: name cannot be empty"],
            },
        )

    @patch("poly.cli_commands.sync.json_print")
    def test_validate_json_without_errors_exits_0(self, mock_json_print):
        """JSON mode reports a valid project as a success."""
        self.project.validate_project.return_value = []

        ValidateCommand.validate_project(TEST_DIR, output_json=True)

        self.assertEqual(
            mock_json_print.call_args[0][0], {"success": True, "valid": True, "errors": []}
        )

    @patch("poly.cli_commands.shared.json_print")
    def test_diff_against_an_unknown_name_exits_1(self, mock_json_print):
        """A --before name that matches nothing is a failure, not an empty diff."""
        self.project.diff_remote_named_versions.side_effect = ValueError(
            "No branch, environment or deployment version named 'typo' was found."
        )

        with self.assertRaises(SystemExit) as ctx:
            DiffCommand.diff(TEST_DIR, before="typo", after="main", output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(
            mock_json_print.call_args[0][0],
            {
                "success": False,
                "error": "No branch, environment or deployment version named 'typo' was found.",
            },
        )


class PrintDeploymentsTest(unittest.TestCase):
    """Tests for the print_deployments CLI method."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.deployments.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.mock_load.return_value = self.proj

        self.versions = [{"version_hash": f"hash{i:05d}xxxx", "name": f"v{i}"} for i in range(15)]
        self.active_hashes = {"sandbox": "hash00000xxxx"}

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.plain")
    def test_no_versions_is_not_an_error(self, mock_plain):
        """Listing an environment with no versions says so and exits 0."""
        self.proj.get_deployments.return_value = ([], {})

        DeploymentsCommand.deployments_list(TEST_DIR)

        self.assertIn("No versions found", mock_plain.call_args[0][0])

    @patch("poly.cli_commands.deployments.json_print")
    def test_no_versions_json_is_an_empty_list(self, mock_json):
        """JSON mode with no versions prints an empty list."""
        self.proj.get_deployments.return_value = ([], {})

        DeploymentsCommand.deployments_list(TEST_DIR, output_json=True)

        self.assertEqual(mock_json.call_args[0][0]["versions"], [])

    @patch("poly.output.console.print_deployments")
    def test_default_call_shows_all(self, mock_print_dep):
        """Default call (no hash, no json, no limit) displays all versions."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        DeploymentsCommand.deployments_list(TEST_DIR)

        mock_print_dep.assert_called_once()
        displayed_versions = mock_print_dep.call_args[0][0]
        self.assertEqual(len(displayed_versions), 15)
        self.assertEqual(displayed_versions[0]["name"], "v0")

    @patch("poly.output.console.print_deployments")
    def test_explicit_limit(self, mock_print_dep):
        """--limit caps the number of displayed versions."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        DeploymentsCommand.deployments_list(TEST_DIR, limit=5)

        displayed_versions = mock_print_dep.call_args[0][0]
        self.assertEqual(len(displayed_versions), 5)

    @patch("poly.cli_commands.deployments.json_print")
    def test_output_json_calls_json_print(self, mock_json_print):
        """print_deployments with output_json=True calls json_print."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        DeploymentsCommand.deployments_list(TEST_DIR, output_json=True)

        mock_json_print.assert_called_once()
        output = mock_json_print.call_args[0][0]
        self.assertIn("versions", output)
        self.assertIn("active_deployment_hashes", output)
        self.assertEqual(len(output["versions"]), 15)

    @patch("poly.output.console.print_deployments")
    def test_hash_sets_offset(self, mock_print_dep):
        """print_deployments with hash finds version index and uses it as offset."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        DeploymentsCommand.deployments_list(TEST_DIR, version_hash="hash00005")

        mock_print_dep.assert_called_once()
        displayed_versions = mock_print_dep.call_args[0][0]
        self.assertEqual(displayed_versions[0]["name"], "v5")

    @patch("poly.output.console.error")
    def test_hash_not_found_calls_error(self, mock_error):
        """print_deployments with unknown hash calls error."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_list(TEST_DIR, version_hash="zzz999999")

        mock_error.assert_called_once()
        self.assertIn("not found", mock_error.call_args[0][0])

    @patch("poly.output.console.print_deployments")
    def test_limit_and_offset_applied(self, mock_print_dep):
        """print_deployments with custom limit and offset slices correctly."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        DeploymentsCommand.deployments_list(TEST_DIR, limit=3, offset=2)

        mock_print_dep.assert_called_once()
        displayed_versions = mock_print_dep.call_args[0][0]
        self.assertEqual(len(displayed_versions), 3)
        self.assertEqual(displayed_versions[0]["name"], "v2")

    @patch("poly.output.console.print_deployments")
    def test_details_passed_through(self, mock_print_dep):
        """print_deployments with details=True passes it to the console function."""
        self.proj.get_deployments.return_value = (self.versions, self.active_hashes)

        DeploymentsCommand.deployments_list(TEST_DIR, details=True)

        mock_print_dep.assert_called_once()
        call_kwargs = mock_print_dep.call_args[1]
        self.assertTrue(call_kwargs["details"])


def _make_version(index: int, env: str = "sandbox") -> dict:
    """Build a realistic deployment version dict for tests."""
    return {
        "id": f"dep-{index}",
        "version_hash": f"hash{index:05d}xxxx",
        "created_at": f"Mon, 28 Apr 2026 14:{index:02d}:00 GMT",
        "created_by": "user@example.com",
        "artifact_version": str(40 + index),
        "function_deployment_version": str(index),
        "client_env": env,
        "deployment_metadata": {
            "deployment_type": "manual",
            "deployment_message": f"Deploy {index}",
        },
    }


class DeploymentsShowTest(unittest.TestCase):
    """Tests for the deployments_show CLI method."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.deployments.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.using_simplified_deployments = False
        self.mock_load.return_value = self.proj

        # Sandbox versions: [v0(newest), v1, v2, v3, v4(oldest)]
        self.sandbox_versions = [_make_version(i) for i in range(5)]
        self.active_hashes = {"sandbox": "hash00000xxxx"}

    def tearDown(self):
        patch.stopall()

    # ── Error cases ──────────────────────────────────────────────────

    @patch("poly.output.console.error")
    def test_no_versions_calls_error(self, mock_error):
        """When the project has no versions, error is called."""
        self.proj.get_deployments.return_value = ([], {})

        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_show(TEST_DIR, version_hash="hash00000")

        mock_error.assert_called_once()
        self.assertIn("No versions found", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_hash_not_found_calls_error(self, mock_error):
        """When the version hash doesn't match any version, error is called."""
        self.proj.get_deployments.return_value = (self.sandbox_versions, self.active_hashes)

        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_show(TEST_DIR, version_hash="zzz999999")

        mock_error.assert_called_once()
        self.assertIn("not found", mock_error.call_args[0][0])

    # ── JSON output structure ────────────────────────────────────────

    @patch("poly.cli_commands.deployments.json_print")
    def test_json_output_contains_required_keys(self, mock_json):
        """JSON output includes success, deployment, active_deployment_hashes, included."""
        self.proj.get_deployments.return_value = (self.sandbox_versions, self.active_hashes)

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="hash00000", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertIn("deployment", payload)
        self.assertIn("active_deployment_hashes", payload)
        self.assertIn("included_deployments", payload)

    @patch("poly.cli_commands.deployments.json_print")
    def test_json_deployment_matches_target_version(self, mock_json):
        """The deployment field in JSON output matches the requested version."""
        self.proj.get_deployments.return_value = (self.sandbox_versions, self.active_hashes)

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="hash00002", output_json=True)

        payload = mock_json.call_args[0][0]
        self.assertEqual(payload["deployment"]["id"], "dep-2")
        self.assertEqual(payload["deployment"]["version_hash"], "hash00002xxxx")

    # ── Sandbox included deployments ─────────────────────────────────

    @patch("poly.cli_commands.deployments.json_print")
    def test_sandbox_target_with_predecessor(self, mock_json):
        """In sandbox, included = sandbox[target:predecessor].

        sandbox: [v0, v1, v2, v3, v4]
        target = v1, predecessor = v2 (next in list)
        included = sandbox[1:2] = [v1]
        """
        self.proj.get_deployments.return_value = (self.sandbox_versions, {})

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="hash00001", output_json=True)

        payload = mock_json.call_args[0][0]
        included_ids = [d["id"] for d in payload["included_deployments"]]
        self.assertEqual(included_ids, ["dep-1"])

    @patch("poly.cli_commands.deployments.json_print")
    def test_sandbox_last_version_no_predecessor(self, mock_json):
        """The oldest sandbox version has no predecessor — included is just itself.

        sandbox: [v0, v1, v2, v3, v4]
        target = v4, no predecessor → included = sandbox[4:] = [v4]
        """
        self.proj.get_deployments.return_value = (self.sandbox_versions, {})

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="hash00004", output_json=True)

        payload = mock_json.call_args[0][0]
        included_ids = [d["id"] for d in payload["included_deployments"]]
        self.assertEqual(included_ids, ["dep-4"])

    # ── Cross-env (pre-release/live) included deployments ────────────

    @patch("poly.cli_commands.deployments.json_print")
    def test_live_resolves_included_from_sandbox(self, mock_json):
        """For live, included deployments are resolved from sandbox history.

        sandbox: [v0, v1, v2, v3, v4]
        live:    [v0(promoted), v3(promoted)]
        target = v0, predecessor in live = v3
        → look up in sandbox: v0 at idx 0, v3 at idx 3
        → included = sandbox[0:3] = [v0, v1, v2]
        """
        live_versions = [
            _make_version(0, env="live"),
            _make_version(3, env="live"),
        ]
        self.proj.get_deployments.side_effect = [
            (live_versions, {"live": "hash00000xxxx"}),
            (self.sandbox_versions, {}),
        ]

        DeploymentsCommand.deployments_show(
            TEST_DIR, version_hash="hash00000", environment="live", output_json=True
        )

        payload = mock_json.call_args[0][0]
        included_ids = [d["id"] for d in payload["included_deployments"]]
        self.assertEqual(included_ids, ["dep-0", "dep-1", "dep-2"])

    @patch("poly.cli_commands.deployments.json_print")
    def test_live_first_deployment_includes_all_sandbox(self, mock_json):
        """First deployment in live has no predecessor — included is everything from target onward.

        sandbox: [v0, v1, v2, v3, v4]
        live:    [v2(promoted)]  (first ever live deployment)
        target = v2, no predecessor
        → included = sandbox[2:] = [v2, v3, v4]
        """
        live_versions = [_make_version(2, env="live")]
        self.proj.get_deployments.side_effect = [
            (live_versions, {"live": "hash00002xxxx"}),
            (self.sandbox_versions, {}),
        ]

        DeploymentsCommand.deployments_show(
            TEST_DIR, version_hash="hash00002", environment="live", output_json=True
        )

        payload = mock_json.call_args[0][0]
        included_ids = [d["id"] for d in payload["included_deployments"]]
        self.assertEqual(included_ids, ["dep-2", "dep-3", "dep-4"])

    @patch("poly.cli_commands.deployments.json_print")
    def test_live_adjacent_versions_includes_only_target(self, mock_json):
        """When live target and predecessor are adjacent in sandbox, included is just target.

        sandbox: [v0, v1, v2, v3, v4]
        live:    [v1(promoted), v2(promoted)]
        target = v1, predecessor in live = v2
        → included = sandbox[1:2] = [v1]
        """
        live_versions = [
            _make_version(1, env="live"),
            _make_version(2, env="live"),
        ]
        self.proj.get_deployments.side_effect = [
            (live_versions, {"live": "hash00001xxxx"}),
            (self.sandbox_versions, {}),
        ]

        DeploymentsCommand.deployments_show(
            TEST_DIR, version_hash="hash00001", environment="live", output_json=True
        )

        payload = mock_json.call_args[0][0]
        included_ids = [d["id"] for d in payload["included_deployments"]]
        self.assertEqual(included_ids, ["dep-1"])

    # ── Environment routing ──────────────────────────────────────────

    @patch("poly.cli_commands.deployments.json_print")
    def test_non_sandbox_env_fetches_sandbox_separately(self, mock_json):
        """For non-sandbox envs, get_deployments is called twice: env + sandbox."""
        live_versions = [_make_version(0, env="live")]
        self.proj.get_deployments.side_effect = [
            (live_versions, {}),
            (self.sandbox_versions, {}),
        ]

        DeploymentsCommand.deployments_show(
            TEST_DIR, version_hash="hash00000", environment="live", output_json=True
        )

        calls = self.proj.get_deployments.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].kwargs["client_env"], "live")
        self.assertEqual(calls[1].kwargs["client_env"], "sandbox")

    @patch("poly.cli_commands.deployments.json_print")
    def test_sandbox_env_does_not_fetch_twice(self, mock_json):
        """For sandbox, get_deployments is only called once."""
        self.proj.get_deployments.return_value = (self.sandbox_versions, {})

        DeploymentsCommand.deployments_show(
            TEST_DIR, version_hash="hash00000", environment="sandbox", output_json=True
        )

        self.proj.get_deployments.assert_called_once_with(client_env="sandbox")

    # ── Rich output path ─────────────────────────────────────────────

    @patch("poly.output.console.print_deployment_show")
    def test_rich_output_calls_print_deployment_show(self, mock_show):
        """Without output_json, the rich console function is called."""
        self.proj.get_deployments.return_value = (self.sandbox_versions, self.active_hashes)

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="hash00000")

        mock_show.assert_called_once()
        args = mock_show.call_args[0]
        self.assertEqual(args[0]["id"], "dep-0")
        self.assertEqual(args[1], self.active_hashes)

    # ── Hash prefix truncation ───────────────────────────────────────

    @patch("poly.cli_commands.deployments.json_print")
    def test_long_hash_is_truncated_to_nine_chars(self, mock_json):
        """A hash longer than 9 characters still matches via its 9-char prefix."""
        self.proj.get_deployments.return_value = (self.sandbox_versions, {})

        DeploymentsCommand.deployments_show(
            TEST_DIR, version_hash="hash00001xxxx_extra", output_json=True
        )

        payload = mock_json.call_args[0][0]
        self.assertEqual(payload["deployment"]["id"], "dep-1")


class DeploymentsPromoteTest(unittest.TestCase):
    """Tests for AgentStudioCLI.deployments_promote."""

    VERSIONS = [
        {
            "id": "dep-1",
            "version_hash": "abc123456xyz",
            "deployment_metadata": {"deployment_message": "initial release"},
        },
        {
            "id": "dep-2",
            "version_hash": "def789012xyz",
            "deployment_metadata": {"deployment_message": "hotfix"},
        },
    ]
    ACTIVE_HASHES = {"sandbox": "abc123456xyz", "pre-release": "def789012xyz"}

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.deployments.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.using_simplified_deployments = False
        self.proj.get_deployments.return_value = (list(self.VERSIONS), dict(self.ACTIVE_HASHES))
        self.proj.promote_deployment.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_happy_path_json(self, mock_json):
        """Promote with --json prints success and calls promote_deployment."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="abc123456",
            to_env="pre-release",
            message="ship it",
            force=True,
            output_json=True,
        )

        self.proj.promote_deployment.assert_called_once_with(
            "dep-1", "pre-release", message="ship it"
        )
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["from_hash"], "abc123456xyz")
        self.assertIn("included_deployments", payload)

    @patch("poly.output.console.success")
    def test_promote_happy_path_force(self, mock_success):
        """Promote with --force skips confirmation and prints success."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="abc123456",
            to_env="pre-release",
            message="ship it",
            force=True,
            output_json=False,
        )

        self.proj.promote_deployment.assert_called_once()
        mock_success.assert_called_once()

    def test_promote_to_live_searches_pre_release_and_sandbox(self):
        """Promoting to live fetches pre-release then sandbox for linear history."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="def789012",
            to_env="live",
            force=True,
            output_json=True,
        )

        calls = self.proj.get_deployments.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], ("pre-release",))
        self.assertEqual(calls[1][0], ("sandbox",))

    def test_promote_to_pre_release_searches_sandbox(self):
        """Promoting to pre-release fetches deployments from sandbox."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="abc123456",
            to_env="pre-release",
            force=True,
            output_json=True,
        )

        self.proj.get_deployments.assert_called_once_with("sandbox")

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_rollback_returns_reverted_deployments(self, mock_json):
        """Promoting to an older version returns the deployments being reverted.

        sandbox: [dep-1(newest), dep-2(oldest)]
        active pre-release = dep-1 (newer), promoting dep-2 (older)
        → rollback: included = sandbox[0:1] = [dep-1] (the version being reverted)
        """
        active = {"sandbox": "abc123456xyz", "pre-release": "abc123456xyz"}
        self.proj.get_deployments.return_value = (list(self.VERSIONS), active)

        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="def789012",
            to_env="pre-release",
            force=True,
            output_json=True,
        )

        payload = mock_json.call_args[0][0]
        included_ids = [d["id"] for d in payload["included_deployments"]]
        self.assertEqual(included_ids, ["dep-1"])

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_resolves_env_name_to_hash(self, mock_json):
        """Passing an env name like 'sandbox' resolves via active_deployment_hashes."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="sandbox",
            to_env="pre-release",
            force=True,
            output_json=True,
        )

        # sandbox -> abc123456xyz -> matches dep-1
        self.proj.promote_deployment.assert_called_once_with(
            "dep-1", "pre-release", message="initial release"
        )

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_not_found_json(self, mock_json):
        """Promote with unknown hash prints error JSON and exits."""
        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_promote(
                TEST_DIR,
                from_deployment="zzz999999",
                to_env="pre-release",
                force=True,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("not found", payload["error"])

    @patch("poly.output.console.error")
    def test_promote_not_found_rich(self, mock_error):
        """Promote with unknown hash prints error and exits."""
        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_promote(
                TEST_DIR,
                from_deployment="zzz999999",
                to_env="pre-release",
                force=True,
                output_json=False,
            )

        mock_error.assert_called_once()
        self.assertIn("not found", mock_error.call_args[0][0])

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_api_error_json(self, mock_json):
        """API exception during promote prints error JSON and exits."""
        self.proj.promote_deployment.side_effect = RuntimeError("API down")

        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_promote(
                TEST_DIR,
                from_deployment="abc123456",
                to_env="pre-release",
                force=True,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("API down", payload["error"])

    @patch("poly.output.console.error")
    def test_promote_api_error_rich(self, mock_error):
        """API exception during promote prints error and exits."""
        self.proj.promote_deployment.side_effect = RuntimeError("API down")

        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_promote(
                TEST_DIR,
                from_deployment="abc123456",
                to_env="pre-release",
                force=True,
                output_json=False,
            )

        mock_error.assert_called_once()
        self.assertIn("API down", mock_error.call_args[0][0])

    @patch("questionary.confirm")
    @patch("poly.output.console.warning")
    def test_promote_user_aborts_confirmation(self, mock_warning, mock_confirm):
        """User declining confirmation aborts with exit 0."""
        mock_confirm.return_value.ask.return_value = False

        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_promote(
                TEST_DIR,
                from_deployment="abc123456",
                to_env="pre-release",
                force=False,
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 0)
        mock_warning.assert_called_once()
        self.proj.promote_deployment.assert_not_called()

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_uses_deployment_message_when_no_message_provided(self, mock_json):
        """When --message is not given, the existing deployment_message is used."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="abc123456",
            to_env="pre-release",
            message=None,
            force=True,
            output_json=True,
        )

        self.proj.promote_deployment.assert_called_once_with(
            "dep-1", "pre-release", message="initial release"
        )

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_custom_message_overrides_deployment_message(self, mock_json):
        """When --message is provided, it overrides the deployment_message."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="abc123456",
            to_env="pre-release",
            message="custom notes",
            force=True,
            output_json=True,
        )

        self.proj.promote_deployment.assert_called_once_with(
            "dep-1", "pre-release", message="custom notes"
        )

    @patch("poly.cli_commands.deployments.json_print")
    def test_dry_run_is_a_json_success_without_calling_api(self, mock_json):
        """A promote dry run reports success and does not promote."""
        DeploymentsCommand.deployments_promote(
            TEST_DIR,
            from_deployment="abc123456",
            to_env="pre-release",
            output_json=True,
            dry_run=True,
        )

        self.proj.promote_deployment.assert_not_called()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertTrue(payload["dry_run"])


class DeploymentsRollbackTest(unittest.TestCase):
    """Tests for AgentStudioCLI.deployments_rollback."""

    VERSIONS = [
        {
            "id": "dep-1",
            "version_hash": "abc123456xyz",
            "deployment_metadata": {"deployment_message": "initial release"},
        },
        {
            "id": "dep-2",
            "version_hash": "def789012xyz",
            "deployment_metadata": {"deployment_message": "hotfix"},
        },
    ]
    ACTIVE_HASHES = {"sandbox": "abc123456xyz"}

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.deployments.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.using_simplified_deployments = False
        self.proj.get_deployments.return_value = (list(self.VERSIONS), dict(self.ACTIVE_HASHES))
        self.proj.rollback_deployment.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.cli_commands.deployments.json_print")
    def test_rollback_happy_path_json(self, mock_json):
        """Rollback with --json prints success and calls rollback_deployment."""
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="def789012",
            message="revert",
            force=True,
            output_json=True,
        )

        self.proj.rollback_deployment.assert_called_once_with("dep-2", message="revert")
        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["target_hash"], "def789012xyz")
        self.assertEqual(payload["message"], "revert")
        self.assertIn("reverted_deployments", payload)

    @patch("poly.output.console.success")
    def test_rollback_happy_path_force(self, mock_success):
        """Rollback with --force skips confirmation and prints success."""
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="def789012",
            message="revert",
            force=True,
            output_json=False,
        )

        self.proj.rollback_deployment.assert_called_once()
        mock_success.assert_called_once()

    def test_rollback_always_searches_sandbox(self):
        """Rollback always fetches deployments from sandbox."""
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="abc123456",
            force=True,
            output_json=True,
        )

        self.proj.get_deployments.assert_called_once_with("sandbox")

    @patch("poly.cli_commands.deployments.json_print")
    def test_rollback_resolves_env_name_to_hash(self, mock_json):
        """Passing 'sandbox' as deployment resolves via active_deployment_hashes."""
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="sandbox",
            force=True,
            output_json=True,
        )

        # sandbox -> abc123456xyz -> matches dep-1
        self.proj.rollback_deployment.assert_called_once_with("dep-1", message="initial release")

    @patch("poly.cli_commands.deployments.json_print")
    def test_rollback_not_found_json(self, mock_json):
        """Rollback with unknown hash prints error JSON and exits."""
        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_rollback(
                TEST_DIR,
                deployment="zzz999999",
                force=True,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("not found", payload["error"])

    @patch("poly.output.console.error")
    def test_rollback_not_found_rich(self, mock_error):
        """Rollback with unknown hash prints error and exits."""
        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_rollback(
                TEST_DIR,
                deployment="zzz999999",
                force=True,
                output_json=False,
            )

        mock_error.assert_called_once()
        self.assertIn("not found", mock_error.call_args[0][0])

    @patch("poly.cli_commands.deployments.json_print")
    def test_rollback_api_error_json(self, mock_json):
        """API exception during rollback prints error JSON and exits."""
        self.proj.rollback_deployment.side_effect = RuntimeError("timeout")

        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_rollback(
                TEST_DIR,
                deployment="abc123456",
                force=True,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("timeout", payload["error"])

    @patch("poly.output.console.error")
    def test_rollback_api_error_rich(self, mock_error):
        """API exception during rollback prints error and exits."""
        self.proj.rollback_deployment.side_effect = RuntimeError("timeout")

        with self.assertRaises(SystemExit):
            DeploymentsCommand.deployments_rollback(
                TEST_DIR,
                deployment="abc123456",
                force=True,
                output_json=False,
            )

        mock_error.assert_called_once()
        self.assertIn("timeout", mock_error.call_args[0][0])

    @patch("questionary.confirm")
    @patch("poly.output.console.warning")
    def test_rollback_user_aborts_confirmation(self, mock_warning, mock_confirm):
        """User declining confirmation aborts with exit 0."""
        mock_confirm.return_value.ask.return_value = False

        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_rollback(
                TEST_DIR,
                deployment="abc123456",
                force=False,
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 0)
        mock_warning.assert_called_once()
        self.proj.rollback_deployment.assert_not_called()

    @patch("poly.cli_commands.deployments.json_print")
    def test_rollback_uses_deployment_message_when_no_message_provided(self, mock_json):
        """When --message is not given, the existing deployment_message is used."""
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="abc123456",
            message=None,
            force=True,
            output_json=True,
        )

        self.proj.rollback_deployment.assert_called_once_with("dep-1", message="initial release")

    @patch("poly.cli_commands.deployments.json_print")
    def test_rollback_custom_message_overrides_deployment_message(self, mock_json):
        """When --message is provided, it overrides the deployment_message."""
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="abc123456",
            message="emergency fix",
            force=True,
            output_json=True,
        )

        self.proj.rollback_deployment.assert_called_once_with("dep-1", message="emergency fix")

    # ── Dry run ──────────────────────────────────────────────────────

    @patch("poly.cli_commands.deployments.json_print")
    def test_dry_run_shows_reverted_without_calling_api(self, mock_json):
        """Dry run shows reverted deployments but does not call rollback_deployment.

        versions: [dep-1(newest, active sandbox), dep-2(oldest)]
        Rolling back to dep-2 → dep-1 is reverted.
        """
        DeploymentsCommand.deployments_rollback(
            TEST_DIR,
            deployment="def789012",
            output_json=True,
            dry_run=True,
        )

        self.proj.rollback_deployment.assert_not_called()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["success"])
        self.assertEqual(payload["target_hash"], "def789012xyz")
        reverted_ids = [d["id"] for d in payload["reverted_deployments"]]
        self.assertEqual(reverted_ids, ["dep-1"])


class InitProjectTest(unittest.TestCase):
    """Tests for the init_project interactive selection flow."""

    @patch("poly.cli_commands.project.AgentStudioProject.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_init_with_explicit_ids_looks_up_project_name(self, mock_iface_cls, mock_init):
        """When all IDs are provided, project name is looked up by project_id key."""
        api = mock_iface_cls.return_value
        api.get_projects.return_value = {"proj_1": "My Project"}
        mock_init.return_value = (MagicMock(), None)

        InitCommand.init_project(
            TEST_DIR, region="eu-west-1", account_id="acc_1", project_id="proj_1"
        )

        mock_init.assert_called_once()
        self.assertEqual(mock_init.call_args[1]["project_name"], "My Project")

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_init_exits_when_no_accounts(self, mock_iface_cls):
        """When get_accounts returns empty dict, init exits with error."""
        api = mock_iface_cls.return_value
        api.get_accounts.return_value = {}

        with self.assertRaises(SystemExit) as ctx:
            InitCommand.init_project(TEST_DIR, region="eu-west-1")

        self.assertEqual(ctx.exception.code, 1)

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_init_exits_when_no_projects_json_mode(self, mock_iface_cls):
        """When get_projects returns empty dict in JSON mode, init exits with error."""
        api = mock_iface_cls.return_value
        api.get_accounts.return_value = {"acc_1": "Only Account"}
        api.get_projects.return_value = {}

        with self.assertRaises(SystemExit) as ctx:
            InitCommand.init_project(
                TEST_DIR, region="eu-west-1", account_id="acc_1", output_json=True
            )

        self.assertEqual(ctx.exception.code, 1)

    @patch("questionary.confirm")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_init_offers_create_when_no_projects(self, mock_iface_cls, mock_confirm):
        """When get_projects returns empty dict, user is offered to create a project."""
        api = mock_iface_cls.return_value
        api.get_accounts.return_value = {"acc_1": "Only Account"}
        api.get_projects.return_value = {}
        mock_confirm.return_value.ask.return_value = False

        InitCommand.init_project(TEST_DIR, region="eu-west-1")

        mock_confirm.assert_called_once()

    @patch("poly.cli_commands.project.ProjectCommand.create_project")
    @patch("questionary.confirm")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_init_delegates_to_create_project_when_accepted(
        self, mock_iface_cls, mock_confirm, mock_create
    ):
        """When user accepts create prompt, create_project is called."""
        api = mock_iface_cls.return_value
        api.get_accounts.return_value = {"acc_1": "Only Account"}
        api.get_projects.return_value = {}
        mock_confirm.return_value.ask.return_value = True

        InitCommand.init_project(TEST_DIR, region="eu-west-1")

        mock_create.assert_called_once_with(
            TEST_DIR, region="eu-west-1", account_id="acc_1", output_json=False
        )


class ListProjectsTest(unittest.TestCase):
    """Tests for the list project command."""

    @patch("poly.cli_commands.project.json_print")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_json_rows_carry_the_agent_id_as_project_id(self, mock_iface_cls, mock_json_print):
        """The API names the id agentId; the row must not come out with a null project_id."""
        mock_iface_cls.return_value.list_agents.return_value = [
            {
                "agentId": "AGENT-1",
                "agentName": "My First Agent",
                "updatedAt": "2026-11-03T19:06:16Z",
                "branchCount": 2,
            }
        ]

        ProjectCommand.list_projects(region="us-1", account_id="acc-456", output_json=True)

        mock_json_print.assert_called_once_with(
            {
                "success": True,
                "agents": [
                    {
                        "project_id": "AGENT-1",
                        "agent_name": "My First Agent",
                        "updated_at": "2026-11-03T19:06:16Z",
                        "branch_count": 2,
                    }
                ],
            }
        )


class CreateProjectTest(unittest.TestCase):
    """Tests for the create project command."""

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_non_interactive_creates_project_and_inits(self, mock_iface_cls, mock_init):
        """create project with all args provided creates the project and inits locally."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.create_project.return_value = {"id": "proj-123", "name": "my-project"}

        ProjectCommand.create_project(
            TEST_DIR,
            region="us-1",
            account_id="acc-456",
            project_name="my-project",
            project_id="proj-123",
            output_json=False,
        )

        mock_iface.create_project.assert_called_once_with(
            "us-1",
            "acc-456",
            "my-project",
            "proj-123",
            "Hello, how can I help you?",
            None,
        )
        mock_init.assert_called_once_with(
            TEST_DIR,
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            output_json=False,
        )

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.text")
    @patch("questionary.select")
    def test_interactive_flow_selects_region_account_and_name(
        self, mock_select, mock_text, mock_iface_cls, mock_init
    ):
        """create project with no args probes regions, prompts account/name/id."""
        mock_select.return_value.ask.side_effect = ["us-1", "acc-789"]
        mock_text.return_value.ask.side_effect = ["new-project", "new-project"]

        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1", "euw-1"]
        mock_iface.get_accounts.return_value = {"acc-789": "My Account", "acc-456": "Other"}
        mock_iface.create_project.return_value = {"id": "proj-001", "name": "new-project"}

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_iface.get_accessible_regions.assert_called_once()
        mock_iface.get_accounts.assert_called_once_with("us-1")
        mock_iface.create_project.assert_called_once_with(
            "us-1",
            "acc-789",
            "new-project",
            "new-project",
            "Hello, how can I help you?",
            None,
        )
        mock_init.assert_called_once_with(
            TEST_DIR,
            region="us-1",
            account_id="acc-789",
            project_id="proj-001",
            output_json=False,
        )

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.select")
    @patch("questionary.text")
    def test_auto_selects_single_region_and_account(
        self, mock_text, mock_select, mock_iface_cls, mock_init
    ):
        """create project auto-selects when only one region and one account."""
        mock_text.return_value.ask.side_effect = ["new-project", "new-project"]

        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1"]
        mock_iface.get_accounts.return_value = {"acc-789": "My Account"}
        mock_iface.create_project.return_value = {"id": "proj-001", "name": "new-project"}

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_select.assert_not_called()
        mock_iface.create_project.assert_called_once_with(
            "us-1",
            "acc-789",
            "new-project",
            "new-project",
            "Hello, how can I help you?",
            None,
        )

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_json_mode_requires_all_args(self, mock_iface_cls):
        """create project --json without all args exits with error."""
        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.create_project(
                TEST_DIR,
                region="us-1",
                account_id=None,
                project_name=None,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface_cls.return_value.create_project.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.select")
    def test_user_cancels_region_selection(self, mock_select, mock_iface_cls, mock_init):
        """create project returns early when user cancels region selection."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1", "euw-1"]
        mock_select.return_value.ask.return_value = None

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_iface.create_project.assert_not_called()
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.select")
    def test_user_cancels_account_selection(self, mock_select, mock_iface_cls, mock_init):
        """create project returns early when user cancels account selection."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1", "euw-1"]
        mock_iface.get_accounts.return_value = {"acc-100": "Acme Corp", "acc-200": "Other"}
        mock_select.return_value.ask.side_effect = ["us-1", None]

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_iface.create_project.assert_not_called()
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.text")
    @patch("questionary.select")
    def test_user_cancels_project_name_entry(
        self, mock_select, mock_text, mock_iface_cls, mock_init
    ):
        """create project returns early when user enters empty project name."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1", "euw-1"]
        mock_iface.get_accounts.return_value = {"acc-200": "My Account", "acc-300": "Other"}
        mock_select.return_value.ask.side_effect = ["us-1", "acc-200"]
        mock_text.return_value.ask.return_value = ""

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_iface.create_project.assert_not_called()
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_api_error_during_creation_reports_failure(self, mock_iface_cls, mock_init):
        """create project reports error and exits when API call fails."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.create_project.side_effect = RuntimeError("API is down")

        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.create_project(
                TEST_DIR,
                region="us-1",
                account_id="acc-300",
                project_name="bad-project",
                project_id="bad-project",
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface.create_project.assert_called_once()
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_api_error_in_json_mode_returns_error_json(self, mock_iface_cls, mock_init):
        """create project --json exits with error JSON when API call fails."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.create_project.side_effect = RuntimeError("Server error")

        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.create_project(
                TEST_DIR,
                region="us-1",
                account_id="acc-400",
                project_name="failing-project",
                project_id="failing-project",
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.select")
    def test_no_accounts_found_exits(self, mock_select, mock_iface_cls, mock_init):
        """create project exits when no accounts exist for the region."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1", "euw-1"]
        mock_iface.get_accounts.return_value = {}
        mock_select.return_value.ask.return_value = "us-1"

        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.create_project(
                TEST_DIR,
                region=None,
                account_id=None,
                project_name=None,
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface.create_project.assert_not_called()
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_no_project_id_in_response_does_not_init(self, mock_iface_cls, mock_init):
        """create project exits when API response has no project ID."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.create_project.return_value = {"id": None, "name": "orphan"}

        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.create_project(
                TEST_DIR,
                region="us-1",
                account_id="acc-500",
                project_name="orphan",
                project_id="orphan",
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_init.assert_not_called()

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.text")
    def test_project_name_is_stripped(self, mock_text, mock_iface_cls, mock_init):
        """create project strips whitespace from interactively entered project name."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["euw-1"]
        mock_iface.get_accounts.return_value = {"acc-600": "My Account"}
        mock_iface.create_project.return_value = {"id": "proj-007", "name": "spaced-name"}
        mock_text.return_value.ask.side_effect = ["  spaced-name  ", "spaced-name"]

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_iface.create_project.assert_called_once_with(
            "euw-1",
            "acc-600",
            "spaced-name",
            "spaced-name",
            "Hello, how can I help you?",
            None,
        )

    @patch("poly.cli_commands.project.InitCommand.init_project")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.text")
    def test_project_id_defaults_to_slugified_name(self, mock_text, mock_iface_cls, mock_init):
        """create project ID prompt defaults to lowercase hyphenated version of the name."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_accessible_regions.return_value = ["us-1"]
        mock_iface.get_accounts.return_value = {"acc-1": "Acme"}
        mock_iface.create_project.return_value = {"id": "my-new-project", "name": "My New Project"}
        mock_text.return_value.ask.side_effect = ["My New Project", "my-new-project"]

        ProjectCommand.create_project(
            TEST_DIR,
            region=None,
            account_id=None,
            project_name=None,
            output_json=False,
        )

        mock_iface.create_project.assert_called_once_with(
            "us-1",
            "acc-1",
            "My New Project",
            "my-new-project",
            "Hello, how can I help you?",
            None,
        )


class DeleteProjectTest(unittest.TestCase):
    """Tests for the delete project command."""

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_non_interactive_delete_with_force_succeeds(self, mock_iface_cls):
        """delete project with all args and force=True skips confirmation and deletes."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}

        ProjectCommand.delete_project(
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            force=True,
            output_json=False,
        )

        mock_iface.delete_project.assert_called_once_with("us-1", "proj-123")

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_json_mode_requires_all_args(self, mock_iface_cls):
        """delete project --json without all args exits with error."""
        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.delete_project(
                region="us-1",
                account_id=None,
                project_id=None,
                force=False,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface_cls.return_value.delete_project.assert_not_called()

    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.confirm")
    def test_interactive_confirm_false_cancels_delete(self, mock_confirm, mock_iface_cls):
        """delete project returns early when user declines confirmation prompt."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}
        mock_confirm.return_value.ask.return_value = False

        ProjectCommand.delete_project(
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            force=False,
            output_json=False,
        )

        mock_iface.delete_project.assert_not_called()

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_api_failure_surfaces_error(self, mock_iface_cls):
        """delete project exits with error when the API call fails."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}
        mock_iface.delete_project.side_effect = RuntimeError("Server exploded")

        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.delete_project(
                region="us-1",
                account_id="acc-456",
                project_id="proj-123",
                force=True,
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface.delete_project.assert_called_once()

    @patch("poly.cli_commands.project.json_print")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_json_mode_outputs_success_payload(self, mock_iface_cls, mock_json_print):
        """delete project --json outputs success JSON with project_id."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}

        ProjectCommand.delete_project(
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            force=True,
            output_json=True,
        )

        mock_iface.delete_project.assert_called_once_with("us-1", "proj-123")
        mock_json_print.assert_called_with({"success": True, "project_id": "proj-123"})


class DuplicateProjectTest(unittest.TestCase):
    """Tests for the duplicate project command."""

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_non_interactive_duplicate_with_all_args_succeeds(self, mock_iface_cls):
        """duplicate project with all args provided creates the duplicate."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}
        mock_iface.duplicate_project.return_value = {"id": "proj-copy", "name": "My Copy"}
        mock_iface.get_project.return_value = {"config": {"deployment_mode": "releases"}}

        ProjectCommand.duplicate_project(
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            new_name="My Copy",
            new_project_id="proj-copy",
            output_json=False,
        )

        mock_iface.duplicate_project.assert_called_once_with(
            "us-1", "proj-123", "My Copy", "proj-copy"
        )

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_json_mode_requires_all_args_including_name(self, mock_iface_cls):
        """duplicate project --json without --name exits with error."""
        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.duplicate_project(
                region="us-1",
                account_id="acc-456",
                project_id="proj-123",
                new_name=None,
                output_json=True,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface_cls.return_value.duplicate_project.assert_not_called()

    @patch("poly.cli_commands.project.AgentStudioInterface")
    @patch("questionary.text")
    def test_interactive_flow_prompts_for_name_and_id(self, mock_text, mock_iface_cls):
        """duplicate project without name/id prompts user for both."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}
        mock_iface.duplicate_project.return_value = {"id": "proj-dup", "name": "My Project (copy)"}
        mock_iface.get_project.return_value = {"config": {"deployment_mode": "releases"}}

        # First text prompt: project name. Second: project id.
        mock_text.return_value.ask.side_effect = ["My Project (copy)", "proj-dup"]

        ProjectCommand.duplicate_project(
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            new_name=None,
            new_project_id=None,
            output_json=False,
        )

        mock_iface.duplicate_project.assert_called_once_with(
            "us-1", "proj-123", "My Project (copy)", "proj-dup"
        )

    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_api_failure_surfaces_error(self, mock_iface_cls):
        """duplicate project exits with error when the API call fails."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}
        mock_iface.duplicate_project.side_effect = RuntimeError("Timeout")

        with self.assertRaises(SystemExit) as ctx:
            ProjectCommand.duplicate_project(
                region="us-1",
                account_id="acc-456",
                project_id="proj-123",
                new_name="Copy",
                new_project_id="proj-copy",
                output_json=False,
            )

        self.assertEqual(ctx.exception.code, 1)
        mock_iface.duplicate_project.assert_called_once()

    @patch("poly.cli_commands.project.json_print")
    @patch("poly.cli_commands.project.AgentStudioInterface")
    def test_json_mode_outputs_success_payload(self, mock_iface_cls, mock_json_print):
        """duplicate project --json outputs success JSON with project_id and agent_name."""
        mock_iface = mock_iface_cls.return_value
        mock_iface.get_agents.return_value = {"proj-123": "My Project"}
        mock_iface.duplicate_project.return_value = {"id": "proj-dup", "name": "Dup Name"}
        mock_iface.get_project.return_value = {"config": {"deployment_mode": "releases"}}

        ProjectCommand.duplicate_project(
            region="us-1",
            account_id="acc-456",
            project_id="proj-123",
            new_name="Dup Name",
            new_project_id="proj-dup",
            output_json=True,
        )

        mock_iface.duplicate_project.assert_called_once_with(
            "us-1", "proj-123", "Dup Name", "proj-dup"
        )
        mock_json_print.assert_called_with(
            {"success": True, "project_id": "proj-dup", "agent_name": "Dup Name"}
        )


class DuplicateProjectDeploymentModeTest(unittest.TestCase):
    """Tests for carrying the source's deployment mode over to a duplicated project.

    The platform creates duplicates in the account's default deployment mode, so
    `poly project duplicate` sets the source's mode on the new project itself.
    """

    SOURCE_ID = "proj-123"
    DUPLICATE_ID = "proj-dup"

    def setUp(self):
        self.iface_patcher = patch("poly.cli_commands.project.AgentStudioInterface")
        self.mock_iface = self.iface_patcher.start().return_value
        self.mock_iface.get_agents.return_value = {self.SOURCE_ID: "My Project"}
        self.mock_iface.duplicate_project.return_value = {
            "id": self.DUPLICATE_ID,
            "name": "My Copy",
        }

    def tearDown(self):
        patch.stopall()

    def _set_deployment_modes(self, source: str | None, duplicate: str | None) -> None:
        """Make get_project report each project's config.deployment_mode (None = not set)."""
        modes = {self.SOURCE_ID: source, self.DUPLICATE_ID: duplicate}

        def get_project(region: str, account_id: str, project_id: str) -> dict:
            mode = modes[project_id]
            return {"id": project_id, "config": {"deployment_mode": mode}} if mode else {}

        self.mock_iface.get_project.side_effect = get_project

    def _duplicate(self, output_json: bool) -> None:
        """Duplicate the source project with every argument supplied (no prompts)."""
        ProjectCommand.duplicate_project(
            region="us-1",
            account_id="acc-456",
            project_id=self.SOURCE_ID,
            new_name="My Copy",
            new_project_id=self.DUPLICATE_ID,
            output_json=output_json,
        )

    @patch("poly.cli_commands.project.json_print")
    def test_source_mode_is_set_on_the_duplicate_when_they_differ(self, _mock_json_print):
        """A duplicate created in another mode is switched to the source's mode."""
        self._set_deployment_modes(source="releases_branches", duplicate="releases")

        self._duplicate(output_json=True)

        self.mock_iface.set_deployment_mode.assert_called_once_with(
            "us-1", "acc-456", self.DUPLICATE_ID, "releases_branches"
        )

    @patch("poly.cli_commands.project.json_print")
    def test_duplicate_already_in_the_source_mode_is_not_updated(self, _mock_json_print):
        """No update is sent when the platform already gave the duplicate the right mode."""
        self._set_deployment_modes(source="simple", duplicate="simple")

        self._duplicate(output_json=True)

        self.mock_iface.set_deployment_mode.assert_not_called()

    @patch("poly.cli_commands.project.json_print")
    def test_source_without_a_mode_leaves_the_duplicate_alone(self, mock_json_print):
        """With no mode on the source there is nothing to copy, and none is reported."""
        self._set_deployment_modes(source=None, duplicate="releases")

        self._duplicate(output_json=True)

        self.mock_iface.set_deployment_mode.assert_not_called()
        mock_json_print.assert_called_once_with(
            {"success": True, "project_id": self.DUPLICATE_ID, "agent_name": "My Copy"}
        )

    @patch("poly.cli_commands.project.json_print")
    def test_failure_to_copy_the_mode_still_reports_a_successful_duplicate(self, mock_json_print):
        """The duplicate exists either way, so a failed mode update is reported, not fatal."""
        self._set_deployment_modes(source="simple", duplicate="releases")
        self.mock_iface.set_deployment_mode.side_effect = ValueError("Forbidden")

        self._duplicate(output_json=True)

        mock_json_print.assert_called_once_with(
            {
                "success": True,
                "project_id": self.DUPLICATE_ID,
                "agent_name": "My Copy",
                "deployment_mode_error": "Forbidden",
            }
        )

    @patch("poly.output.console.warning")
    @patch("poly.output.console.success")
    def test_failure_to_copy_the_mode_warns_after_the_success_message(
        self, mock_success, mock_warning
    ):
        """Console output confirms the duplicate, then warns that the mode was not copied."""
        self._set_deployment_modes(source="simple", duplicate="releases")
        self.mock_iface.set_deployment_mode.side_effect = ValueError("Forbidden")

        self._duplicate(output_json=False)

        mock_success.assert_called_once()
        warning_message = mock_warning.call_args[0][0]
        self.assertIn(self.DUPLICATE_ID, warning_message)
        self.assertIn("Forbidden", warning_message)
        self.assertIn("Dialog Studio", warning_message)

    @patch("poly.output.console.warning")
    def test_successful_copy_prints_no_warning(self, mock_warning):
        """A clean duplicate in console mode prints no deployment-mode warning."""
        self._set_deployment_modes(source="simple", duplicate="releases")

        self._duplicate(output_json=False)

        mock_warning.assert_not_called()


class ConversationsCommandTest(unittest.TestCase):
    """Tests for the conversations list/get/get-audio CLI commands."""

    SAMPLE_CONVERSATIONS = {
        "conversations": [
            {
                "conversationId": "KA-123",
                "startedAt": "2026-05-26T10:00:00+00:00",
                "duration": 90,
                "channel": "VOICE-SIP",
                "variantId": "Voice",
                "handoff": False,
                "shortSummary": '{"heading": "Test call", "content": "Details here"}',
            }
        ],
        "count": 1,
        "limit": 50,
        "offset": 0,
    }

    SAMPLE_DETAIL = {
        "conversationId": "KA-123",
        "channel": "VOICE-SIP",
        "startedAt": "2026-05-26T10:00:00+00:00",
        "duration": 90,
        "turns": [
            {"user_input": "", "agent_response": "Hello!"},
            {"user_input": "Hi", "agent_response": "How can I help?"},
        ],
    }

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.conversations.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.region = "us-1"
        self.proj.project_id = "test-project"
        self.proj.get_conversation_url.return_value = "https://studio.us.poly.ai/conv"
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.cli_commands.conversations.AgentStudioInterface.list_conversations")
    @patch("poly.output.console.print_conversations")
    def test_list_calls_api_with_params(self, mock_print, mock_api):
        """conversations list passes limit/offset to the API."""
        mock_api.return_value = self.SAMPLE_CONVERSATIONS

        ConversationsCommand.conversations_list(TEST_DIR, limit=20, offset=5)

        mock_api.assert_called_once_with(
            region="us-1", project_id="test-project", limit=20, offset=5
        )
        mock_print.assert_called_once()

    @patch("poly.cli_commands.conversations.AgentStudioInterface.list_conversations")
    @patch("poly.cli_commands.conversations.json_print")
    def test_list_json_outputs_raw_response(self, mock_json, mock_api):
        """conversations list --json outputs the full API response."""
        mock_api.return_value = self.SAMPLE_CONVERSATIONS

        ConversationsCommand.conversations_list(TEST_DIR, output_json=True)

        mock_json.assert_called_once_with(self.SAMPLE_CONVERSATIONS)

    @patch("poly.cli_commands.conversations.AgentStudioInterface.list_conversations")
    @patch("poly.output.console.info")
    def test_list_empty_shows_info(self, mock_info, mock_api):
        """conversations list with no results shows info message."""
        mock_api.return_value = {"conversations": [], "count": 0, "limit": 50, "offset": 0}

        ConversationsCommand.conversations_list(TEST_DIR)

        mock_info.assert_called_once()

    @patch("poly.cli_commands.conversations.AgentStudioInterface.get_conversation")
    @patch("poly.output.console.print_conversation_detail")
    def test_get_calls_api_and_prints(self, mock_print, mock_api):
        """conversations get calls API with conversation_id and prints detail."""
        mock_api.return_value = self.SAMPLE_DETAIL

        ConversationsCommand.conversations_get(TEST_DIR, "KA-123")

        mock_api.assert_called_once_with(
            region="us-1", project_id="test-project", conversation_id="KA-123"
        )
        mock_print.assert_called_once()
        self.assertEqual(mock_print.call_args[1]["studio_url"], "https://studio.us.poly.ai/conv")

    @patch("poly.cli_commands.conversations.AgentStudioInterface.get_conversation")
    @patch("poly.cli_commands.conversations.json_print")
    def test_get_json_outputs_raw_response(self, mock_json, mock_api):
        """conversations get --json outputs the full API response."""
        mock_api.return_value = self.SAMPLE_DETAIL

        ConversationsCommand.conversations_get(TEST_DIR, "KA-123", output_json=True)

        mock_json.assert_called_once_with(self.SAMPLE_DETAIL)

    @patch("builtins.open", create=True)
    @patch("poly.cli_commands.conversations.AgentStudioInterface.get_conversation_audio")
    @patch("poly.output.console.success")
    def test_get_audio_writes_file(self, mock_success, mock_api, mock_open):
        """conversations get-audio downloads and writes a WAV file."""
        mock_open.return_value.__enter__ = MagicMock()
        mock_open.return_value.__exit__ = MagicMock(return_value=False)
        mock_api.return_value = b"\x00" * 2_000_000

        ConversationsCommand.conversations_get_audio(
            TEST_DIR, "KA-123", output_path="/tmp/test.wav"
        )

        mock_api.assert_called_once_with(
            region="us-1",
            project_id="test-project",
            conversation_id="KA-123",
            direction="combined",
            redacted=False,
        )
        mock_success.assert_called_once()
        self.assertIn("2.0 MB", mock_success.call_args[0][0])


class StudioCommandTest(unittest.TestCase):
    """Tests for StudioCommand.open_agent_studio URL construction."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.project.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.studio_base_url = "https://studio.us.poly.ai/test_account/test_project"
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.cli_commands.project.json_print")
    def test_json_output_url_targets_feature_branch(self, mock_json_print):
        """studio --json emits a /wren URL with the feature branch id as branchId."""
        from poly.cli_commands.project import StudioCommand

        self.proj.branch_id = "BRANCH-SMOHN3M1"

        StudioCommand.open_agent_studio(base_path=TEST_DIR, output_json=True)

        url = mock_json_print.call_args[0][0]["url"]
        self.assertEqual(
            url,
            "https://studio.us.poly.ai/test_account/test_project/wren?branchId=BRANCH-SMOHN3M1",
        )
        self.assertTrue(url.endswith("/wren?branchId=BRANCH-SMOHN3M1"))

    @patch("poly.cli_commands.project.json_print")
    def test_json_output_url_targets_default_branch(self, mock_json_print):
        """studio --json emits a /wren URL with branchId=main on the default branch."""
        from poly.cli_commands.project import StudioCommand

        self.proj.branch_id = "main"

        StudioCommand.open_agent_studio(base_path=TEST_DIR, output_json=True)

        url = mock_json_print.call_args[0][0]["url"]
        self.assertEqual(
            url,
            "https://studio.us.poly.ai/test_account/test_project/wren?branchId=main",
        )
        self.assertTrue(url.endswith("/wren?branchId=main"))


class BranchHistoryTest(unittest.TestCase):
    """Tests for BranchCommand.branch_history CLI handler."""

    SAMPLE_BRANCHES = {
        "main": {"branchId": "main-id"},
        "feature-a": {"branchId": "branch-a-id"},
    }

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.get_branches.return_value = ("feature-a", dict(self.SAMPLE_BRANCHES))
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.print_branch_history")
    @patch("poly.output.console.plain")
    def test_defaults_to_current_branch(self, mock_plain, mock_print_history):
        """When no branch_name is given, history uses the current branch."""
        self.proj.get_branch_history.return_value = [{"mergedAt": "2026-07-01", "branchName": "x"}]

        BranchCommand.branch_history(TEST_DIR)

        self.proj.get_branch_history.assert_called_once_with("branch-a-id")
        mock_print_history.assert_called_once()

    @patch("poly.output.console.print_branch_history")
    @patch("poly.output.console.plain")
    def test_explicit_branch_name(self, mock_plain, mock_print_history):
        """An explicit branch_name looks up its ID and fetches history."""
        self.proj.get_branch_history.return_value = [{"mergedAt": "2026-07-01"}]

        BranchCommand.branch_history(TEST_DIR, branch_name="main")

        self.proj.get_branch_history.assert_called_once_with("main-id")

    @patch("poly.cli_commands.branch.json_print")
    def test_json_output(self, mock_json):
        """JSON mode outputs branch_name, branch_id, and history."""
        history = [{"mergedAt": "2026-07-01", "branchName": "feat"}]
        self.proj.get_branch_history.return_value = history

        BranchCommand.branch_history(TEST_DIR, branch_name="feature-a", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertEqual(payload["branch_name"], "feature-a")
        self.assertEqual(payload["branch_id"], "branch-a-id")
        self.assertEqual(payload["history"], history)

    @patch("poly.output.console.plain")
    def test_empty_history_shows_message(self, mock_plain):
        """When history is empty, a 'no history found' message is shown."""
        self.proj.get_branch_history.return_value = []

        BranchCommand.branch_history(TEST_DIR, branch_name="feature-a")

        mock_plain.assert_called_once()
        self.assertIn("No history found", mock_plain.call_args[0][0])

    @patch("poly.output.console.warning")
    def test_nonexistent_branch_shows_warning(self, mock_warning):
        """A branch name not in the branches dict shows a warning."""
        with self.assertRaises(SystemExit):
            BranchCommand.branch_history(TEST_DIR, branch_name="no-such-branch")

        self.proj.get_branch_history.assert_not_called()
        mock_warning.assert_called_once()
        self.assertIn("does not exist", mock_warning.call_args[0][0])

    @patch("poly.output.console.print_branch_history")
    @patch("poly.output.console.plain")
    def test_limit_truncates_history(self, mock_plain, mock_print_history):
        """--limit truncates history to the given number of entries."""
        self.proj.get_branch_history.return_value = [
            {"mergedAt": f"2026-07-{i:02d}"} for i in range(1, 21)
        ]

        BranchCommand.branch_history(TEST_DIR, branch_name="feature-a", limit=5)

        mock_print_history.assert_called_once()
        printed = mock_print_history.call_args[0][0]
        self.assertEqual(len(printed), 5)

    @patch("poly.output.console.print_branch_history")
    @patch("poly.output.console.plain")
    def test_no_limit_shows_all(self, mock_plain, mock_print_history):
        """Without --limit, all history entries are shown."""
        self.proj.get_branch_history.return_value = [
            {"mergedAt": f"2026-07-{i:02d}"} for i in range(1, 21)
        ]

        BranchCommand.branch_history(TEST_DIR, branch_name="feature-a")

        mock_print_history.assert_called_once()
        printed = mock_print_history.call_args[0][0]
        self.assertEqual(len(printed), 20)

    @patch("poly.cli_commands.branch.json_print")
    def test_limit_applies_to_json_output(self, mock_json):
        """--limit also truncates history in JSON mode."""
        self.proj.get_branch_history.return_value = [
            {"mergedAt": f"2026-07-{i:02d}"} for i in range(1, 21)
        ]

        BranchCommand.branch_history(TEST_DIR, branch_name="feature-a", output_json=True, limit=3)

        payload = mock_json.call_args[0][0]
        self.assertEqual(len(payload["history"]), 3)


class BranchRenameTest(unittest.TestCase):
    """Tests for BranchCommand.branch_rename CLI handler."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.get_branches.return_value = ("feature-a", {})
        self.proj.rename_branch.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.success")
    def test_successful_rename(self, mock_success):
        """A successful rename prints a success message."""
        BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name")

        self.proj.rename_branch.assert_called_once_with("new-name")
        mock_success.assert_called_once()
        self.assertIn("feature-a", mock_success.call_args[0][0])
        self.assertIn("new-name", mock_success.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_successful_rename_json(self, mock_json):
        """JSON mode outputs old_branch_name, new_branch_name, and success."""
        BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["old_branch_name"], "feature-a")
        self.assertEqual(payload["new_branch_name"], "new-name")

    @patch("poly.output.console.error")
    def test_rename_failure_shows_error(self, mock_error):
        """When rename_branch returns False, a failure message is shown."""
        self.proj.rename_branch.return_value = False

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name")

        mock_error.assert_called_once()
        self.assertIn("Failed to rename", mock_error.call_args[0][0])

    @patch("poly.output.console.warning")
    def test_no_current_branch_shows_warning(self, mock_warning):
        """When current branch is None, a warning is shown."""
        self.proj.get_branches.return_value = (None, {})

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name")

        self.proj.rename_branch.assert_not_called()
        mock_warning.assert_called_once()
        self.assertIn("doesn't exist", mock_warning.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_no_current_branch_json(self, mock_json):
        """JSON mode outputs error when no current branch exists."""
        self.proj.get_branches.return_value = (None, {})

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("doesn't exist", payload["error"])

    @patch("poly.output.console.error")
    def test_main_branch_shows_error(self, mock_error):
        """Renaming main branch shows an error."""
        self.proj.get_branches.return_value = ("main", {})

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name")

        self.proj.rename_branch.assert_not_called()
        mock_error.assert_called_once()
        self.assertIn("Cannot rename the main branch", mock_error.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_main_branch_json(self, mock_json):
        """JSON mode outputs error when trying to rename main."""
        self.proj.get_branches.return_value = ("main", {})

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="new-name", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("Cannot rename the main branch", payload["error"])

    @patch("poly.cli_commands.branch.json_print")
    def test_no_name_json_mode(self, mock_json):
        """JSON mode with no name reports the error and does not rename."""
        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name=None, output_json=True)

        mock_json.assert_called_once()
        self.assertFalse(mock_json.call_args[0][0]["success"])
        self.assertIn("No new branch name provided", mock_json.call_args[0][0]["error"])
        self.proj.rename_branch.assert_not_called()

    @patch("poly.output.console.error")
    def test_rename_exception_shows_error(self, mock_error):
        """When rename_branch raises, the error message is shown and the command exits 1."""
        self.proj.rename_branch.side_effect = ValueError("Branch already exists.")

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="existing")

        mock_error.assert_called_once()
        self.assertIn("Branch already exists", mock_error.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_rename_exception_json(self, mock_json):
        """JSON mode outputs the error when rename_branch raises, and exits 1."""
        self.proj.rename_branch.side_effect = ValueError("Branch already exists.")

        with self.assertRaises(SystemExit):
            BranchCommand.branch_rename(TEST_DIR, new_branch_name="existing", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("Branch already exists", payload["error"])


class BranchListArchivedTest(unittest.TestCase):
    """Tests for BranchCommand.branch_list with --archived flag."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.print_archived_branches")
    def test_archived_flag_calls_list_archived(self, mock_print):
        """--archived delegates to list_archived_branches and prints the table."""
        archived = [
            {
                "branchId": "BRANCH-1",
                "name": "old-prompts",
                "parentBranchId": "main",
                "archivedAt": "2026-07-05",
                "daysLeft": 15,
            },
        ]
        self.proj.list_archived_branches.return_value = archived

        BranchCommand.branch_list(TEST_DIR, archived=True)

        self.proj.list_archived_branches.assert_called_once()
        mock_print.assert_called_once_with(archived, {"BRANCH-1": "old-prompts"})

    @patch("poly.output.console.plain")
    def test_archived_empty_shows_message(self, mock_plain):
        """When no archived branches exist, a 'no archived' message is shown."""
        self.proj.list_archived_branches.return_value = []

        BranchCommand.branch_list(TEST_DIR, archived=True)

        mock_plain.assert_called_once()
        self.assertIn("No archived branches", mock_plain.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_archived_json_output(self, mock_json):
        """JSON mode with --archived outputs archived_branches."""
        archived = [{"branchId": "BRANCH-1", "name": "old", "daysLeft": 30}]
        self.proj.list_archived_branches.return_value = archived

        BranchCommand.branch_list(TEST_DIR, output_json=True, archived=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertEqual(payload["archived_branches"], archived)

    @patch("poly.output.console.print_branches")
    def test_no_archived_flag_uses_normal_list(self, mock_print):
        """Without --archived, branch_list uses the normal get_branches flow."""
        self.proj.get_branches.return_value = ("main", {"main": "main-id"})

        BranchCommand.branch_list(TEST_DIR, archived=False)

        self.proj.list_archived_branches.assert_not_called()
        self.proj.get_branches.assert_called_once()


class BranchRestoreTest(unittest.TestCase):
    """Tests for BranchCommand.branch_restore CLI handler."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.restore_branch.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.success")
    def test_successful_restore(self, mock_success):
        """A successful restore prints a success message."""
        BranchCommand.branch_restore(TEST_DIR, branch_id="old-branch")

        self.proj.restore_branch.assert_called_once_with("old-branch")
        mock_success.assert_called_once()
        self.assertIn("old-branch", mock_success.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_successful_restore_json(self, mock_json):
        """JSON mode outputs success and the branch name."""
        BranchCommand.branch_restore(TEST_DIR, branch_id="old-branch", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["branch_id"], "old-branch")

    @patch("poly.output.console.error")
    def test_restore_failure(self, mock_error):
        """When restore_branch returns False, a failure message is shown."""
        self.proj.restore_branch.return_value = False

        with self.assertRaises(SystemExit):
            BranchCommand.branch_restore(TEST_DIR, branch_id="old-branch")

        mock_error.assert_called_once()
        self.assertIn("Failed to restore", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_restore_not_found_shows_error(self, mock_error):
        """When the branch isn't in the archive, the ValueError is shown and the command exits 1."""
        self.proj.restore_branch.side_effect = ValueError("not found in archive")

        with self.assertRaises(SystemExit):
            BranchCommand.branch_restore(TEST_DIR, branch_id="no-such-branch")

        mock_error.assert_called_once()
        self.assertIn("not found in archive", mock_error.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_restore_not_found_json(self, mock_json):
        """JSON mode outputs the error when restore_branch raises, and exits 1."""
        self.proj.restore_branch.side_effect = ValueError("not found in archive")

        with self.assertRaises(SystemExit):
            BranchCommand.branch_restore(TEST_DIR, branch_id="no-such-branch", output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("not found in archive", payload["error"])

    @patch("poly.cli_commands.branch.json_print")
    def test_no_name_json_mode_exits(self, mock_json):
        """JSON mode without a branch name prints error and exits."""
        with self.assertRaises(SystemExit):
            BranchCommand.branch_restore(TEST_DIR, branch_id=None, output_json=True)

        mock_json.assert_called_once()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("requires a branch id", payload["error"])

    @patch("poly.output.console.plain")
    def test_no_name_empty_archive_shows_message(self, mock_plain):
        """Interactive mode with no archived branches shows a message."""
        self.proj.list_archived_branches.return_value = []

        BranchCommand.branch_restore(TEST_DIR, branch_id=None)

        mock_plain.assert_called_once()
        self.assertIn("No archived branches", mock_plain.call_args[0][0])
        self.proj.restore_branch.assert_not_called()

    @patch("questionary.select")
    @patch("poly.output.console.warning")
    def test_no_name_user_cancels_shows_warning(self, mock_warning, mock_select):
        """Interactive mode where user cancels shows a warning."""
        self.proj.list_archived_branches.return_value = [
            {"branchId": "BRANCH-1", "name": "old-branch"}
        ]
        mock_select.return_value.ask.return_value = None

        BranchCommand.branch_restore(TEST_DIR, branch_id=None)

        mock_warning.assert_called_once()
        self.assertIn("No branch selected", mock_warning.call_args[0][0])

    @patch("questionary.select")
    @patch("poly.output.console.success")
    def test_no_name_interactive_success(self, mock_success, mock_select):
        """Interactive mode selects a branch and restores it."""
        self.proj.list_archived_branches.return_value = [
            {"branchId": "BRANCH-1", "name": "old-branch", "parentBranchId": "main"},
            {"branchId": "BRANCH-2", "name": "old-branch", "parentBranchId": "BRANCH-1"},
        ]
        # BRANCH-1 is the parent and is itself archived, so the label marks it.
        mock_select.return_value.ask.return_value = (
            "old-branch (BRANCH-2) — parent: old-branch (archived)"
        )
        self.proj.restore_branch.return_value = True

        BranchCommand.branch_restore(TEST_DIR, branch_id=None)

        self.proj.restore_branch.assert_called_once_with("BRANCH-2")
        mock_success.assert_called_once()
        self.assertIn("old-branch", mock_success.call_args[0][0])

    @patch("questionary.select")
    @patch("poly.output.console.error")
    def test_no_name_interactive_restore_fails(self, mock_error, mock_select):
        """Interactive mode shows error when restore returns False."""
        self.proj.list_archived_branches.return_value = [
            {"branchId": "BRANCH-1", "name": "old-branch", "parentBranchId": "main"},
        ]
        mock_select.return_value.ask.return_value = "old-branch (BRANCH-1) — parent: main"
        self.proj.restore_branch.return_value = False

        with self.assertRaises(SystemExit):
            BranchCommand.branch_restore(TEST_DIR, branch_id=None)

        mock_error.assert_called_once()
        self.assertIn("Failed to restore", mock_error.call_args[0][0])


class RequireDeploymentSimplificationTest(unittest.TestCase):
    """Tests for the require_deployment_simplification CLI gate."""

    def setUp(self):
        self.proj = MagicMock()

    @patch("poly.output.console.error")
    def test_returns_silently_when_enabled(self, mock_error):
        """An enabled project passes through without output or exit."""
        self.proj.using_simplified_deployments = True

        require_deployment_simplification(self.proj)

        mock_error.assert_not_called()

    @patch("poly.output.console.error")
    def test_exits_with_error_when_disabled(self, mock_error):
        """A disabled project is refused on stderr with exit code 1."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit) as ctx:
            require_deployment_simplification(self.proj)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("simplified deployments", mock_error.call_args[0][0])

    @patch("poly.cli_commands.shared.json_print")
    def test_reports_failure_as_json(self, mock_json_print):
        """In JSON mode the refusal is a machine-readable payload, not stderr text."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit) as ctx:
            require_deployment_simplification(self.proj, output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        payload = mock_json_print.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("simplified deployments", payload["error"])

    @patch("poly.cli_commands.shared.json_print")
    def test_json_payload_carries_no_rich_markup(self, mock_json_print):
        """The JSON error stays markup-free so consumers get plain text."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit):
            require_deployment_simplification(self.proj, output_json=True)

        self.assertNotIn("[bold]", mock_json_print.call_args[0][0]["error"])


class RequireExperimentsEnabledTest(unittest.TestCase):
    """Tests for the require_experiments_enabled CLI gate."""

    def setUp(self):
        self.proj = MagicMock()

    @patch("poly.output.console.error")
    def test_returns_silently_when_enabled(self, mock_error):
        """An eligible project passes through without output or exit."""
        self.proj.experiments_enabled = True

        require_experiments_enabled(self.proj)

        mock_error.assert_not_called()

    @patch("poly.output.console.error")
    def test_exits_with_error_when_disabled(self, mock_error):
        """An ineligible project is refused on stderr with exit code 1."""
        self.proj.experiments_enabled = False

        with self.assertRaises(SystemExit) as ctx:
            require_experiments_enabled(self.proj)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("top-level branches", mock_error.call_args[0][0])

    @patch("poly.cli_commands.shared.json_print")
    def test_reports_failure_as_json(self, mock_json_print):
        """In JSON mode the refusal is a machine-readable payload, not stderr text."""
        self.proj.experiments_enabled = False

        with self.assertRaises(SystemExit) as ctx:
            require_experiments_enabled(self.proj, output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        payload = mock_json_print.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("top-level branches", payload["error"])


class BranchTagTest(unittest.TestCase):
    """Tests for BranchCommand.branch_tag and branch_untag."""

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.branch.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.using_simplified_deployments = True
        self.proj.get_current_branch.return_value = "feature-a"
        self.proj.tag_branch.return_value = True
        self.proj.untag_branch.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.output.console.success")
    def test_tag_success_reports_branch_name(self, mock_success):
        """A successful tag names the branch that was staged."""
        BranchCommand.branch_tag(TEST_DIR)

        self.proj.tag_branch.assert_called_once_with()
        self.assertIn("feature-a", mock_success.call_args[0][0])

    @patch("poly.output.console.success")
    def test_untag_success_reports_branch_name(self, mock_success):
        """A successful untag names the branch whose tag was removed."""
        BranchCommand.branch_untag(TEST_DIR)

        self.proj.untag_branch.assert_called_once_with()
        self.assertIn("feature-a", mock_success.call_args[0][0])

    @patch("poly.output.console.error")
    def test_tag_failure_is_reported(self, mock_error):
        """A False from the project layer surfaces as an error."""
        self.proj.tag_branch.return_value = False

        with self.assertRaises(SystemExit):
            BranchCommand.branch_tag(TEST_DIR)

        self.assertIn("Failed to tag", mock_error.call_args[0][0])

    @patch("poly.output.console.error")
    def test_untag_failure_is_reported(self, mock_error):
        """A False from the project layer surfaces as an error."""
        self.proj.untag_branch.return_value = False

        with self.assertRaises(SystemExit):
            BranchCommand.branch_untag(TEST_DIR)

        self.assertIn("Failed to remove tag", mock_error.call_args[0][0])

    @patch("poly.cli_commands.branch.json_print")
    def test_json_mode_reports_outcome(self, mock_json_print):
        """JSON mode reports the boolean outcome for both commands."""
        BranchCommand.branch_tag(TEST_DIR, output_json=True)
        self.assertEqual(mock_json_print.call_args[0][0], {"success": True})

        self.proj.untag_branch.return_value = False
        with self.assertRaises(SystemExit):
            BranchCommand.branch_untag(TEST_DIR, output_json=True)
        self.assertEqual(mock_json_print.call_args[0][0], {"success": False})

    @patch("poly.output.console.error")
    def test_tag_blocked_without_simplified_deployments(self, mock_error):
        """Staging tags only exist under simplified deployments, so tag is gated."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_tag(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("simplified deployments", mock_error.call_args[0][0])
        self.proj.tag_branch.assert_not_called()

    @patch("poly.output.console.error")
    def test_untag_blocked_without_simplified_deployments(self, mock_error):
        """Untag is gated on the same flag as tag."""
        self.proj.using_simplified_deployments = False

        with self.assertRaises(SystemExit) as ctx:
            BranchCommand.branch_untag(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("simplified deployments", mock_error.call_args[0][0])
        self.proj.untag_branch.assert_not_called()


class AudioCacheCommandTest(unittest.TestCase):
    """Tests for the audio-cache CLI commands."""

    SAMPLE_LIST = {
        "entries": [
            {
                "id": "1",
                "transcript": "Hello there",
                "cached_at": "2026-05-26T10:00:00+00:00",
                "hit_count": 3,
                "duration": 1.2,
                "regenerated": False,
                "provider": "eleven_labs",
                "provider_voice_id": "21m00Tcm4TlvDq8ikWAM",
                "audio_filename": "1.wav",
                "imported": False,
                "language_code": "en-US",
            }
        ],
        "total_count": 1,
    }

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.audio_cache.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.region = "us-1"
        self.proj.project_id = "test-project"
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.list_audio_cache")
    @patch("poly.output.console.print_audio_cache_entries")
    def test_list_calls_api_with_params(self, mock_print, mock_api):
        """audio-cache list passes limit/offset/sort to the API."""
        mock_api.return_value = self.SAMPLE_LIST

        AudioCacheCommand.audio_cache_list(TEST_DIR, limit=20, offset=5, sort="hit_count:desc")

        mock_api.assert_called_once_with(
            region="us-1", project_id="test-project", limit=20, offset=5, sort="hit_count:desc"
        )
        mock_print.assert_called_once()

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.list_audio_cache")
    @patch("poly.cli_commands.audio_cache.json_print")
    def test_list_json_outputs_raw_response(self, mock_json, mock_api):
        """audio-cache list --json outputs the full API response."""
        mock_api.return_value = self.SAMPLE_LIST

        AudioCacheCommand.audio_cache_list(TEST_DIR, output_json=True)

        mock_json.assert_called_once_with(self.SAMPLE_LIST)

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.list_audio_cache")
    @patch("poly.output.console.info")
    def test_list_empty_shows_info(self, mock_info, mock_api):
        """audio-cache list with no results shows info message."""
        mock_api.return_value = {"entries": [], "total_count": 0}

        AudioCacheCommand.audio_cache_list(TEST_DIR)

        mock_info.assert_called_once()

    @patch("builtins.open", create=True)
    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.get_audio_cache_file")
    @patch("poly.output.console.success")
    def test_get_file_writes_file(self, mock_success, mock_api, mock_open):
        """audio-cache get-file downloads and writes a WAV file."""
        mock_open.return_value.__enter__ = MagicMock()
        mock_open.return_value.__exit__ = MagicMock(return_value=False)
        mock_api.return_value = b"\x00" * 2_000_000

        AudioCacheCommand.audio_cache_get_file(TEST_DIR, "entry-1", output_path="/tmp/test.wav")

        mock_api.assert_called_once_with(
            region="us-1", project_id="test-project", entry_id="entry-1"
        )
        mock_success.assert_called_once()
        self.assertIn("2.0 MB", mock_success.call_args[0][0])

    @patch("builtins.open", create=True)
    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.update_audio_cache_file")
    @patch("poly.output.console.success")
    def test_update_file_reads_and_sends_bytes(self, mock_success, mock_api, mock_open):
        """audio-cache update-file reads the local file and sends its bytes."""
        mock_open.return_value.__enter__.return_value.read.return_value = b"RIFF-data"
        mock_open.return_value.__exit__ = MagicMock(return_value=False)

        AudioCacheCommand.audio_cache_update_file(
            TEST_DIR, "entry-1", "/tmp/replacement.wav", filename="clip.wav"
        )

        mock_api.assert_called_once_with(
            region="us-1",
            project_id="test-project",
            entry_id="entry-1",
            audio_bytes=b"RIFF-data",
            filename="clip.wav",
        )
        mock_success.assert_called_once()

    @patch("builtins.open", create=True)
    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.update_audio_cache_details")
    @patch("poly.output.console.success")
    def test_update_details_parses_config_and_sends_settings(
        self, mock_success, mock_api, mock_open
    ):
        """audio-cache update-details parses --config JSON into the settings payload."""
        mock_open.return_value.__enter__.return_value.read.return_value = b"RIFF-data"
        mock_open.return_value.__exit__ = MagicMock(return_value=False)

        AudioCacheCommand.audio_cache_update_details(
            TEST_DIR, "entry-1", "/tmp/replacement.wav", "hello", '{"stability": 0.5}'
        )

        mock_api.assert_called_once_with(
            region="us-1",
            project_id="test-project",
            entry_id="entry-1",
            audio_bytes=b"RIFF-data",
            settings={"text": "hello", "config": {"stability": 0.5}},
            filename="replacement.wav",
        )
        mock_success.assert_called_once()

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.update_audio_cache_details")
    @patch("poly.cli_commands.audio_cache.json_print")
    def test_update_details_invalid_config_json_exits(self, mock_json, mock_api):
        """An invalid --config JSON string exits with an error instead of calling the API."""
        with self.assertRaises(SystemExit):
            AudioCacheCommand.audio_cache_update_details(
                TEST_DIR, "entry-1", "/tmp/replacement.wav", "hello", "{not json", output_json=True
            )

        mock_api.assert_not_called()
        mock_json.assert_called_once()
        self.assertFalse(mock_json.call_args[0][0]["success"])

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.delete_audio_cache_entry")
    @patch("poly.output.console.success")
    def test_delete_calls_api(self, mock_success, mock_api):
        """audio-cache delete calls the API with the entry ID."""
        mock_api.return_value = {"success": True}

        AudioCacheCommand.audio_cache_delete(TEST_DIR, "entry-1")

        mock_api.assert_called_once_with(
            region="us-1", project_id="test-project", entry_id="entry-1"
        )
        mock_success.assert_called_once()

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.bulk_delete_audio_cache")
    @patch("poly.output.console.success")
    def test_bulk_delete_splits_comma_separated_ids(self, mock_success, mock_api):
        """audio-cache bulk-delete parses the --ids flag into a list."""
        mock_api.return_value = {"deleted": ["1", "2"], "failed": []}

        AudioCacheCommand.audio_cache_bulk_delete(TEST_DIR, "1, 2")

        mock_api.assert_called_once_with(region="us-1", project_id="test-project", ids=["1", "2"])
        mock_success.assert_called_once()

    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.bulk_delete_audio_cache")
    @patch("poly.output.console.error")
    def test_bulk_delete_reports_failures(self, mock_error, mock_api):
        """audio-cache bulk-delete reports IDs that failed to delete."""
        mock_api.return_value = {"deleted": [], "failed": ["9"]}

        with self.assertRaises(SystemExit):
            AudioCacheCommand.audio_cache_bulk_delete(TEST_DIR, "9")

        mock_error.assert_called_once()

    @patch("builtins.open", create=True)
    @patch("poly.cli_commands.audio_cache.AgentStudioInterface.synthesize_audio_cache")
    @patch("poly.output.console.success")
    def test_synthesize_writes_preview_file(self, mock_success, mock_api, mock_open):
        """audio-cache synthesize downloads and writes a preview WAV file."""
        mock_open.return_value.__enter__ = MagicMock()
        mock_open.return_value.__exit__ = MagicMock(return_value=False)
        mock_api.return_value = b"\x00" * 1_000_000

        AudioCacheCommand.audio_cache_synthesize(TEST_DIR, "entry-1", "hello", "{}")

        mock_api.assert_called_once_with(
            region="us-1",
            project_id="test-project",
            entry_id="entry-1",
            text="hello",
            config={},
            language=None,
        )
        mock_success.assert_called_once()
        self.assertIn("entry-1-preview.wav", mock_success.call_args[0][0])


class FunctionsCommandTest(unittest.TestCase):
    """Tests for the functions CLI commands (public Functions REST API)."""

    SAMPLE_FUNCTION = {
        "function_id": "fn-1",
        "name": "my_func",
        "description": "desc",
        "parameters": [{"name": "x", "type": "string", "description": "an x"}],
        "code": "def my_func(conv, x: str):\n    pass\n",
        "active": True,
        "usage_count": 2,
    }

    def setUp(self):
        self.mock_scope_patcher = patch("poly.cli_commands.functions.resolve_project_scope")
        self.mock_scope = self.mock_scope_patcher.start()
        self.mock_scope.return_value = ("us-1", "test-project", "branch-1")

    def tearDown(self):
        patch.stopall()

    @patch("poly.cli_commands.functions.AgentStudioInterface.execute_function")
    @patch("poly.cli_commands.functions.AgentStudioInterface.list_functions")
    def test_execute_resolves_function_id_by_name(self, mock_list, mock_api):
        """functions execute resolves a function name to its ID before calling the API."""
        mock_list.return_value = [{"id": "fn-1", "name": "my_func"}]
        mock_api.return_value = {"body": {"ok": True}, "logs": [], "runtime": 5}

        FunctionsCommand.functions_execute(TEST_DIR, "my_func", '{"x": 1}')

        mock_api.assert_called_once_with(
            region="us-1",
            project_id="test-project",
            branch_id="branch-1",
            function_id="fn-1",
            args={"x": 1},
        )

    @patch("poly.cli_commands.functions.AgentStudioInterface.execute_function")
    @patch("poly.cli_commands.functions.AgentStudioInterface.list_functions")
    def test_execute_accepts_function_id_directly(self, mock_list, mock_api):
        """functions execute also accepts a raw function ID, not just a name."""
        mock_list.return_value = [{"id": "fn-1", "name": "my_func"}]
        mock_api.return_value = {"body": {"ok": True}, "logs": [], "runtime": 5}

        FunctionsCommand.functions_execute(TEST_DIR, "fn-1", '{"x": 1}')

        mock_api.assert_called_once_with(
            region="us-1",
            project_id="test-project",
            branch_id="branch-1",
            function_id="fn-1",
            args={"x": 1},
        )

    @patch("poly.cli_commands.functions.AgentStudioInterface.list_functions")
    @patch("poly.output.console.error")
    def test_execute_unknown_function_exits(self, mock_error, mock_list):
        """functions execute exits cleanly when the name/ID matches no function."""
        mock_list.return_value = [{"id": "fn-1", "name": "my_func"}]

        with self.assertRaises(SystemExit):
            FunctionsCommand.functions_execute(TEST_DIR, "not_a_function", "{}")

        mock_error.assert_called_once()

    @patch("poly.output.console.error")
    def test_execute_invalid_args_json_exits(self, mock_error):
        """functions execute rejects malformed --args JSON before resolving the function."""
        with self.assertRaises(SystemExit):
            FunctionsCommand.functions_execute(TEST_DIR, "fn-1", "{not json")

        mock_error.assert_called_once()

    @patch("poly.cli_commands.functions.AgentStudioInterface.validate_functions")
    @patch("poly.output.console.print_function_validation_issues")
    def test_validate_passes_valid_and_issues(self, mock_print, mock_api):
        """functions validate hands the valid flag and issues to the printer."""
        issues = [{"type": "syntax_error", "function_id": "fn-1"}]
        mock_api.return_value = {"valid": False, "issues": issues}

        with self.assertRaises(SystemExit) as ctx:
            FunctionsCommand.functions_validate(TEST_DIR)

        self.assertEqual(ctx.exception.code, 1)
        mock_print.assert_called_once_with(False, issues)

    @patch("poly.cli_commands.functions.AgentStudioInterface.validate_functions")
    @patch("poly.cli_commands.functions.json_print")
    def test_validate_json_with_issues_exits_1(self, mock_json_print, mock_api):
        """functions validate --json prints the result and exits 1 when it is not valid."""
        mock_api.return_value = {"valid": False, "issues": [{"type": "syntax_error"}]}

        with self.assertRaises(SystemExit) as ctx:
            FunctionsCommand.functions_validate(TEST_DIR, output_json=True)

        self.assertEqual(ctx.exception.code, 1)
        mock_json_print.assert_called_once_with(mock_api.return_value)

    @patch("poly.cli_commands.functions.AgentStudioInterface.validate_functions")
    @patch("poly.output.console.print_function_validation_issues")
    def test_validate_without_issues_exits_0(self, mock_print, mock_api):
        """functions validate returns normally when every function is valid."""
        mock_api.return_value = {"valid": True, "issues": []}

        FunctionsCommand.functions_validate(TEST_DIR)

        mock_print.assert_called_once_with(True, [])


# argparse wraps the usage line to the terminal width, which differs between the
# Linux and Windows CI runners. Pin it so grouped-help assertions are stable.
HELP_TEST_COLUMNS = "100"


def _format_help_at_fixed_width(parser) -> str:
    """Render a parser's help text at a fixed terminal width."""
    with patch.dict(os.environ, {"COLUMNS": HELP_TEST_COLUMNS}):
        return parser.format_help()


def _help_body(help_text: str) -> str:
    """Return the help text after the usage block, which may wrap over lines."""
    _usage, _, body = help_text.partition("\n\n")
    return body


class StartupImportsTest(unittest.TestCase):
    """Tests for what building the CLI imports before any command runs."""

    # Heavy modules that only some commands need. Each command imports them where it
    # uses them, so every other command, --help and shell completion skip the cost.
    DEFERRED_MODULES = [
        "requests",
        "rich",
        "asyncio",
        "webbrowser",
        "dateutil",
        "google.protobuf",
    ]

    def test_heavy_modules_are_not_imported_at_startup(self):
        script = (
            "import sys\n"
            "from poly.cli import AgentStudioCLI\n"
            "cli = AgentStudioCLI()\n"
            "cli.register_commands()\n"
            "cli._create_parser()\n"
            f"print(' '.join(m for m in {self.DEFERRED_MODULES!r} if m in sys.modules))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "", msg="imported at startup")


class LazyCommandLoadingTest(unittest.TestCase):
    """Tests for loading only the command that runs."""

    def test_registry_matches_the_command_classes(self):
        for entry in COMMAND_REGISTRY:
            with self.subTest(command=entry.command):
                command = entry.load()
                self.assertEqual(command.command, entry.command)
                self.assertEqual(command.group, entry.group)

    def test_every_command_class_is_registered(self):
        """A command class missing from COMMAND_REGISTRY could never run."""

        def subclasses(cls):
            for subclass in cls.__subclasses__():
                yield subclass
                yield from subclasses(subclass)

        for module in pkgutil.iter_modules(poly.cli_commands.__path__):
            importlib.import_module(f"poly.cli_commands.{module.name}")
        command_classes = {
            (cls.__module__.removeprefix("poly.cli_commands."), cls.__name__)
            for cls in subclasses(BaseCommand)
            if "command" in vars(cls)
        }

        self.assertEqual(
            command_classes, {(entry.module, entry.class_name) for entry in COMMAND_REGISTRY}
        )

    def test_help_is_the_same_without_loading_commands(self):
        """Placeholder subparsers render exactly like the real ones in `poly --help`."""
        full = AgentStudioCLI()
        full.register_commands()
        lazy = AgentStudioCLI()
        lazy.register_commands([])

        self.assertEqual(
            _format_help_at_fixed_width(lazy._create_parser()),
            _format_help_at_fixed_width(full._create_parser()),
        )

    def test_invoked_command(self):
        cases = [
            (["pull", "--json"], "pull"),
            (["--", "status"], "status"),
            (["audio-cache", "list"], "audio-cache"),
            (["--help"], None),
            (["--version"], None),
            ([], None),
            (["not-a-command"], None),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.assertEqual(invoked_command(argv), expected)

    def test_main_loads_only_the_invoked_command(self):
        cli = AgentStudioCLI()
        with (
            patch("poly.cli_commands.update.display_update_message"),
            patch.object(CompletionCommand, "run") as run,
        ):
            cli.main(["completion", "bash"])

        self.assertEqual(cli.commands, [CompletionCommand])
        run.assert_called_once()

    def test_main_loads_no_command_for_version(self):
        cli = AgentStudioCLI()
        with patch("sys.stdout", new_callable=StringIO), self.assertRaises(SystemExit):
            cli.main(["--version"])

        self.assertEqual(cli.commands, [])

    def test_help_and_version_import_no_command_module(self):
        script = (
            "import sys\n"
            "from poly.cli import AgentStudioCLI\n"
            "cli = AgentStudioCLI()\n"
            "cli.register_commands([])\n"
            "cli._create_parser().format_help()\n"
            "print(' '.join(m for m in sys.modules if m.startswith('poly.cli_commands.')"
            " and m != 'poly.cli_commands.base'))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "", msg="imported for --help")


class GroupedHelpOutputTest(unittest.TestCase):
    """Tests for the grouped section headers in `poly --help`."""

    def setUp(self):
        cli = AgentStudioCLI()
        cli.register_commands()
        self.commands = cli.commands
        self.help_text = _format_help_at_fixed_width(cli._create_parser())

    def test_every_command_has_a_known_group(self):
        """A command with a typo'd group would be silently dropped from its section."""
        for command in self.commands:
            self.assertIn(command.group, COMMAND_GROUP_ORDER, msg=command.command)

    def test_every_command_is_listed_once(self):
        """No command disappears from the help output when it is regrouped."""
        for command in self.commands:
            with self.subTest(command=command.command):
                self.assertIn(f"    {command.command} ", self.help_text)

    def test_headers_appear_in_declared_order(self):
        """Sections render in COMMAND_GROUP_ORDER, not registration order."""
        positions = [
            self.help_text.index(f"\n{title}:")
            for title in COMMAND_GROUP_ORDER
            if f"\n{title}:" in self.help_text
        ]
        self.assertEqual(positions, sorted(positions))

    def test_builder_api_group_lists_api_backed_commands(self):
        """The Builder API section holds the REST-API-backed command families."""
        section = self.help_text.split(f"\n{BUILDER_API_GROUP}:")[1]
        section = section.split(f"\n{OTHER_GROUP}:")[0]

        for command in ["functions", "conversations", "audio-cache", "deployments", "library"]:
            self.assertIn(command, section)
        self.assertNotIn("pull", section)
        # rtc/test/chat operate on local project/branch state, not pure remote
        # API calls, so they belong in Project sync instead.
        for command in ["rtc", "test", "chat"]:
            self.assertNotIn(f"    {command} ", section)

    def test_commands_are_listed_before_options(self):
        """Commands matter more than -h/-v, so they come first."""
        self.assertLess(
            self.help_text.index(f"{COMMAND_GROUP_ORDER[0]}:"),
            self.help_text.index("options:"),
        )

    def test_no_trailing_whitespace_or_blank_runs(self):
        """The header mechanism must not leave ragged whitespace behind."""
        lines = self.help_text.split("\n")
        self.assertEqual([line for line in lines if line != line.rstrip()], [])
        self.assertNotIn("\n\n\n", self.help_text)

    def test_subparsers_placeholder_line_is_hidden(self):
        """The <command> metavar belongs in the usage line, not the body."""
        self.assertIn("<command>", self.help_text.partition("\n\n")[0])
        self.assertNotIn("<command>", _help_body(self.help_text))

    def test_unknown_group_still_renders(self):
        """A subcommand with an unrecognised group is shown rather than dropped."""
        parser = ArgumentParser(formatter_class=GroupedHelpFormatter)
        subparsers = add_grouped_subparsers(parser, dest="command", metavar="<command>")
        subparsers.add_parser("known", help="A grouped command.")
        subparsers.add_parser("stray", help="A stray command.")

        group_subcommands(
            subparsers,
            {"known": BUILDER_API_GROUP, "stray": "Not A Real Group"},
            [BUILDER_API_GROUP],
        )

        help_text = parser.format_help()
        self.assertIn("stray", help_text)
        self.assertIn(f"{OTHER_GROUP}:", help_text)

    def test_unmapped_subcommand_falls_back(self):
        """A subcommand absent from the mapping still appears, under the fallback."""
        parser = ArgumentParser(formatter_class=GroupedHelpFormatter)
        subparsers = add_grouped_subparsers(parser, dest="command", metavar="<command>")
        subparsers.add_parser("forgotten", help="Never assigned a group.")

        group_subcommands(subparsers, {}, [BUILDER_API_GROUP], fallback_group="Leftovers")

        help_text = parser.format_help()
        self.assertIn("Leftovers:", help_text)
        self.assertIn("forgotten", help_text)


class EnvironmentNamesTest(unittest.TestCase):
    """Environment flags advertise staging and draft, and keep the platform names working."""

    def setUp(self):
        cli = AgentStudioCLI()
        cli.register_commands()
        self.parser = cli._create_parser()

    def _parse(self, argv: str) -> Namespace:
        return self.parser.parse_args(shlex.split(argv))

    def _help(self, *path: str) -> str:
        parser = self.parser
        for name in path:
            action = [a for a in parser._actions if isinstance(a, _SubParsersAction)][0]
            parser = action.choices[name]
        return _format_help_at_fixed_width(parser)

    def test_staging_resolves_to_pre_release(self):
        cases = {
            "deployments list --env staging": ("env", "pre-release"),
            "deployments show abc123 --env staging": ("env", "pre-release"),
            "chat -e staging": ("environment", "pre-release"),
            "branch create hotfix --env staging": ("environment", "pre-release"),
            "rtc push --env staging": ("env", "pre-release"),
            "push --include-rtc --rtc-env staging": ("rtc_env", "pre-release"),
            "conversations search --env staging": ("env", ["pre-release"]),
        }
        for argv, (dest, expected) in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(getattr(self._parse(argv), dest), expected)

    def test_draft_resolves_to_sandbox_for_rtc(self):
        self.assertEqual(self._parse("rtc pull --env draft").env, "sandbox")
        self.assertEqual(self._parse("rtc edit --env DRAFT").env, "sandbox")
        self.assertEqual(self._parse("push --include-rtc --rtc-env draft").rtc_env, "sandbox")

    def test_platform_names_still_parse(self):
        self.assertEqual(self._parse("deployments list --env sandbox").env, "sandbox")
        self.assertEqual(self._parse("chat -e pre-release").environment, "pre-release")
        self.assertEqual(self._parse("rtc push --env sandbox").env, "sandbox")

    def test_draft_is_rtc_only(self):
        with patch("sys.stderr", new_callable=StringIO), self.assertRaises(SystemExit):
            self._parse("deployments list --env draft")

    def test_help_advertises_new_names_only(self):
        cases = {
            ("deployments", "list"): "{staging,live}",
            ("chat",): "{branch,staging,live}",
            ("rtc", "push"): "{draft,staging,live}",
            ("rtc", "pull"): "{draft,staging,live,all}",
        }
        for path, choices in cases.items():
            with self.subTest(command=" ".join(path)):
                help_text = self._help(*path)
                self.assertIn(choices, help_text)
                self.assertNotIn("sandbox", help_text)
                self.assertNotIn("pre-release", help_text)

    def test_promote_is_hidden_but_still_parses(self):
        self.assertNotIn("promote", self._help("deployments"))
        args = self._parse("deployments promote --from abc123 --to staging")
        self.assertEqual(args.deployments_subcommand, "promote")
        self.assertEqual(args.to_env, "pre-release")

    def test_rtc_output_uses_advertised_names(self):
        from poly.cli_commands.shared import env_label, rtc_env_label

        self.assertEqual(rtc_env_label("sandbox"), "draft")
        self.assertEqual(rtc_env_label("pre-release"), "staging")
        self.assertEqual(env_label("pre-release"), "staging")
        self.assertEqual(env_label("live"), "live")


class GroupedBranchHelpOutputTest(unittest.TestCase):
    """Tests for the grouped section headers in `poly branch --help`."""

    def setUp(self):
        cli = AgentStudioCLI()
        cli.register_commands()
        parser = cli._create_parser()
        branch_action = [a for a in parser._actions if isinstance(a, _SubParsersAction)][0]
        self.help_text = _format_help_at_fixed_width(branch_action.choices["branch"])

    def test_every_branch_subcommand_is_grouped(self):
        """The mapping must cover every registered branch subcommand."""
        cli = AgentStudioCLI()
        cli.register_commands()
        parser = cli._create_parser()
        branch_action = [a for a in parser._actions if isinstance(a, _SubParsersAction)][0]
        branch_parser = branch_action.choices["branch"]
        registered = [a for a in branch_parser._actions if isinstance(a, _SubParsersAction)][
            0
        ].choices

        self.assertEqual(set(registered), set(BRANCH_SUBCOMMAND_GROUPS))

    def test_lifecycle_and_inspect_sections_render(self):
        """Both sections appear, lifecycle first."""
        self.assertIn(f"{BRANCH_LIFECYCLE_GROUP}:", self.help_text)
        self.assertIn(f"{BRANCH_INSPECT_GROUP}:", self.help_text)
        self.assertLess(
            self.help_text.index(f"{BRANCH_LIFECYCLE_GROUP}:"),
            self.help_text.index(f"{BRANCH_INSPECT_GROUP}:"),
        )

    def test_inspect_section_holds_read_only_subcommands(self):
        """diff/review/status are grouped as inspection, not lifecycle."""
        inspect_section = self.help_text.split(f"{BRANCH_INSPECT_GROUP}:")[1]

        for subcommand in ["diff", "review", "status"]:
            self.assertIn(subcommand, inspect_section)
        for subcommand in ["create", "switch", "merge"]:
            self.assertNotIn(f"    {subcommand} ", inspect_section)

    def test_description_examples_are_still_raw(self):
        """The hand-formatted example block must survive the grouped formatter."""
        self.assertIn("  poly branch create new-branch", self.help_text)

    def test_no_placeholder_or_ragged_whitespace(self):
        """Same cleanup guarantees as the root parser."""
        self.assertNotIn("<subcommand>", _help_body(self.help_text))
        self.assertNotIn("positional arguments:", self.help_text)
        self.assertNotIn("\n\n\n", self.help_text)
        lines = self.help_text.split("\n")
        self.assertEqual([line for line in lines if line != line.rstrip()], [])


class GroupedFunctionsHelpOutputTest(unittest.TestCase):
    """Tests for the grouped section headers in `poly functions --help`."""

    def _functions_parser(self):
        cli = AgentStudioCLI()
        cli.register_commands()
        parser = cli._create_parser()
        root = [a for a in parser._actions if isinstance(a, _SubParsersAction)][0]
        return root.choices["functions"]

    def setUp(self):
        self.help_text = _format_help_at_fixed_width(self._functions_parser())

    def test_every_functions_subcommand_is_grouped(self):
        """The mapping must cover every registered functions subcommand."""
        functions_parser = self._functions_parser()
        registered = [a for a in functions_parser._actions if isinstance(a, _SubParsersAction)][
            0
        ].choices

        self.assertEqual(set(registered), set(FUNCTIONS_SUBCOMMAND_GROUPS))

    def test_all_sections_render_in_order(self):
        """Every section appears, in the declared order."""
        positions = []
        for title in FUNCTIONS_SUBCOMMAND_GROUP_ORDER:
            self.assertIn(f"{title}:", self.help_text)
            positions.append(self.help_text.index(f"{title}:"))

        self.assertEqual(positions, sorted(positions))

    def test_description_examples_are_still_raw(self):
        """The hand-formatted example block must survive the grouped formatter."""
        self.assertIn("  poly functions validate", self.help_text)

    def test_no_placeholder_or_ragged_whitespace(self):
        """Same cleanup guarantees as the other grouped parsers."""
        self.assertNotIn("<subcommand>", _help_body(self.help_text))
        self.assertNotIn("positional arguments:", self.help_text)
        self.assertNotIn("\n\n\n", self.help_text)
        lines = self.help_text.split("\n")
        self.assertEqual([line for line in lines if line != line.rstrip()], [])


class DeploymentsSimplifiedModeTest(unittest.TestCase):
    """Deployment-mode awareness across the deployments command family.

    Under simplified deployments main deploys straight to live and sandbox is frozen
    at its pre-migration state, so these commands must target live rather than reading
    or writing the stale sandbox history. Legacy-mode behaviour is covered by the
    DeploymentsShowTest/PromoteTest/RollbackTest classes above.
    """

    VERSIONS = [
        {
            "id": "dep-1",
            "version_hash": "abc123456xyz",
            "deployment_metadata": {"deployment_message": "initial release"},
        },
        {
            "id": "dep-2",
            "version_hash": "def789012xyz",
            "deployment_metadata": {"deployment_message": "hotfix"},
        },
    ]
    ACTIVE_HASHES = {"sandbox": "abc123456xyz", "live": "abc123456xyz"}

    def setUp(self):
        self.mock_load_patcher = patch("poly.cli_commands.deployments.load_project")
        self.mock_load = self.mock_load_patcher.start()
        self.proj = MagicMock()
        self.proj.get_deployments.return_value = (list(self.VERSIONS), dict(self.ACTIVE_HASHES))
        self.proj.rollback_deployment.return_value = True
        self.mock_load.return_value = self.proj

    def tearDown(self):
        patch.stopall()

    def _client_envs_queried(self):
        """Every client_env passed to get_deployments, positional or keyword."""
        return [
            call.kwargs.get("client_env", call.args[0] if call.args else None)
            for call in self.proj.get_deployments.call_args_list
        ]

    # ── list ─────────────────────────────────────────────────────────

    @patch("poly.output.console.print_deployments")
    def test_list_defaults_to_live_when_simplified(self, _mock_print):
        """With no --env, a converged project lists live rather than frozen sandbox."""
        self.proj.using_simplified_deployments = True

        DeploymentsCommand.deployments_list(TEST_DIR)

        self.assertEqual(self._client_envs_queried(), ["live"])

    @patch("poly.output.console.print_deployments")
    def test_list_defaults_to_sandbox_when_not_simplified(self, _mock_print):
        """An unmigrated project keeps the legacy sandbox default."""
        self.proj.using_simplified_deployments = False

        DeploymentsCommand.deployments_list(TEST_DIR)

        self.assertEqual(self._client_envs_queried(), ["sandbox"])

    @patch("poly.output.console.print_deployments")
    def test_list_explicit_env_wins_when_simplified(self, _mock_print):
        """--env sandbox still reads the frozen pre-migration history."""
        self.proj.using_simplified_deployments = True

        DeploymentsCommand.deployments_list(TEST_DIR, environment="sandbox")

        self.assertEqual(self._client_envs_queried(), ["sandbox"])

    # ── show ─────────────────────────────────────────────────────────

    @patch("poly.output.console.print_deployment_show")
    def test_show_defaults_to_live_when_simplified(self, _mock_print):
        """show defaults to live, then reads sandbox for the included-deployment history."""
        self.proj.using_simplified_deployments = True

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="abc123456")

        self.assertEqual(self._client_envs_queried(), ["live", "sandbox"])

    @patch("poly.cli_commands.deployments.json_print")
    def test_show_reports_no_included_deployments_for_a_post_migration_deploy(self, mock_json):
        """A live-only hash is absent from frozen sandbox, so nothing is bundled into it."""
        self.proj.using_simplified_deployments = True
        live_only = [
            {
                "id": "dep-live",
                "version_hash": "live99999xyz",
                "deployment_metadata": {"deployment_message": "merge to main"},
            }
        ]
        # live holds the merge; sandbox is frozen and never saw this hash
        self.proj.get_deployments.side_effect = [
            (live_only, {"live": "live99999xyz"}),
            (list(self.VERSIONS), dict(self.ACTIVE_HASHES)),
        ]

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="live99999", output_json=True)

        payload = mock_json.call_args[0][0]
        self.assertEqual(payload["included_deployments"], [])
        self.assertFalse(payload["is_rollback"])

    @patch("poly.cli_commands.deployments.json_print")
    def test_show_still_resolves_included_for_a_pre_migration_deploy(self, mock_json):
        """A pre-migration promotion kept its sandbox hash, so its bundle still resolves."""
        self.proj.using_simplified_deployments = True
        promoted = [{**self.VERSIONS[0]}]
        self.proj.get_deployments.side_effect = [
            (promoted, {"live": "abc123456xyz"}),
            (list(self.VERSIONS), dict(self.ACTIVE_HASHES)),
        ]

        DeploymentsCommand.deployments_show(TEST_DIR, version_hash="abc123456", output_json=True)

        payload = mock_json.call_args[0][0]
        self.assertEqual(
            [d["version_hash"] for d in payload["included_deployments"]],
            ["abc123456xyz", "def789012xyz"],
        )

    # ── promote ──────────────────────────────────────────────────────

    @patch("poly.output.console.error")
    def test_promote_blocked_when_simplified(self, mock_error):
        """Promote is refused before any API call — the platform does not reject it."""
        self.proj.using_simplified_deployments = True

        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_promote(
                TEST_DIR, from_deployment="abc123456", to_env="live", force=True
            )

        self.assertEqual(ctx.exception.code, 1)
        self.proj.promote_deployment.assert_not_called()
        self.proj.get_deployments.assert_not_called()
        self.assertIn("simplified deployments", mock_error.call_args[0][0])

    @patch("poly.cli_commands.deployments.json_print")
    def test_promote_blocked_when_simplified_json(self, mock_json):
        """The refusal is machine-readable in --json mode."""
        self.proj.using_simplified_deployments = True

        with self.assertRaises(SystemExit) as ctx:
            DeploymentsCommand.deployments_promote(
                TEST_DIR, from_deployment="abc123456", to_env="live", output_json=True
            )

        self.assertEqual(ctx.exception.code, 1)
        self.proj.promote_deployment.assert_not_called()
        payload = mock_json.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("simplified deployments", payload["error"])

    # ── rollback ─────────────────────────────────────────────────────

    @patch("poly.output.console.success")
    def test_rollback_targets_live_when_simplified(self, mock_success):
        """Rollback reads live candidates — the only target the platform accepts."""
        self.proj.using_simplified_deployments = True

        DeploymentsCommand.deployments_rollback(TEST_DIR, deployment="abc123456", force=True)

        self.assertEqual(self._client_envs_queried(), ["live"])
        self.proj.rollback_deployment.assert_called_once_with("dep-1", message="initial release")
        self.assertIn("Live", mock_success.call_args[0][0])


class _FakeDistribution:
    """Stand-in for importlib.metadata.Distribution that serves one metadata file."""

    def __init__(self, direct_url_text: str | None):
        self.direct_url_text = direct_url_text

    def read_text(self, filename: str) -> str | None:
        """Return the file's contents, or None when the distribution does not ship it."""
        return self.direct_url_text if filename == "direct_url.json" else None


class EditableInstallDetectionTest(unittest.TestCase):
    """Tests for is_editable_install (PEP 610 direct_url.json marker)."""

    def _is_editable_with_direct_url(self, direct_url_text: str | None) -> bool:
        """Run the editable check against a distribution shipping the given direct_url.json."""
        with patch(
            "importlib.metadata.distribution",
            return_value=_FakeDistribution(direct_url_text),
        ):
            return install_method.is_editable_install()

    def test_editable_flag_true_is_editable(self):
        """A 'pip install -e .' checkout records dir_info.editable = true."""
        direct_url = json.dumps(
            {"url": "file:///Users/x/adk", "dir_info": {"editable": True}},
        )

        self.assertTrue(self._is_editable_with_direct_url(direct_url))

    def test_editable_flag_false_is_not_editable(self):
        """Installing from a local directory without -e records editable = false."""
        direct_url = json.dumps(
            {"url": "file:///Users/x/adk", "dir_info": {"editable": False}},
        )

        self.assertFalse(self._is_editable_with_direct_url(direct_url))

    def test_missing_dir_info_is_not_editable(self):
        """A VCS install has no dir_info block at all, so it is not editable."""
        direct_url = json.dumps(
            {
                "url": "https://github.com/PolyAI-LDN/adk",
                "vcs_info": {"vcs": "git", "commit_id": "abc123"},
            },
        )

        self.assertFalse(self._is_editable_with_direct_url(direct_url))

    def test_no_direct_url_file_is_not_editable(self):
        """A wheel from PyPI ships no direct_url.json, so read_text returns None."""
        self.assertFalse(self._is_editable_with_direct_url(None))

    def test_package_not_found_is_not_editable(self):
        """When polyai-adk has no installed distribution the check falls back to False."""
        with patch("importlib.metadata.distribution", side_effect=PackageNotFoundError):
            self.assertFalse(install_method.is_editable_install())


class InstallMethodDetectionTest(unittest.TestCase):
    """Tests for detect_install_method across real-world sys.prefix values."""

    def _detect(self, prefix: str, uv_on_path: bool = True) -> str:
        """Detect the install method for a sys.prefix, with the editable check ruled out."""
        with (
            patch("poly.utils.install_method.is_editable_install", return_value=False),
            patch("sys.prefix", prefix),
            patch("shutil.which", return_value="/usr/local/bin/uv" if uv_on_path else None),
        ):
            return install_method.detect_install_method()

    def test_editable_checkout_wins_over_prefix(self):
        """An editable install is reported as such even from a uv cache prefix."""
        with (
            patch("poly.utils.install_method.is_editable_install", return_value=True),
            patch("sys.prefix", "/Users/x/.cache/uv/archive-v0/QkiymbOgtpuIQfwx"),
        ):
            self.assertEqual(install_method.detect_install_method(), "editable")

    def test_uvx_archive_cache_is_ephemeral(self):
        """'uvx polyai-adk' runs from the versioned archive cache."""
        prefix = "/Users/x/.cache/uv/archive-v0/QkiymbOgtpuIQfwx"

        self.assertEqual(self._detect(prefix), "ephemeral")

    def test_uv_build_temp_dir_is_ephemeral(self):
        """uv's temporary build environments live under builds-v0."""
        prefix = "/Users/x/.cache/uv/builds-v0/.tmpPAhuix"

        self.assertEqual(self._detect(prefix), "ephemeral")

    def test_uv_run_with_environment_is_ephemeral(self):
        """'uv run --with polyai-adk' creates a throwaway environment under environments-v2."""
        prefix = "/Users/x/.cache/uv/environments-v2/abc"

        self.assertEqual(self._detect(prefix), "ephemeral")

    def test_uv_tool_install_is_uv_tool(self):
        """'uv tool install polyai-adk' places the venv under uv/tools."""
        prefix = "/Users/x/.local/share/uv/tools/polyai-adk"

        self.assertEqual(self._detect(prefix), "uv-tool")

    def test_pipx_install_is_pipx(self):
        """'pipx install polyai-adk' places the venv under pipx/venvs."""
        prefix = "/Users/x/.local/pipx/venvs/polyai-adk"

        self.assertEqual(self._detect(prefix), "pipx")

    def test_windows_pipx_prefix_is_pipx(self):
        """Backslash-separated Windows prefixes are normalised before matching."""
        prefix = "C:\\Users\\x\\.local\\pipx\\venvs\\polyai-adk"

        self.assertEqual(self._detect(prefix), "pipx")

    def test_project_venv_with_uv_available_is_uv_pip(self):
        """A plain project venv is upgraded with uv when uv is on PATH."""
        prefix = "/Users/x/adk/.venv"

        self.assertEqual(self._detect(prefix, uv_on_path=True), "uv-pip")

    def test_project_venv_without_uv_is_pip(self):
        """The same venv falls back to pip when uv is not installed."""
        prefix = "/Users/x/adk/.venv"

        self.assertEqual(self._detect(prefix, uv_on_path=False), "pip")

    def test_conda_environment_with_uv_available_is_uv_pip(self):
        """A conda environment is not special-cased, so it follows the uv-on-PATH rule."""
        prefix = "/opt/homebrew/Caskroom/miniconda/base/envs/foo"

        self.assertEqual(self._detect(prefix, uv_on_path=True), "uv-pip")

    def test_conda_environment_without_uv_is_pip(self):
        """Without uv on PATH a conda environment is upgraded with pip."""
        prefix = "/opt/homebrew/Caskroom/miniconda/base/envs/foo"

        self.assertEqual(self._detect(prefix, uv_on_path=False), "pip")


class RefuseIfNotUpgradableTest(unittest.TestCase):
    """Tests for which installs UpdateCommand.refuse_if_not_upgradable refuses, and what it says."""

    WINDOWS_PYTHON = "C:\\Program Files\\Python312\\python.exe"

    def _start(self, patcher) -> MagicMock:
        """Start a patch for the duration of the test."""
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def _patch(self, target: str, **kwargs) -> MagicMock:
        return self._start(patch(target, **kwargs))

    def _patch_update(self, attribute: str, **kwargs) -> MagicMock:
        return self._start(patch.object(UpdateCommand, attribute, **kwargs))

    def setUp(self):
        """Simulate a pip install on Windows, with the call extra installed."""
        self.method = self._patch(
            "poly.cli_commands.update.detect_install_method", return_value="pip"
        )
        self._patch_update("_package_spec", return_value="polyai-adk[call]")
        self._patch("sys.platform", new="win32")
        self._patch("sys.executable", new=self.WINDOWS_PYTHON)
        self.warning = self._patch("poly.output.console.warning")

    def test_windows_pip_install_is_refused(self):
        """pip cannot replace the running poly.exe, so the update is refused, not attempted."""
        self.assertTrue(UpdateCommand.refuse_if_not_upgradable(output_json=False))

    def test_windows_pip_refusal_gives_the_pip_command_to_run(self):
        """The message names the exact pip command for PowerShell, which runs a quoted path
        only after `&`."""
        UpdateCommand.refuse_if_not_upgradable(output_json=False)

        message = self.warning.call_args[0][0]
        self.assertIn(
            "& 'C:\\Program Files\\Python312\\python.exe' -m pip install --upgrade "
            "'polyai-adk\\[call]'",
            message,
        )
        self.assertIn("poly update --skills-only", message)

    def test_windows_refusal_quotes_a_path_powershell_would_misread(self):
        """In PowerShell a `'` ends a string and `$` expands a variable, even in double quotes."""
        self._patch("sys.executable", new="C:\\Users\\O'Brien\\$work\\python.exe")

        UpdateCommand.refuse_if_not_upgradable(output_json=False)

        self.assertIn(
            "& 'C:\\Users\\O''Brien\\$work\\python.exe' -m pip", self.warning.call_args[0][0]
        )

    def test_windows_refusal_keeps_the_command_on_one_line(self):
        """A command wrapped across two lines doesn't run when pasted."""
        UpdateCommand.refuse_if_not_upgradable(output_json=False)

        self.assertTrue(self.warning.call_args.kwargs["soft_wrap"])

    @patch("poly.cli_commands.update.json_print")
    def test_windows_pip_refusal_pins_the_target_version(self, mock_json_print):
        """With --to, the suggested command installs that version, unescaped in JSON."""
        UpdateCommand.refuse_if_not_upgradable(output_json=True, target_version="0.52.0")

        payload = mock_json_print.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("-m pip install 'polyai-adk[call]==0.52.0'", payload["error"])

    def test_pip_install_off_windows_is_upgradable(self):
        """pip can replace a running script on macOS and Linux, so nothing is refused."""
        self._patch("sys.platform", new="darwin")

        self.assertFalse(UpdateCommand.refuse_if_not_upgradable(output_json=False))

    def test_every_windows_install_is_refused_with_its_own_command(self):
        """Every method's upgrade replaces files the running poly uses, so none runs in place."""
        commands = {
            "uv-tool": "uv tool upgrade polyai-adk",
            "pipx": "pipx upgrade polyai-adk",
            "uv-pip": (
                "uv pip install --python 'C:\\Program Files\\Python312\\python.exe' "
                "--upgrade 'polyai-adk\\[call]'"
            ),
        }
        for method, command in commands.items():
            with self.subTest(method):
                self.method.return_value = method

                self.assertTrue(UpdateCommand.refuse_if_not_upgradable(output_json=False))
                self.assertIn(command, self.warning.call_args[0][0])

    def test_windows_install_is_not_refused_when_nothing_is_installed(self):
        """Checking for updates and refreshing skills replace nothing, so they still run."""
        self.assertFalse(
            UpdateCommand.refuse_if_not_upgradable(output_json=False, installing=False)
        )

    @patch("poly.output.console.info")
    def test_windows_check_still_reports_an_update(self, mock_info):
        self._patch_update("check_for_updates", return_value=(True, "9.9.9"))

        UpdateCommand.update(check=True, output_json=False)

        self.warning.assert_not_called()
        self.assertIn("Update available", mock_info.call_args[0][0])

    @patch("poly.output.console.info")
    def test_windows_update_refuses_before_announcing_it(self, mock_info):
        self._patch_update("check_for_updates", return_value=(True, "9.9.9"))
        run = self._patch("poly.cli_commands.update.subprocess.run")

        UpdateCommand.update(check=False, output_json=False)

        self.warning.assert_called_once()
        run.assert_not_called()
        announced = [c[0][0] for c in mock_info.call_args_list]
        self.assertFalse(any("Updating Poly CLI" in m for m in announced), announced)

    @patch("poly.output.console.info")
    def test_windows_update_with_nothing_new_still_refreshes_skills(self, mock_info):
        self._patch_update("check_for_updates", return_value=(False, "0.0.1"))
        skills = self._patch_update("update_skills_step", return_value=True)

        UpdateCommand.update(check=False, output_json=False)

        self.warning.assert_not_called()
        skills.assert_called_once()

    def test_editable_install_is_still_refused(self):
        """The existing refusals are unchanged."""
        self.method.return_value = "editable"

        self.assertTrue(UpdateCommand.refuse_if_not_upgradable(output_json=False))
        self.assertIn("editable/dev mode", self.warning.call_args[0][0])

    def test_perform_update_never_runs_pip_on_windows(self):
        """perform_update refuses as well, so calling it directly cannot break the install."""
        run = self._patch("poly.cli_commands.update.subprocess.run")

        self.assertFalse(UpdateCommand.perform_update(output_json=False))
        run.assert_not_called()


class IsNewerVersionTest(unittest.TestCase):
    """Tests for shared.is_newer_version, which gates the 'update available' message."""

    def test_higher_version_is_newer(self):
        """A released version above the installed one is an update."""
        self.assertTrue(is_newer_version("0.54.0", "0.53.0"))

    def test_lower_version_is_not_newer(self):
        """A version below the installed one is not an update."""
        self.assertFalse(is_newer_version("0.52.0", "0.53.0"))

    def test_equal_versions_are_not_newer(self):
        """Being on the latest release means there is nothing to install."""
        self.assertFalse(is_newer_version("0.53.0", "0.53.0"))

    def test_unknown_candidate_is_not_newer(self):
        """PyPI being unreachable yields 'unknown', which must not offer an update."""
        self.assertFalse(is_newer_version("unknown", "0.53.0"))

    def test_unknown_current_is_not_newer(self):
        """An uninstallable local build reports 'unknown', which must not offer an update."""
        self.assertFalse(is_newer_version("0.53.0", "unknown"))

    def test_release_candidate_above_current_is_newer(self):
        """A pre-release still sorts above an older stable release."""
        self.assertTrue(is_newer_version("0.54.0rc1", "0.53.0"))

    def test_extra_segment_is_newer_than_base_version(self):
        """A post-style '0.53.0.1' build sorts above plain '0.53.0'."""
        self.assertTrue(is_newer_version("0.53.0.1", "0.53.0"))

    def test_local_dev_build_does_not_report_an_update(self):
        """A local '+g<sha>' build of the latest release is not behind it.

        A plain '!=' comparison used to report an update on every run for these.
        """
        self.assertFalse(is_newer_version("0.53.0", "0.53.0+g7ccb68e"))

    def test_dev_build_ahead_of_latest_release_does_not_report_an_update(self):
        """A '0.53.1.dev1' checkout is already ahead of the released 0.53.0."""
        self.assertFalse(is_newer_version("0.53.0", "0.53.1.dev1"))


class _FakePyPIResponse:
    """Stand-in for a requests Response serving the PyPI JSON API."""

    def __init__(self, payload: dict, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        """Raise like requests does when the response is an error status."""
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")

    def json(self) -> dict:
        """Return the decoded response body."""
        return self.payload


class GetAvailableVersionsTest(unittest.TestCase):
    """Tests for shared.get_available_versions, which lists releases for '--to'."""

    def _versions_for_response(self, response: _FakePyPIResponse) -> list[str]:
        """Run the lookup against a stubbed PyPI response."""
        with patch("requests.get", return_value=response):
            return get_available_versions()

    def test_versions_are_sorted_oldest_first_by_version_order(self):
        """Sorting is by real version ordering, so 0.9.0 comes before 0.10.0."""
        response = _FakePyPIResponse({"releases": {"0.10.0": [], "0.9.0": [], "0.53.0": []}})

        self.assertEqual(self._versions_for_response(response), ["0.9.0", "0.10.0", "0.53.0"])

    def test_unparseable_versions_are_skipped(self):
        """A malformed release key is dropped instead of failing the whole lookup."""
        response = _FakePyPIResponse(
            {"releases": {"0.52.0": [], "not-a-version": [], "0.53.0": []}}
        )

        self.assertEqual(self._versions_for_response(response), ["0.52.0", "0.53.0"])

    def test_missing_releases_key_returns_empty_list(self):
        """A response without a releases block yields no versions."""
        response = _FakePyPIResponse({"info": {"version": "0.53.0"}})

        self.assertEqual(self._versions_for_response(response), [])

    def test_network_error_returns_empty_list(self):
        """An unreachable PyPI is reported as 'no versions known', not an exception."""
        with patch("requests.get", side_effect=requests.ConnectionError("no network")):
            self.assertEqual(get_available_versions(), [])

    def test_error_status_returns_empty_list(self):
        """A non-200 response is treated the same as being offline."""
        response = _FakePyPIResponse({"releases": {"0.53.0": []}}, status_code=404)

        self.assertEqual(self._versions_for_response(response), [])


class UpgradeCommandTest(unittest.TestCase):
    """Tests for UpdateCommand._upgrade_command across install methods."""

    def setUp(self):
        """Install without the call extra, so the spec is the bare package name."""
        patcher = patch.object(UpdateCommand, "_package_spec", return_value="polyai-adk")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_uv_tool_latest_upgrades_in_place(self):
        """Without a target version, a uv tool install is upgraded to the latest."""
        command = UpdateCommand._upgrade_command("uv-tool", None)

        self.assertEqual(command, ["uv", "tool", "upgrade", "polyai-adk"])

    def test_uv_tool_pinned_reinstalls_with_force(self):
        """'uv tool upgrade' never moves backwards, so a pinned spec reinstalls instead."""
        command = UpdateCommand._upgrade_command("uv-tool", "0.52.0")

        self.assertEqual(command, ["uv", "tool", "install", "--force", "polyai-adk==0.52.0"])

    def test_pipx_latest_upgrades_in_place(self):
        """Without a target version, a pipx install is upgraded to the latest."""
        command = UpdateCommand._upgrade_command("pipx", None)

        self.assertEqual(command, ["pipx", "upgrade", "polyai-adk"])

    def test_pipx_pinned_reinstalls_with_force(self):
        """'pipx upgrade' never moves backwards, so a pinned spec reinstalls instead."""
        command = UpdateCommand._upgrade_command("pipx", "0.52.0")

        self.assertEqual(command, ["pipx", "install", "--force", "polyai-adk==0.52.0"])

    def test_uv_pip_latest_passes_upgrade_flag(self):
        """A uv-managed venv upgrades with 'uv pip install --upgrade', into poly's own venv
        whether or not it's active."""
        command = UpdateCommand._upgrade_command("uv-pip", None)

        self.assertEqual(
            command,
            ["uv", "pip", "install", "--python", sys.executable, "--upgrade", "polyai-adk"],
        )

    def test_uv_pip_pinned_drops_upgrade_flag(self):
        """A pinned spec installs exactly that version, so --upgrade is dropped."""
        command = UpdateCommand._upgrade_command("uv-pip", "0.52.0")

        self.assertEqual(
            command, ["uv", "pip", "install", "--python", sys.executable, "polyai-adk==0.52.0"]
        )

    def test_pip_latest_passes_upgrade_flag(self):
        """A plain venv upgrades via the running interpreter's pip."""
        command = UpdateCommand._upgrade_command("pip", None)

        self.assertEqual(
            command, [sys.executable, "-m", "pip", "install", "--upgrade", "polyai-adk"]
        )

    def test_pip_pinned_drops_upgrade_flag(self):
        """A pinned spec installs exactly that version, so --upgrade is dropped."""
        command = UpdateCommand._upgrade_command("pip", "0.52.0")

        self.assertEqual(command, [sys.executable, "-m", "pip", "install", "polyai-adk==0.52.0"])

    def test_no_pinned_command_carries_upgrade_flag(self):
        """--upgrade alongside a pinned spec would block downgrades, so it is never used."""
        for method in ("uv-tool", "pipx", "uv-pip", "pip"):
            with self.subTest(method=method):
                self.assertNotIn("--upgrade", UpdateCommand._upgrade_command(method, "0.52.0"))


class PackageSpecTest(unittest.TestCase):
    """Tests for UpdateCommand._package_spec, which keeps the call extra across updates."""

    def test_voice_deps_installed_keeps_call_extra(self):
        """When aiortc is importable the call extra is installed, so the spec requests it."""
        with patch("poly.cli_commands.update.importlib.util.find_spec", return_value=MagicMock()):
            self.assertEqual(UpdateCommand._package_spec(), "polyai-adk[call]")

    def test_voice_deps_missing_uses_bare_package(self):
        """Without aiortc the extra was never installed, so the bare package is requested."""
        with patch("poly.cli_commands.update.importlib.util.find_spec", return_value=None):
            self.assertEqual(UpdateCommand._package_spec(), "polyai-adk")


class UpgradeCommandWithCallExtraTest(unittest.TestCase):
    """Tests for UpdateCommand._upgrade_command when the call extra is installed."""

    def setUp(self):
        """Install with the call extra, so the spec carries it."""
        patcher = patch.object(UpdateCommand, "_package_spec", return_value="polyai-adk[call]")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_uv_tool_latest_upgrades_by_tool_name(self):
        """'uv tool upgrade' takes the tool name and reapplies the recorded extras itself."""
        command = UpdateCommand._upgrade_command("uv-tool", None)

        self.assertEqual(command, ["uv", "tool", "upgrade", "polyai-adk"])

    def test_uv_tool_pinned_reinstall_keeps_call_extra(self):
        """A forced reinstall replaces uv's record of the extras, so the spec must carry it."""
        command = UpdateCommand._upgrade_command("uv-tool", "0.52.0")

        self.assertEqual(command, ["uv", "tool", "install", "--force", "polyai-adk[call]==0.52.0"])

    def test_pipx_latest_upgrades_by_tool_name(self):
        """'pipx upgrade' takes the tool name and reapplies the recorded extras itself."""
        command = UpdateCommand._upgrade_command("pipx", None)

        self.assertEqual(command, ["pipx", "upgrade", "polyai-adk"])

    def test_pipx_pinned_reinstall_keeps_call_extra(self):
        """A forced pipx reinstall must request the extra again or the voice deps are lost."""
        command = UpdateCommand._upgrade_command("pipx", "0.52.0")

        self.assertEqual(command, ["pipx", "install", "--force", "polyai-adk[call]==0.52.0"])

    def test_uv_pip_latest_keeps_call_extra(self):
        """An upgrade in a uv-managed venv also upgrades the voice deps."""
        command = UpdateCommand._upgrade_command("uv-pip", None)

        self.assertEqual(
            command,
            ["uv", "pip", "install", "--python", sys.executable, "--upgrade", "polyai-adk[call]"],
        )

    def test_uv_pip_pinned_keeps_call_extra(self):
        """A pinned install in a uv-managed venv requests the extra at that version."""
        command = UpdateCommand._upgrade_command("uv-pip", "0.52.0")

        self.assertEqual(
            command,
            ["uv", "pip", "install", "--python", sys.executable, "polyai-adk[call]==0.52.0"],
        )

    def test_pip_latest_keeps_call_extra(self):
        """An upgrade via pip also upgrades the voice deps."""
        command = UpdateCommand._upgrade_command("pip", None)

        self.assertEqual(
            command, [sys.executable, "-m", "pip", "install", "--upgrade", "polyai-adk[call]"]
        )

    def test_pip_pinned_keeps_call_extra(self):
        """A pinned install via pip requests the extra at that version."""
        command = UpdateCommand._upgrade_command("pip", "0.52.0")

        self.assertEqual(
            command, [sys.executable, "-m", "pip", "install", "polyai-adk[call]==0.52.0"]
        )


class PerformUpdateFailureTest(unittest.TestCase):
    """Tests for how UpdateCommand.perform_update reports a failed install."""

    def setUp(self):
        """Simulate a uv tool install with the call extra whose installer fails.

        Off Windows, where poly update refuses before running the installer.
        """
        for patcher in (
            patch("poly.cli_commands.update.detect_install_method", return_value="uv-tool"),
            patch.object(UpdateCommand, "_package_spec", return_value="polyai-adk[call]"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("sys.platform", new="linux")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch(
            "poly.cli_commands.update.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "uv"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_error_shows_call_extra_literally(self):
        """'[call]' in the failed command is printed as text, not swallowed as Rich markup."""
        stderr = StringIO()
        test_console = Console(file=stderr, width=200)

        with patch("poly.output.console.err_console", test_console):
            with self.assertRaises(SystemExit):
                UpdateCommand.perform_update(output_json=False, target_version="0.52.0")

        self.assertIn("uv tool install --force polyai-adk[call]==0.52.0", stderr.getvalue())

    @patch("poly.cli_commands.update.json_print")
    def test_json_error_is_not_markup_escaped(self, mock_json_print):
        """JSON output is not rendered by Rich, so the command appears without escapes."""
        with self.assertRaises(SystemExit):
            UpdateCommand.perform_update(output_json=True, target_version="0.52.0")

        payload = mock_json_print.call_args[0][0]
        self.assertFalse(payload["success"])
        self.assertIn("uv tool install --force polyai-adk[call]==0.52.0", payload["error"])


class CheckVersionExistsTest(unittest.TestCase):
    """Tests for UpdateCommand.check_version_exists, which validates '--to VERSION'."""

    def _check(self, target_version: str, available: list[str]) -> bool:
        """Validate a target version against a stubbed set of PyPI releases."""
        with patch("poly.cli_commands.update.get_available_versions", return_value=available):
            return UpdateCommand.check_version_exists(target_version, output_json=False)

    def test_released_version_exists(self):
        """A version PyPI knows about can be installed."""
        self.assertTrue(self._check("0.52.0", ["0.51.0", "0.52.0", "0.53.0"]))

    def test_unreleased_version_does_not_exist(self):
        """A version PyPI does not list cannot be installed."""
        self.assertFalse(self._check("9.9.9", ["0.51.0", "0.52.0", "0.53.0"]))

    @patch("poly.output.console.error")
    def test_unreleased_version_error_names_recent_versions(self, mock_error):
        """The error suggests the newest releases, newest first, to guide a retry."""
        available = ["0.48.0", "0.49.0", "0.50.0", "0.51.0", "0.52.0", "0.53.0"]

        with patch("poly.cli_commands.update.get_available_versions", return_value=available):
            UpdateCommand.check_version_exists("9.9.9", output_json=False)

        message = mock_error.call_args[0][0]
        self.assertIn("'9.9.9' not found on PyPI", message)
        self.assertIn("0.53.0, 0.52.0, 0.51.0, 0.50.0, 0.49.0", message)
        self.assertNotIn("0.48.0", message)

    def test_unreachable_pypi_accepts_any_version(self):
        """With no version list to check against, the installer decides instead."""
        self.assertTrue(self._check("0.52.0", []))


class UpdateControlFlowTest(unittest.TestCase):
    """Tests for what UpdateCommand.update installs, checks, or skips."""

    def setUp(self):
        """Stub the network-backed lookups and the installer, and silence console output."""
        self.refuse_if_not_upgradable = self._patch_command("refuse_if_not_upgradable", False)
        self.check_for_updates = self._patch_command("check_for_updates", (True, "0.54.0"))
        self.check_version_exists = self._patch_command("check_version_exists", True)
        self.perform_update = self._patch_command("perform_update", True)
        self.update_skills_step = self._patch_command("update_skills_step", True)
        for console_function in ("info", "success"):
            patcher = patch(f"poly.output.console.{console_function}")
            patcher.start()
            self.addCleanup(patcher.stop)

    def _patch_command(self, name: str, return_value) -> MagicMock:
        """Replace an UpdateCommand method for the duration of the test."""
        patcher = patch.object(UpdateCommand, name, return_value=return_value)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def test_check_only_does_not_install_latest(self):
        """'poly update --check' reports the available version without installing it."""
        UpdateCommand.update(check=True, output_json=False)

        self.perform_update.assert_not_called()

    def test_check_only_does_not_install_target_version(self):
        """'poly update --check --to 0.52.0' validates the version without installing it."""
        UpdateCommand.update(check=True, output_json=False, target_version="0.52.0")

        self.check_version_exists.assert_called_once_with("0.52.0", False)
        self.perform_update.assert_not_called()

    def test_target_version_skips_the_update_available_check(self):
        """An explicit target bypasses the 'is anything newer' gate entirely."""
        UpdateCommand.update(check=False, output_json=False, target_version="0.52.0")

        self.check_for_updates.assert_not_called()
        self.perform_update.assert_called_once_with(False, "0.52.0")

    def test_older_target_version_is_installed(self):
        """Downgrading works: an older target is installed rather than reported as up to date."""
        self.check_for_updates.return_value = (False, "0.53.0")

        UpdateCommand.update(check=False, output_json=False, target_version="0.40.0")

        self.perform_update.assert_called_once_with(False, "0.40.0")

    def test_unknown_target_version_exits_with_error(self):
        """Asking for a version that does not exist is a usage error, not a no-op."""
        self.check_version_exists.return_value = False

        with self.assertRaises(SystemExit) as raised:
            UpdateCommand.update(check=False, output_json=False, target_version="9.9.9")

        self.assertEqual(raised.exception.code, 1)
        self.perform_update.assert_not_called()

    def test_no_update_available_does_not_install(self):
        """Being on the latest version with no target given installs nothing."""
        self.check_for_updates.return_value = (False, "0.53.0")

        UpdateCommand.update(check=False, output_json=False)

        self.perform_update.assert_not_called()

    def test_update_available_installs_latest_with_no_pinned_version(self):
        """The latest path passes target_version=None, selecting the upgrade command form."""
        UpdateCommand.update(check=False, output_json=False)

        self.perform_update.assert_called_once_with(False, None)

    def test_default_update_also_updates_the_skills(self):
        """A plain 'poly update' refreshes the AI agent skills after the CLI."""
        UpdateCommand.update(check=False, output_json=False)

        self.perform_update.assert_called_once()
        self.update_skills_step.assert_called_once_with(False, required=False)

    def test_cli_only_skips_the_skills(self):
        """'poly update --cli-only' updates the CLI without touching the skills."""
        UpdateCommand.update(check=False, output_json=False, cli_only=True)

        self.perform_update.assert_called_once()
        self.update_skills_step.assert_not_called()

    def test_check_does_not_touch_the_skills(self):
        """'--check' is a CLI version check; the skills are left alone."""
        UpdateCommand.update(check=True, output_json=False)

        self.update_skills_step.assert_not_called()

    def test_up_to_date_cli_still_updates_the_skills(self):
        """Being on the latest CLI version still refreshes the skills."""
        self.check_for_updates.return_value = (False, "0.53.0")

        UpdateCommand.update(check=False, output_json=False)

        self.perform_update.assert_not_called()
        self.update_skills_step.assert_called_once_with(False, required=False)

    def test_skills_only_updates_skills_and_nothing_else(self):
        """'--skills-only' skips the CLI paths entirely, including the upgradable gate."""
        UpdateCommand.update(check=False, output_json=False, skills_only=True)

        self.refuse_if_not_upgradable.assert_not_called()
        self.check_for_updates.assert_not_called()
        self.perform_update.assert_not_called()
        self.update_skills_step.assert_called_once_with(False, required=True)

    def test_skills_only_failure_exits_non_zero(self):
        """A failed '--skills-only' run is the whole command failing."""
        self.update_skills_step.return_value = False

        with self.assertRaises(SystemExit) as raised:
            UpdateCommand.update(check=False, output_json=False, skills_only=True)

        self.assertEqual(raised.exception.code, 1)

    def test_skills_failure_does_not_fail_a_combined_update(self):
        """In a default update the skills half is best-effort — no exit, CLI result stands."""
        self.update_skills_step.return_value = False

        UpdateCommand.update(check=False, output_json=False)

        self.perform_update.assert_called_once()

    def test_cli_only_and_skills_only_are_mutually_exclusive(self):
        """The parser rejects '--cli-only --skills-only' as contradictory."""
        cli = AgentStudioCLI()
        cli.register_commands()

        with self.assertRaises(SystemExit):
            cli._create_parser().parse_args(["update", "--cli-only", "--skills-only"])

    def test_not_upgradable_install_is_refused_before_any_lookup(self):
        """An editable or ephemeral install refuses without consulting PyPI first."""
        self.refuse_if_not_upgradable.return_value = True

        UpdateCommand.update(check=False, output_json=False)

        self.check_for_updates.assert_not_called()
        self.perform_update.assert_not_called()

    def test_not_upgradable_install_is_refused_before_validating_target(self):
        """A refused install does not validate --to against PyPI, nor claim to be updating."""
        self.refuse_if_not_upgradable.return_value = True

        UpdateCommand.update(check=False, output_json=False, target_version="0.52.0")

        self.check_version_exists.assert_not_called()
        self.perform_update.assert_not_called()


# Real sys.prefix shapes, used by the startup update check tests below.
UV_TOOL_PREFIX = "/Users/x/.local/share/uv/tools/polyai-adk"
PIPX_PREFIX = "/Users/x/.local/pipx/venvs/polyai-adk"
PROJECT_VENV_PREFIX = "/Users/x/adk/.venv"
UVX_CACHE_PREFIX = "/Users/x/.cache/uv/archive-v0/QkiymbOgtpuIQfwx"


class ToolInstallMethodTest(unittest.TestCase):
    """Tests for tool_install_method, the startup check's install-type gate."""

    def _method_for_prefix(self, prefix: str) -> str | None:
        """Detect the tool install method for a given sys.prefix."""
        with patch("sys.prefix", prefix):
            return install_method.tool_install_method()

    def test_uv_tool_prefix_is_uv_tool(self):
        """'uv tool install polyai-adk' places the venv under uv/tools."""
        self.assertEqual(self._method_for_prefix(UV_TOOL_PREFIX), "uv-tool")

    def test_pipx_prefix_is_pipx(self):
        """'pipx install polyai-adk' places the venv under pipx/venvs."""
        self.assertEqual(self._method_for_prefix(PIPX_PREFIX), "pipx")

    def test_windows_uv_tool_prefix_is_uv_tool(self):
        """Backslash-separated Windows prefixes are normalised before matching."""
        prefix = "C:\\Users\\x\\AppData\\Roaming\\uv\\tools\\polyai-adk"

        self.assertEqual(self._method_for_prefix(prefix), "uv-tool")

    def test_windows_pipx_prefix_is_pipx(self):
        """The same normalisation applies to a Windows pipx install."""
        prefix = "C:\\Users\\x\\.local\\pipx\\venvs\\polyai-adk"

        self.assertEqual(self._method_for_prefix(prefix), "pipx")

    def test_project_venv_is_not_a_tool_install(self):
        """A project venv's version is the project's business, so it reports no tool method."""
        self.assertIsNone(self._method_for_prefix(PROJECT_VENV_PREFIX))

    def test_conda_environment_is_not_a_tool_install(self):
        """A conda environment is a project-style install too."""
        prefix = "/opt/homebrew/Caskroom/miniconda/base/envs/foo"

        self.assertIsNone(self._method_for_prefix(prefix))

    def test_uvx_cache_is_not_a_tool_install(self):
        """'uvx polyai-adk' runs from a throwaway cache directory, not a managed tool venv."""
        self.assertIsNone(self._method_for_prefix(UVX_CACHE_PREFIX))

    def test_detection_reads_no_package_metadata_and_scans_no_path(self):
        """Every command pays for this check, so it must stay pure string work.

        Package metadata reads and PATH scans are booby-trapped here: if the
        implementation ever reaches for either, the test fails rather than
        silently making CLI startup slower.
        """
        with (
            patch("sys.prefix", UV_TOOL_PREFIX),
            patch("importlib.metadata.distribution", side_effect=AssertionError("read metadata")),
            patch("shutil.which", side_effect=AssertionError("scanned PATH")),
        ):
            self.assertEqual(install_method.tool_install_method(), "uv-tool")


class _FakeStdout:
    """Stand-in for sys.stdout whose isatty() answer the test controls."""

    def __init__(self, is_a_tty: bool):
        self.is_a_tty = is_a_tty

    def isatty(self) -> bool:
        """Report whether output is going to a terminal."""
        return self.is_a_tty


class UpdateSkillsStepTest(unittest.TestCase):
    """Tests for UpdateCommand.update_skills_step, the npx-backed skills half."""

    def setUp(self):
        """Stub the Node gate and the npx runner, and silence console output."""
        self.node_gate = patch("poly.cli_commands.update.node_gate_reason", return_value=None)
        self.mock_gate = self.node_gate.start()
        self.addCleanup(self.node_gate.stop)
        self.skills_update = patch("poly.cli_commands.update.update_skills", return_value=True)
        self.mock_update = self.skills_update.start()
        self.addCleanup(self.skills_update.stop)
        for console_function in ("info", "error", "warning"):
            patcher = patch(f"poly.output.console.{console_function}")
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_missing_node_skips_without_running_npx(self):
        """A gated environment reports failure without attempting the update."""
        self.mock_gate.return_value = "Node.js (with npx) was not found on your PATH"

        self.assertFalse(UpdateCommand.update_skills_step(output_json=False, required=False))
        self.mock_update.assert_not_called()

    def test_json_mode_runs_npx_quietly(self):
        """--json output stays a single object: npx output is captured, not streamed."""
        updated = UpdateCommand.update_skills_step(output_json=True, required=False)

        self.assertTrue(updated)
        self.mock_update.assert_called_once_with(quiet=True)

    def test_interactive_mode_streams_npx_output(self):
        """Without --json the npx output is streamed for the user to follow."""
        UpdateCommand.update_skills_step(output_json=False, required=False)

        self.mock_update.assert_called_once_with(quiet=False)

    def test_failure_returns_false_without_exiting(self):
        """The step never exits — the caller owns the exit code."""
        self.mock_update.return_value = False

        self.assertFalse(UpdateCommand.update_skills_step(output_json=False, required=True))


class TestRunNameTest(unittest.TestCase):
    """Tests for ``poly test run --name``."""

    def setUp(self):
        self.mock_load = patch("poly.cli_commands.testing.load_project").start()
        self.proj = MagicMock()
        self.proj.resolve_tests.return_value = [MagicMock(resource_id="tc-1")]
        self.proj.trigger_tests.return_value = {"id": "run-1", "test_case_count": 1}
        self.mock_load.return_value = self.proj
        patch("poly.output.console.info").start()
        patch("poly.output.console.success").start()

    def tearDown(self):
        patch.stopall()

    def _run(self, *argv: str) -> None:
        cli = AgentStudioCLI()
        cli.register_commands()
        args = cli._create_parser().parse_args(["test", "run", "--dont-poll", *argv])
        testing_cli.TestingCommand.run(args)

    def test_name_flag_is_forwarded_to_the_trigger(self):
        """'test run --name <name>' reaches trigger_tests as the run name."""
        self._run("--name", "Pre-release check · booking flow")

        self.proj.trigger_tests.assert_called_once_with(
            ["tc-1"], name="Pre-release check · booking flow"
        )

    def test_run_without_a_name_sends_none(self):
        """Without --name the platform keeps naming the run itself."""
        self._run()

        self.proj.trigger_tests.assert_called_once_with(["tc-1"], name=None)


class TestRunExitCodeTest(unittest.TestCase):
    """Tests that a polled ``poly test run`` exits 1 unless every test passed."""

    def setUp(self):
        self.mock_load = patch("poly.cli_commands.testing.load_project").start()
        self.proj = MagicMock()
        self.proj.resolve_tests.return_value = [MagicMock(resource_id="tc-1")]
        self.proj.trigger_tests.return_value = {"id": "run-1", "test_case_count": 1}
        self.mock_load.return_value = self.proj
        self.poll = patch("poly.output.console.poll_test_run_live").start()
        patch("poly.output.console.info").start()
        patch("poly.output.console.success").start()

    def tearDown(self):
        patch.stopall()

    def _run(self) -> None:
        cli = AgentStudioCLI()
        cli.register_commands()
        testing_cli.TestingCommand.run(cli._create_parser().parse_args(["test", "run"]))

    def test_a_run_where_every_test_passed_exits_0(self):
        """A finished run with no failures or errors returns normally."""
        self.poll.return_value = {"status": "completed", "passedCount": 1, "failedCount": 0}

        self._run()

    def test_a_run_that_did_not_fully_pass_exits_1(self):
        """A failed test, an errored test, or polling that gave up all exit 1."""
        for result in [
            {"status": "completed", "failedCount": 1, "errorCount": 0},
            {"status": "completed", "failedCount": 0, "errorCount": 1},
            {"status": "running", "failedCount": 0, "errorCount": 0},
            {},
        ]:
            with self.subTest(result=result):
                self.poll.return_value = result

                with self.assertRaises(SystemExit) as ctx:
                    self._run()

                self.assertEqual(ctx.exception.code, 1)


class TestRunJsonTest(unittest.TestCase):
    """Tests for ``poly test run --json``, which returns without polling."""

    def setUp(self):
        self.mock_load = patch("poly.cli_commands.testing.load_project").start()
        self.proj = MagicMock()
        self.proj.resolve_tests.return_value = [MagicMock(resource_id="tc-1")]
        self.proj.trigger_tests.return_value = {"id": "run-1", "status": "pending"}
        self.mock_load.return_value = self.proj
        self.json_print = patch("poly.cli_commands.testing.json_print").start()
        self.poll = patch("poly.output.console.poll_test_run_live").start()

    def tearDown(self):
        patch.stopall()

    def _run(self, *argv: str) -> dict:
        cli = AgentStudioCLI()
        cli.register_commands()
        args = cli._create_parser().parse_args(["test", "run", "--json", *argv])
        testing_cli.TestingCommand.run(args)
        return self.json_print.call_args.args[0]

    def test_returns_the_run_and_the_command_to_check_on_it(self):
        """--json prints the pending run with a follow-up show command, and never polls."""
        output = self._run()

        self.assertEqual(output["test_run"]["id"], "run-1")
        self.assertEqual(output["next_command"], "poly test show run-1 --json")
        self.poll.assert_not_called()

    def test_next_command_keeps_a_path_outside_the_current_directory(self):
        """With --path, the follow-up command points at the same project."""
        output = self._run("--path", "/projects/my agent")

        self.assertEqual(
            output["next_command"], "poly test show run-1 --path '/projects/my agent' --json"
        )


class StartupUpdateMessageTest(unittest.TestCase):
    """Tests for display_update_message, the passive check run at the start of every command."""

    def setUp(self):
        """Open every gate so the message would be shown; each test closes one of them."""
        self.get_latest_version = self._patch(
            "poly.cli_commands.update.get_latest_version", return_value="0.54.0"
        )
        self.get_package_version = self._patch(
            "poly.cli_commands.update.get_package_version", return_value="0.53.0"
        )
        self.update_check_is_due = self._patch(
            "poly.cli_commands.update._update_check_is_due", return_value=True
        )
        # Stubbed so no test can ever write to the real ~/.poly.
        self.record_update_check = self._patch("poly.cli_commands.update._record_update_check")
        # display_update_message imports plain() lazily, so the console module is the seam.
        self.plain = self._patch("poly.output.console.plain")
        self._set_prefix(UV_TOOL_PREFIX)
        self._set_tty(True)
        self._set_environ({})

    def _patch(self, target: str, **kwargs) -> MagicMock:
        """Replace a module-level name for the duration of the test."""
        patcher = patch(target, **kwargs)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def _set_prefix(self, prefix: str) -> None:
        """Pretend the CLI is running from the given sys.prefix."""
        patcher = patch("sys.prefix", prefix)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _set_tty(self, is_a_tty: bool) -> None:
        """Pretend stdout is (or is not) attached to a terminal."""
        patcher = patch("sys.stdout", _FakeStdout(is_a_tty))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _set_environ(self, environ: dict[str, str]) -> None:
        """Run with exactly the given environment, so the developer's own env cannot leak in."""
        patcher = patch.dict(os.environ, environ, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _assert_stayed_silent_without_calling_pypi(self) -> None:
        """Assert nothing was printed and, crucially, that no network call was made."""
        self.plain.assert_not_called()
        self.get_latest_version.assert_not_called()

    # -- The message is shown for standalone tool installs --

    def test_uv_tool_install_is_told_about_a_newer_release(self):
        """A uv tool install can be upgraded in place, so it gets the notice."""
        display_update_message()

        message = " ".join(call.args[0] for call in self.plain.call_args_list)
        self.assertIn("0.53.0", message)
        self.assertIn("0.54.0", message)
        self.assertIn("poly update", message)

    def test_pipx_install_is_told_about_a_newer_release(self):
        """A pipx install can be upgraded in place too."""
        self._set_prefix(PIPX_PREFIX)

        display_update_message()

        message = " ".join(call.args[0] for call in self.plain.call_args_list)
        self.assertIn("0.53.0", message)
        self.assertIn("0.54.0", message)

    # -- Every gate stays silent and skips the network --

    def test_project_venv_install_is_not_nagged(self):
        """A project pins its own version, so upgrade advice there would be undone next sync."""
        self._set_prefix(PROJECT_VENV_PREFIX)

        display_update_message()

        self._assert_stayed_silent_without_calling_pypi()

    def test_ephemeral_uvx_run_is_not_nagged(self):
        """There is nothing to upgrade in a throwaway uvx environment."""
        self._set_prefix(UVX_CACHE_PREFIX)

        display_update_message()

        self._assert_stayed_silent_without_calling_pypi()

    def test_json_output_is_not_polluted_with_a_notice(self):
        """Machine-readable output must stay parseable."""
        display_update_message(output_json=True)

        self._assert_stayed_silent_without_calling_pypi()

    def test_non_tty_output_is_not_polluted_with_a_notice(self):
        """Piped or redirected output is being consumed by something, not read by a human."""
        self._set_tty(False)

        display_update_message()

        self._assert_stayed_silent_without_calling_pypi()

    def test_poly_no_update_check_opts_out_entirely(self):
        """POLY_NO_UPDATE_CHECK is the escape hatch for CI and scripted use."""
        self._set_environ({"POLY_NO_UPDATE_CHECK": "1"})

        display_update_message()

        self._assert_stayed_silent_without_calling_pypi()

    def test_ci_environment_is_not_nagged(self):
        """A CI runner with a terminal still gets no notice, and costs no PyPI round trip."""
        self._set_environ({"CI": "true"})

        display_update_message()

        self._assert_stayed_silent_without_calling_pypi()

    def test_recent_check_defers_to_the_stamp_file(self):
        """Within the check interval the whole thing is skipped, network included."""
        self.update_check_is_due.return_value = False

        display_update_message()

        self._assert_stayed_silent_without_calling_pypi()

    # -- When the check does run --

    def test_unreachable_pypi_does_not_record_a_check(self):
        """A transient failure must not buy hours of silence, so the stamp is left alone."""
        self.get_latest_version.return_value = "unknown"

        display_update_message()

        self.record_update_check.assert_not_called()
        self.plain.assert_not_called()

    def test_being_up_to_date_still_records_the_check(self):
        """A successful check counts, even with nothing to report, so it is not repeated."""
        self.get_latest_version.return_value = "0.53.0"

        display_update_message()

        self.record_update_check.assert_called_once()
        self.plain.assert_not_called()

    def test_a_failing_check_never_breaks_the_command_being_run(self):
        """Whatever the user actually ran must survive an update check that blows up."""
        self.get_latest_version.side_effect = RuntimeError("PyPI lookup exploded")

        display_update_message()

        self.plain.assert_not_called()


class UpdateCheckSuppressionTest(unittest.TestCase):
    """Tests for _update_check_suppressed, the gate that keeps the startup notice quiet."""

    def _suppressed(
        self,
        output_json: bool = False,
        is_a_tty: bool = True,
        environ: dict[str, str] | None = None,
    ) -> bool:
        """Ask the gate its answer for a given output mode, terminal and environment.

        The environment is always replaced wholesale, so CI variables that happen to
        be set on the machine running the tests cannot change the answer.
        """
        with (
            patch("sys.stdout", _FakeStdout(is_a_tty)),
            patch.dict(os.environ, environ or {}, clear=True),
        ):
            return _update_check_suppressed(output_json)

    def test_interactive_terminal_with_a_clean_environment_is_not_suppressed(self):
        """A human at a terminal is exactly who the notice is for."""
        self.assertFalse(self._suppressed())

    def test_json_output_is_suppressed(self):
        """A notice printed alongside JSON would make the output unparseable."""
        self.assertTrue(self._suppressed(output_json=True))

    def test_non_tty_output_is_suppressed(self):
        """Piped or redirected output is being consumed by something, not read by a human."""
        self.assertTrue(self._suppressed(is_a_tty=False))

    def test_opt_out_env_var_is_suppressed(self):
        """POLY_NO_UPDATE_CHECK is the user's explicit escape hatch."""
        self.assertTrue(self._suppressed(environ={"POLY_NO_UPDATE_CHECK": "1"}))

    def test_ci_env_var_is_suppressed(self):
        """CI=true is set by most providers, and nobody reads a CI log for upgrade prompts."""
        self.assertTrue(self._suppressed(environ={"CI": "true"}))

    def test_jenkins_is_suppressed(self):
        """Jenkins sets JENKINS_URL but notably does not set CI."""
        self.assertTrue(self._suppressed(environ={"JENKINS_URL": "https://jenkins.example.com/"}))

    def test_azure_pipelines_is_suppressed(self):
        """Azure Pipelines identifies itself with TF_BUILD."""
        self.assertTrue(self._suppressed(environ={"TF_BUILD": "True"}))

    def test_teamcity_is_suppressed(self):
        """TeamCity identifies itself with TEAMCITY_VERSION."""
        self.assertTrue(self._suppressed(environ={"TEAMCITY_VERSION": "2024.03"}))

    def test_ci_set_to_the_empty_string_is_not_suppressed(self):
        """Shells export empty variables; an empty CI must not be read as 'in CI'."""
        self.assertFalse(self._suppressed(environ={"CI": ""}))

    def test_opt_out_set_to_the_empty_string_is_not_suppressed(self):
        """An empty POLY_NO_UPDATE_CHECK is not an opt-out either."""
        self.assertFalse(self._suppressed(environ={"POLY_NO_UPDATE_CHECK": ""}))


class UpdateCheckStampTest(unittest.TestCase):
    """Tests for the stamp file that throttles the startup update check to once per interval."""

    THIRTEEN_HOURS_SECONDS = 13 * 60 * 60

    def setUp(self):
        """Point the stamp at a throwaway directory, never the real ~/.poly."""
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.stamp_file = Path(temp_dir.name) / ".poly" / ".update_check"
        patcher = patch("poly.cli_commands.update.UPDATE_CHECK_STAMP_FILE", self.stamp_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_stamp(self, contents: str) -> None:
        """Put the given raw contents in the stamp file."""
        self.stamp_file.parent.mkdir(parents=True, exist_ok=True)
        self.stamp_file.write_text(contents)

    def test_missing_stamp_means_a_check_is_due(self):
        """On a first ever run there is no stamp, so the check runs."""
        self.assertTrue(_update_check_is_due())

    def test_fresh_stamp_defers_the_check(self):
        """A check that just happened is not repeated."""
        self._write_stamp(str(time.time()))

        self.assertFalse(_update_check_is_due())

    def test_stamp_older_than_the_interval_means_a_check_is_due(self):
        """Thirteen hours is past the twelve-hour interval, so the check runs again."""
        self._write_stamp(str(time.time() - self.THIRTEEN_HOURS_SECONDS))

        self.assertTrue(_update_check_is_due())

    def test_unparseable_stamp_means_a_check_is_due(self):
        """A corrupt stamp is treated as no stamp rather than crashing startup."""
        self._write_stamp("not-a-timestamp")

        self.assertTrue(_update_check_is_due())

    def test_recording_creates_the_directory_and_writes_a_timestamp(self):
        """The first recorded check creates ~/.poly if it does not exist yet."""
        self.assertFalse(self.stamp_file.parent.exists())

        _record_update_check()

        self.assertAlmostEqual(float(self.stamp_file.read_text()), time.time(), delta=10)

    def test_recording_a_check_defers_the_next_one(self):
        """Round trip: what _record_update_check writes is what _update_check_is_due reads."""
        _record_update_check()

        self.assertFalse(_update_check_is_due())

    def test_a_stamp_that_cannot_be_written_is_ignored(self):
        """An unwritable home must not break the command the user actually ran."""
        # A regular file where the .poly directory should be, so mkdir fails with an OSError.
        self.stamp_file.parent.write_text("not a directory")

        _record_update_check()

        self.assertFalse(self.stamp_file.exists())


class CampaignCommandTest(unittest.TestCase):
    """`poly campaign` subcommands, with the HTTP layer mocked."""

    CAMPAIGN = "Appointment reminders"
    CAMPAIGN_ID = "CMPGN-TEST0001"
    MAIN_SEQUENCE = {"lastKnownSequence": "41", "projection": {}}
    CAMPAIGN_URL = (
        "https://api.us.poly.ai/adk/v1/accounts/test_account/projects/test_project"
        "/branches/{branch}/outbound-campaigns/CMPGN-TEST0001"
    )

    def setUp(self):
        from poly.handlers.interface import AgentStudioInterface
        from poly.handlers.sdk import SourcererSDK
        from poly.project import AgentStudioProject
        from poly.tests.project_test import PROJECT_DATA

        patch.object(AgentStudioProject, "save_config").start()
        patch("poly.handlers.sdk.retrieve_api_key", return_value="test-key").start()
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="test-key").start()
        self.request = patch("requests.request").start()
        self.session = MagicMock()
        patch.object(
            SourcererSDK, "session", new_callable=PropertyMock, return_value=self.session
        ).start()
        self.post = patch("requests.post").start()
        self.addCleanup(patch.stopall)

        self.campaigns_enabled = patch.object(
            AgentStudioProject,
            "outbound_campaigns_enabled",
            new_callable=PropertyMock,
            return_value=True,
        ).start()
        self.project = AgentStudioProject.from_dict(PROJECT_DATA, TEST_DIR)
        self.pull_main = patch.object(
            AgentStudioInterface,
            "pull_branch_resources",
            side_effect=lambda *_: (self.project.resources, []),
        ).start()
        patch("poly.cli_commands.campaign.load_project", return_value=self.project).start()
        self.json_print = patch("poly.cli_commands.campaign.json_print").start()
        self.shared_json_print = patch("poly.cli_commands.shared.json_print").start()

    def _respond(self, *responses: MagicMock) -> None:
        self.request.side_effect = list(responses)

    def _request(self, index: int = 0) -> tuple[str, str, dict]:
        call = self.request.call_args_list[index]
        data = call.kwargs.get("data")
        return call.kwargs["method"], call.kwargs["url"], json.loads(data) if data else None

    def _output(self) -> dict:
        return self.json_print.call_args.args[0]

    def _json_file(self, data: Any) -> str:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as file:
            json.dump(data, file)
        self.addCleanup(os.remove, file.name)
        return file.name

    def _run(self, subcommand: str, name: str, **kwargs: Any) -> None:
        renamed = {
            "contact_file": "contact",
            "sample_outputs_file": "sample_outputs",
            "send_result": "result",
            "send_state": "state",
            "output_json": "json",
        }
        values = {
            "contact": None,
            "phone": None,
            "sample_outputs": None,
            "start_node": None,
            "run": None,
            "result": None,
            "state": [],
            "ask_branches": None,
            "last_send": None,
            "timeout": 600,
            "force": False,
            "json": False,
        }
        values.update({renamed.get(key, key): value for key, value in kwargs.items()})
        CampaignCommand.run(
            Namespace(campaign_subcommand=subcommand, path=TEST_DIR, name=name, **values)
        )

    def _lifecycle(
        self, action: str, name: str, force: bool = False, output_json: bool = False
    ) -> None:
        CampaignCommand.run(
            Namespace(
                campaign_subcommand=action,
                path=TEST_DIR,
                name=name,
                force=force,
                json=output_json,
            )
        )

    def _validate(self, name: str, output_json: bool = True) -> None:
        CampaignCommand.run(
            Namespace(campaign_subcommand="validate", path=TEST_DIR, name=name, json=output_json)
        )

    def test_validate_posts_to_the_branch_route(self):
        """validate checks the campaign on the current branch and returns the platform's result."""
        self._respond(make_mock_response(200, {"valid": True, "errors": [], "warnings": []}))

        self._validate(self.CAMPAIGN, output_json=True)

        self.assertEqual(
            self._request(), ("POST", self.CAMPAIGN_URL.format(branch="main") + "/validate", None)
        )
        self.assertEqual(
            self._output(),
            {
                "success": True,
                "campaign": self.CAMPAIGN,
                "result": {"valid": True, "errors": [], "warnings": []},
            },
        )

    def test_validate_names_nodes_by_label_and_fails(self):
        """Issues name nodes by their label, and an invalid campaign exits 1."""
        self._respond(
            make_mock_response(
                200,
                {
                    "valid": False,
                    "errors": [
                        {
                            "node_id": "call-1",
                            "field": "flowName",
                            "message": "No live flow is named test_flow",
                            "is_warning": False,
                        }
                    ],
                    "warnings": [],
                },
            )
        )

        with patch("poly.output.console.error") as error, self.assertRaises(SystemExit) as exit:
            self._validate(self.CAMPAIGN, output_json=False)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            error.call_args_list[0].args[0],
            "Reminder call: flowName: No live flow is named test_flow",
        )

    def test_preview_sends_contact_and_sample_outputs(self):
        """preview sends the contact, and sample outputs and start node by id, to the dry-run route."""
        result = {
            "steps": [],
            "stopped_at": "call-1",
            "stop_reason": "call",
            "error": None,
            "notes": [],
        }
        self._respond(make_mock_response(200, result))

        self._run(
            "preview",
            self.CAMPAIGN,
            contact_file=self._json_file({"first_name": "Ada", "age": 30, "plan": "gold"}),
            phone="+15550100",
            sample_outputs_file=self._json_file({"Import contacts": {"contacts": []}}),
            start_node="Reminder call",
            send_result="no_answer",
            output_json=True,
        )

        method, url, body = self._request()
        self.assertEqual(
            (method, url), ("POST", self.CAMPAIGN_URL.format(branch="main") + "/dry-run")
        )
        self.assertEqual(
            body,
            {
                "contactData": {
                    "first_name": "Ada",
                    "age": 30,
                    "plan": "gold",
                    "phone": "+15550100",
                },
                "sampleOutputs": {"trigger-1": {"contacts": []}},
                "startNodeId": "call-1",
                "sendOutcome": {"result": "no_answer", "state": {}},
            },
        )
        self.assertEqual(
            self._output(),
            {
                "success": True,
                "campaign": self.CAMPAIGN,
                "result": {**result, "stopped_at_node": "Reminder call"},
            },
        )

    def test_preview_of_a_node_the_campaign_lacks_fails_before_sending(self):
        """A node name that matches nothing is refused with the campaign's node names."""
        with self.assertRaises(SystemExit) as exit:
            self._run(
                "preview", self.CAMPAIGN, phone="+15550100", start_node="Goodbye", output_json=True
            )

        self.assertEqual(exit.exception.code, 1)
        self.assertIn("has no node named 'Goodbye'", self._output()["error"])
        self.request.assert_not_called()

    def test_test_runs_on_main_and_waits_for_the_step(self):
        """test always runs on main, whatever the branch, and polls until the step is done."""
        self._on_branch()
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        done = {"step_id": "TSTEP-1", "status": "done", "run": run, "result": {"steps": []}}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            make_mock_response(200, {"step_id": "TSTEP-1", "status": "running", "run": run}),
            make_mock_response(200, done),
        )

        with patch("poly.project.time.sleep"):
            self._run(
                "test",
                self.CAMPAIGN,
                contact_file=self._json_file({"firstName": "Ada"}),
                phone="+15550100",
                output_json=True,
            )

        main_url = self.CAMPAIGN_URL.format(branch="main")
        self.assertEqual(
            self._request(0),
            (
                "POST",
                main_url + "/test-steps",
                {"contact": {"firstName": "Ada", "phone": "+15550100"}},
            ),
        )
        self.assertEqual(self._request(2), ("GET", main_url + "/test-steps/TSTEP-1", None))
        self.assertEqual(
            self._output(), {"success": True, "campaign": self.CAMPAIGN, "test_step": done}
        )

    def test_test_continues_a_run(self):
        """A later step sends the node to carry on from and the previous run."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-2", "status": "queued", "run": run}),
            make_mock_response(200, {"step_id": "TSTEP-2", "status": "done", "run": run}),
        )

        self._run(
            "test",
            self.CAMPAIGN,
            phone="+15550100",
            start_node="call-1",
            run=json.dumps(run),
            send_result="replied",
            send_state=["booked=true", "slot=7pm"],
            output_json=True,
        )

        self.assertEqual(
            self._request(0)[2],
            {
                "contact": {"phone": "+15550100"},
                "startNodeId": "call-1",
                "run": {"contactId": "C1", "enrolmentId": "E1", "graphHash": "H1"},
                "sendOutcome": {"result": "replied", "state": {"booked": True, "slot": "7pm"}},
            },
        )

    def test_carry_on_hint_matches_how_the_step_stopped(self):
        """A call or text carries on from itself with its result; a wait from the node after."""
        cases = {
            "reply": "--start-node 'Reminder text' --result <how it went>",
            "call": "--start-node 'Reminder text' --result <how it went>",
            "condition": "--start-node 'Reminder text' --sample-outputs <file>, with "
            '{"Reminder text": {"branch": "<value>"}} in that file, or {"branch": null} for the '
            "default branch",
            "wait": "--start-node Wait",
            "end": None,
        }
        for stop_reason, expected in cases.items():
            with self.subTest(stop_reason=stop_reason):
                result = {
                    "stop_reason": stop_reason,
                    "stopped_at": "sms-1",
                    "stopped_at_node": "Reminder text",
                    "resume_node_id": "wait-1",
                    "resume_node": "Wait",
                }

                self.assertEqual(CampaignCommand._carry_on_flags(result), expected)

    def test_carry_on_hint_adds_the_values_to_pass_back(self):
        """The run, or the last send, goes in the hint as quoted JSON; an unset one is left out."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        result = {"stop_reason": "call", "stopped_at": "call-1", "stopped_at_node": "Reminder call"}

        hint = CampaignCommand._carry_on_flags(result, {"run": run, "last-send": None})

        self.assertEqual(
            hint,
            "--start-node 'Reminder call' --result <how it went> "
            f"--run {shlex.quote(json.dumps(run))}",
        )
        self.assertEqual(shlex.split(hint)[-1], json.dumps(run))

    def test_test_refuses_a_run_without_its_node(self):
        """A run without the node it stopped at is refused before anything is sent."""
        with self.assertRaises(SystemExit) as exit:
            self._run(
                "test",
                self.CAMPAIGN,
                phone="+15550100",
                run='{"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}',
                output_json=True,
            )

        self.assertEqual(exit.exception.code, 1)
        self.assertFalse(self._output()["success"])
        self.request.assert_not_called()

    def test_lifecycle_sends_one_command_to_main(self):
        """Each lifecycle action sends exactly one command, straight to main."""
        expected = {
            "publish": "outbound_campaign_publish",
            "pause": "outbound_campaign_pause",
            "resume": "outbound_campaign_resume",
            "archive": "outbound_campaign_archive_definition",
        }
        self._on_branch()
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = make_mock_response(200, {"success": True})
        for action, command_type in expected.items():
            with self.subTest(action=action):
                self.post.reset_mock()

                self._lifecycle(action, self.CAMPAIGN, force=True, output_json=True)

                url = self.post.call_args.args[0]
                self.assertTrue(url.endswith("/branches/main/command-batch"), url)
                batch = CommandBatch()
                batch.ParseFromString(self.post.call_args.kwargs["data"])
                self.assertEqual(batch.last_known_sequence, 41)
                self.assertEqual([command.type for command in batch.commands], [command_type])
                self.assertEqual(getattr(batch.commands[0], command_type).id, self.CAMPAIGN_ID)
                self.assertEqual(
                    self._output(), {"success": True, "campaign": self.CAMPAIGN, "action": action}
                )
        self.session.get.assert_any_call(
            "https://api.us.poly.ai/adk/v1/accounts/test_account/projects/test_project"
            "/branches/main/sequence"
        )

    @staticmethod
    def _platform_error(status: int, code: str, message: str) -> MagicMock:
        return make_mock_response(
            status,
            {
                "error": message,
                "error_id": "adk-1",
                "error_code": code,
                "error_message": message,
                "success": False,
            },
        )

    def test_missing_campaigns_key_shows_the_platform_message_once(self):
        """The platform's own setup advice is shown once, with the campaign by name."""
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = self._platform_error(
            412,
            "CAMPAIGNS_KEY_MISSING",
            f"[command 1: outboundCampaignResume ({self.CAMPAIGN_ID})] This project isn’t set "
            "up to run campaigns yet. Publish or resume a campaign once in Dialog Studio, then "
            "try again",
        )

        with self.assertRaises(SystemExit):
            self._lifecycle("resume", self.CAMPAIGN, force=True, output_json=True)

        error = self._output()["error"]
        self.assertIn(f"Could not resume campaign '{self.CAMPAIGN}'", error)
        self.assertEqual(error.count("in Dialog Studio"), 1)
        self.assertEqual(error.count("set up to run campaigns"), 1)
        self.assertNotIn(self.CAMPAIGN_ID, error)

    def test_lifecycle_asks_before_acting_on_live(self):
        """Without --force, a lifecycle action asks first and sends nothing when declined."""
        with patch("questionary.confirm") as confirm, self.assertRaises(SystemExit) as exit:
            confirm.return_value.ask.return_value = False
            self._lifecycle("publish", self.CAMPAIGN)

        self.assertEqual(exit.exception.code, 0)
        self.assertIn("to live", confirm.call_args.args[0])
        self.post.assert_not_called()

    def test_lifecycle_on_an_unknown_campaign_fails_before_asking(self):
        """A name that matches no campaign fails straight away, without the live warning."""
        with patch("questionary.confirm") as confirm, self.assertRaises(SystemExit) as exit:
            self._lifecycle("publish", "Nope")

        self.assertEqual(exit.exception.code, 1)
        confirm.assert_not_called()
        self.post.assert_not_called()

    def test_lifecycle_by_folder_name_shows_the_campaign_name(self):
        """Naming a campaign by its folder still prompts and reports with its real name."""
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = make_mock_response(200, {"success": True})

        with patch("questionary.confirm") as confirm:
            confirm.return_value.ask.return_value = True
            self._lifecycle("pause", "appointment_reminders")

        self.assertIn(f"'{self.CAMPAIGN}'", confirm.call_args.args[0])

    def test_test_on_an_unknown_campaign_fails_before_asking(self):
        """test checks the campaign exists before warning that it will call the contact."""
        with patch("questionary.confirm") as confirm, self.assertRaises(SystemExit) as exit:
            self._run("test", "Nope", phone="+15550100")

        self.assertEqual(exit.exception.code, 1)
        confirm.assert_not_called()
        self.request.assert_not_called()

    def test_unknown_campaign_lists_the_known_ones(self):
        """An unknown name lists the campaigns that do exist."""
        with self.assertRaises(SystemExit):
            self._validate("Nope", output_json=True)

        self.assertEqual(
            self._output()["error"],
            f"No campaign named 'Nope'. Campaigns: {self.CAMPAIGN}.",
        )
        self.request.assert_not_called()

    def test_campaign_is_found_by_folder_name(self):
        """A campaign can be named by its folder as well as its name."""
        self._respond(make_mock_response(200, {"valid": True, "errors": [], "warnings": []}))

        self._validate("appointment_reminders", output_json=True)

        self.assertTrue(self._output()["success"])

    def _add_namesake(self) -> None:
        from poly.resources import OutboundCampaign

        campaigns = self.project.resources[OutboundCampaign]
        namesake = dataclasses.replace(
            campaigns[self.CAMPAIGN_ID],
            resource_id="CMPGN-TEST0002",
            name=f"{self.CAMPAIGN} (1)",
            folder_name="appointment_reminders_1",
            platform_label=self.CAMPAIGN,
        )
        campaigns[namesake.resource_id] = namesake

    def test_campaigns_sharing_a_name_in_agent_studio_are_listed_by_folder(self):
        """A name two campaigns share in Dialog Studio is refused with the folders to use."""
        self._add_namesake()

        with self.assertRaises(SystemExit):
            self._validate(self.CAMPAIGN, output_json=True)

        self.assertEqual(
            self._output()["error"],
            f"More than one campaign is named '{self.CAMPAIGN}'. Name it by its folder "
            "instead: appointment_reminders, appointment_reminders_1.",
        )
        self.request.assert_not_called()

    def test_campaign_sharing_a_name_is_found_by_its_pulled_name_or_folder(self):
        """Pull names the second of two namesakes `<name> (1)`, and either names it."""
        self._add_namesake()
        for name in (f"{self.CAMPAIGN} (1)", "appointment_reminders_1"):
            with self.subTest(name=name):
                self._respond(
                    make_mock_response(200, {"valid": True, "errors": [], "warnings": []})
                )

                self._validate(name, output_json=True)

                self.assertEqual(
                    self._request()[1],
                    self.CAMPAIGN_URL.format(branch="main").replace("TEST0001", "TEST0002")
                    + "/validate",
                )

    def test_validate_campaign_names_nodes_in_its_issues(self):
        """The project returns issues with node names, inside the platform's message too."""
        self._respond(
            make_mock_response(
                200,
                {
                    "valid": False,
                    "errors": [
                        {"node_id": None, "message": "Node 'call-1' cannot reach an end"},
                        {"node_id": "call-1", "field": "flowName", "message": "No flow"},
                    ],
                    "warnings": [],
                },
            )
        )

        result = self.project.validate_campaign(self.CAMPAIGN)

        self.assertEqual(result["errors"][0]["message"], "Node 'Reminder call' cannot reach an end")
        self.assertEqual(result["errors"][1]["node"], "Reminder call")
        self.assertEqual(result["errors"][1]["node_id"], "call-1")

    def test_campaigns_turned_off_exit_before_any_request(self):
        """The ADK checks the project's flag first, so nothing reaches the platform."""
        self.campaigns_enabled.return_value = False

        with self.assertRaises(SystemExit) as exit:
            self._validate(self.CAMPAIGN, output_json=True)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            self.shared_json_print.call_args.args[0],
            {
                "success": False,
                "error": "Outbound campaigns aren't turned on for this project.",
                "campaign": self.CAMPAIGN,
            },
        )
        self.request.assert_not_called()

    def test_platform_refusal_for_campaigns_turned_off_shows_its_message_once(self):
        """The platform's flag refusal is shown in its own words, not as a bare 403."""
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = self._platform_error(
            403, "OUTBOUND_CAMPAIGNS_DISABLED", "Campaigns aren’t turned on for this project"
        )

        with self.assertRaises(SystemExit):
            self._lifecycle("pause", self.CAMPAIGN, force=True, output_json=True)

        error = self._output()["error"]
        self.assertEqual(
            error,
            f"Could not pause campaign '{self.CAMPAIGN}': "
            "Campaigns aren’t turned on for this project",
        )

    def test_412_with_no_message_shows_the_status(self):
        """A refusal with no message of its own is shown as a push shows it, with no hint added."""
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = make_mock_response(412)

        with self.assertRaises(SystemExit):
            self._lifecycle("publish", self.CAMPAIGN, force=True, output_json=True)

        self.assertEqual(
            self._output()["error"],
            f"Could not publish campaign '{self.CAMPAIGN}': API Error 412: ",
        )

    def test_test_step_that_fails_exits_1_with_its_error(self):
        """A failed test step exits 1 and returns the step with its error."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        failed = {
            "step_id": "TSTEP-1",
            "status": "failed",
            "run": run,
            "error": {"error": "Number is not reachable"},
        }
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            make_mock_response(200, failed),
        )

        with self.assertRaises(SystemExit) as exit:
            self._run("test", self.CAMPAIGN, phone="+15550100", force=True, output_json=True)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            self._output(),
            {
                "success": False,
                "campaign": self.CAMPAIGN,
                "test_step": failed,
                "error": "Test step failed: Number is not reachable.",
            },
        )

    def test_test_step_still_running_at_the_timeout_exits_1(self):
        """A step still running when --timeout runs out exits 1."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            make_mock_response(200, {"step_id": "TSTEP-1", "status": "running", "run": run}),
        )

        with self.assertRaises(SystemExit) as exit:
            self._run(
                "test", self.CAMPAIGN, phone="+15550100", timeout=0, force=True, output_json=True
            )

        self.assertEqual(exit.exception.code, 1)
        output = self._output()
        self.assertIn("is still running after 0 seconds", output["error"])
        self.assertEqual((output["step_id"], output["run"]), ("TSTEP-1", run))

    def test_test_step_poll_refused_is_not_retried(self):
        """A 4xx while polling is not going to pass, so it is reported straight away."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            self._platform_error(404, "CAMPAIGN_TEST_NOT_FOUND", "Campaign test not found"),
        )

        with self.assertRaises(SystemExit):
            self._run("test", self.CAMPAIGN, phone="+15550100", force=True, output_json=True)

        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self._output()["run"], run)

    def test_test_prints_the_run_as_soon_as_the_step_starts(self):
        """The run is printed, ready to paste, before waiting, so a failed wait keeps it."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run})
        )

        with (
            patch.object(
                self.project,
                "wait_for_campaign_test_step",
                side_effect=TimeoutError("Stopped waiting. The step carries on."),
            ),
            patch("poly.output.console.info") as info,
            patch("poly.output.console.error") as error,
            self.assertRaises(SystemExit) as exit,
        ):
            self._run("test", self.CAMPAIGN, phone="+15550100", force=True)

        self.assertEqual(exit.exception.code, 1)
        lines = [call.args[0] for call in info.call_args_list]
        self.assertIn("TSTEP-1", lines[0])
        self.assertEqual(lines[1], f"Run: {shlex.quote(json.dumps(run))}")
        self.assertIn("The step carries on", error.call_args.args[0])

    def test_test_checks_its_inputs_before_asking(self):
        """A missing phone, or a result with no run, fails before the confirmation prompt."""
        cases = {
            "no phone": {},
            "result without run": {"phone": "+15550100", "send_result": "no_answer"},
        }
        for case, kwargs in cases.items():
            with self.subTest(case=case):
                with (
                    patch("questionary.confirm") as confirm,
                    self.assertRaises(SystemExit) as exit,
                ):
                    self._run("test", self.CAMPAIGN, **kwargs)

                self.assertEqual(exit.exception.code, 1)
                confirm.assert_not_called()
        self.request.assert_not_called()

    def test_start_campaign_test_checks_its_inputs(self):
        """Called directly, the project refuses bad step inputs before anything is sent."""
        campaign = self.project.get_live_campaign(self.CAMPAIGN)

        with self.assertRaisesRegex(ValueError, "needs a phone number"):
            self.project.start_campaign_test(campaign, {"firstName": "Ada"})

        self.request.assert_not_called()

    def test_run_takes_json_not_a_file(self):
        """--run is the JSON the previous step printed, never a file to look for."""
        with self.assertRaises(SystemExit):
            self._run(
                "test",
                self.CAMPAIGN,
                phone="+15550100",
                start_node="Reminder call",
                run="run.json",
                output_json=True,
            )

        self.assertTrue(self._output()["error"].startswith("--run is not valid JSON"))
        self.request.assert_not_called()

    def test_preview_names_the_nodes_in_its_steps(self):
        """Each step names its node and the next one, next to their ids."""
        step = {"node_id": "trigger-1", "node_type": "trigger", "next_node_id": "call-1"}
        self._respond(
            make_mock_response(
                200, {"steps": [step], "stopped_at": "call-1", "stop_reason": "call"}
            )
        )

        self._run("preview", self.CAMPAIGN, phone="+15550100", output_json=True)

        result = self._output()["result"]
        self.assertEqual(
            result["steps"], [{**step, "node": "Import contacts", "next_node": "Reminder call"}]
        )
        self.assertEqual(result["stopped_at_node"], "Reminder call")

    def test_missing_contact_file_says_so(self):
        """--contact takes a file, and one that isn't there is reported as missing."""
        with self.assertRaises(SystemExit):
            self._run("preview", self.CAMPAIGN, contact_file="ada.json", output_json=True)

        self.assertEqual(
            self._output()["error"],
            "No --contact file at ada.json.",
        )

    def _on_branch(self, main_resources: dict | None = None) -> MagicMock:
        self.project.branch_id = "BRANCH-1"
        handler = self.project.api_handler
        self.assertEqual(handler.branch_id, "BRANCH-1")
        pull = patch.object(
            handler,
            "pull_branch_resources",
            return_value=(
                self.project.resources if main_resources is None else main_resources,
                [],
            ),
        ).start()
        return pull

    def test_test_names_its_start_node_as_main_has_it(self):
        """Off main, --start-node is matched against main's nodes, which the test runs."""
        from poly.resources import OutboundCampaign, OutboundCampaignNode

        main_nodes = {
            node_id: dataclasses.replace(node, name=f"{node.name} (live)")
            for node_id, node in self.project.resources[OutboundCampaignNode].items()
        }
        pull = self._on_branch(
            {
                OutboundCampaign: self.project.resources[OutboundCampaign],
                OutboundCampaignNode: main_nodes,
            }
        )
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-2", "status": "queued", "run": run}),
            make_mock_response(200, {"step_id": "TSTEP-2", "status": "done", "run": run}),
        )

        with self.assertRaises(SystemExit):
            self._run(
                "test",
                self.CAMPAIGN,
                phone="+15550100",
                start_node="Reminder call",
                run=json.dumps(run),
                output_json=True,
            )
        self.assertIn("has no node named 'Reminder call'", self._output()["error"])
        self.request.assert_not_called()

        self._run(
            "test",
            self.CAMPAIGN,
            phone="+15550100",
            start_node="Reminder call (live)",
            run=json.dumps(run),
            output_json=True,
        )

        self.assertEqual({call.args for call in pull.call_args_list}, {("main",)})
        self.assertEqual(self._request(0)[2]["startNodeId"], "call-1")

    def test_campaign_main_lacks_is_refused_before_asking(self):
        """A campaign only on an unmerged branch is refused before test or lifecycle prompts."""
        self._on_branch({})
        runs = {
            "test": lambda: self._run("test", self.CAMPAIGN, phone="+15550100"),
            "publish": lambda: self._lifecycle("publish", self.CAMPAIGN),
        }
        for command, run in runs.items():
            with self.subTest(command=command):
                with (
                    patch("questionary.confirm") as confirm,
                    patch("poly.output.console.error") as error,
                    self.assertRaises(SystemExit) as exit,
                ):
                    run()

                self.assertEqual(exit.exception.code, 1)
                confirm.assert_not_called()
                self.assertEqual(
                    error.call_args.args[0],
                    f"No campaign named '{self.CAMPAIGN}' on main. A campaign made on a branch "
                    "must be merged first. Campaigns on main: none.",
                )
        self.request.assert_not_called()
        self.post.assert_not_called()

    def test_test_step_done_at_a_failed_node_is_a_failure(self):
        """A step that finished by stopping at an error exits 1, in both outputs."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        step = {
            "step_id": "TSTEP-1",
            "status": "done",
            "run": run,
            "result": {
                "steps": [],
                "stopped_at": "call-1",
                "stop_reason": "error",
                "resume_node_id": None,
                "error": {"error": "FunctionFailed", "node_id": "call-1"},
                "notes": [],
            },
            "error": None,
        }
        queued = {"step_id": "TSTEP-1", "status": "queued", "run": run}

        self._respond(make_mock_response(202, queued), make_mock_response(200, step))
        with self.assertRaises(SystemExit) as exit:
            self._run("test", self.CAMPAIGN, phone="+15550100", force=True, output_json=True)
        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            self._output(),
            {
                "success": False,
                "campaign": self.CAMPAIGN,
                "test_step": {
                    **step,
                    "result": {
                        **step["result"],
                        "stopped_at_node": "Reminder call",
                        "error": {
                            "error": "FunctionFailed",
                            "node_id": "call-1",
                            "node": "Reminder call",
                        },
                    },
                },
                "error": "Test step stopped at an error: FunctionFailed.",
            },
        )

        self._respond(make_mock_response(202, queued), make_mock_response(200, step))
        with (
            patch("poly.output.console.success") as success,
            patch("poly.output.console.error") as error,
            self.assertRaises(SystemExit) as exit,
        ):
            self._run("test", self.CAMPAIGN, phone="+15550100", force=True)
        self.assertEqual(exit.exception.code, 1)
        success.assert_not_called()
        messages = [call.args[0] for call in error.call_args_list]
        self.assertEqual(messages, ["FunctionFailed at Reminder call"])

    def test_campaign_requests_have_a_timeout(self):
        """A stalled connection cannot hang a campaign call: each request has a timeout."""
        self._respond(make_mock_response(200, {"valid": True, "errors": [], "warnings": []}))

        self._validate(self.CAMPAIGN, output_json=True)

        self.assertEqual(self.request.call_args.kwargs["timeout"], 30)

    def test_validate_checks_the_branch_exists_first(self):
        """validate checks the branch exists before its request, as other remote calls do."""
        self.project.branch_id = "BRANCH-1"
        check = patch.object(
            self.project.api_handler.sync_client, "assert_branch_exists", return_value="BRANCH-1"
        ).start()
        self._respond(make_mock_response(200, {"valid": True, "errors": [], "warnings": []}))

        self._validate(self.CAMPAIGN, output_json=True)

        check.assert_called_once()
        self.assertNotIn("branch", self._output())

    def test_main_is_read_once_per_command_even_on_main(self):
        """Live checks read main's projection, not the local copy, and only once."""
        self.post.return_value = make_mock_response(200, {"success": True})
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)

        self._lifecycle("pause", self.CAMPAIGN, force=True, output_json=True)

        self.pull_main.assert_called_once_with("main")

    def test_main_that_cannot_be_read_fails_before_sending(self):
        """A failed read of main is reported as it is, and nothing is sent."""
        self.pull_main.side_effect = ValueError("API error: Try again shortly")

        with self.assertRaises(SystemExit) as exit:
            self._lifecycle("pause", self.CAMPAIGN, force=True, output_json=True)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(self._output()["error"], "API error: Try again shortly")
        self.post.assert_not_called()

    def test_lifecycle_failure_is_reported_as_the_error_it_is(self):
        """A send that fails, a timeout included, is a plain failure, sent once."""
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.side_effect = requests.ReadTimeout("read timed out")

        with self.assertRaises(SystemExit) as exit:
            self._lifecycle("resume", self.CAMPAIGN, force=True, output_json=True)

        self.assertEqual(exit.exception.code, 1)
        output = self._output()
        self.assertEqual(set(output), {"success", "error", "campaign", "action"}, output)
        self.assertFalse(output["success"])
        self.assertTrue(output["error"].startswith(f"Could not resume campaign '{self.CAMPAIGN}'"))
        self.assertEqual(self.post.call_count, 1)

    def test_refused_test_start_shows_the_platform_message(self):
        """A test start the platform refuses is reported in its own words."""
        self.request.side_effect = [
            self._platform_error(
                503, "HERMES_UNAVAILABLE", "Testing isn’t available right now. Try again shortly"
            )
        ]

        with self.assertRaises(SystemExit):
            self._run("test", self.CAMPAIGN, phone="+15550100", output_json=True)

        self.assertEqual(
            self._output()["error"],
            f"Could not test campaign '{self.CAMPAIGN}': Testing isn’t available right now. "
            "Try again shortly",
        )

    def test_preview_refuses_a_result_without_a_start_node(self):
        """How a call or text went only makes sense when carrying on from it."""
        for kwargs in ({"send_result": "no_answer"}, {"send_state": ["booked=true"]}):
            with self.subTest(**kwargs), self.assertRaises(SystemExit):
                self._run("preview", self.CAMPAIGN, phone="+15550100", output_json=True, **kwargs)

            self.assertIn("carries on from a node", self._output()["error"])
        self.request.assert_not_called()

    def test_json_failures_carry_a_short_error(self):
        """Every success: false has a top-level error, beside the platform's result."""
        invalid = {"valid": False, "errors": [], "warnings": []}
        cases = {
            "validate": (
                invalid,
                lambda: self._validate(self.CAMPAIGN, output_json=True),
                f"Campaign '{self.CAMPAIGN}' is not valid.",
            ),
            "preview error": (
                {
                    "steps": [],
                    "stopped_at": "call-1",
                    "stop_reason": "error",
                    "error": {"error": "TemplateError", "node_id": "call-1"},
                    "notes": [],
                },
                lambda: self._run("preview", self.CAMPAIGN, phone="+15550100", output_json=True),
                "The preview stopped at an error: TemplateError.",
            ),
            "preview step cap": (
                {
                    "steps": [],
                    "stopped_at": "wait-1",
                    "stop_reason": "step_cap",
                    "error": None,
                    "notes": [],
                },
                lambda: self._run("preview", self.CAMPAIGN, phone="+15550100", output_json=True),
                "The path hit the step cap, which usually means the campaign loops.",
            ),
        }
        for case, (body, run, message) in cases.items():
            with self.subTest(case=case):
                self._respond(make_mock_response(200, body))

                with self.assertRaises(SystemExit) as exit:
                    run()

                self.assertEqual(exit.exception.code, 1)
                self.assertFalse(self._output()["success"])
                self.assertEqual(self._output()["error"], message)

    def test_preview_with_no_route_is_a_success(self):
        """Running out of routes is where a path ends, not a failure."""
        result = {
            "steps": [],
            "stopped_at": "end-1",
            "stop_reason": "no_route",
            "error": None,
            "notes": [],
        }
        self._respond(make_mock_response(200, result))

        self._run("preview", self.CAMPAIGN, phone="+15550100", output_json=True)

        self.assertTrue(self._output()["success"])

    def test_interrupted_step_says_a_call_or_text_may_have_gone_out(self):
        """An interrupted step may already have contacted the person."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        interrupted = {
            "step_id": "TSTEP-1",
            "status": "interrupted",
            "run": run,
            "result": None,
            "error": {"error": "WorkerLost"},
        }
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            make_mock_response(200, interrupted),
        )

        with (
            patch("poly.output.console.error") as error,
            self.assertRaises(SystemExit) as exit,
        ):
            self._run("test", self.CAMPAIGN, phone="+15550100", force=True)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            error.call_args.args[0],
            "Test step was interrupted (WorkerLost). A call or text may already have gone out.",
        )

    def test_lifecycle_finds_the_campaign_by_its_name_on_main(self):
        """A campaign renamed on the branch is paused by its live name, and named as main has it."""
        from poly.resources import OutboundCampaign, OutboundCampaignNode

        live = dataclasses.replace(
            self.project.resources[OutboundCampaign][self.CAMPAIGN_ID],
            name="Live reminders",
            folder_name="live_reminders",
        )
        self._on_branch(
            {
                OutboundCampaign: {self.CAMPAIGN_ID: live},
                OutboundCampaignNode: self.project.resources[OutboundCampaignNode],
            }
        )
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = make_mock_response(200, {"success": True})

        with patch("questionary.confirm") as confirm, patch("poly.output.console.success") as ok:
            confirm.return_value.ask.return_value = True
            self._lifecycle("pause", "Live reminders")

        self.assertIn("'Live reminders'", confirm.call_args.args[0])
        self.assertEqual(ok.call_args.args[0], "Paused campaign 'Live reminders'.")
        batch = CommandBatch()
        batch.ParseFromString(self.post.call_args.kwargs["data"])
        self.assertEqual(batch.commands[0].outbound_campaign_pause.id, self.CAMPAIGN_ID)

    def test_lifecycle_refusal_shows_the_platform_message(self):
        """The platform's refusal is shown in its own words, with the campaign by name."""
        self.session.get.return_value = make_mock_response(200, self.MAIN_SEQUENCE)
        self.post.return_value = self._platform_error(
            409,
            "CAMPAIGN_LIFECYCLE_REFUSED",
            f"[command 1: outboundCampaignArchiveDefinition ({self.CAMPAIGN_ID})] The campaign "
            "could not be archived. Refresh to see its current status",
        )

        with self.assertRaises(SystemExit):
            self._lifecycle("archive", self.CAMPAIGN, force=True, output_json=True)

        self.assertEqual(
            self._output()["error"],
            f"Could not archive campaign '{self.CAMPAIGN}': [command 1: "
            f"outboundCampaignArchiveDefinition ({self.CAMPAIGN})] The campaign could not be "
            "archived. Refresh to see its current status",
        )

    def test_live_campaign_missing_on_main_lists_main_campaigns(self):
        """A name main lacks lists main's campaigns, whatever the branch holds."""
        from poly.resources import OutboundCampaign

        live = dataclasses.replace(
            self.project.resources[OutboundCampaign][self.CAMPAIGN_ID], name="Live reminders"
        )
        self._on_branch({OutboundCampaign: {self.CAMPAIGN_ID: live}})

        with self.assertRaises(SystemExit):
            self._lifecycle("pause", "Nope", force=True, output_json=True)

        self.assertEqual(
            self._output()["error"],
            "No campaign named 'Nope' on main. A campaign made on a branch must be merged first. "
            "Campaigns on main: Live reminders.",
        )

    def test_preview_carries_on_with_the_last_send(self):
        """The previous step's last send goes back as journey.last_send, and the hint gives it."""
        last_send = {
            "node_id": "call-1",
            "node_label": "Reminder call",
            "channel": "voice",
            "status": "completed",
            "result": "voicemail",
            "state": {},
            "attempted_at": None,
            "completed_at": None,
        }
        result = {
            "steps": [],
            "stopped_at": "sms-1",
            "stop_reason": "reply",
            "error": None,
            "notes": [],
            "last_send": {**last_send, "node_id": "sms-1"},
        }
        self._respond(make_mock_response(200, result))

        with patch("poly.output.console.info") as info:
            self._run(
                "preview",
                self.CAMPAIGN,
                phone="+15550100",
                start_node="Reminder call",
                send_result="voicemail",
                last_send=json.dumps(last_send),
            )

        self.assertEqual(
            self._request()[2]["contactData"],
            {"phone": "+15550100", "journey": {"last_send": last_send}},
        )
        hint = next(call.args[0] for call in info.call_args_list if "Carry on" in call.args[0])
        self.assertIn(f"--last-send {shlex.quote(json.dumps(result['last_send']))}", hint)

    def test_preview_refuses_a_last_send_on_a_first_step(self):
        """A last send only makes sense when carrying on from a node."""
        with self.assertRaises(SystemExit):
            self._run("preview", self.CAMPAIGN, phone="+15550100", last_send="{}", output_json=True)

        self.assertIn("carries on from a node", self._output()["error"])
        self.request.assert_not_called()

    def test_start_that_times_out_is_reported_as_the_error_it_is(self):
        """A start the platform is slow to answer is a plain failure, sent once."""
        self.request.side_effect = requests.ReadTimeout("read timed out")

        with self.assertRaises(SystemExit) as exit:
            self._run("test", self.CAMPAIGN, phone="+15550100", output_json=True)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            self._output()["error"],
            f"Could not test campaign '{self.CAMPAIGN}': Request failed: read timed out",
        )
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.request.call_args.kwargs["timeout"], (10, 300))

    def test_failed_read_of_main_after_the_step_keeps_the_run(self):
        """The step already called or texted, so a failure naming its nodes keeps the run."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            make_mock_response(
                200, {"step_id": "TSTEP-1", "status": "done", "run": run, "result": {"steps": []}}
            ),
        )
        reads = iter([(self.project.resources, [])])

        def pull(*_):
            try:
                return next(reads)
            except StopIteration:
                raise ValueError("API error: Try again shortly") from None

        self.pull_main.side_effect = pull

        with self.assertRaises(SystemExit) as exit:
            self._run("test", self.CAMPAIGN, phone="+15550100", output_json=True)

        self.assertEqual(exit.exception.code, 1)
        output = self._output()
        self.assertEqual(output["error"], "API error: Try again shortly")
        self.assertEqual((output["step_id"], output["run"]), ("TSTEP-1", run))

    def test_json_test_step_reads_main_once_per_need(self):
        """Without a prompt there is no separate check: main is read for the lookup, the
        start node and the result's node names."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-2", "status": "queued", "run": run}),
            make_mock_response(
                200, {"step_id": "TSTEP-2", "status": "done", "run": run, "result": {"steps": []}}
            ),
        )

        self._run(
            "test",
            self.CAMPAIGN,
            phone="+15550100",
            start_node="Reminder call",
            run=json.dumps(run),
            send_result="no_answer",
            output_json=True,
        )

        self.assertEqual(self.pull_main.call_count, 3)
        self.assertTrue(self._output()["success"])

    def test_failed_poll_is_reported_as_the_error_it_is_with_the_run(self):
        """A poll that fails ends the wait with the platform's error, keeping the step and run."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            self._platform_error(503, "UNAVAILABLE", "Try again shortly"),
        )

        with patch("poly.project.time.sleep") as sleep, self.assertRaises(SystemExit) as exit:
            self._run("test", self.CAMPAIGN, phone="+15550100", output_json=True)

        self.assertEqual(exit.exception.code, 1)
        sleep.assert_not_called()
        self.assertEqual(self.request.call_count, 2)
        output = self._output()
        self.assertEqual(
            output["error"],
            f"Could not check the test step of campaign '{self.CAMPAIGN}': Try again shortly",
        )
        self.assertEqual((output["step_id"], output["run"]), ("TSTEP-1", run))

    def test_test_step_that_hits_the_step_cap_fails(self):
        """A step that hits the step cap is a failure, as in preview."""
        run = {"contact_id": "C1", "enrolment_id": "E1", "graph_hash": "H1"}
        step = {
            "step_id": "TSTEP-1",
            "status": "done",
            "run": run,
            "result": {"steps": [], "stopped_at": "wait-1", "stop_reason": "step_cap"},
            "error": None,
        }
        self._respond(
            make_mock_response(202, {"step_id": "TSTEP-1", "status": "queued", "run": run}),
            make_mock_response(200, step),
        )

        with self.assertRaises(SystemExit) as exit:
            self._run("test", self.CAMPAIGN, phone="+15550100", output_json=True)

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(
            self._output()["error"],
            "Test step hit the step cap, which usually means the campaign loops.",
        )

    def test_empty_result_is_refused(self):
        """The platform needs a result of at least one character; none is left out instead."""
        with self.assertRaises(SystemExit):
            self._run(
                "preview",
                self.CAMPAIGN,
                phone="+15550100",
                start_node="Reminder call",
                send_result="",
                output_json=True,
            )

        self.assertEqual(self._output()["error"], "A result can't be empty. Leave it out for none.")
        self.request.assert_not_called()

    def test_test_contact_keys_the_platform_drops_are_refused(self):
        """Preview's import shape is refused for a test, before anything is sent."""
        with (
            patch("questionary.confirm") as confirm,
            self.assertRaises(SystemExit) as exit,
        ):
            self._run(
                "test",
                self.CAMPAIGN,
                contact_file=self._json_file(
                    {"phone": "+15550100", "first_name": "Ada", "plan": "gold"}
                ),
            )

        self.assertEqual(exit.exception.code, 1)
        confirm.assert_not_called()
        self.request.assert_not_called()

        with self.assertRaises(SystemExit):
            self._run(
                "test",
                self.CAMPAIGN,
                contact_file=self._json_file(
                    {"phone": "+15550100", "first_name": "Ada", "plan": "gold"}
                ),
                output_json=True,
            )
        self.assertEqual(
            self._output()["error"],
            "The test contact has keys the platform doesn't take: first_name, plan. Use phone, "
            "firstName, lastName, externalId and metadata, and put other columns in metadata.",
        )

    def test_preview_with_no_route_says_the_path_stopped(self):
        """No route is a success, said plainly in the human output."""
        result = {
            "steps": [],
            "stopped_at": "sms-1",
            "stop_reason": "no_route",
            "error": None,
            "notes": [],
        }
        self._respond(make_mock_response(200, result))

        with patch("poly.output.console.info") as info:
            self._run("preview", self.CAMPAIGN, phone="+15550100")

        self.assertIn(
            "No route matched the outcome, so the path stopped there.",
            [call.args[0] for call in info.call_args_list],
        )

    def test_preview_sends_ask_branches_and_repeats_it_in_the_hint(self):
        """--ask-branches reaches the body, and the condition hint keeps it."""
        result = {
            "steps": [],
            "stopped_at": "cond-1",
            "stop_reason": "condition",
            "error": None,
            "notes": [],
        }
        self._respond(make_mock_response(200, result))

        with patch("poly.output.console.info") as info:
            self._run("preview", self.CAMPAIGN, phone="+15550100", ask_branches=True)

        self.assertTrue(self._request()[2]["askBranches"])
        hint = next(call.args[0] for call in info.call_args_list if "Carry on" in call.args[0])
        self.assertIn("--sample-outputs <file> --ask-branches,", hint)
        self.assertIn('{"branch": null} for the default branch', hint)

    def test_test_hint_never_suggests_sample_outputs(self):
        """A real step runs conditions itself, so its hints leave --sample-outputs to preview."""
        result = {"stop_reason": "condition", "stopped_at": "cond-1", "stopped_at_node": "Check"}

        self.assertIsNone(CampaignCommand._carry_on_flags(result, {"run": {}}, conditions=False))
        self.assertIn("--sample-outputs", CampaignCommand._carry_on_flags(result, {"run": None}))

    def test_parsed_command_line_reaches_validate(self):
        """`poly campaign validate <name> --json` is wired through the parser to the handler."""
        cli = AgentStudioCLI()
        cli.register_commands()
        args = cli._create_parser().parse_args(["campaign", "validate", self.CAMPAIGN, "--json"])
        self._respond(make_mock_response(200, {"valid": True, "errors": [], "warnings": []}))

        CampaignCommand.run(args)

        self.assertEqual(self._request()[1], self.CAMPAIGN_URL.format(branch="main") + "/validate")
        self.assertTrue(self._output()["success"])


class LibraryCommandTest(unittest.TestCase):
    """Tests for `poly library refresh`, `poly library asr` and `poly library llm`."""

    LLM_MODELS = [
        {"name": "GPT-4.1 mini", "providerModelId": "azure-oai-gpt-41-mini", "polyaiModel": False},
        {"name": "PolyAI Raven 3.5", "providerModelId": "polywhirl-3-5", "polyaiModel": True},
        {"name": "Anthropic Claude 4.5 Haiku", "providerModelId": "aws-claude-45-haiku"},
        {"name": "Dialog-RSN-1", "providerModelId": "raven-omni", "polyaiModel": True},
    ]

    ASR_MODELS = [
        {"name": "Soniox STT RT v5", "provider": "soniox", "model": "stt-rt-v5"},
        {"name": "Raven ASR", "provider": "raven", "model": "raven-asr-1"},
        {"name": "Deepgram Nova 3", "provider": "deepgram", "model": "nova-3"},
        {"name": "Auto", "provider": "default", "model": "poly-latency"},
        {"name": "PolyAI ASR", "provider": "Poly", "model": "asr-1"},
    ]

    def setUp(self):
        self.library = Library.build_library("us-1", self.ASR_MODELS, self.LLM_MODELS, [])
        self.mock_load = patch("poly.cli_commands.library.load_project").start()
        self.proj = MagicMock()
        self.proj.region = "us-1"
        self.proj.account_id = "acct"
        self.proj.library = self.library
        self.proj.refresh_library.return_value = self.library
        self.mock_load.return_value = self.proj
        self.mock_get_asr = patch(
            "poly.handlers.interface.AgentStudioInterface.get_asr_models",
            return_value=self.ASR_MODELS,
        ).start()
        self.mock_get_llm = patch(
            "poly.handlers.interface.AgentStudioInterface.get_llm_models",
            return_value=self.LLM_MODELS,
        ).start()

    def tearDown(self):
        patch.stopall()

    def _json_output(self, method, *args, **kwargs):
        """Run a command method with --json and return the one JSON document it printed."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            method(TEST_DIR, *args, output_json=True, **kwargs)
        return json.loads(stdout.getvalue())

    @patch("poly.cli_commands.library.LibraryCommand.list_llm_models")
    def test_llm_subcommand_dispatches_with_path_and_json(self, mock_list):
        """`poly library llm --json --path` reaches list_llm_models with both flags."""
        AgentStudioCLI().main(["library", "llm", "--json", "--path", TEST_DIR])

        mock_list.assert_called_once_with(TEST_DIR, None, refresh=False, output_json=True)

    @patch("poly.cli_commands.library.LibraryCommand.list_asr_models")
    def test_asr_subcommand_dispatches_region_and_refresh(self, mock_list):
        """`poly library asr --region --refresh` passes both through."""
        AgentStudioCLI().main(
            ["library", "asr", "--region", "euw-1", "--refresh", "--path", TEST_DIR]
        )

        mock_list.assert_called_once_with(TEST_DIR, "euw-1", refresh=True, output_json=False)

    @patch("poly.cli_commands.library.LibraryCommand.refresh_library")
    def test_refresh_subcommand_dispatches_with_path_and_json(self, mock_refresh):
        """`poly library refresh --json --path` reaches refresh_library with both flags."""
        AgentStudioCLI().main(["library", "refresh", "--json", "--path", TEST_DIR])

        mock_refresh.assert_called_once_with(TEST_DIR, None, output_json=True)

    def test_unknown_region_is_rejected(self):
        """--region only takes the regions the CLI knows."""
        with self.assertRaises(SystemExit):
            AgentStudioCLI().main(["library", "llm", "--region", "mars-1"])

    def test_library_without_subcommand_is_rejected(self):
        """`poly library` on its own needs a subcommand."""
        with self.assertRaises(SystemExit):
            AgentStudioCLI().main(["library"])

    def test_refresh_refetches_the_project_library_even_when_recent(self):
        """`poly library refresh` has the project refetch its library even when it's recent."""
        output = self._json_output(LibraryCommand.refresh_library, None)

        self.proj.refresh_library.assert_called_once_with(force_refresh=True)
        self.assertEqual(
            output,
            {"success": True, "number_of_asr_models": 5, "number_of_llm_models": 4},
        )

    def test_refresh_with_region_fetches_and_saves_without_a_project(self):
        """`poly library refresh --region` needs no project and saves that region's library."""
        self._json_output(LibraryCommand.refresh_library, "euw-1")

        self.mock_load.assert_not_called()
        self.mock_get_asr.assert_called_once_with("euw-1")
        saved = Library.load_library_from_file("euw-1")
        self.assertEqual(len(saved.llm_models), len(self.LLM_MODELS))

    def test_refresh_prints_counts_without_json(self):
        """Without --json, refresh reports how many models it found."""
        with console.capture() as capture:
            LibraryCommand.refresh_library(TEST_DIR, None)

        self.assertIn("5 asr models and 4 language models", capture.get().lower())

    def test_llm_json_lists_polyai_models_first_then_by_name(self):
        """Models flagged polyaiModel come first, and each group is sorted by name."""
        names = [
            m["name"] for m in self._json_output(LibraryCommand.list_llm_models, None)["llm_models"]
        ]

        self.assertEqual(
            names,
            ["Dialog-RSN-1", "PolyAI Raven 3.5", "Anthropic Claude 4.5 Haiku", "GPT-4.1 mini"],
        )

    def test_asr_json_lists_polyai_models_first_then_by_name(self):
        """ASR models from a PolyAI provider or with a poly- model come first, by name."""
        names = [
            m["name"] for m in self._json_output(LibraryCommand.list_asr_models, None)["asr_models"]
        ]

        self.assertEqual(
            names,
            ["Auto", "PolyAI ASR", "Raven ASR", "Deepgram Nova 3", "Soniox STT RT v5"],
        )

    def test_list_json_is_one_object_with_success_and_the_models(self):
        """Each list prints one object: success, and the models under their own key."""
        for method, key in (
            (LibraryCommand.list_asr_models, "asr_models"),
            (LibraryCommand.list_llm_models, "llm_models"),
        ):
            with self.subTest(method.__name__):
                output = self._json_output(method, None)

                self.assertEqual(set(output), {"success", key})
                self.assertIs(output["success"], True)

    VOICES = [
        {
            "id": "VOICE-anne",
            "name": "Anne",
            "provider": "ELEVEN_LABS",
            "providerVoiceId": "el-anne",
            "config": {},
            "metadata": {
                "accent": "en-GB",
                "sample_voice": ["https://example.com/anne.mp3"],
            },
            "isPolyVoice": True,
            "owner": "global",
        },
        {
            "id": "VOICE-ben",
            "name": "Ben",
            "provider": "CARTESIA",
            "providerVoiceId": "ca-ben",
            "config": {},
            "metadata": {"accent": "en-US"},
            "isPolyVoice": False,
            "owner": "account",
        },
    ]

    def _use_voices(self, voices: list[dict] | None = None) -> None:
        self.proj.library = Library.build_library(
            "us-1",
            self.ASR_MODELS,
            self.LLM_MODELS,
            self.VOICES if voices is None else voices,
            account_id="acct",
        )
        self.proj.refresh_library.return_value = self.proj.library

    def _json_failure(self, method, *args, **kwargs):
        """Run a command method with --json that should fail; return its JSON document."""
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            with self.assertRaises(SystemExit) as ctx:
                method(TEST_DIR, *args, output_json=True, **kwargs)
        self.assertEqual(ctx.exception.code, 1)
        return json.loads(stdout.getvalue())

    def test_voice_list_json_is_one_object_with_the_voices(self):
        """`voice list --json` prints success and the voices under their own key."""
        self._use_voices()

        output = self._json_output(LibraryCommand.list_tts_voices)

        self.assertEqual(set(output), {"success", "voices"})
        self.assertEqual([voice["name"] for voice in output["voices"]], ["Anne", "Ben"])

    def test_voice_list_owner_keeps_only_that_owners_voices(self):
        """--owner lists only the shared library's voices, or only the account's own."""
        self._use_voices()

        for owner, names in (("global", ["Anne"]), ("account", ["Ben"])):
            with self.subTest(owner):
                output = self._json_output(LibraryCommand.list_tts_voices, owner=owner)

                self.assertEqual([voice["name"] for voice in output["voices"]], names)

    def test_voice_list_and_show_agree_on_a_voice_with_only_a_language_code(self):
        """--language matches the accent in list and show alike, never language_code."""
        self._use_voices([{**self.VOICES[1], "metadata": {"language_code": "en-US"}}])

        listed = self._json_output(LibraryCommand.list_tts_voices, language="en")
        shown = self._json_failure(LibraryCommand.show_tts_voice, "Ben", language="en")

        self.assertEqual(listed["voices"], [])
        self.assertFalse(shown["success"])

    def test_voice_list_name_filter_skips_a_voice_with_no_name(self):
        """--name doesn't fail on a voice whose name is missing."""
        self._use_voices([self.VOICES[0], {**self.VOICES[1], "name": None}])

        output = self._json_output(LibraryCommand.list_tts_voices, name="ann")

        self.assertEqual([voice["name"] for voice in output["voices"]], ["Anne"])

    def test_voice_errors_print_bracketed_names_literally(self):
        """A voice name with brackets is printed as typed in the console's error messages."""
        self._use_voices([{**self.VOICES[1], "id": "VOICE-bob", "name": "Bob [/UK]"}])

        for method, voice, expected in (
            (LibraryCommand.show_tts_voice, "Zed [/UK]", 'No voice called "Zed [/UK]"'),
            (LibraryCommand.play_tts_voice, "VOICE-bob", "Bob [/UK] has no recording"),
        ):
            with self.subTest(method.__name__):
                with err_console.capture() as capture, self.assertRaises(SystemExit):
                    method(TEST_DIR, voice)

                self.assertIn(expected, capture.get())

    @patch("poly.cli_commands.library.LibraryCommand.list_tts_voices")
    def test_voice_list_subcommand_passes_owner(self, mock_list):
        """`poly library voice list --owner account` reaches list_tts_voices."""
        AgentStudioCLI().main(["library", "voice", "list", "--owner", "account", "--path", TEST_DIR])

        self.assertEqual(mock_list.call_args.kwargs["owner"], "account")

    def test_voice_list_rejects_an_unknown_owner(self):
        """--owner only takes global or account."""
        with self.assertRaises(SystemExit):
            AgentStudioCLI().main(["library", "voice", "list", "--owner", "team"])

    def test_voice_show_json_puts_the_voice_under_its_own_key(self):
        """`voice show --json` prints success and the voice, not the voice's fields."""
        self._use_voices()

        output = self._json_output(LibraryCommand.show_tts_voice, "Anne")

        self.assertEqual(set(output), {"success", "voice"})
        self.assertEqual(output["voice"]["id"], "VOICE-anne")

    def test_voice_show_json_reports_an_unknown_voice_as_an_error(self):
        """A voice that can't be found fails with the standard error shape."""
        self._use_voices()

        output = self._json_failure(LibraryCommand.show_tts_voice, "Zed")

        self.assertEqual(set(output), {"success", "error"})
        self.assertFalse(output["success"])
        self.assertIn('No voice called "Zed"', output["error"])

    def test_voice_play_json_returns_the_recording_without_playing(self):
        """`voice play --json` reports the recording's URL."""
        self._use_voices()

        output = self._json_output(LibraryCommand.play_tts_voice, "Anne")

        self.assertEqual(
            output,
            {
                "success": True,
                "voice_id": "VOICE-anne",
                "name": "Anne",
                "sample_voice_url": "https://example.com/anne.mp3",
            },
        )

    def test_voice_play_json_fails_for_a_voice_with_no_recording(self):
        """A voice with no recording fails with the standard error shape."""
        self._use_voices()

        output = self._json_failure(LibraryCommand.play_tts_voice, "Ben")

        self.assertEqual(output, {"success": False, "error": "Ben has no recording to play."})

    def test_list_leaves_a_loaded_library_for_the_project_to_refresh(self):
        """With a library loaded, listing lets the project refresh it only if it's stale."""
        self._json_output(LibraryCommand.list_llm_models, None)

        self.proj.refresh_library.assert_called_once_with()
        self.mock_get_llm.assert_not_called()

    def test_list_fetches_the_library_when_the_project_has_none(self):
        """A project with no saved library fetches one before listing."""
        self.proj.library = None

        output = self._json_output(LibraryCommand.list_asr_models, None)["asr_models"]

        self.proj.refresh_library.assert_called_once_with(force_refresh=True)
        self.assertEqual(len(output), len(self.ASR_MODELS))

    def test_list_refetches_a_stale_saved_region(self):
        """A saved --region library past the refresh interval is refetched before listing."""
        stale = Library.build_library("uk-1", [], [], [])
        stale.last_refreshed = datetime.now(UTC) - timedelta(days=2)
        stale.save_library()

        output = self._json_output(LibraryCommand.list_asr_models, "uk-1")["asr_models"]

        self.mock_get_asr.assert_called_once_with("uk-1")
        self.assertEqual(len(output), len(self.ASR_MODELS))

    def test_list_with_new_region_fetches_and_saves_it(self):
        """--region for a region with no saved library fetches and saves it."""
        output = self._json_output(LibraryCommand.list_llm_models, "uk-1")["llm_models"]

        self.mock_get_llm.assert_called_once_with("uk-1")
        self.assertEqual(len(output), len(self.LLM_MODELS))
        self.assertEqual(Library.load_library_from_file("uk-1").region, "uk-1")

    def test_list_with_saved_region_reads_it_from_disk(self):
        """--region for a region already saved reads it without calling the API."""
        Library.build_library("uk-1", self.ASR_MODELS[:1], self.LLM_MODELS[:1], []).save_library()

        output = self._json_output(LibraryCommand.list_asr_models, "uk-1")["asr_models"]

        self.mock_get_asr.assert_not_called()
        self.assertEqual([m["name"] for m in output], ["Soniox STT RT v5"])

    def _save_stale_region(self, region: str) -> None:
        stale = Library.build_library(region, self.ASR_MODELS[:1], self.LLM_MODELS[:1], [])
        stale.last_refreshed = datetime.now(UTC) - timedelta(days=2)
        stale.save_library()

    def test_failed_refresh_lists_the_stale_copy_with_a_warning(self):
        """If a stale library can't be refreshed, its saved models are listed with a warning."""
        self._save_stale_region("uk-1")
        self.mock_get_asr.side_effect = RuntimeError("list route down")

        with console.capture() as capture:
            LibraryCommand.list_asr_models(TEST_DIR, "uk-1")
        output = capture.get()

        self.assertIn("Warning", output)
        self.assertIn("list route down", output)
        self.assertIn("Soniox STT RT v5", output)

    def test_failed_refresh_with_json_prints_only_the_stale_list(self):
        """With --json, the stale fallback still prints exactly one JSON document."""
        self._save_stale_region("uk-1")
        self.mock_get_llm.side_effect = RuntimeError("list route down")

        output = self._json_output(LibraryCommand.list_llm_models, "uk-1")["llm_models"]

        self.assertEqual([m["name"] for m in output], ["GPT-4.1 mini"])

    def test_failed_fetch_with_nothing_saved_raises(self):
        """With no saved library to fall back on, the fetch error reaches the user."""
        self.mock_get_asr.side_effect = RuntimeError("list route down")

        with self.assertRaisesRegex(RuntimeError, "list route down"):
            LibraryCommand.list_asr_models(TEST_DIR, "euw-1")

    def test_refresh_flag_refetches_and_prints_one_json_document(self):
        """--refresh refetches before listing, and --json still prints only the one object."""
        Library.build_library("uk-1", [], [], []).save_library()

        for method, key in (
            (LibraryCommand.list_asr_models, "asr_models"),
            (LibraryCommand.list_llm_models, "llm_models"),
        ):
            with self.subTest(method.__name__):
                output = self._json_output(method, "uk-1", refresh=True)

                self.assertTrue(output["success"])
                self.assertTrue(output[key])

    def test_llm_table_tags_polyai_models(self):
        """The table lists PolyAI's models first, with the PolyAI tag."""
        with console.capture() as capture:
            LibraryCommand.list_llm_models(TEST_DIR, None)
        rows = [line for line in capture.get().splitlines() if "-" in line]

        self.assertIn("Dialog-RSN-1", rows[0])
        self.assertIn("PolyAI", rows[0])
        self.assertNotIn("PolyAI", rows[-1])

    def test_asr_table_tags_polyai_models(self):
        """The table tags ASR models that Dialog Studio counts as PolyAI's."""
        with console.capture() as capture:
            LibraryCommand.list_asr_models(TEST_DIR, None)
        output = capture.get()
        auto_row = next(line for line in output.splitlines() if "poly-latency" in line)
        soniox_row = next(line for line in output.splitlines() if "stt-rt-v5" in line)

        self.assertIn("PolyAI", auto_row)
        self.assertNotIn("PolyAI", soniox_row)


class RunningCommandTest(unittest.TestCase):
    """Tests for naming the running command in X-Poly-Command."""

    def test_every_real_command_fits_the_accepted_shape(self):
        """Every command and subcommand fits the shape the platform accepts."""
        cli = AgentStudioCLI()
        cli.register_commands()
        commands = next(
            a for a in cli._create_parser()._actions if isinstance(a, _SubParsersAction)
        ).choices
        self.assertIn("pull", commands)
        for name, parser in commands.items():
            subparsers = [a for a in parser._actions if isinstance(a, _SubParsersAction)]
            for sub in [None, *(subparsers[0].choices if subparsers else [])]:
                value = f"{name} {sub}" if sub else name
                self.assertRegex(value, r"^[a-z][a-z_ -]{0,39}$")

    def test_command_is_named_while_it_runs_and_cleared_after_a_failure(self):
        """The command and subcommand are current during run, and cleared even if it raises."""
        from poly.utils.request_context import current_command

        seen = []

        class Failing(BaseCommand):
            command = "branch"

            @classmethod
            def run(cls, args):
                seen.append(current_command())
                raise ValueError("bad")

        cli = AgentStudioCLI()
        cli.commands = [Failing]
        with self.assertRaises(ValueError):
            cli._run_command(Namespace(command="branch", branch_subcommand="list"))

        self.assertEqual(seen, ["branch list"])
        self.assertIsNone(current_command())


class CommandOutcomeTest(unittest.TestCase):
    """Tests for how a command's end becomes outcome properties."""

    def test_outcomes(self):
        response = MagicMock(status_code=403)
        cases = [
            (None, {"outcome": "success"}),
            (KeyboardInterrupt(), {"outcome": "interrupted"}),
            (SystemExit(0), {"outcome": "success"}),
            (SystemExit(2), {"outcome": "error", "error_type": "SystemExit", "exit_code": 2}),
            (SystemExit("msg"), {"outcome": "error", "error_type": "SystemExit", "exit_code": 1}),
            (ValueError("/secret/path"), {"outcome": "error", "error_type": "ValueError"}),
            (
                requests.HTTPError("denied", response=response),
                {"outcome": "error", "error_type": "HTTPError", "http_status": 403},
            ),
        ]
        for exc, expected in cases:
            with self.subTest(exc=exc):
                self.assertEqual(_command_outcome(exc), expected)


class RunAndReportTest(unittest.TestCase):
    """Tests for the one usage event each command sends, and the first-run notice."""

    def setUp(self):
        self.spawn = patch.object(usage_data, "_spawn_sender").start()
        patch.object(usage_data, "detect_install_method", return_value="uv-tool").start()
        patch.dict(os.environ, {"CI": ""}).start()
        self.addCleanup(patch.stopall)

    def _run(self, run=None, command="pull", **args):
        runner = MagicMock()
        runner.run.side_effect = run
        _run(runner, Namespace(command=command, **args))

    def _sent(self) -> list[dict]:
        self.spawn.assert_called_once()
        return json.loads(self.spawn.call_args.args[0])

    def test_success_sends_one_event_in_the_background(self):
        """One event with the outcome and base properties, handed to the detached sender."""
        self._run(region="studio", branch_subcommand="list")

        (event,) = self._sent()
        self.assertEqual(event["event"], "cli_command_completed")
        self.assertEqual(event["groups"], {"cluster": "plg-us-1-prod"})
        props = event["properties"]
        self.assertEqual(
            {k: props[k] for k in ("command", "subcommand", "outcome", "install_method", "ci")},
            {
                "command": "pull",
                "subcommand": "list",
                "outcome": "success",
                "install_method": "uv-tool",
                "ci": False,
            },
        )
        self.assertIsInstance(props["duration_ms"], int)
        self.assertTrue(event["distinct_id"].startswith("anon:"))

    def test_failure_is_reported_without_its_message_and_reraised(self):
        with self.assertRaises(ValueError):
            self._run(ValueError("boom"))

        (event,) = self._sent()
        self.assertEqual(event["properties"]["error_type"], "ValueError")
        self.assertNotIn("boom", json.dumps(event))

    def test_completion_sends_nothing(self):
        """Shell rc files run ``poly completion`` on every new terminal; it isn't usage."""
        self._run(command="completion")
        self.spawn.assert_not_called()

    def test_off_sends_nothing(self):
        """Either opt-out variable or ``poly telemetry disable`` stops the event."""
        for name in TELEMETRY_OPT_OUT_ENV_VARS:
            with self.subTest(name), patch.dict(os.environ, {name: "1"}):
                self._run()
        usage_data.set_telemetry_enabled(False)
        self._run()
        self.spawn.assert_not_called()

    def test_first_run_notice_goes_to_stderr_once_and_not_for_telemetry(self):
        with open(usage_data.TELEMETRY_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump({}, f)
        with patch("poly.output.console.err_console.print") as notice:
            self._run(command="telemetry", telemetry_subcommand="status")
            notice.assert_not_called()
            self._run()
            self._run()
        notice.assert_called_once()
        self.assertIn("poly telemetry disable", notice.call_args.args[0])
