"""How the ADK was installed, from the running interpreter.

Copyright PolyAI Limited
"""

import json
import re
import shutil
import sys

from poly.constants import PACKAGE_NAME


def is_editable_install() -> bool:
    """Check whether polyai-adk is installed in editable/dev mode (e.g. ``pip install -e .``).

    Returns:
        True if installed editable, per the PEP 610 ``direct_url.json`` marker.
    """
    from importlib.metadata import distribution

    # Deliberately broad: unreadable or malformed metadata should make this fall
    # back to "not editable" rather than crash the whole command. The guard is a
    # safety check, so failing it must not be worse than not having it.
    try:
        direct_url_text = distribution(PACKAGE_NAME).read_text("direct_url.json")
        if not direct_url_text:
            return False
        direct_url = json.loads(direct_url_text)
    except Exception:
        return False
    return bool(direct_url.get("dir_info", {}).get("editable", False))


def tool_install_method() -> str | None:
    """Detect a standalone tool install (``uv tool`` / ``pipx``) from ``sys.prefix``.

    Deliberately cheap — string comparisons only, no metadata lookups or PATH
    scans — because the startup update check calls this on every command.

    Returns:
        "uv-tool" or "pipx" if the CLI is installed as a standalone tool, else
        None. None covers project installs, where the version is the project's
        business rather than something the user should be nagged about.
    """
    prefix = sys.prefix.replace("\\", "/")
    if "/uv/tools/" in prefix:
        return "uv-tool"
    if "/pipx/venvs/" in prefix:
        return "pipx"
    return None


def detect_install_method() -> str:
    """Detect how the Poly CLI was installed, based on the active interpreter's prefix.

    Returns:
        One of "editable", "ephemeral", "uv-tool", "pipx", "uv-pip", or "pip".
    """
    if is_editable_install():
        return "editable"
    prefix = sys.prefix.replace("\\", "/")
    # uv's throwaway environments (uvx, uv run --with) live in versioned cache
    # directories, e.g. ~/.cache/uv/archive-v0/<hash>. The version suffixes are
    # bumped by uv over time, so match the shape rather than exact names.
    if re.search(r"/(archive|builds|environments)-v\d+/", prefix):
        return "ephemeral"
    tool_method = tool_install_method()
    if tool_method:
        return tool_method
    if shutil.which("uv"):
        return "uv-pip"
    return "pip"
