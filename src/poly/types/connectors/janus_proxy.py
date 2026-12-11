# Copyright PolyAI Limited
# flake8: noqa
# ruff: noqa
# type: ignore
from __future__ import annotations

import requests
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

__all__ = [
    "DEFAULT_BASE_URL",
    "JANUS_VENDOR_TIMEOUT_SECONDS",
    "JANUS_ANSWER_MARGIN_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "JANUS_FORWARDED_HEADER",
    "JanusProxyError",
    "JanusProxyArgumentError",
    "JanusProxyConfigError",
    "JanusProxySSRFBlocked",
    "JanusProxyUpstreamError",
    "JanusProxyTimeout",
    "JanusProxyRateLimited",
    "JanusProxyAuthError",
    "JanusProxyPathForbidden",
    "JanusProxyHostNotAllowed",
    "JanusProxyInvalidRequest",
    "JanusProxyPaused",
    "KNOWN_ERROR_CODES",
    "janus_base_url",
    "normalize_environment",
    "janus_forwarded",
    "proxy_timeout",
    "vendor_timeout",
    "build_response",
    "JanusProxyClient",
]

DEFAULT_BASE_URL: str = ...
JANUS_VENDOR_TIMEOUT_SECONDS: int = ...
JANUS_ANSWER_MARGIN_SECONDS: int = ...
DEFAULT_TIMEOUT_SECONDS: int = ...
JANUS_FORWARDED_HEADER: str = ...


class JanusProxyError(requests.ConnectionError):
    error_code: Any
    status_code: Any
    retry_after: Any
    sent: Any

    def __init__(
        self,
        *args: object,
        error_code: str | None = None,
        status_code: int | None = None,
        retry_after: float | None = None,
        sent: bool | None = None,
    ) -> None: ...


class JanusProxyArgumentError(ValueError):
    sent: bool


class JanusProxyConfigError(JanusProxyError): ...


class JanusProxySSRFBlocked(JanusProxyError): ...


class JanusProxyUpstreamError(JanusProxyError): ...


class JanusProxyTimeout(JanusProxyError, requests.Timeout): ...


class JanusProxyRateLimited(JanusProxyError): ...


class JanusProxyAuthError(JanusProxyError): ...


class JanusProxyPathForbidden(JanusProxyError): ...


class JanusProxyHostNotAllowed(JanusProxyError): ...


class JanusProxyInvalidRequest(JanusProxyError): ...


class JanusProxyPaused(JanusProxyError): ...


KNOWN_ERROR_CODES: Any = ...


def janus_base_url() -> str: ...
def normalize_environment(environment: str | None) -> str: ...
def janus_forwarded(headers: Mapping[str, str]) -> bool | None: ...
def proxy_timeout(timeout: object) -> float | tuple[float, float]: ...
def vendor_timeout(timeout: object) -> float | None: ...
def build_response(
    status_code: int,
    body: str | bytes,
    content_type: str = ...,
    headers: Mapping[str, str] | None = None,
    elapsed: timedelta | None = None,
) -> requests.Response: ...


class JanusProxyClient:
    account_id: Any
    project_id: Any
    environment: Any
    base_url: Any
    timeout: Any

    def __init__(
        self,
        account_id: str | None,
        project_id: str,
        environment: str,
        token: str | None = None,
        base_url: str = ...,
        timeout: int = ...,
        session: requests.Session | None = None,
    ) -> None: ...
    @property
    def url(self) -> str: ...
    @property
    def mcp_url(self) -> str: ...
    @property
    def through_kong(self) -> bool: ...
    def request(
        self,
        integration: str,
        method: str,
        path: str,
        query: dict | None = None,
        headers: dict[str, str] | None = None,
        body: Any = None,
        form: dict | None = None,
        timeout: float | tuple[float, float] | None = None,
        raise_unmarked_5xx: bool = False,
        vendor_timeout: float | None = None,
        stream: bool = False,
    ) -> requests.Response: ...
    def mcp(self, integration: str, tool: str, arguments: dict) -> dict: ...
