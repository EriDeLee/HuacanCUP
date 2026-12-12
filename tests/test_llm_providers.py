"""三种接口的请求拼法和返回解析（eda_agent/llm/providers.py）。不联网：HTTP 换成假的 transport。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from eda_agent.llm.providers import (
    AnthropicProvider,
    HttpResult,
    OpenAIChatProvider,
    OpenAIResponsesProvider,
    check_status,
    parse_anthropic,
    parse_openai_chat,
    parse_openai_responses,
)
from eda_agent.llm.types import LLMError, Message, ProviderRequest, ToolCall, ToolSpec

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "llm" / "providers.json").read_text(encoding="utf-8")
)
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
TOOL = ToolSpec("catalog_search", "查器件表", {"type": "object", "properties": {}})


def conversation() -> ProviderRequest:
    return ProviderRequest(
        model="m",
        system="你是选型智能体",
        messages=(
            Message("user", "选一个 MOSFET"),
            Message(
                "assistant", "查一下", (ToolCall("c1", "catalog_search", {"category": "mosfet"}),)
            ),
            Message("tool", "IRLZ44N", tool_call_id="c1", tool_name="catalog_search"),
        ),
        tools=(TOOL,),
        output_schema=SCHEMA,
        max_tokens=1000,
    )


class Recorder:
    def __init__(self, result: HttpResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout_s: float
    ) -> HttpResult:
        self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
        return self.result


def ok(name: str) -> HttpResult:
    return HttpResult(200, {}, json.dumps(FIXTURES[name]))


# ---------------------------------------------------------------- Anthropic


def test_anthropic_request_shape() -> None:
    t = Recorder(ok("anthropic"))
    AnthropicProvider("https://a.example/", "k", transport=t).complete(conversation())
    call = t.calls[0]
    assert call["url"] == "https://a.example/v1/messages"
    assert call["headers"]["x-api-key"] == "k" and "anthropic-version" in call["headers"]
    body = call["body"]
    assert body["system"] == "你是选型智能体" and body["max_tokens"] == 1000
    assert body["tools"][0]["input_schema"] == {"type": "object", "properties": {}}
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    # 工具调用是 assistant 的 tool_use 块，结果是下一条 user 消息里的 tool_result 块
    assert body["messages"][1]["content"][1] == {
        "type": "tool_use",
        "id": "c1",
        "name": "catalog_search",
        "input": {"category": "mosfet"},
    }
    assert body["messages"][2] == {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "IRLZ44N"}],
    }


def test_anthropic_bearer_auth_and_prompt_mode() -> None:
    t = Recorder(ok("anthropic"))
    p = AnthropicProvider("https://a", "k", auth="bearer", structured="prompt", transport=t)
    p.complete(conversation())
    assert t.calls[0]["headers"]["authorization"] == "Bearer k"
    assert "x-api-key" not in t.calls[0]["headers"]
    assert "output_config" not in t.calls[0]["body"]


def test_anthropic_response_parsing() -> None:
    r = parse_anthropic(FIXTURES["anthropic"])
    assert r.text == "先查一下器件表。" and r.stop == "tool_use"
    assert r.tool_calls == (ToolCall("toolu_1", "catalog_search", {"category": "mosfet"}),)
    assert (r.usage.input_tokens, r.usage.cached_input_tokens, r.usage.cache_write_tokens) == (
        1200,
        300,
        50,
    )


# ---------------------------------------------------------------- Chat Completions


def test_chat_request_shape() -> None:
    t = Recorder(ok("openai_chat"))
    OpenAIChatProvider("https://o.example/v1", "k", transport=t).complete(conversation())
    call = t.calls[0]
    assert call["url"] == "https://o.example/v1/chat/completions"
    assert call["headers"]["authorization"] == "Bearer k"
    body = call["body"]
    assert body["messages"][0] == {"role": "system", "content": "你是选型智能体"}
    assert body["messages"][2]["tool_calls"][0]["function"]["name"] == "catalog_search"
    assert json.loads(body["messages"][2]["tool_calls"][0]["function"]["arguments"]) == {
        "category": "mosfet"
    }
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "IRLZ44N"}
    assert body["tools"][0]["type"] == "function"
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["max_completion_tokens"] == 1000


def test_chat_old_gateways_get_max_tokens() -> None:
    t = Recorder(ok("openai_chat"))
    p = OpenAIChatProvider("https://o", "k", max_tokens_field="max_tokens", transport=t)
    p.complete(conversation())
    assert t.calls[0]["body"]["max_tokens"] == 1000


def test_chat_response_parsing_counts_cache_once() -> None:
    r = parse_openai_chat(FIXTURES["openai_chat"])
    assert r.stop == "tool_use" and r.tool_calls[0].arguments == {"category": "mosfet"}
    # prompt_tokens 含缓存部分：1500 = 1200 未命中 + 300 命中
    assert (r.usage.input_tokens, r.usage.cached_input_tokens, r.usage.output_tokens) == (
        1200,
        300,
        80,
    )


# ---------------------------------------------------------------- Responses


def test_responses_request_shape() -> None:
    t = Recorder(ok("openai_responses"))
    OpenAIResponsesProvider("https://o.example/v1/", "k", transport=t).complete(conversation())
    call = t.calls[0]
    assert call["url"] == "https://o.example/v1/responses"
    body = call["body"]
    assert body["instructions"] == "你是选型智能体" and body["store"] is False
    assert body["max_output_tokens"] == 1000
    assert body["input"][0] == {"role": "user", "content": "选一个 MOSFET"}
    assert body["input"][2] == {
        "type": "function_call",
        "call_id": "c1",
        "name": "catalog_search",
        "arguments": json.dumps({"category": "mosfet"}),
    }
    assert body["input"][3] == {
        "type": "function_call_output",
        "call_id": "c1",
        "output": "IRLZ44N",
    }
    assert body["tools"][0]["type"] == "function" and body["tools"][0]["name"] == "catalog_search"
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["schema"] == SCHEMA


def test_responses_parsing_text_tools_and_incomplete() -> None:
    r = parse_openai_responses(FIXTURES["openai_responses"])
    assert r.text == '{"ok": true}' and r.stop == "end" and not r.tool_calls
    assert (r.usage.input_tokens, r.usage.cached_input_tokens) == (1200, 300)
    tool = parse_openai_responses(FIXTURES["openai_responses_tool"])
    assert tool.stop == "tool_use"
    assert tool.tool_calls == (ToolCall("call_9", "catalog_search", {"category": "diode"}),)
    assert parse_openai_responses(FIXTURES["openai_responses_incomplete"]).stop == "max_tokens"


def test_responses_error_object_is_an_error() -> None:
    with pytest.raises(LLMError, match="Responses"):
        parse_openai_responses({"error": {"message": "bad"}, "output": []})


# ---------------------------------------------------------------- 状态码


@pytest.mark.parametrize(
    "status, retryable", [(429, True), (500, True), (503, True), (400, False), (401, False)]
)
def test_status_codes(status: int, retryable: bool) -> None:
    with pytest.raises(LLMError) as info:
        check_status(HttpResult(status, {"Retry-After": "7"}, "{}"))
    assert info.value.retryable is retryable and info.value.status == status
    assert info.value.retry_after_s == 7.0


def test_a_body_that_is_not_json_is_an_error() -> None:
    with pytest.raises(LLMError, match="不是 JSON"):
        check_status(HttpResult(200, {}, "<html>"))


def test_the_api_key_is_not_in_the_body() -> None:
    for provider, name in (
        (AnthropicProvider, "anthropic"),
        (OpenAIChatProvider, "openai_chat"),
        (OpenAIResponsesProvider, "openai_responses"),
    ):
        t = Recorder(ok(name))
        provider("https://x", "SECRET-KEY", transport=t).complete(conversation())  # type: ignore[operator]
        assert "SECRET-KEY" not in json.dumps(t.calls[0]["body"])
