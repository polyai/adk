# Copyright PolyAI Limited
# flake8: noqa
# ruff: noqa
# type: ignore
from __future__ import annotations

from pydantic import BaseModel, Json, StrictBool, StrictStr
from .janus_api_connector import JanusApiConnector
from typing import Any, Literal

__all__ = ["JanusMcpConnector"]


class JanusMcpConnector(JanusApiConnector): ...


class _McpTextContent(BaseModel):
    model_config: Any
    type: Literal["text"]
    text: StrictStr


class _McpToolResultMock(BaseModel):
    model_config: Any
    content: list[_McpTextContent]
    structured_content: dict[str, Any] | None
    is_error: StrictBool


class _McpMockResponse(BaseModel):
    model_config: Any
    status: Literal[200]
    body: Json[_McpToolResultMock] | _McpToolResultMock
    headers: dict[str, str]
