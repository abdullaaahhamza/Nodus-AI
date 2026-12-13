"""Tool specification shared by every provider.

A tool is a read-only, permission-scoped function over the tenant's own data. The *application* binds the
handler to the caller's auth context, so a model can never reach data the user could not reach through the
API directly. Numbers in answers come from tool results, never from the model's arithmetic.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    permission: str
    handler: Callable[[BaseModel], dict]  # returns JSON-serialisable dict with at least "summary"
    keywords: tuple[str, ...] = field(default=())  # used by the rule-based router

    def input_schema(self) -> dict[str, Any]:
        schema = self.args_model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        return schema


@dataclass
class ToolCall:
    name: str
    arguments: dict
    status: str  # ok | denied | invalid | error
    summary: str
    result: dict | None = None
    duration_ms: int = 0


@dataclass
class AssistantReply:
    text: str
    provider: str  # "anthropic:<model>" | "rule_based"
    tool_calls: list[ToolCall]
    stop_reason: str | None = None
