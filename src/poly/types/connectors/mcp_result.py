# Copyright PolyAI Limited
# flake8: noqa
# ruff: noqa
# type: ignore
from __future__ import annotations

__all__ = ["McpError", "McpToolResult"]

from dataclasses import dataclass, field
from typing import Any


class McpError(Exception):
    code: Any
    data: Any

    def __init__(self, message: str, code: int | None = None, data: Any = None) -> None: ...


@dataclass(frozen=True)
class McpToolResult:
    content: list[dict[str, Any]] = field(default_factory=list)
    structured: Any = ...
    is_error: bool = ...

    @property
    def text(self) -> str: ...
    def raise_for_error(self) -> None: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_reply(cls, reply: dict[str, Any]) -> McpToolResult: ...
