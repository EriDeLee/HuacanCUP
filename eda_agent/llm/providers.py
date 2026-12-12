"""三种接口的适配：Anthropic Messages、OpenAI 兼容 Chat Completions、OpenAI Responses。

请求、返回的字段按 2026-11-11 读的官方参考文档（docs.anthropic.com/en/api/messages、
developers.openai.com 的 chat/completions 和 responses 的 create）：
- Anthropic：POST {base}/v1/messages；工具 input_schema；
  结构化输出 output_config.format（json_schema）；返回 content 里的 text、tool_use 块；
  usage 的 input_tokens 不含缓存，另有 cache_read_input_tokens、cache_creation_input_tokens。
- Chat Completions：POST {base}/chat/completions；工具 {"type":"function","function":{...}}；
  结构化输出 response_format json_schema；返回 choices[0].message；usage.prompt_tokens 含缓存，
  缓存部分在 prompt_tokens_details.cached_tokens。
- Responses：POST {base}/responses；instructions 放系统提示；工具 {"type":"function","name",...}；
  结构化输出 text.format json_schema；返回 output 里的 message（output_text）和 function_call；
  usage.input_tokens 含缓存，缓存部分在 input_tokens_details.cached_tokens。

HTTP 只用标准库 urllib，发送由 Transport 完成，测试里换成假的。密钥由调用方从环境变量取来传进来，
这里不读环境变量、不写日志，原始请求里也不带密钥（只有请求头里有）。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from eda_agent.llm.types import (
    LLMError,
    Message,
    ProviderRequest,
    ProviderResponse,
    StopReason,
    ToolCall,
    Usage,
)

Kind = Literal["anthropic", "openai_chat", "openai_responses"]
KINDS: tuple[Kind, ...] = ("anthropic", "openai_chat", "openai_responses")


@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: Mapping[str, str]
    body: str


class Transport(Protocol):
    def __call__(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout_s: float
    ) -> HttpResult: ...


def urllib_transport(
    url: str, headers: Mapping[str, str], body: bytes, timeout_s: float
) -> HttpResult:
    """网络层出错（连不上、超时）抛可重试的 LLMError；HTTP 错误码原样返回，由上层判断。"""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return HttpResult(
                response.status, dict(response.headers), response.read().decode("utf-8")
            )
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return HttpResult(exc.code, dict(exc.headers or {}), text)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise LLMError(f"网络错误：{exc}", retryable=True) from exc


class Provider(Protocol):
    name: str

    def complete(self, request: ProviderRequest) -> ProviderResponse: ...


def _retry_after(headers: Mapping[str, str]) -> float | None:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                return float(value)
            except ValueError:
                return None
    return None


def check_status(result: HttpResult) -> dict[str, Any]:
    """2xx 返回解析好的 JSON；429 和 5xx 是可重试的错误；其余 4xx 不重试。"""
    if 200 <= result.status < 300:
        try:
            data = json.loads(result.body)
        except ValueError as exc:
            raise LLMError(
                "返回的不是 JSON", status=result.status, body=result.body[-2000:]
            ) from exc
        if not isinstance(data, dict):
            raise LLMError("返回的 JSON 不是对象", status=result.status, body=result.body[-2000:])
        return data
    retryable = result.status == 429 or result.status >= 500
    raise LLMError(
        f"HTTP {result.status}",
        status=result.status,
        retryable=retryable,
        retry_after_s=_retry_after(result.headers),
        body=result.body[-2000:],
    )


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {"_unparsed": raw}
    return value if isinstance(value, dict) else {"_unparsed": raw}


# ---------------------------------------------------------------- Anthropic Messages


@dataclass
class AnthropicProvider:
    base_url: str
    api_key: str
    api_version: str = "2023-06-01"
    auth: Literal["x-api-key", "bearer"] = "x-api-key"
    structured: Literal["native", "prompt"] = "native"
    timeout_s: float = 300
    transport: Transport = urllib_transport
    name: str = "anthropic"

    def body(self, request: ProviderRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        for m in request.messages:
            if m.role == "tool":
                block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
                # 连续几条工具结果合进同一条 user 消息（接口要求 user / assistant 交替）
                last = messages[-1] if messages else None
                if (
                    last is not None
                    and last["role"] == "user"
                    and isinstance(last["content"], list)
                    and all(b.get("type") == "tool_result" for b in last["content"])
                ):
                    last["content"].append(block)
                else:
                    messages.append({"role": "user", "content": [block]})
            elif m.role == "assistant":
                content: list[dict[str, Any]] = []
                if m.content:
                    content.append({"type": "text", "text": m.content})
                for c in m.tool_calls:
                    content.append(
                        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                    )
                messages.append({"role": "assistant", "content": content or m.content})
            else:
                messages.append({"role": "user", "content": m.content})
        body: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": messages,
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in request.tools
            ]
        if request.output_schema is not None and self.structured == "native":
            body["output_config"] = {
                "format": {"type": "json_schema", "schema": request.output_schema}
            }
        return body

    def headers(self) -> dict[str, str]:
        auth = (
            {"x-api-key": self.api_key}
            if self.auth == "x-api-key"
            else {"authorization": f"Bearer {self.api_key}"}
        )
        return {
            "content-type": "application/json",
            "anthropic-version": self.api_version,
            **auth,
        }

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        url = self.base_url.rstrip("/") + "/v1/messages"
        body = json.dumps(self.body(request), ensure_ascii=False).encode("utf-8")
        data = check_status(self.transport(url, self.headers(), body, self.timeout_s))
        return parse_anthropic(data)


def parse_anthropic(data: dict[str, Any]) -> ProviderResponse:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in data.get("content") or []:
        if block.get("type") == "text":
            texts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            calls.append(ToolCall(block["id"], block["name"], _arguments(block.get("input"))))
    usage = data.get("usage") or {}
    stop_map: dict[str, StopReason] = {
        "end_turn": "end",
        "stop_sequence": "end",
        "tool_use": "tool_use",
        "max_tokens": "max_tokens",
        "refusal": "refusal",
    }
    return ProviderResponse(
        text="".join(texts),
        tool_calls=tuple(calls),
        usage=Usage(
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cached_input_tokens=int(usage.get("cache_read_input_tokens") or 0),
            cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
        ),
        stop=stop_map.get(str(data.get("stop_reason")), "other"),
        model=str(data.get("model", "")),
        raw=data,
    )


# ---------------------------------------------------------------- OpenAI 兼容 Chat Completions


@dataclass
class OpenAIChatProvider:
    base_url: str
    api_key: str
    structured: Literal["native", "prompt"] = "native"
    max_tokens_field: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"
    timeout_s: float = 300
    transport: Transport = urllib_transport
    name: str = "openai_chat"

    def body(self, request: ProviderRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": request.system}]
        for m in request.messages:
            if m.role == "tool":
                messages.append(
                    {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content}
                )
            elif m.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": m.content or None}
                if m.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {
                                "name": c.name,
                                "arguments": json.dumps(c.arguments, ensure_ascii=False),
                            },
                        }
                        for c in m.tool_calls
                    ]
                messages.append(entry)
            else:
                messages.append({"role": "user", "content": m.content})
        body: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            self.max_tokens_field: request.max_tokens,
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in request.tools
            ]
        if request.output_schema is not None and self.structured == "native":
            # strict 要求每一层都 additionalProperties: false 且字段全部 required，
            # pydantic 生成的 Schema 不满足，所以不开 strict，校验在本地做（D43）
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "schema": request.output_schema,
                    "strict": False,
                },
            }
        return body

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        url = self.base_url.rstrip("/") + "/chat/completions"
        headers = {"content-type": "application/json", "authorization": f"Bearer {self.api_key}"}
        body = json.dumps(self.body(request), ensure_ascii=False).encode("utf-8")
        data = check_status(self.transport(url, headers, body, self.timeout_s))
        return parse_openai_chat(data)


def parse_openai_chat(data: dict[str, Any]) -> ProviderResponse:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError("返回里没有 choices", body=json.dumps(data)[-2000:])
    choice = choices[0]
    message = choice.get("message") or {}
    calls = tuple(
        ToolCall(
            c.get("id", ""),
            (c.get("function") or {}).get("name", ""),
            _arguments((c.get("function") or {}).get("arguments")),
        )
        for c in message.get("tool_calls") or []
    )
    usage = data.get("usage") or {}
    prompt = int(usage.get("prompt_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0)
    written = int(details.get("cache_write_tokens") or 0)
    stop_map: dict[str, StopReason] = {
        "stop": "end",
        "tool_calls": "tool_use",
        "function_call": "tool_use",
        "length": "max_tokens",
        "content_filter": "refusal",
    }
    text = message.get("content") or ""
    if not text and message.get("refusal"):
        text = ""
    return ProviderResponse(
        text=text if isinstance(text, str) else json.dumps(text, ensure_ascii=False),
        tool_calls=calls,
        usage=Usage(
            input_tokens=max(prompt - cached - written, 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cached_input_tokens=cached,
            cache_write_tokens=written,
        ),
        stop="refusal"
        if message.get("refusal")
        else stop_map.get(str(choice.get("finish_reason")), "other"),
        model=str(data.get("model", "")),
        raw=data,
    )


# ---------------------------------------------------------------- OpenAI Responses


@dataclass
class OpenAIResponsesProvider:
    base_url: str
    api_key: str
    structured: Literal["native", "prompt"] = "native"
    timeout_s: float = 300
    transport: Transport = urllib_transport
    name: str = "openai_responses"

    def body(self, request: ProviderRequest) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for m in request.messages:
            if m.role == "assistant" and m.response_items:
                items.extend(m.response_items)
            elif m.role == "tool":
                items.append(
                    {"type": "function_call_output", "call_id": m.tool_call_id, "output": m.content}
                )
            elif m.role == "assistant":
                if m.content:
                    items.append({"role": "assistant", "content": m.content})
                for c in m.tool_calls:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": c.id,
                            "name": c.name,
                            "arguments": json.dumps(c.arguments, ensure_ascii=False),
                        }
                    )
            else:
                items.append({"role": "user", "content": m.content})
        body: dict[str, Any] = {
            "model": request.model,
            "instructions": request.system,
            "input": items,
            "max_output_tokens": request.max_tokens,
            # 不让服务端存对话：每次都把完整的输入发过去，回放、缓存都只看本地记录
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                    "strict": False,
                }
                for t in request.tools
            ]
        if request.output_schema is not None and self.structured == "native":
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": request.schema_name,
                    "schema": request.output_schema,
                    "strict": False,
                }
            }
        return body

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        url = self.base_url.rstrip("/") + "/responses"
        headers = {"content-type": "application/json", "authorization": f"Bearer {self.api_key}"}
        body = json.dumps(self.body(request), ensure_ascii=False).encode("utf-8")
        data = check_status(self.transport(url, headers, body, self.timeout_s))
        return parse_openai_responses(data)


def parse_openai_responses(data: dict[str, Any]) -> ProviderResponse:
    if data.get("error") or data.get("status") in ("failed", "cancelled"):
        raise LLMError("Responses 请求失败", body=json.dumps(data)[-2000:])
    texts: list[str] = []
    calls: list[ToolCall] = []
    refused = False
    for item in data.get("output") or []:
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    texts.append(part.get("text", ""))
                elif part.get("type") == "refusal":
                    refused = True
        elif kind == "function_call":
            calls.append(
                ToolCall(
                    item.get("call_id", ""), item.get("name", ""), _arguments(item.get("arguments"))
                )
            )
    usage = data.get("usage") or {}
    total_in = int(usage.get("input_tokens") or 0)
    details = usage.get("input_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0)
    written = int(details.get("cache_write_tokens") or 0)
    stop: StopReason
    if refused:
        stop = "refusal"
    elif data.get("status") == "incomplete":
        reason = (data.get("incomplete_details") or {}).get("reason")
        stop = "max_tokens" if reason == "max_output_tokens" else "other"
    elif calls:
        stop = "tool_use"
    else:
        stop = "end"
    return ProviderResponse(
        text="".join(texts),
        tool_calls=tuple(calls),
        usage=Usage(
            input_tokens=max(total_in - cached - written, 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cached_input_tokens=cached,
            cache_write_tokens=written,
        ),
        stop=stop,
        model=str(data.get("model", "")),
        raw=data,
    )


def assistant_message(response: ProviderResponse) -> Message:
    items = tuple(
        item
        for item in response.raw.get("output") or ()
        if isinstance(item, dict)
        and (
            item.get("type") in ("function_call", "message")
            or (item.get("type") == "reasoning" and item.get("encrypted_content"))
        )
    )
    return Message(
        role="assistant",
        content=response.text,
        tool_calls=response.tool_calls,
        response_items=items,
    )
