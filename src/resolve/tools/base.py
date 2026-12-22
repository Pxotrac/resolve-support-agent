"""Tool plumbing shared by the Claude agent and the MCP server.

A tool is a pydantic input model plus a handler. `call_tool` is the single entry point:
it validates arguments, enforces policy (inside handlers), and writes the audit log.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from resolve import audit
from resolve.db import Database, dumps, utcnow
from resolve.policy import PolicyViolation

Actor = Literal["agent", "mcp", "operator"]


@dataclass(frozen=True)
class ToolContext:
    """Who is acting, and for which customer. Never derived from model output."""

    db: Database
    customer_id: str
    actor: Actor
    # Set by trusted application configuration; never taken from tool arguments.
    client_workspace_id: str = "northstar-revops"
    conversation_id: str | None = None
    approved_by: str | None = None
    now: datetime = field(default_factory=utcnow)


class ToolError(Exception):
    """An expected failure (bad id, nothing found). Returned to the model as `is_error`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ToolResult:
    data: dict[str, Any]
    is_error: bool = False
    approval_id: str | None = None  # set when the call is parked for human approval

    def to_content(self) -> str:
        return dumps(self.data)


# Statuses that describe what happened to an *action*; anything else is just data ("delivered").
ACTION_STATUSES = frozenset({"pending_approval", "refunded", "rejected_by_specialist"})
GTM_TOOL_NAMES = frozenset({"lookup_lead", "qualify_lead", "create_crm_draft"})


def outcome_label(data: dict[str, Any], is_error: bool) -> str:
    """A short label for a tool result, as shown on UI chips and streamed to clients."""
    if is_error:
        return "error"
    status = data.get("status")
    return status if status in ACTION_STATUSES else "ok"


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NoArguments(ToolInput):
    pass


Handler = Callable[[ToolContext, Any], ToolResult]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[ToolInput]
    handler: Handler
    read_only: bool

    @property
    def input_schema(self) -> dict[str, Any]:
        schema: dict[str, Any] = _clean_schema(self.input_model.model_json_schema())
        return schema

    def anthropic_definition(self) -> dict[str, Any]:
        # strict: the API guarantees inputs match the schema; we still validate with pydantic.
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "strict": True,
        }


REGISTRY: dict[str, ToolSpec] = {}


def tool(input_model: type[ToolInput], *, read_only: bool) -> Callable[[Handler], Handler]:
    """Register a handler. Its docstring is the description the model sees."""

    def register(handler: Handler) -> Handler:
        name = handler.__name__
        REGISTRY[name] = ToolSpec(
            name=name,
            description=" ".join((handler.__doc__ or "").split()),
            input_model=input_model,
            handler=handler,
            read_only=read_only,
        )
        return handler

    return register


def call_tool(
    ctx: ToolContext,
    name: str,
    arguments: dict[str, Any],
    *,
    allowed_tools: frozenset[str] | None = None,
) -> ToolResult:
    spec = REGISTRY.get(name)
    try:
        if spec is None:
            raise ToolError("unknown_tool", f"No tool named {name!r}.")
        if allowed_tools is not None and name not in allowed_tools:
            raise ToolError("tool_not_allowed", f"Tool {name!r} is not available in this agent.")
        result = spec.handler(ctx, spec.input_model.model_validate(arguments))
        outcome = "pending_approval" if result.approval_id else "ok"
    except ValidationError as exc:
        errors = [
            {"field": ".".join(map(str, e["loc"])), "problem": e["msg"]} for e in exc.errors()
        ]
        result = ToolResult({"error": "invalid_arguments", "details": errors}, is_error=True)
        outcome = "invalid"
    except PolicyViolation as exc:
        result = ToolResult({"error": exc.code, "message": str(exc)}, is_error=True)
        outcome = "denied"
    except ToolError as exc:
        result = ToolResult({"error": exc.code, "message": str(exc)}, is_error=True)
        outcome = "error"
    audit.record(
        ctx.db,
        actor=ctx.actor,
        tool=name,
        arguments=arguments,
        outcome=outcome,
        detail=result.data,
        customer_id=ctx.customer_id,
        conversation_id=ctx.conversation_id,
        client_workspace_id=ctx.client_workspace_id,
    )
    return result


def _clean_schema(node: Any) -> Any:
    """Adapt pydantic JSON Schema to the subset accepted by Anthropic tool inputs.

    Numeric bounds remain enforced by the input model at execution time; Anthropic
    rejects ``minimum``/``maximum`` on integer schemas, so omit only those keywords
    from the API-facing schema.
    """
    if isinstance(node, list):
        return [_clean_schema(v) for v in node]
    if not isinstance(node, dict):
        return node
    unsupported_integer_bounds = {"minimum", "maximum"} if node.get("type") == "integer" else set()
    cleaned = {
        k: _clean_schema(v)
        for k, v in node.items()
        if k not in {"title", "default"} | unsupported_integer_bounds
    }
    if "properties" in node:  # property *names* may legitimately be "title" or "default"
        cleaned["properties"] = {k: _clean_schema(v) for k, v in node["properties"].items()}
    return cleaned
