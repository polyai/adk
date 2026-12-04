"""Tests for the onboarding flow: ``poly setup``, skill installation, and auth.

Covers ``poly.cli_commands.setup``, ``poly.cli_commands.skills``, and the
region/API-key-activation behaviour of ``poly.cli_commands.auth``.

Copyright PolyAI Limited
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from poly.cli import AgentStudioCLI
from poly.cli_commands.auth import (
    LoginCommand,
    _authenticate_and_save_key,
    _select_region,
)
from poly.cli_commands.setup import COMPLETION_MARKER, SetupCommand
from poly.cli_commands.skills import (
    SKILLS_NPX_PACKAGE,
    SKILLS_SOURCE,
    install_skills,
    node_gate_reason,
    update_skills,
)


def setUpModule():
    """Keep every ``poly setup`` run in this module from sending usage events."""
    global _saved_opt_out
    _saved_opt_out = os.environ.get("POLY_NO_TELEMETRY")
    os.environ["POLY_NO_TELEMETRY"] = "1"


def tearDownModule():
    if _saved_opt_out is None:
        os.environ.pop("POLY_NO_TELEMETRY", None)
    else:
        os.environ["POLY_NO_TELEMETRY"] = _saved_opt_out


def _listed_pat(pat_id: str, key_prefix: str, key_suffix: str) -> dict:
    """A PAT as the platform lists it: no secret, only its first and last four characters."""
    return {
        "id": pat_id,
        "name": "adk-key",
        "key_prefix": key_prefix,
        "key_suffix": key_suffix,
    }


def _parse_setup_args(argv: list[str]):
    """Parse a ``poly setup ...`` command line with the real CLI parser."""
    cli = AgentStudioCLI()
    cli.register_commands()
    return cli._create_parser().parse_args(argv)


class NodeGateReasonTest(unittest.TestCase):
    """Tests for skills.node_gate_reason, the guard around the npx skills step."""

    def test_missing_node_on_path_reports_node_not_found(self):
        """With no node binary, the reason names Node.js rather than a version."""
        with patch("poly.cli_commands.skills.shutil.which", return_value=None):
            reason = node_gate_reason()

        self.assertEqual(reason, "Node.js (with npx) was not found on your PATH")

    def test_missing_npx_on_path_reports_node_not_found(self):
        """node without npx is still unusable, so the step is gated."""
        with patch(
            "poly.cli_commands.skills.shutil.which",
            side_effect=lambda binary: "/usr/bin/node" if binary == "node" else None,
        ):
            reason = node_gate_reason()

        self.assertEqual(reason, "Node.js (with npx) was not found on your PATH")

    def test_unparseable_version_output_reports_unknown_version(self):
        """Output that is not a version string is treated as undeterminable."""
        with (
            patch("poly.cli_commands.skills.shutil.which", return_value="/usr/bin/node"),
            patch(
                "poly.cli_commands.skills.subprocess.run",
                return_value=MagicMock(stdout="not-a-version\n"),
            ),
        ):
            reason = node_gate_reason()

        self.assertEqual(reason, "the Node.js version could not be determined")

    def test_node_version_command_failure_reports_unknown_version(self):
        """A node --version that fails to run is reported as undeterminable, not raised."""
        with (
            patch("poly.cli_commands.skills.shutil.which", return_value="/usr/bin/node"),
            patch(
                "poly.cli_commands.skills.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="node", timeout=10),
            ),
        ):
            reason = node_gate_reason()

        self.assertEqual(reason, "the Node.js version could not be determined")

    def test_node_major_below_minimum_reports_too_old(self):
        """Node 16 is below the supported minimum, so the reason names the version."""
        with (
            patch("poly.cli_commands.skills.shutil.which", return_value="/usr/bin/node"),
            patch(
                "poly.cli_commands.skills.subprocess.run",
                return_value=MagicMock(stdout="v16.20.2\n"),
            ),
        ):
            reason = node_gate_reason()

        self.assertEqual(reason, "Node.js 16 is too old (Node 18+ is required)")

    def test_supported_node_version_returns_no_reason(self):
        """A modern Node install means there is nothing blocking the skills step."""
        with (
            patch("poly.cli_commands.skills.shutil.which", return_value="/usr/bin/node"),
            patch(
                "poly.cli_commands.skills.subprocess.run",
                return_value=MagicMock(stdout="v20.11.0\n"),
            ),
        ):
            reason = node_gate_reason()

        self.assertIsNone(reason)


class InstallSkillsTest(unittest.TestCase):
    """Tests for skills.install_skills command construction and failure handling."""

    def setUp(self):
        self.run_patcher = patch("poly.cli_commands.skills.subprocess.run")
        self.mock_run = self.run_patcher.start()
        self.mock_run.return_value = MagicMock(returncode=0)
        self.addCleanup(self.run_patcher.stop)

    def _command(self) -> list[str]:
        """Return the argv list passed to subprocess.run."""
        return self.mock_run.call_args[0][0]

    def test_defaults_install_published_source_into_current_project(self):
        """With no options, skills are added from the published ADK repo."""
        installed = install_skills()

        self.assertTrue(installed)
        self.assertEqual(
            self._command(),
            ["npx", "-y", SKILLS_NPX_PACKAGE, "add", SKILLS_SOURCE, "-y"],
        )

    def test_explicit_source_replaces_the_published_repo(self):
        """A local path passed as source is used instead of the published repo."""
        install_skills(source="./skills")

        self.assertEqual(
            self._command(),
            ["npx", "-y", SKILLS_NPX_PACKAGE, "add", "./skills", "-y"],
        )

    def test_global_install_adds_global_flag(self):
        """global_install=True installs user-level via the --global flag."""
        install_skills(global_install=True)

        self.assertEqual(self._command()[-1], "--global")

    def test_agents_are_passed_after_a_single_agent_flag(self):
        """Multiple agents are passed as one --agent flag followed by each name."""
        install_skills(agents=["claude-code", "cursor"])

        self.assertEqual(
            self._command(),
            ["npx", "-y", SKILLS_NPX_PACKAGE, "add", SKILLS_SOURCE, "-y", "--agent"]
            + ["claude-code", "cursor"],
        )

    def test_non_zero_exit_reports_failure(self):
        """A failing npx run returns False rather than raising."""
        self.mock_run.return_value = MagicMock(returncode=1)

        self.assertFalse(install_skills())

    def test_subprocess_error_reports_failure_without_raising(self):
        """An npx binary that cannot be executed is reported as a failed install."""
        self.mock_run.side_effect = FileNotFoundError("npx not found")

        self.assertFalse(install_skills())

    def test_timeout_reports_failure_without_raising(self):
        """A hung npx run times out and is reported as a failed install."""
        self.mock_run.side_effect = subprocess.TimeoutExpired(cmd="npx", timeout=600)

        self.assertFalse(install_skills())


class UpdateSkillsTest(unittest.TestCase):
    """Tests for skills.update_skills command construction."""

    def setUp(self):
        self.run_patcher = patch("poly.cli_commands.skills.subprocess.run")
        self.mock_run = self.run_patcher.start()
        self.mock_run.return_value = MagicMock(returncode=0)
        self.addCleanup(self.run_patcher.stop)

    def test_update_runs_npx_skills_update(self):
        """update_skills runs the pinned package's update subcommand."""
        updated = update_skills()

        self.assertTrue(updated)
        self.assertEqual(
            self.mock_run.call_args[0][0],
            ["npx", "-y", SKILLS_NPX_PACKAGE, "update", "-y"],
        )

    def test_global_only_adds_global_flag(self):
        """global_only=True restricts the update to user-level installs."""
        update_skills(global_only=True)

        self.assertEqual(self.mock_run.call_args[0][0][-1], "--global")

    def test_non_zero_exit_reports_failure(self):
        """A failing update returns False rather than raising."""
        self.mock_run.return_value = MagicMock(returncode=1)

        self.assertFalse(update_skills())


class SetupAuthStepTest(unittest.TestCase):
    """Tests for the authentication step of ``poly setup``.

    Each test runs the full setup sequence in a throwaway directory that already
    contains a project.yaml and under an unrecognised shell, so the completion,
    skills, and project steps skip themselves and only auth is exercised.
    """

    def setUp(self):
        self.base_path = tempfile.mkdtemp()
        Path(self.base_path, "project.yaml").write_text("projectId: proj-1\n", encoding="utf-8")
        self.addCleanup(shutil.rmtree, self.base_path, True)

        env_patcher = patch.dict(os.environ, {"SHELL": "/bin/unrecognised-shell"})
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

        self.mock_signin = patch("poly.cli_commands.setup._signin").start()
        self.mock_signin.return_value = "jwt-token"
        self.mock_save_key = patch("poly.cli_commands.setup._authenticate_and_save_key").start()
        self.mock_select_region = patch("poly.cli_commands.setup._select_region").start()
        self.mock_select_region.return_value = "studio"
        self.mock_credentials = patch("poly.cli_commands.setup.any_credentials_exist").start()
        self.mock_credentials.return_value = False
        self.mock_session = patch("poly.cli_commands.setup.apikey_session").start()
        patch("poly.cli_commands.setup.read_env_var", return_value="key-in-profile").start()
        self.addCleanup(patch.stopall)

    def _run_setup(self, **kwargs) -> None:
        """Run setup with the skills step disabled unless a test opts in."""
        kwargs.setdefault("skip_skills", True)
        SetupCommand.setup(base_path=self.base_path, **kwargs)

    def test_skip_auth_never_signs_in(self):
        """--skip-auth leaves credentials untouched even when none exist."""
        self._run_setup(skip_auth=True)

        self.mock_signin.assert_not_called()
        self.mock_save_key.assert_not_called()

    def test_existing_credentials_skip_sign_in(self):
        """Re-running setup with credentials already saved does not sign in again."""
        self.mock_credentials.return_value = True

        self._run_setup()

        self.mock_signin.assert_not_called()
        self.mock_save_key.assert_not_called()

    def test_explicit_region_is_used_without_prompting(self):
        """--region signs in to that region and skips the interactive picker."""
        self._run_setup(region="us-1")

        self.mock_select_region.assert_not_called()
        self.mock_signin.assert_called_once_with("us-1", auth_details=None)
        self.mock_save_key.assert_called_once_with("jwt-token", region="us-1", source="setup", ref=None)

    def test_sign_in_is_kept_for_poly_apikey(self):
        """The sign-in is saved to the apikey session so the account key step can reuse it."""
        self._run_setup(region="us-1")

        self.mock_session.save.assert_called_once_with("us-1", "jwt-token")

    def test_studio_signs_in_with_the_apikey_client(self):
        """On studio setup uses the client `poly apikey` uses, so one sign-in serves both."""
        from poly.handlers.auth0_handler import APIKEY_AUTH_DETAILS

        self._run_setup(region="studio")

        self.mock_signin.assert_called_once_with("studio", auth_details=APIKEY_AUTH_DETAILS)

    def test_missing_region_is_prompted_for_and_threaded_through(self):
        """Without --region the user picks one, and that choice is used to sign in."""
        self.mock_select_region.return_value = "uk-1"

        self._run_setup()

        self.mock_select_region.assert_called_once()
        self.mock_signin.assert_called_once_with("uk-1", auth_details=None)
        self.mock_save_key.assert_called_once_with("jwt-token", region="uk-1", source="setup", ref=None)


class SetupSkillsStepTest(unittest.TestCase):
    """Tests for the AI-skills step of ``poly setup``."""

    def setUp(self):
        self.base_path = tempfile.mkdtemp()
        Path(self.base_path, "project.yaml").write_text("projectId: proj-1\n", encoding="utf-8")
        self.addCleanup(shutil.rmtree, self.base_path, True)

        env_patcher = patch.dict(os.environ, {"SHELL": "/bin/unrecognised-shell"})
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

        self.mock_gate = patch("poly.cli_commands.setup.node_gate_reason").start()
        self.mock_gate.return_value = None
        self.mock_install = patch("poly.cli_commands.setup.install_skills").start()
        self.mock_install.return_value = True
        self.addCleanup(patch.stopall)

    def _run_setup(self, **kwargs) -> None:
        """Run setup with authentication disabled so only the skills step runs."""
        SetupCommand.setup(base_path=self.base_path, skip_auth=True, **kwargs)

    def test_skip_skills_does_not_check_node_or_install(self):
        """--skip-skills short-circuits before the Node check."""
        self._run_setup(skip_skills=True)

        self.mock_gate.assert_not_called()
        self.mock_install.assert_not_called()

    @patch("poly.output.console.warning")
    def test_blocked_node_gate_skips_install_and_warns_with_the_reason(self, mock_warning):
        """When Node is unusable, the skills step warns and installs nothing."""
        self.mock_gate.return_value = "Node.js 16 is too old (Node 18+ is required)"

        self._run_setup()

        self.mock_install.assert_not_called()
        self.assertIn("too old", mock_warning.call_args[0][0])

    def test_default_run_installs_from_the_published_source(self):
        """A plain setup installs skills from the published repo into the project."""
        self._run_setup()

        self.mock_install.assert_called_once_with(source=None, global_install=False, agents=None)

    def test_dev_installs_from_the_local_skills_directory(self):
        """--dev points the installer at the working copy's ./skills directory."""
        self._run_setup(dev=True)

        self.assertEqual(self.mock_install.call_args[1]["source"], "./skills")

    def test_agents_and_global_flags_are_forwarded_to_the_installer(self):
        """--agent and --global reach install_skills unchanged."""
        self._run_setup(agents=["claude-code"], global_install=True)

        self.mock_install.assert_called_once_with(
            source=None, global_install=True, agents=["claude-code"]
        )

    @patch("poly.output.console.warning")
    def test_failed_install_warns_but_setup_still_completes(self, mock_warning):
        """A skills failure is non-fatal: setup finishes and suggests a re-run."""
        self.mock_install.return_value = False

        self._run_setup()

        self.assertIn("Re-run 'poly setup'", mock_warning.call_args[0][0])


class SetupCompletionInstallTest(unittest.TestCase):
    """Tests for SetupCommand._install_completion against a throwaway HOME."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)

    def _install_with_shell(self, shell_path: str) -> None:
        """Run the completion step as if the user's shell were shell_path.

        Sets both HOME and USERPROFILE: ``Path.expanduser`` resolves ``~`` from
        HOME on POSIX but from USERPROFILE on Windows, and the throwaway home
        must win on either platform.
        """
        env = {"HOME": self.home, "USERPROFILE": self.home, "SHELL": shell_path}
        with patch.dict(os.environ, env):
            SetupCommand._install_completion()

    def test_bash_rc_gets_the_completion_eval_appended(self):
        """A bash user gets an eval line, tagged with the setup marker."""
        rc_path = Path(self.home, ".bashrc")
        rc_path.write_text("export EDITOR=vim\n", encoding="utf-8")

        self._install_with_shell("/bin/bash")

        contents = rc_path.read_text(encoding="utf-8")
        self.assertIn("export EDITOR=vim", contents)
        self.assertIn(COMPLETION_MARKER, contents)
        self.assertIn('eval "$(poly completion bash)"', contents)

    def test_zsh_rc_is_created_when_missing(self):
        """A zsh user with no .zshrc still gets completion configured."""
        self._install_with_shell("/bin/zsh")

        contents = Path(self.home, ".zshrc").read_text(encoding="utf-8")
        self.assertIn('eval "$(poly completion zsh)"', contents)

    def test_rerunning_setup_does_not_append_completion_twice(self):
        """The marker makes the completion step idempotent across re-runs."""
        self._install_with_shell("/bin/zsh")
        self._install_with_shell("/bin/zsh")

        contents = Path(self.home, ".zshrc").read_text(encoding="utf-8")
        self.assertEqual(contents.count('eval "$(poly completion zsh)"'), 1)

    def test_manually_configured_completion_is_left_alone(self):
        """An existing 'poly completion' line counts as configured, marker or not."""
        rc_path = Path(self.home, ".zshrc")
        rc_path.write_text("source <(poly completion zsh)\n", encoding="utf-8")

        self._install_with_shell("/bin/zsh")

        self.assertEqual(rc_path.read_text(encoding="utf-8"), "source <(poly completion zsh)\n")

    def test_fish_completion_file_is_written(self):
        """A fish user gets a completions file, with its parent directories created."""
        self._install_with_shell("/usr/local/bin/fish")

        completion_path = Path(self.home, ".config", "fish", "completions", "poly.fish")
        self.assertTrue(completion_path.exists())
        self.assertIn("poly", completion_path.read_text(encoding="utf-8"))

    def test_existing_fish_completion_file_is_not_overwritten(self):
        """An existing poly.fish is left as-is so user edits survive a re-run."""
        completion_path = Path(self.home, ".config", "fish", "completions", "poly.fish")
        completion_path.parent.mkdir(parents=True)
        completion_path.write_text("# hand written\n", encoding="utf-8")

        self._install_with_shell("/usr/local/bin/fish")

        self.assertEqual(completion_path.read_text(encoding="utf-8"), "# hand written\n")

    @patch("poly.output.console.info")
    def test_unrecognised_shell_writes_nothing_and_explains(self, mock_info):
        """An unsupported shell is reported with manual instructions, not a failure."""
        self._install_with_shell("/bin/unrecognised-shell")

        self.assertEqual(os.listdir(self.home), [])
        self.assertIn("poly completion --help", mock_info.call_args[0][0])

    @patch("poly.output.console.warning")
    def test_unreadable_rc_file_warns_instead_of_raising(self, mock_warning):
        """A .zshrc that cannot be read (here, a directory) must not abort setup."""
        Path(self.home, ".zshrc").mkdir()

        self._install_with_shell("/bin/zsh")

        self.assertIn("could not install automatically", mock_warning.call_args[0][0])


class SetupProjectStepTest(unittest.TestCase):
    """Tests for SetupCommand._setup_project."""

    def setUp(self):
        self.base_path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base_path, True)

        self.mock_create = patch("poly.cli_commands.setup.ProjectCommand.create_project").start()
        self.mock_init = patch("poly.cli_commands.setup.InitCommand.init_project").start()
        self.mock_select = patch("questionary.select").start()
        self.mock_stdin = patch("sys.stdin").start()
        self.mock_stdin.isatty.return_value = True
        self.addCleanup(patch.stopall)

    def test_existing_project_yaml_skips_the_project_step(self):
        """Running setup inside an ADK project does not prompt to create another."""
        Path(self.base_path, "project.yaml").write_text("projectId: proj-1\n", encoding="utf-8")

        SetupCommand._setup_project(self.base_path, region="us-1")

        self.mock_select.assert_not_called()
        self.mock_create.assert_not_called()
        self.mock_init.assert_not_called()

    def test_status_file_without_project_yaml_skips_the_project_step(self):
        """A checkout reconstructable from the status file alone is a project too."""
        status_path = Path(self.base_path, "_gen", ".agent_studio_config")
        status_path.parent.mkdir()
        status_path.write_bytes(b"eyJwcm9qZWN0X2lkIjogInByb2otMSJ9")

        SetupCommand._setup_project(self.base_path, region="us-1")

        self.mock_select.assert_not_called()
        self.mock_create.assert_not_called()
        self.mock_init.assert_not_called()

    @patch("poly.output.console.info")
    def test_non_interactive_terminal_skips_the_prompt(self, mock_info):
        """Piped/CI runs cannot answer a prompt, so the step explains and skips."""
        self.mock_stdin.isatty.return_value = False

        SetupCommand._setup_project(self.base_path, region="us-1")

        self.mock_select.assert_not_called()
        self.assertIn("not an interactive terminal", mock_info.call_args[0][0])

    def test_choosing_create_creates_a_project_in_the_chosen_region(self):
        """Selecting 'create' delegates to project create with the setup region."""
        self.mock_select.return_value.ask.return_value = "create"

        SetupCommand._setup_project(self.base_path, region="us-1")

        self.mock_create.assert_called_once_with(self.base_path, region="us-1")
        self.mock_init.assert_not_called()

    def test_choosing_connect_inits_an_existing_project(self):
        """Selecting 'init' delegates to project init with the setup region."""
        self.mock_select.return_value.ask.return_value = "init"

        SetupCommand._setup_project(self.base_path, region="uk-1")

        self.mock_init.assert_called_once_with(self.base_path, region="uk-1")
        self.mock_create.assert_not_called()

    def test_choosing_skip_leaves_the_directory_untouched(self):
        """Selecting 'skip' creates and connects nothing."""
        self.mock_select.return_value.ask.return_value = "skip"

        SetupCommand._setup_project(self.base_path, region="us-1")

        self.mock_create.assert_not_called()
        self.mock_init.assert_not_called()
        self.assertEqual(os.listdir(self.base_path), [])


class SetupAccountKeyStepTest(unittest.TestCase):
    """Tests for SetupCommand._setup_account_key, the optional `poly apikey` step."""

    def setUp(self):
        self.mock_apikey = patch("poly.cli_commands.setup.ApiKeyCommand.apikey").start()
        self.mock_profile = patch("poly.cli_commands.setup.read_env_var", return_value=None).start()
        self.mock_tty = patch("sys.stdin.isatty", return_value=True).start()
        self.mock_confirm = patch("questionary.confirm").start()
        self.mock_confirm.return_value.ask.return_value = True
        self.mock_select_region = patch(
            "poly.cli_commands.setup._select_region", return_value="uk-1"
        ).start()
        self.addCleanup(patch.stopall)

    def test_yes_runs_poly_apikey_for_the_region(self):
        """Accepting the offer hands over to `poly apikey` with setup's region."""
        outcome = SetupCommand._setup_account_key(False, "us-1")

        self.assertEqual(outcome, "done")
        self.mock_apikey.assert_called_once_with(region="us-1", source="setup", ref=None)
        self.assertIn("Optional for the ADK", self.mock_confirm.call_args.args[0])

    def test_failed_apikey_does_not_mark_setup_failed(self):
        """Setup carries on past a failed `poly apikey`, so its outcome drops that failure."""
        from poly.handlers.posthog import (
            add_command_properties,
            command_properties,
            reset_command_properties,
        )

        def failing_apikey(**_kwargs):
            add_command_properties(failed_step="env", error_type="EnvVarConflict")
            raise SystemExit(2)

        reset_command_properties()
        add_command_properties(ref="docs")
        self.mock_apikey.side_effect = failing_apikey

        outcome = SetupCommand._setup_account_key(False, "us-1")

        self.assertEqual(outcome, "failed")
        self.assertEqual(command_properties(), {"ref": "docs"})

    def test_no_declines_without_running_poly_apikey(self):
        """Declining leaves everything alone and reports it."""
        self.mock_confirm.return_value.ask.return_value = False

        self.assertEqual(SetupCommand._setup_account_key(False, "us-1"), "declined")
        self.mock_apikey.assert_not_called()

    def test_key_already_in_the_profile_skips_without_asking(self):
        """A POLY_API_KEY already exported means there is nothing to offer."""
        self.mock_profile.return_value = "existing-key"

        self.assertEqual(SetupCommand._setup_account_key(False, "us-1"), "skipped")
        self.mock_profile.assert_called_once_with("POLY_API_KEY")
        self.mock_confirm.assert_not_called()
        self.mock_apikey.assert_not_called()

    def test_skip_auth_and_no_terminal_skip_without_asking(self):
        """--skip-auth, or no terminal to ask at, skips the step."""
        self.assertEqual(SetupCommand._setup_account_key(True, "us-1"), "skipped")
        self.mock_tty.return_value = False
        self.assertEqual(SetupCommand._setup_account_key(False, "us-1"), "skipped")

        self.mock_confirm.assert_not_called()
        self.mock_apikey.assert_not_called()

    def test_region_is_asked_for_when_setup_has_none(self):
        """With credentials already saved setup may hold no region; ask before `poly apikey`."""
        SetupCommand._setup_account_key(False, None)

        self.mock_apikey.assert_called_once_with(region="uk-1", source="setup", ref=None)

    def test_poly_apikey_stopping_does_not_stop_setup(self):
        """`poly apikey` exits on failure; setup reports the step failed and carries on."""
        self.mock_apikey.side_effect = SystemExit(1)

        self.assertEqual(SetupCommand._setup_account_key(False, "us-1"), "failed")


class SetupTelemetryTest(unittest.TestCase):
    """Tests for the usage events of ``poly setup``: started, one per step, completed.

    ``track`` adds the person, groups and base properties; ``posthog_test`` covers those.

    Runs the full sequence inside an existing project and under an unrecognised
    shell, so each step skips unless a test makes it do something.
    """

    def setUp(self):
        self.base_path = tempfile.mkdtemp()
        Path(self.base_path, "project.yaml").write_text("projectId: proj-1\n", encoding="utf-8")
        self.addCleanup(shutil.rmtree, self.base_path, True)
        patch.dict(os.environ, {"SHELL": "/bin/unrecognised-shell"}).start()

        self.capture = patch("poly.cli_commands.setup.track", return_value=True).start()
        self.mock_signin = patch("poly.cli_commands.setup._signin", return_value="jwt").start()
        patch("poly.cli_commands.setup._authenticate_and_save_key").start()
        self.mock_credentials = patch(
            "poly.cli_commands.setup.any_credentials_exist", return_value=True
        ).start()
        self.mock_gate = patch(
            "poly.cli_commands.setup.node_gate_reason", return_value=None
        ).start()
        patch("poly.cli_commands.setup.install_skills", return_value=True).start()
        patch("poly.cli_commands.setup.apikey_session").start()
        # An exported key makes the optional account key step skip itself.
        patch("poly.cli_commands.setup.read_env_var", return_value="key-in-profile").start()
        self.addCleanup(patch.stopall)

    def _run_setup(self, **kwargs) -> None:
        kwargs.setdefault("region", "us-1")
        SetupCommand.setup(base_path=self.base_path, **kwargs)

    def _steps(self) -> dict[str, dict]:
        """Properties of each captured ``setup_step`` event, by step name."""
        return {
            call.kwargs["step"]: call.kwargs
            for call in self.capture.call_args_list
            if call.args[1] == "setup_step"
        }

    def test_run_sends_started_then_each_step_then_completed(self):
        """One started event, the five steps in order, then completed, all under one run id."""
        self._run_setup(skip_skills=True)

        calls = self.capture.call_args_list
        self.assertEqual(
            [call.args[1] for call in calls],
            ["setup_started", *["setup_step"] * 5, "setup_completed"],
        )
        self.assertEqual(list(self._steps()), ["auth", "apikey", "completion", "skills", "project"])
        run_ids = {call.kwargs["run_id"] for call in calls}
        self.assertEqual(len(run_ids), 1)
        self.assertTrue(run_ids.pop().startswith("setup:"))
        self.assertEqual({call.args[0] for call in calls}, {"us-1"})
        self.assertEqual(set(calls[-1].kwargs), {"run_id"})

    def test_started_carries_credential_state_and_ref(self):
        """The started event says whether credentials existed and where the run came from."""
        self._run_setup(skip_skills=True, ref="docs")

        started = self.capture.call_args_list[0].kwargs
        self.assertEqual(set(started), {"run_id", "had_credentials", "ref"})
        self.assertIs(started["had_credentials"], True)
        self.assertEqual(started["ref"], "docs")

    def test_invalid_ref_is_dropped(self):
        """A ref that is not a short tag is not sent."""
        self._run_setup(skip_skills=True, ref="not a tag; rm -rf")

        self.assertIsNone(self.capture.call_args_list[0].kwargs["ref"])

    def test_nothing_else_is_sent_when_the_first_event_is_not(self):
        """An opt-out or a failed first send silences the rest of the run."""
        self.capture.return_value = False

        self._run_setup(skip_skills=True)

        self.assertEqual(self.capture.call_count, 1)

    def test_opt_out_never_builds_a_client(self):
        """With the opt-out variable set no PostHog client is created at all."""
        patch.stopall()
        with (
            patch.dict(os.environ, {"DO_NOT_TRACK": "1", "SHELL": "/bin/unrecognised-shell"}),
            patch("poly.cli_commands.setup.any_credentials_exist", return_value=True),
            patch("poly.cli_commands.setup.read_env_var", return_value="key-in-profile"),
            patch("poly.handlers.posthog.get_posthog_client") as mock_client,
        ):
            self._run_setup(skip_skills=True)

        mock_client.assert_not_called()

    def test_step_outcomes_and_durations_are_reported(self):
        """Sign-in is done, skills install is done, and the rest skip themselves."""
        self.mock_credentials.return_value = False

        self._run_setup()

        steps = self._steps()
        self.assertEqual(
            {name: step["outcome"] for name, step in steps.items()},
            {
                "auth": "done",
                "apikey": "skipped",
                "completion": "skipped",
                "skills": "done",
                "project": "skipped",
            },
        )
        for step in steps.values():
            self.assertIsInstance(step["duration_ms"], int)
            self.assertNotIn("reason", step)

    def test_chosen_region_is_used_for_later_events(self):
        """A region picked at the prompt routes the step events to that region's project."""
        self.mock_credentials.return_value = False
        with patch("poly.cli_commands.setup._select_region", return_value="uk-1"):
            self._run_setup(region=None, skip_skills=True)

        regions = [call.args[0] for call in self.capture.call_args_list]
        self.assertEqual(regions[0], None)
        self.assertEqual(set(regions[1:]), {"uk-1"})

    def test_skills_skipped_for_node_carries_the_reason(self):
        """A Node.js skip is told apart from --skip-skills by its reason."""
        self.mock_gate.return_value = "Node.js (with npx) was not found on your PATH"
        self._run_setup()
        with_reason = self._steps()["skills"]

        self.capture.reset_mock()
        self._run_setup(skip_skills=True)
        flagged = self._steps()["skills"]

        self.assertEqual(with_reason["outcome"], "skipped")
        self.assertEqual(with_reason["reason"], "Node.js (with npx) was not found on your PATH")
        self.assertEqual(flagged["outcome"], "skipped")
        self.assertNotIn("reason", flagged)

    def test_failed_skills_install_is_reported_and_setup_continues(self):
        """A failed install is a failed step, and the project step still runs."""
        with patch("poly.cli_commands.setup.install_skills", return_value=False):
            self._run_setup()

        self.assertEqual(self._steps()["skills"]["outcome"], "failed")
        self.assertIn("project", self._steps())

    def test_step_that_raises_is_reported_and_re_raised(self):
        """An aborted sign-in is a failed auth step with the error's class; setup stops there."""
        self.mock_credentials.return_value = False
        self.mock_signin.side_effect = SystemExit(1)

        with self.assertRaises(SystemExit):
            self._run_setup()

        steps = self._steps()
        self.assertEqual(list(steps), ["auth"])
        self.assertEqual(steps["auth"]["outcome"], "failed")
        self.assertEqual(steps["auth"]["reason"], "SystemExit")
        self.assertNotIn("setup_completed", [c.args[1] for c in self.capture.call_args_list])

    def test_project_choice_is_the_project_step_outcome(self):
        """Creating, connecting or declining a project is reported on the project step."""
        os.remove(os.path.join(self.base_path, "project.yaml"))
        for choice, outcome in (("create", "created"), ("init", "connected"), ("skip", "declined")):
            with (
                self.subTest(choice=choice),
                patch("sys.stdin.isatty", return_value=True),
                patch("questionary.select") as mock_select,
                patch("poly.cli_commands.setup.ProjectCommand.create_project"),
                patch("poly.cli_commands.setup.InitCommand.init_project"),
            ):
                mock_select.return_value.ask.return_value = choice
                self.capture.reset_mock()
                self._run_setup(skip_skills=True)
                self.assertEqual(self._steps()["project"]["outcome"], outcome)

    def test_completion_failure_is_reported_with_the_error_class(self):
        """A completion install that cannot write reports failed, and setup carries on."""
        with (
            patch.dict(os.environ, {"SHELL": "/bin/zsh"}),
            patch("poly.cli_commands.setup.Path.expanduser", side_effect=OSError("read-only")),
        ):
            self._run_setup(skip_skills=True)

        step = self._steps()["completion"]
        self.assertEqual((step["outcome"], step["reason"]), ("failed", "OSError"))
        self.assertIn("project", self._steps())


class SetupArgumentParsingTest(unittest.TestCase):
    """Tests for the ``poly setup`` command line."""

    def test_defaults_leave_every_step_enabled(self):
        """Bare 'poly setup' runs all steps against the current directory."""
        args = _parse_setup_args(["setup"])

        self.assertIsNone(args.region)
        self.assertIsNone(args.agents)
        self.assertFalse(args.skip_auth)
        self.assertFalse(args.skip_skills)
        self.assertFalse(args.dev)
        self.assertFalse(args.global_install)

    def test_repeated_agent_flags_accumulate(self):
        """--agent is repeatable and collects into a list in order."""
        args = _parse_setup_args(["setup", "--agent", "claude-code", "--agent", "cursor"])

        self.assertEqual(args.agents, ["claude-code", "cursor"])

    def test_global_long_and_short_flags_both_set_global_install(self):
        """--global and -g are the same switch."""
        self.assertTrue(_parse_setup_args(["setup", "--global"]).global_install)
        self.assertTrue(_parse_setup_args(["setup", "-g"]).global_install)

    def test_region_choice_is_validated_against_known_regions(self):
        """A known region parses; an unknown one is rejected by the parser."""
        self.assertEqual(_parse_setup_args(["setup", "--region", "us-1"]).region, "us-1")

        with self.assertRaises(SystemExit):
            _parse_setup_args(["setup", "--region", "mars-1"])

    @patch("poly.cli_commands.setup.install_skills", return_value=True)
    @patch("poly.cli_commands.setup.node_gate_reason", return_value=None)
    def test_parsed_flags_reach_the_skills_installer(self, _mock_gate, mock_install):
        """'poly setup --dev -g --agent claude-code' installs dev skills globally."""
        base_path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base_path, True)
        Path(base_path, "project.yaml").write_text("projectId: proj-1\n", encoding="utf-8")
        args = _parse_setup_args(
            ["setup", "--base-path", base_path, "--skip-auth", "--dev", "-g", "--agent", "cursor"]
        )

        with patch.dict(os.environ, {"SHELL": "/bin/unrecognised-shell"}):
            SetupCommand.run(args)

        mock_install.assert_called_once_with(
            source="./skills", global_install=True, agents=["cursor"]
        )


class SelectRegionTest(unittest.TestCase):
    """Tests for the shared interactive region picker."""

    @patch("questionary.select")
    def test_offers_the_studio_and_enterprise_regions_with_studio_default(self, mock_select):
        """The picker lists studio plus the enterprise regions and defaults to studio."""
        mock_select.return_value.ask.return_value = "uk-1"

        selected = _select_region()

        self.assertEqual(selected, "uk-1")
        choices = mock_select.call_args.kwargs["choices"]
        self.assertEqual([choice.value for choice in choices], ["studio", "us-1", "uk-1", "euw-1"])
        self.assertEqual(mock_select.call_args.kwargs["default"], "studio")


class AuthenticateAndSaveKeyTest(unittest.TestCase):
    """Tests for auth._authenticate_and_save_key, including the activation poll."""

    def setUp(self):
        env_patcher = patch.dict(os.environ, {})
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

        self.api = patch("poly.cli_commands.auth.AgentStudioInterface").start().return_value
        # The PAT list carries no secrets, only each key's first and last four characters.
        self.api.get_pats.return_value = [_listed_pat("pat-1", "savd", "1234")]
        self.api.create_pat.return_value = "new-pat"
        self.api.get_accounts.return_value = {"acc-1": "Account"}
        self.mock_load = patch(
            "poly.cli_commands.auth.load_api_key_from_credential_file", return_value=None
        ).start()
        self.mock_save = patch("poly.cli_commands.auth.save_api_key_credential_file").start()
        patch("time.sleep").start()
        self.addCleanup(patch.stopall)

    def test_saved_key_that_is_still_one_of_the_users_pats_is_kept(self):
        """A saved key that matches one of the user's PATs is kept, with nothing created."""
        self.mock_load.return_value = "savd-secret-1234"

        _authenticate_and_save_key("jwt-token", region="us-1")

        self.mock_load.assert_called_once_with("us-1")
        self.api.create_pat.assert_not_called()
        self.mock_save.assert_not_called()
        self.assertEqual(os.environ["POLY_ADK_KEY"], "savd-secret-1234")

    def test_existing_pats_without_a_saved_key_get_a_new_one_created(self):
        """Existing PATs can't be read back, so a user with PATs but no saved key gets a new one."""
        _authenticate_and_save_key("jwt-token", region="us-1")

        self.api.create_pat.assert_called_once_with(
            region="us-1", jwt_token="jwt-token", name="adk-key"
        )
        self.mock_save.assert_called_once_with("new-pat", region="us-1")

    def test_saved_key_that_is_not_the_users_is_replaced(self):
        """A saved key that isn't one of the signed-in user's PATs is replaced by a new one."""
        self.mock_load.return_value = "othr-secret-9999"

        _authenticate_and_save_key("jwt-token", region="us-1")

        self.api.create_pat.assert_called_once()
        self.mock_save.assert_called_once_with("new-pat", region="us-1")

    def test_account_without_a_key_gets_a_new_one_created(self):
        """With no PATs, a fresh adk-key is created and saved."""
        self.api.get_pats.return_value = []

        _authenticate_and_save_key("jwt-token", region="us-1")

        self.api.create_pat.assert_called_once_with(
            region="us-1", jwt_token="jwt-token", name="adk-key"
        )
        self.mock_save.assert_called_once_with("new-pat", region="us-1")

    @patch("poly.output.console.error")
    def test_at_the_pat_limit_exits_without_creating(self, mock_error):
        """With two PATs already, nothing is created and the user is told to delete one."""
        self.api.get_pats.return_value = [
            _listed_pat("pat-1", "aaaa", "1111"),
            _listed_pat("pat-2", "bbbb", "2222"),
        ]

        with self.assertRaises(SystemExit) as ctx:
            _authenticate_and_save_key("jwt-token", region="us-1")

        self.assertEqual(ctx.exception.code, 1)
        self.api.create_pat.assert_not_called()
        self.mock_save.assert_not_called()
        self.assertIn("Personal Access Token tab", mock_error.call_args[0][0])

    def test_at_the_pat_limit_a_saved_key_that_is_one_of_them_is_kept(self):
        """The limit only matters when a new PAT is needed."""
        self.api.get_pats.return_value = [
            _listed_pat("pat-1", "savd", "1234"),
            _listed_pat("pat-2", "bbbb", "2222"),
        ]
        self.mock_load.return_value = "savd-secret-1234"

        _authenticate_and_save_key("jwt-token", region="us-1")

        self.api.create_pat.assert_not_called()
        self.assertEqual(os.environ["POLY_ADK_KEY"], "savd-secret-1234")

    def test_polls_until_the_new_key_activates(self):
        """A key that is not active yet is retried until the platform accepts it."""
        self.api.get_accounts.side_effect = [
            Exception("401 unauthorized"),
            Exception("401 unauthorized"),
            {"acc-1": "Account"},
        ]

        _authenticate_and_save_key("jwt-token", region="us-1")

        self.assertEqual(self.api.get_accounts.call_count, 3)

    @patch("poly.output.console.warning")
    def test_key_that_never_activates_warns_but_does_not_exit(self, mock_warning):
        """A timed-out activation poll leaves the saved key in place and only warns."""
        self.api.get_accounts.side_effect = Exception("401 unauthorized")

        _authenticate_and_save_key("jwt-token", region="us-1")

        self.mock_save.assert_called_once_with("new-pat", region="us-1")
        self.assertIn("not active yet", mock_warning.call_args[0][0])


class LoginSignupEventTest(unittest.TestCase):
    """Tests for the identity and cli_signup sent by poly login and poly setup sign-in."""

    def setUp(self):
        self.api = patch("poly.cli_commands.auth.AgentStudioInterface").start().return_value
        self.api.get_pats.return_value = []
        self.api.create_pat.return_value = "pat-new-0001"
        self.api.get_accounts.return_value = {"acc-1": "Account"}
        self.api.authorise.return_value = {"user": {"email": "ada@example.com"}}
        self.saved_key = patch(
            "poly.cli_commands.auth.load_api_key_from_credential_file", return_value=None
        ).start()
        patch("poly.cli_commands.auth.save_api_key_credential_file").start()
        patch.dict(os.environ, {}).start()
        patch("time.sleep").start()
        self.capture = patch("poly.handlers.posthog.capture_event", return_value=True).start()
        self.addCleanup(patch.stopall)

    def _signups(self) -> list:
        return [
            (call.args[2], call.args[3], call.kwargs.get("groups"))
            for call in self.capture.call_args_list
            if call.args[1] == "cli_signup"
        ]

    def test_new_studio_account_sends_cli_signup_for_login(self):
        """'poly login' creating a studio account counts as a login sign-up."""
        self.api.authorise.return_value = {
            "user": {"email": "ada@example.com", "is_first_login": True}
        }

        _authenticate_and_save_key("jwt", region="studio", source="login", ref="docs")

        [(properties, distinct_id, groups)] = self._signups()
        self.assertEqual(distinct_id, "ada@example.com")
        self.assertEqual(groups["company"], "acc-1")
        self.assertEqual(properties["source"], "login")
        self.assertEqual(properties["ref"], "docs")

    def test_setup_sign_in_counts_as_setup(self):
        """The same sign-in from poly setup carries source setup."""
        self.api.authorise.return_value = {
            "user": {"email": "ada@example.com", "is_first_login": True}
        }

        _authenticate_and_save_key("jwt", region="studio", source="setup")

        [(properties, _, _)] = self._signups()
        self.assertEqual(properties["source"], "setup")

    def test_returning_user_saves_identity_without_a_signup(self):
        """A returning login sends no sign-up but is attributed from now on."""
        from poly.handlers.posthog import get_user_identity

        _authenticate_and_save_key("jwt", region="studio")

        self.assertEqual(self._signups(), [])
        self.assertEqual(get_user_identity(), "ada@example.com")

    def test_reused_saved_key_still_saves_identity(self):
        """Keeping the saved key still ties later events to the person and account."""
        from poly.handlers.posthog import get_user_identity

        self.saved_key.return_value = "pat-saved-abcd"
        self.api.get_pats.return_value = [{"key_prefix": "pat-", "key_suffix": "abcd"}]

        _authenticate_and_save_key("jwt", region="studio")

        self.api.create_pat.assert_not_called()
        self.assertEqual(self._signups(), [])
        self.assertEqual(get_user_identity(), "ada@example.com")

    def test_several_accounts_leave_the_group_out(self):
        """With more than one account there is no single account group."""
        self.api.get_accounts.return_value = {"acc-1": "One", "acc-2": "Two"}
        self.api.authorise.return_value = {
            "user": {"email": "ada@example.com", "is_first_login": True}
        }

        _authenticate_and_save_key("jwt", region="studio")

        [(_, _, groups)] = self._signups()
        self.assertNotIn("company", groups)


class LoginCommandRegionTest(unittest.TestCase):
    """Tests for how ``poly login`` resolves its region."""

    def setUp(self):
        self.mock_signin = patch("poly.cli_commands.auth._signin").start()
        self.mock_signin.return_value = "jwt-token"
        self.mock_save_key = patch("poly.cli_commands.auth._authenticate_and_save_key").start()
        self.mock_select_region = patch("poly.cli_commands.auth._select_region").start()
        self.mock_select_region.return_value = "studio"
        patch("questionary.press_any_key_to_continue").start()
        self.addCleanup(patch.stopall)

    def test_explicit_region_skips_the_picker(self):
        """'poly login --region us-1' logs straight in to that region."""
        LoginCommand.login(region="us-1")

        self.mock_select_region.assert_not_called()
        self.mock_signin.assert_called_once_with("us-1")
        self.mock_save_key.assert_called_once_with("jwt-token", region="us-1", source="login", ref=None)

    def test_run_forwards_the_parsed_region(self):
        """'poly login --region euw-1' reaches the login handler intact."""
        cli = AgentStudioCLI()
        cli.register_commands()
        args = cli._create_parser().parse_args(["login", "--region", "euw-1"])

        LoginCommand.run(args)

        self.mock_signin.assert_called_once_with("euw-1")

    def test_missing_region_uses_the_shared_picker(self):
        """'poly login' asks for a region using the same picker as setup and start."""
        self.mock_select_region.return_value = "uk-1"

        LoginCommand.login()

        self.mock_select_region.assert_called_once()
        self.mock_signin.assert_called_once_with("uk-1")
        self.mock_save_key.assert_called_once_with("jwt-token", region="uk-1", source="login", ref=None)


if __name__ == "__main__":
    unittest.main()
