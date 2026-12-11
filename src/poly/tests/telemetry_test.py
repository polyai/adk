"""Tests for ``poly telemetry status|enable|disable``.

Copyright PolyAI Limited
"""

import json
import os
import unittest
from argparse import Namespace
from unittest.mock import patch

from poly.cli_commands.telemetry import TelemetryCommand
from poly.handlers import usage_data
from poly.handlers.posthog import TELEMETRY_OPT_OUT_ENV_VARS


def _settings() -> dict:
    with open(usage_data.TELEMETRY_FILE_PATH, encoding="utf-8") as f:
        return json.load(f)


class TelemetryCommandTest(unittest.TestCase):
    """Tests for poly telemetry status|enable|disable."""

    def _json(self, subcommand: str, env: dict | None = None) -> dict:
        with (
            patch.dict(os.environ, env or {}),
            patch("poly.output.json_output.json_print") as out,
        ):
            TelemetryCommand.run(Namespace(telemetry_subcommand=subcommand, json=True))
        return out.call_args.args[0]["telemetry"]

    def test_status_enable_disable(self):
        clear = {name: "" for name in TELEMETRY_OPT_OUT_ENV_VARS}
        self.assertEqual(self._json("status", clear), {"enabled": True, "reason": None})
        self.assertFalse(self._json("disable", clear)["enabled"])
        self.assertFalse(_settings()["enabled"])
        self.assertTrue(self._json("enable", clear)["enabled"])

    def test_env_opt_out_wins(self):
        status = self._json("enable", {"POLY_NO_TELEMETRY": "1"})
        self.assertEqual(status, {"enabled": False, "reason": "POLY_NO_TELEMETRY is set"})


if __name__ == "__main__":
    unittest.main()
