"""Tests for the X-Poly-Command header: which poly command a platform request comes from.

Copyright PolyAI Limited
"""

import os
import unittest
from argparse import Namespace, _SubParsersAction
from unittest.mock import MagicMock, patch

from poly.cli import AgentStudioCLI
from poly.handlers.platform_api import PlatformAPIHandler
from poly.handlers.sdk import SourcererSDK
from poly.tests.testing_utils import make_mock_response
from poly.utils.request_context import (
    COMMAND_HEADER,
    COMMAND_PATTERN,
    clear_current_command,
    current_command,
    set_current_command,
    source_headers,
    user_agent,
)

UA = user_agent()


def _subparsers(parser) -> dict:
    """The subcommand parsers directly under a parser, by name."""
    actions = [a for a in parser._actions if isinstance(a, _SubParsersAction)]
    return actions[0].choices if actions else {}


class SourceHeadersTest(unittest.TestCase):
    """Tests for the header set every platform request starts from."""

    def setUp(self):
        self.addCleanup(clear_current_command)

    def test_no_command_header_outside_the_cli(self):
        """Used as a library, requests carry the source only."""
        self.assertEqual(source_headers(), {"User-Agent": UA, "X-Poly-Source": "adk"})
        self.assertEqual(source_headers("apikey"), {"User-Agent": UA, "X-Poly-Source": "apikey"})

    def test_command_and_subcommand(self):
        """A running command is named, with its subcommand where there is one."""
        set_current_command("pull")
        self.assertEqual(source_headers()[COMMAND_HEADER], "pull")

        set_current_command("branch", "list")
        self.assertEqual(source_headers("apikey")[COMMAND_HEADER], "branch list")

    def test_values_outside_the_pattern_are_never_sent(self):
        """A subcommand that breaks the pattern falls back to the command; a bad command sends nothing."""
        set_current_command("branch", "List2")
        self.assertEqual(current_command(), "branch")

        set_current_command("Bad", None)
        self.assertIsNone(current_command())
        self.assertNotIn(COMMAND_HEADER, source_headers())

        set_current_command("x" * 41)
        self.assertIsNone(current_command())

    def test_opt_out_drops_the_command_header_only(self):
        """POLY_NO_TELEMETRY or DO_NOT_TRACK stops X-Poly-Command; X-Poly-Source stays."""
        set_current_command("pull")
        for name in ("POLY_NO_TELEMETRY", "DO_NOT_TRACK"):
            with self.subTest(name), patch.dict(os.environ, {name: "1"}):
                self.assertEqual(source_headers(), {"User-Agent": UA, "X-Poly-Source": "adk"})
                self.assertEqual(source_headers("apikey"), {"User-Agent": UA, "X-Poly-Source": "apikey"})
        self.assertEqual(source_headers()[COMMAND_HEADER], "pull")

    def test_user_agent_names_the_adk_and_its_version(self):
        """The User-Agent is polyai-adk/<version>, from the version usage events carry."""
        user_agent.cache_clear()
        self.addCleanup(user_agent.cache_clear)
        with patch("poly.cli_commands.shared.get_package_version", return_value="9.9.9"):
            self.assertEqual(user_agent(), "polyai-adk/9.9.9")
            self.assertEqual(source_headers()["User-Agent"], "polyai-adk/9.9.9")

    def test_clear(self):
        """After a command, requests carry no command name."""
        set_current_command("pull")
        clear_current_command()
        self.assertNotIn(COMMAND_HEADER, source_headers())

    def test_every_real_command_fits_the_pattern(self):
        """Every registered command and subcommand is sent in full, never cut back or dropped."""
        cli = AgentStudioCLI()
        cli.register_commands()
        commands = _subparsers(cli._create_parser())
        self.assertIn("pull", commands)

        for name, parser in commands.items():
            set_current_command(name)
            self.assertEqual(current_command(), name)
            self.assertRegex(name, COMMAND_PATTERN)
            for sub in _subparsers(parser):
                set_current_command(name, sub)
                self.assertEqual(current_command(), f"{name} {sub}")


class CommandHeaderOnRequestsTest(unittest.TestCase):
    """Tests that a command's platform requests carry its name, and nothing else's do."""

    def setUp(self):
        patch("poly.handlers.posthog.track", return_value=True).start()
        patch("poly.handlers.platform_api.retrieve_api_key", return_value="secret-key").start()
        self.request = patch("requests.request").start()
        self.request.return_value = make_mock_response(200, json_body={"ok": True})
        self.addCleanup(patch.stopall)
        self.addCleanup(clear_current_command)

    def _run(self, run, **args) -> None:
        """Run a fake command through the CLI wrapper."""
        from poly.cli import _run_and_report

        command = MagicMock()
        command.run.side_effect = run
        _run_and_report(command, Namespace(command="pull", **args))

    def _sent_headers(self) -> dict:
        return self.request.call_args.kwargs["headers"]

    def test_api_key_request_names_the_command(self):
        """A command's API key request carries X-Poly-Command next to X-Poly-Source."""
        self._run(lambda _args: PlatformAPIHandler.make_request("studio", "/adk/v1/accounts"))

        headers = self._sent_headers()
        self.assertEqual(headers["X-Poly-Source"], "adk")
        self.assertEqual(headers[COMMAND_HEADER], "pull")

    def test_jwt_request_names_the_command_and_subcommand(self):
        """A Bearer request keeps its own source and carries the command."""
        self._run(
            lambda _args: PlatformAPIHandler.get_accounts_internal(
                "studio", "jwt-token", source="apikey"
            ),
            branch_subcommand="list",
        )

        headers = self._sent_headers()
        self.assertEqual(headers["X-Poly-Source"], "apikey")
        self.assertEqual(headers[COMMAND_HEADER], "pull list")

    def test_sdk_session_names_the_command(self):
        """The ADK API session carries the command too."""
        sessions = []

        def run(_args):
            with patch("poly.handlers.sdk.retrieve_api_key", return_value="secret-key"):
                sessions.append(SourcererSDK(region="studio").session)

        self._run(run)

        self.assertEqual(sessions[0].headers[COMMAND_HEADER], "pull")
        self.assertEqual(sessions[0].headers["X-Poly-Source"], "adk")

    def test_no_header_after_the_command_or_without_one(self):
        """Requests made outside a command, or after it ends, carry no command."""
        self._run(lambda _args: None)
        PlatformAPIHandler.make_request("studio", "/adk/v1/accounts")

        self.assertNotIn(COMMAND_HEADER, self._sent_headers())

    def test_opt_out_request_has_no_command_header(self):
        """With either opt-out set, a command's request carries the source only."""
        for name in ("POLY_NO_TELEMETRY", "DO_NOT_TRACK"):
            with self.subTest(name), patch.dict(os.environ, {name: "1"}):
                self._run(lambda _args: PlatformAPIHandler.make_request("studio", "/adk/v1/x"))

                headers = self._sent_headers()
                self.assertEqual(headers["X-Poly-Source"], "adk")
                self.assertNotIn(COMMAND_HEADER, headers)

    def test_platform_api_requests_send_the_adk_user_agent(self):
        """API key and JWT requests send polyai-adk/<version>, also under opt-out."""
        for env in ({}, {"POLY_NO_TELEMETRY": "1"}, {"DO_NOT_TRACK": "1"}):
            with self.subTest(env=env), patch.dict(os.environ, env):
                PlatformAPIHandler.make_request("studio", "/adk/v1/accounts")
                self.assertEqual(self._sent_headers()["User-Agent"], UA)

                PlatformAPIHandler.get_accounts_internal("studio", "jwt-token")
                self.assertEqual(self._sent_headers()["User-Agent"], UA)
        self.assertTrue(UA.startswith("polyai-adk/"))

    def test_sdk_requests_send_the_adk_user_agent(self):
        """The ADK API session sends polyai-adk/<version>, also under opt-out."""
        for env in ({}, {"POLY_NO_TELEMETRY": "1"}, {"DO_NOT_TRACK": "1"}):
            with (
                self.subTest(env=env),
                patch.dict(os.environ, env),
                patch("poly.handlers.sdk.retrieve_api_key", return_value="secret-key"),
            ):
                session = SourcererSDK(region="studio").session
                self.assertEqual(session.headers["User-Agent"], UA)

    def test_cleared_when_the_command_fails(self):
        """A failing command doesn't leave its name on later requests."""
        with self.assertRaises(ValueError):
            self._run(ValueError("bad"))

        self.assertIsNone(current_command())


if __name__ == "__main__":
    unittest.main()
