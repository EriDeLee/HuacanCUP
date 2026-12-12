"""与供应商无关的消息、工具、用量格式。三种接口（Anthropic Messages、OpenAI Chat Completions、
OpenAI Responses）都在 providers.py 里和这里的格式互相转换。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Message:
    """user：用户（编排器）的话；assistant：模型的回答（可带工具调用）；tool：一次工具调用的结果。"""

    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str = ""  # role 为 tool 时：回答的是哪一次调用
    tool_name: str = ""
    # Responses 在 store=false 下续接工具轮次需要带回原始输出项（含加密推理项）。
    response_items: tuple[dict[str, Any], ...] = ()

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            data["tool_calls"] = [
                {"id": c.id, "name": c.name, "arguments": c.arguments} for c in self.tool_calls
            ]
        if self.tool_call_id:
            data["tool_call_id"] = self.tool_call_id
            data["tool_name"] = self.tool_name
        if self.response_items:
            data["response_items"] = list(self.response_items)
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Message:
        return cls(
            role=data["role"],
            content=data.get("content", ""),
            tool_calls=tuple(
                ToolCall(c["id"], c["name"], dict(c["arguments"]))
                for c in data.get("tool_calls", [])
            ),
            tool_call_id=data.get("tool_call_id", ""),
            tool_name=data.get("tool_name", ""),
            response_items=tuple(data.get("response_items", ())),
        )


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ProviderRequest:
    """发给供应商的一次请求。model 是供应商那边的模型名（来自 config.yaml）。"""

    model: str
    system: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    output_schema: dict[str, Any] | None = None
    schema_name: str = "result"
    max_tokens: int = 8192
    temperature: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "system": self.system,
            "messages": [m.to_json() for m in self.messages],
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in self.tools
            ],
            "output_schema": self.output_schema,
            "schema_name": self.schema_name,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }


@dataclass(frozen=True)
class Usage:
    """input_tokens 不含命中缓存的部分；cached_input_tokens 是读缓存的，
    cache_write_tokens 是写缓存的。三家口径不同（OpenAI 的 input_tokens 含缓存部分，
    Anthropic 的不含），providers.py 负责换算成这一种。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cached_input_tokens + other.cached_input_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )

    def to_json(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_tokens": self.cache_write_tokens,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Usage:
        return cls(
            int(data.get("input_tokens", 0)),
            int(data.get("output_tokens", 0)),
            int(data.get("cached_input_tokens", 0)),
            int(data.get("cache_write_tokens", 0)),
        )


StopReason = Literal["end", "tool_use", "max_tokens", "refusal", "other"]


@dataclass(frozen=True)
class ProviderResponse:
    text: str
    tool_calls: tuple[ToolCall, ...]
    usage: Usage
    stop: StopReason
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "tool_calls": [
                {"id": c.id, "name": c.name, "arguments": c.arguments} for c in self.tool_calls
            ],
            "usage": self.usage.to_json(),
            "stop": self.stop,
            "model": self.model,
            "raw": self.raw,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ProviderResponse:
        return cls(
            text=data.get("text", ""),
            tool_calls=tuple(
                ToolCall(c["id"], c["name"], dict(c["arguments"]))
                for c in data.get("tool_calls", [])
            ),
            usage=Usage.from_json(data.get("usage", {})),
            stop=data.get("stop", "end"),
            model=data.get("model", ""),
            raw=dict(data.get("raw", {})),
        )


class LLMError(RuntimeError):
    """模型调用失败。retryable：网络错误、限流、5xx 为 True；其余 4xx 为 False。"""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after_s: float | None = None,
        body: str = "",
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after_s = retry_after_s
        self.body = body


class StructuredOutputError(LLMError):
    """重试 3 次输出仍不符合 JSON Schema。"""


class BudgetExceeded(RuntimeError):
    """费用超过上限；编排器捕获后暂停并询问用户。"""

    def __init__(self, spent_usd: float, limit_usd: float) -> None:
        super().__init__(f"费用 {spent_usd:.4f} 美元已超过上限 {limit_usd:.2f} 美元")
        self.spent_usd = spent_usd
        self.limit_usd = limit_usd
