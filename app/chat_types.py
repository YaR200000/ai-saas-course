"""Plain, bounded chat contracts. Runtime context never enters checkpoints."""
import base64
from dataclasses import dataclass, field
import json
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

ToolName = Literal["get_transactions_summary", "get_category_totals", "get_top_expenses", "create_transaction", "update_category"]
FAILURE_CODES = frozenset({
    "invalid_owner", "invalid_message", "thread_not_found", "thread_busy", "chat_busy",
    "closed", "thread_quota", "memory_unavailable", "cleanup_failed", "timeout",
    "workflow_unavailable", "incomplete_workflow", "context_limit", "model_budget",
    "tool_budget", "invalid_model", "answer_limit", "model_unavailable",
    "invalid_tool_result", "tool_result_limit", "invalid_tool_data", "tool_unavailable",
    "provider_limited", "actions_unavailable", "pending_quota",
})


class ChatFailure(Exception):
    def __init__(self, code: str, *, committed: bool = False, cause_code: str | None = None):
        self.code = code if code in FAILURE_CODES else "workflow_unavailable"
        self.committed = committed
        self.cause_code = cause_code if cause_code in FAILURE_CODES or cause_code == "cancelled" else None
        super().__init__(self.code)


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, revalidate_instances="always")


class ChatLimits(Contract):
    model_calls: int = Field(default=3, ge=1, le=3)
    tool_calls: int = Field(default=3, ge=1, le=3)
    deadline_seconds: float = Field(default=90.0, gt=0, le=90)
    cleanup_seconds: float = Field(default=2.0, gt=0, le=2)
    ttl_seconds: float = Field(default=1800.0, gt=0, le=1800)
    owner_threads: int = Field(default=5, ge=1, le=5)
    total_threads: int = Field(default=50, ge=1, le=50)
    completed_turns: int = Field(default=20, ge=1, le=20)
    context_bytes: int = Field(default=131072, ge=1024, le=131072)


class EncodedBytes(Contract):
    encoding: Literal["base64"] = "base64"
    data: str = Field(max_length=10924)

    @model_validator(mode="after")
    def canonical(self):
        value = base64.b64decode(self.data, validate=True)
        if len(value) > 8192 or base64.b64encode(value).decode("ascii") != self.data:
            raise ValueError("Invalid binary envelope")
        return self

    @classmethod
    def encode(cls, value: bytes):
        return cls(data=base64.b64encode(value).decode("ascii"))

    def decode(self):
        return base64.b64decode(self.data, validate=True)


class ToolCall(Contract):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    name: ToolName
    arguments: dict[str, JsonValue]
    # SDK IDs are optional and may not satisfy the internal ID alphabet.
    provider_id: str | None = Field(default=None, min_length=1, max_length=256)


class ToolResult(Contract):
    call_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    name: ToolName
    data: dict[str, JsonValue]

    @model_validator(mode="after")
    def no_runtime_secrets(self):
        forbidden = {"api_key", "password", "authorization", "headers", "database_url",
                     "connection_string", "session", "owner_id", "user_id", "description"}

        def check(value):
            if isinstance(value, dict):
                if forbidden.intersection(key.lower() for key in value):
                    raise ValueError("Forbidden tool result field")
                for item in value.values():
                    check(item)
            elif isinstance(value, list):
                for item in value:
                    check(item)
        check(self.data)
        return self


class Part(Contract):
    text: str | None = Field(default=None, max_length=8000)
    call: ToolCall | None = None
    result: ToolResult | None = None
    thought_signature: EncodedBytes | None = None
    thought: bool = False

    @model_validator(mode="after")
    def single_payload(self):
        count = sum(value is not None for value in (self.text, self.call, self.result))
        if count != 1 and not (count == 0 and self.thought_signature is not None):
            raise ValueError("Exactly one part payload required")
        return self


class Message(Contract):
    role: Literal["user", "model", "tool"]
    parts: list[Part] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def role_payload(self):
        if self.role == "user" and (len(self.parts) != 1 or self.parts[0].text is None
                                   or self.parts[0].thought or self.parts[0].thought_signature):
            raise ValueError("Invalid user message")
        if self.role == "model" and any(part.result is not None for part in self.parts):
            raise ValueError("Invalid model message")
        if self.role == "tool" and any(part.result is None or part.thought_signature or part.thought
                                      for part in self.parts):
            raise ValueError("Invalid tool message")
        return self


@dataclass(frozen=True)
class ExecutionContext:
    owner_id: int
    thread_id: UUID
    alias_key: bytes = field(repr=False)


class ChatModel(Protocol):
    async def generate(self, messages: tuple[Message, ...]) -> Message: ...


class ToolExecutor(Protocol):
    async def execute(self, call: ToolCall, context: ExecutionContext) -> ToolResult: ...


@dataclass(frozen=True)
class ChatResult:
    answer: str
    thread_id: UUID
    actions: tuple = ()


def serialized_size(value) -> int:
    """JSON bytes, not a measurement of Python/serializer/checkpoint RAM."""
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8"))
