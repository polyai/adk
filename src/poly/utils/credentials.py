"""API key credential storage and retrieval.

Copyright PolyAI Limited
"""

import json
import logging
import os
from typing import Optional

from poly.constants import POLY_HOME_DIR, region_display_name

logger = logging.getLogger(__name__)

_API_KEY_ENV_VAR = "POLY_ADK_KEY"

_REGION_TO_KEY_SUFFIX: dict[str, str] = {
    "us-1": "US",
    "euw-1": "EUW",
    "uk-1": "UK",
    "studio": "STUDIO",
    "staging": "STAGING",
    "dev": "DEV",
}

CREDENTIALS_FILE_PATH = os.path.join(POLY_HOME_DIR, "credentials.json")


def save_api_key_credential_file(api_key: str, region: str) -> None:
    """Save the API key to a credential file in the user's home directory."""
    credentials = {}
    if os.path.isfile(CREDENTIALS_FILE_PATH):
        with open(CREDENTIALS_FILE_PATH, "r", encoding="utf-8") as f:
            try:
                credentials = json.load(f)
            except json.JSONDecodeError:
                logger.warning(
                    f"Could not parse existing credentials file at {CREDENTIALS_FILE_PATH!r}. "
                    "It will be overwritten with the new API key."
                )

    credentials[region] = api_key

    os.makedirs(os.path.dirname(CREDENTIALS_FILE_PATH), exist_ok=True)
    with open(CREDENTIALS_FILE_PATH, "w", encoding="utf-8") as f:
        json.dump(credentials, f, indent=4)

    # Set file permissions to be readable/writeable only by the user
    os.chmod(CREDENTIALS_FILE_PATH, 0o600)


def load_api_key_from_credential_file(region: str) -> Optional[str]:
    """Look up the API key stored for `region` in the credential file, if any.

    Unlike `retrieve_api_key`, this never falls back to an environment
    variable and never raises - it answers "is there already a stored
    credential for this region", which is all a caller deciding whether to
    overwrite one needs.

    Args:
        region: The region to look up.

    Returns:
        The stored API key, or None if the credential file has no entry for
        `region`.
    """
    if os.path.isfile(CREDENTIALS_FILE_PATH):
        with open(CREDENTIALS_FILE_PATH, "r", encoding="utf-8") as f:
            try:
                credentials = json.load(f)
                return credentials.get(region)
            except json.JSONDecodeError:
                logger.warning(
                    f"Could not parse credentials file at {CREDENTIALS_FILE_PATH!r}. "
                    "It will be ignored when looking for the API key."
                )
    return None


def matching_key_records(key: str, records: list) -> list[dict]:
    """The records in a key list that could be `key`.

    Key lists never carry a secret, only its first and last four characters as
    `key_prefix` and `key_suffix`, so the match is on those. Entries that are not
    dicts are skipped.

    Args:
        key: The secret to look for.
        records: A key list as the platform returns it (PATs or account API keys).

    Returns:
        Every record whose prefix and suffix match `key`. Callers that need one
        specific record should treat more than one match as ambiguous.
    """
    return [
        record
        for record in records
        if isinstance(record, dict)
        and record.get("key_prefix") == key[:4]
        and record.get("key_suffix") == key[-4:]
    ]


_ACCOUNT_API_KEY_ENV_VAR = "POLY_API_KEY"
_CREDENTIALS_FILE_DISPLAY_PATH = "~/.poly/credentials.json"


def _regions_with_stored_keys() -> list[str]:
    """Regions that hold an ADK key in the credential file or a per-region env var.

    Ordered as in ``_REGION_TO_KEY_SUFFIX``. A credential file that does not
    parse contributes nothing.
    """
    stored: dict = {}
    if os.path.isfile(CREDENTIALS_FILE_PATH):
        with open(CREDENTIALS_FILE_PATH, "r", encoding="utf-8") as f:
            try:
                stored = json.load(f)
            except json.JSONDecodeError:
                stored = {}
    if not isinstance(stored, dict):
        stored = {}
    return [
        region
        for region, suffix in _REGION_TO_KEY_SUFFIX.items()
        if stored.get(region) or os.getenv(f"{_API_KEY_ENV_VAR}_{suffix}")
    ]


def _missing_key_message(region: Optional[str] = None) -> str:
    """The error shown when no ADK key resolves for ``region``.

    Plain text, no markup: it is also returned verbatim as ``error`` under
    ``--json``. Sentence order: what is missing, how to get it, what the user
    already has, the CI alternative.
    With ``region`` None the message covers any region and points at the bare
    ``poly login`` picker.
    """
    if region:
        shown = region_display_name(region)
        sentences = [
            f"No ADK key found for region '{shown}'.",
            f"ADK commands need an ADK key, which `poly login` creates and saves to"
            f" {_CREDENTIALS_FILE_DISPLAY_PATH}.",
            f"Run `poly login --region {shown}` to sign in to that region, or export"
            f" an account API key for that region as {_ACCOUNT_API_KEY_ENV_VAR}.",
        ]
        others = [region_display_name(r) for r in _regions_with_stored_keys() if r != region]
        if others:
            suggestion = (
                f"`--region {others[0]}`" if len(others) == 1 else "`--region <one of those>`"
            )
            sentences.append(
                f"You already have an ADK key for: {', '.join(others)} — re-run with"
                f" {suggestion} if that is the workspace you meant."
            )
    else:
        sentences = [
            "No ADK key found.",
            f"ADK commands need an ADK key, which `poly login` creates and saves to"
            f" {_CREDENTIALS_FILE_DISPLAY_PATH}.",
            "Run `poly login` to sign in, or export an account API key as"
            f" {_ACCOUNT_API_KEY_ENV_VAR}.",
        ]
    suffix = _REGION_TO_KEY_SUFFIX.get(region) if region else None
    per_region = f"{_API_KEY_ENV_VAR}_{suffix}" if suffix else f"{_API_KEY_ENV_VAR}_<REGION>"
    sentences.append(f"(CI or scripts: set {_API_KEY_ENV_VAR} or {per_region} instead.)")
    return " ".join(sentences)


def raise_if_no_credentials() -> None:
    """Raise ``ValueError`` when no ADK key exists for any region.

    For callers that have not settled on a region yet (``poly init`` with no
    ``--region``): the message points at the bare ``poly login`` picker rather
    than a specific region.
    """
    if not any_credentials_exist():
        raise ValueError(_missing_key_message())


def retrieve_api_key(region: str) -> str:
    """Return an API key, preferring a per-region key when available.

    Resolution order:
      1. The credential file entry for *region* (written by ``poly login``)
      2. ``POLY_ADK_KEY_{REGION}`` (e.g. ``POLY_ADK_KEY_US``)
      3. ``POLY_ADK_KEY``
      4. ``POLY_API_KEY``, the account API key from developer home or
         ``poly apikey``. Last, so a key set for the ADK on purpose wins.

    Raises ``ValueError`` with a helpful message when no key is found.
    """
    api_key = load_api_key_from_credential_file(region)
    if api_key:
        return api_key

    suffix = _REGION_TO_KEY_SUFFIX.get(region)
    if suffix:
        per_region_key = os.getenv(f"{_API_KEY_ENV_VAR}_{suffix}")
        if per_region_key:
            return per_region_key

    api_key = os.getenv(_API_KEY_ENV_VAR) or os.getenv(_ACCOUNT_API_KEY_ENV_VAR)
    if not api_key:
        raise ValueError(_missing_key_message(region))
    return api_key


def credential_source(region: str) -> Optional[str]:
    """Where ``retrieve_api_key(region)`` takes its key from, or None if nowhere.

    The credential file path or the environment variable's name, never the key.
    Used to word an error when the platform refuses the key.
    """
    if load_api_key_from_credential_file(region):
        return _CREDENTIALS_FILE_DISPLAY_PATH
    suffix = _REGION_TO_KEY_SUFFIX.get(region)
    if suffix and os.getenv(f"{_API_KEY_ENV_VAR}_{suffix}"):
        return f"{_API_KEY_ENV_VAR}_{suffix}"
    for name in (_API_KEY_ENV_VAR, _ACCOUNT_API_KEY_ENV_VAR):
        if os.getenv(name):
            return name
    return None


def refused_key_hint(region: str) -> Optional[str]:
    """The fix to show when the platform refuses (401 or 403) the key for ``region``.

    Only for a key taken from ``POLY_API_KEY``: an account API key that may not
    have ADK access. Keys from ``poly login`` or ``POLY_ADK_KEY*`` keep the
    platform's own error. Plain text, no markup.
    """
    if credential_source(region) != _ACCOUNT_API_KEY_ENV_VAR:
        return None
    shown = region_display_name(region)
    return (
        f"The key in {_ACCOUNT_API_KEY_ENV_VAR} was refused for region '{shown}'."
        " A key made for the Models API only can't run the ADK: create a key with"
        f" ADK access on developer home, check it is for region '{shown}', or run"
        f" `poly login --region {shown}`."
    )


def any_credentials_exist() -> bool:
    """Check if any API key credentials are available via environment variables or credential file."""
    if os.getenv(_API_KEY_ENV_VAR) or os.getenv(_ACCOUNT_API_KEY_ENV_VAR):
        return True
    for region in _REGION_TO_KEY_SUFFIX.keys():
        if os.getenv(f"{_API_KEY_ENV_VAR}_{_REGION_TO_KEY_SUFFIX[region]}"):
            return True

    if os.path.isfile(CREDENTIALS_FILE_PATH):
        try:
            with open(CREDENTIALS_FILE_PATH, "r", encoding="utf-8") as f:
                credentials = json.load(f)
                if any(region in credentials for region in _REGION_TO_KEY_SUFFIX.keys()):
                    return True
        except json.JSONDecodeError:
            logger.warning(
                f"Could not parse credentials file at {CREDENTIALS_FILE_PATH!r}. "
                "It will be ignored when checking for API key credentials."
            )
    return False
