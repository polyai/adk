# Copyright PolyAI Limited
# flake8: noqa
# ruff: noqa
# type: ignore
from __future__ import annotations

from typing import Any

TOKEN_PATH_TEMPLATE: str = ...
EHR_VENDORS_WITH_SCOPE: Any = ...
DEFAULT_EHR_TOKEN_TIMEOUT: tuple[float, float] = ...


class JanusEhrTokenError(Exception): ...


class JanusTokenMissingError(JanusEhrTokenError): ...


class JanusTokenRejectedError(JanusEhrTokenError): ...


def get_ehr_token_via_janus(
    vendor: str,
    account_id: str,
    project_id: str,
    janus_token: str | None,
    token_url: str,
    client_id: str,
    scope: str = "",
    base_url: str = ...,
    timeout: float | tuple[float, float] = ...,
) -> dict[str, Any]: ...
