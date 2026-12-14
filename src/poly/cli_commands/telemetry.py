"""``poly telemetry``: show or change whether the CLI sends usage data.

Copyright PolyAI Limited
"""

from argparse import ArgumentParser, Namespace, _SubParsersAction

from poly.cli_commands.base import OTHER_GROUP, BaseCommand, Parents
from poly.cli_commands.shared import fail


class TelemetryCommand(BaseCommand):
    """Show, enable or disable CLI usage data on this machine."""

    command = "telemetry"

    group = OTHER_GROUP

    @classmethod
    def add_arguments(cls, subparsers: _SubParsersAction[ArgumentParser], parents: Parents) -> None:
        """Register ``telemetry status|enable|disable``."""
        parser = subparsers.add_parser(
            "telemetry",
            help="Show or change whether the CLI sends usage data",
            description=(
                "Show or change whether the CLI sends usage data: each command's name, "
                "duration and outcome, with your OS and versions. Never arguments, "
                "paths, keys or project data."
            ),
        )
        actions = parser.add_subparsers(dest="telemetry_subcommand", required=True)
        for name, help_text in (
            ("status", "Show whether usage data is on"),
            ("enable", "Turn usage data on for this machine"),
            ("disable", "Turn usage data off for this machine"),
        ):
            actions.add_parser(name, help=help_text, parents=[parents.json])

    @classmethod
    def run(cls, args: Namespace) -> None:
        """Dispatch to the subcommand."""
        if args.telemetry_subcommand == "status":
            cls.status(args.json)
        else:
            cls.set_enabled(args.telemetry_subcommand == "enable", args.json)

    @classmethod
    def status(cls, output_json: bool) -> None:
        """Print whether usage data is on, and why if it is off."""
        from poly.handlers.usage_data import disabled_by_env, telemetry_disabled

        env = disabled_by_env()
        enabled = not telemetry_disabled()
        reason = None
        if env:
            reason = f"{env} is set"
        elif not enabled:
            reason = "turned off with poly telemetry disable"
        if output_json:
            from poly.output.json_output import json_print

            json_print({"success": True, "telemetry": {"enabled": enabled, "reason": reason}})
            return
        from poly.output.console import info

        info(f"Usage data is {'on' if enabled else 'off'}" + (f" ({reason})." if reason else "."))

    @classmethod
    def set_enabled(cls, enabled: bool, output_json: bool) -> None:
        """Save the setting, then report the resulting status."""
        from poly.handlers.usage_data import disabled_by_env, set_telemetry_enabled

        if not set_telemetry_enabled(enabled):
            fail("Could not save the setting to ~/.poly/telemetry.json.", output_json)
        env = disabled_by_env()
        if enabled and env and not output_json:
            from poly.output.console import warning

            warning(f"{env} is set, so usage data stays off until it is unset.")
        cls.status(output_json)
