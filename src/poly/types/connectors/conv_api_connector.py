# Copyright PolyAI Limited
# flake8: noqa
# ruff: noqa
# type: ignore
from __future__ import annotations

from typing import Any
from .janus_proxy import JanusProxyError
from ..log_utils import ConversationLogger
from ..api_connector import ApiClient, ApiConnector

__all__ = [
    "TRANSPORT_LEGACY",
    "TRANSPORT_JANUS_FIRST",
    "TRANSPORT_JANUS_ONLY",
    "TRANSPORTS",
    "PLG_CLUSTER",
    "resolve_transport",
    "fallback_verdict",
    "ConvApiConnector",
]

TRANSPORT_LEGACY: str = ...
TRANSPORT_JANUS_FIRST: str = ...
TRANSPORT_JANUS_ONLY: str = ...
TRANSPORTS: Any = ...
PLG_CLUSTER: str = ...


def resolve_transport(configured: object) -> str: ...
def fallback_verdict(
    error: JanusProxyError | ValueError, method: str, auth_type: str | None
) -> tuple[bool, str]: ...


class ConvApiConnector(ApiConnector):
    def __init__(
        self,
        api_config: dict,
        environment: str,
        project_id: str,
        deferred_logger: Any | None = None,
        overrides: dict[str, list[dict]] | None = None,
        account_id: str | None = None,
        janus_token: str | None = None,
        consumed: dict[str, int] | None = None,
        conversation_logger: ConversationLogger | None = None,
        transport: str | None = None,
    ) -> None: ...
    @property
    def client(self) -> ApiClient: ...
