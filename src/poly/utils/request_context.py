"""Headers that tell the platform where a request came from.

Every platform API request carries ``X-Poly-Source``. When the request comes from a
``poly`` command, it also carries ``X-Poly-Command`` with that command's name, so
platform usage can be broken down by command. Used as a library, outside the CLI,
no command is set and the header is left out. ``POLY_NO_TELEMETRY`` or
``DO_NOT_TRACK`` also leaves it out; ``X-Poly-Source`` is always sent.

Every request also sends ``User-Agent: polyai-adk/<version>`` in place of the
``python-requests`` default, so the platform can tell ADK calls from other Python
clients. It is a standard client identifier with no usage detail, so it is sent
whatever the opt-out.

Copyright PolyAI Limited
"""

import re
from functools import cache

from poly.handlers.posthog import telemetry_disabled

SOURCE_HEADER = "X-Poly-Source"
COMMAND_HEADER = "X-Poly-Command"
USER_AGENT_HEADER = "User-Agent"
USER_AGENT_PRODUCT = "polyai-adk"

# The shape the platform accepts; anything else would be dropped there, so it is
# never sent.
COMMAND_PATTERN = re.compile(r"^[a-z][a-z_ -]{0,39}$")

# A module global rather than a context variable: some commands send requests from
# worker threads, and those must carry the header too.
_current_command: str | None = None


def set_current_command(command: str | None, subcommand: str | None = None) -> None:
    """Record the running ``poly`` command, for the ``X-Poly-Command`` header.

    The value is the command, plus the subcommand where there is one
    (``"deployments list"``). If the pair doesn't fit the accepted shape, the
    command alone is used, and if that doesn't fit either, no header is sent.
    """
    global _current_command
    _current_command = None
    for value in (f"{command} {subcommand}" if subcommand else None, command):
        if value and COMMAND_PATTERN.match(value):
            _current_command = value
            return


def clear_current_command() -> None:
    """Forget the running command, so later requests carry no ``X-Poly-Command``."""
    global _current_command
    _current_command = None


def current_command() -> str | None:
    """The running ``poly`` command, or None outside the CLI."""
    return _current_command


@cache
def user_agent() -> str:
    """``polyai-adk/<version>``, the same version the usage events carry."""
    # Imported here: shared imports the handlers, which import this module.
    from poly.cli_commands.shared import get_package_version

    return f"{USER_AGENT_PRODUCT}/{get_package_version()}"


def source_headers(source: str = "adk") -> dict[str, str]:
    """The ``User-Agent`` and ``X-Poly-Source`` headers, plus ``X-Poly-Command`` while a command runs.

    The command header follows the telemetry opt-out; the other two don't.
    """
    headers = {USER_AGENT_HEADER: user_agent(), SOURCE_HEADER: source}
    if _current_command and not telemetry_disabled():
        headers[COMMAND_HEADER] = _current_command
    return headers
