"""Headers that tell the platform where a request came from.

Every platform API request carries ``X-Poly-Source`` and ``User-Agent:
polyai-adk/<version>``. While a ``poly`` command runs, it also carries
``X-Poly-Command`` with that command's name. Like the ``User-Agent``, these are
request metadata: they name the client and command, never arguments or data.

Copyright PolyAI Limited
"""

from collections.abc import Iterator
from contextlib import contextmanager

from poly.version import __version__

# A module global rather than a context variable: some commands send requests from
# worker threads, and those must carry the header too.
_current_command: str | None = None


@contextmanager
def running_command(command: str, subcommand: str | None = None) -> Iterator[None]:
    """Name ``command`` (and ``subcommand``) in ``X-Poly-Command`` while the block runs."""
    global _current_command
    _current_command = f"{command} {subcommand}" if subcommand else command
    try:
        yield
    finally:
        _current_command = None


def current_command() -> str | None:
    """The running ``poly`` command, or None outside the CLI."""
    return _current_command


def source_headers(source: str = "adk") -> dict[str, str]:
    """The ``User-Agent`` and ``X-Poly-Source`` headers, plus ``X-Poly-Command`` while a command runs."""
    headers = {"User-Agent": f"polyai-adk/{__version__}", "X-Poly-Source": source}
    if _current_command:
        headers["X-Poly-Command"] = _current_command
    return headers
