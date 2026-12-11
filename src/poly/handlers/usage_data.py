"""CLI usage data: the on/off setting, the install id, and the background send.

Each command builds one ``cli_command_completed`` event when it ends and hands it
to ``telemetry_sender``, run as a detached process, so the command never waits on
the network. ``posthog.py`` stays the PostHog client.

Copyright PolyAI Limited
"""

import json
import logging
import os
import platform
import re
import subprocess
import sys
import uuid

from poly.constants import POLY_HOME_DIR
from poly.handlers.posthog import TELEMETRY_OPT_OUT_ENV_VARS, region_to_posthog_cluster
from poly.utils.install_method import detect_install_method
from poly.utils.request_context import current_command

logger = logging.getLogger(__name__)

# Whether usage data is on, whether the first-run notice has been shown, and the
# install id.
TELEMETRY_FILE_PATH = os.path.join(POLY_HOME_DIR, "telemetry.json")
_INSTALL_ID_PREFIX = "anon:"

# Environment variables a coding agent sets in the processes it spawns.
AGENT_ENV_MARKERS = {
    "CLAUDECODE": "claude-code",
    "CURSOR_AGENT": "cursor",
    "CODEX_SANDBOX": "codex",
}

FIRST_RUN_NOTICE = (
    "The poly CLI sends anonymous usage data (command name, duration, outcome, "
    "OS and versions) to help improve the ADK. "
    "Run `poly telemetry disable` or set POLY_NO_TELEMETRY=1 to turn it off."
)


def _read_settings() -> dict:
    """The saved usage-data settings, or an empty dict if there are none."""
    try:
        with open(TELEMETRY_FILE_PATH, "r", encoding="utf-8") as f:
            settings = json.load(f)
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def _write_settings(**changes: object) -> bool:
    """Save changes to the usage-data settings. False if they cannot be stored."""
    settings = {**_read_settings(), **changes}
    try:
        os.makedirs(os.path.dirname(TELEMETRY_FILE_PATH), exist_ok=True)
        with open(TELEMETRY_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=4)
    except OSError:
        return False
    return True


def disabled_by_env() -> str | None:
    """The opt-out environment variable that is set, if any."""
    return next((name for name in TELEMETRY_OPT_OUT_ENV_VARS if os.environ.get(name)), None)


def telemetry_disabled() -> bool:
    """Whether usage data is off: an opt-out variable, or ``poly telemetry disable``.

    Feature flags are unaffected: they read configuration, they do not report usage.
    """
    return disabled_by_env() is not None or _read_settings().get("enabled") is False


def set_telemetry_enabled(enabled: bool) -> bool:
    """Turn usage data on or off for this machine. False if it cannot be saved."""
    return _write_settings(enabled=enabled)


def in_ci() -> bool:
    """Whether this runs in CI (the ``CI`` variable most CI systems set)."""
    return os.environ.get("CI", "").lower() not in ("", "0", "false")


def first_run_notice_due() -> bool:
    """Whether to print ``FIRST_RUN_NOTICE`` now; once true, it is marked shown.

    Never in CI, where no one reads it and nothing is stored between runs, nor when
    usage data is off.
    """
    if in_ci() or telemetry_disabled() or _read_settings().get("notice_shown"):
        return False
    return _write_settings(notice_shown=True)


def invoking_agent() -> str:
    """Name the coding agent that spawned this process, or ``"none"``."""
    return next((a for var, a in AGENT_ENV_MARKERS.items() if os.environ.get(var)), "none")


def base_properties() -> dict:
    """Diagnostic properties sent on every CLI event."""
    from poly.version import __version__

    try:
        install_method = detect_install_method()
    except Exception:
        install_method = "unknown"
    return {
        "os": platform.system().lower(),
        "python_version": platform.python_version(),
        "adk_version": __version__,
        "install_method": install_method,
        "invoking_agent": invoking_agent(),
        "interactive": sys.stdin.isatty(),
        "ci": in_ci(),
    }


_run_id = f"{_INSTALL_ID_PREFIX}{uuid.uuid4()}"


def install_id() -> str:
    """The random id CLI events are sent under: one per machine, made on first use.

    In CI, or if it cannot be stored, a fresh id for this run only, so CI jobs
    don't each count as a new install.
    """
    if not in_ci():
        stored = _read_settings().get("install_id")
        if isinstance(stored, str) and stored.startswith(_INSTALL_ID_PREFIX):
            return stored
        if _write_settings(install_id=_run_id):
            return _run_id
    return _run_id


# Where a sign-up came from (the copied prompt, a docs page). Analytics only, so
# anything that does not look like a short tag is dropped rather than rejected.
SIGNUP_REF_ENV_VAR = "POLY_SIGNUP_REF"
_REF_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,64}")
_signup_ref: str | None = None


def set_signup_ref(ref: str | None) -> None:
    """Keep the running command's ``--ref`` (or ``POLY_SIGNUP_REF``), if it is a valid tag."""
    global _signup_ref
    value = ref if ref is not None else os.environ.get(SIGNUP_REF_ENV_VAR)
    _signup_ref = value if value and _REF_PATTERN.fullmatch(value) else None


def report_signin(region: str, auth_response: dict | None) -> None:
    """Queue one ``cli_signin`` for a CLI sign-in. Never raises.

    ``source`` is the running command (``login``, ``setup`` or ``apikey``).
    ``new_account`` is true only on studio: on enterprise regions ``is_first_login``
    is also true for a user invited into an existing account. No email or name is
    sent.
    """
    try:
        user = (auth_response or {}).get("user") or {}
        track(
            region,
            "cli_signin",
            source=current_command(),
            ref=_signup_ref,
            auth_provider=user.get("auth_provider"),
            new_account=region == "studio" and bool(user.get("is_first_login")),
        )
    except Exception as exc:
        logger.debug("Could not report the sign-in", exc_info=exc)


# CLI events wait here until the command ends, then go in one background send.
_pending: list[dict] = []

# How the sender is started. Tests replace it so no process is ever spawned.
_popen = subprocess.Popen


def track(
    region: str | None, event: str, *, distinct_id: str | None = None, **properties: object
) -> bool:
    """Queue a CLI event with the base properties, for ``send_in_background``.

    Args:
        region: The region whose PostHog project the event lands in.
        event: The event name.
        distinct_id: Who the event is sent under. Defaults to the install id.
        **properties: Event properties; ``None`` values are left out.

    Returns:
        False if usage data is off or the event could not be built.
    """
    if telemetry_disabled():
        return False
    try:
        payload = {**base_properties(), **{k: v for k, v in properties.items() if v is not None}}
        if in_ci():
            # No person profile per CI run.
            payload["$process_person_profile"] = False
        groups = {"cluster": region_to_posthog_cluster.get(region, region)} if region else {}
        _pending.append(
            {
                "region": region,
                "event": event,
                "distinct_id": distinct_id or install_id(),
                "properties": payload,
                "groups": groups,
            }
        )
    except Exception as exc:
        logger.debug(f"Could not build PostHog event={event}", exc_info=exc)
        return False
    return True


def send_in_background() -> None:
    """Hand the queued events to a detached process and return at once.

    The command never waits on the network: offline or slow, it exits as fast as
    with usage data off. Never raises.
    """
    events = list(_pending)
    _pending.clear()
    if not events or telemetry_disabled():
        return
    try:
        _spawn_sender(json.dumps(events))
    except Exception as exc:
        logger.debug("Could not start the usage-data sender", exc_info=exc)


def _spawn_sender(payload: str) -> None:
    """Start ``poly.handlers.telemetry_sender`` detached, with the events on stdin."""
    detach: dict = (
        {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    process = _popen(
        [sys.executable, "-m", "poly.handlers.telemetry_sender"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **detach,
    )
    assert process.stdin is not None
    process.stdin.write(payload.encode())
    process.stdin.close()
