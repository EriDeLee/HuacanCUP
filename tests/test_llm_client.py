"""LLMClient：结构化输出重试、退避重试、计费、缓存、工具调用、trace。
全部用 FakeProvider，不联网。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from eda_agent.config import LlmConfig, ProviderConfig, TierConfig
from eda_agent.llm.client import LLMClient, MemoryLedger, cost_usd, extract_json, missing_keys
from eda_agent.llm.fake import FakeProvider, json_response, text_response, tool_response
from eda_agent.llm.types import (
    BudgetExceeded,
    LLMError,
    Message,
    StructuredOutputError,
    ToolSpec,
    Usage,
)
from eda_agent.trace import TraceWriter, read_trace

SCHEMA = {
    "type": "object",
    "properties": {"value": {"type": "integer"}, "rationale": {"type": "string"}},
    "required": ["value", "rationale"],
}


def config(tmp_path: Path, **llm: Any) -> LlmConfig:
    return LlmConfig.model_validate(
        {
            "providers": {
                "p": {"kind": "anthropic", "base_url": "https://x", "api_key_env": "TEST_KEY"}
            },
            "tiers": {
                "strong": {"provider": "p", "model": "m-strong"},
                "cheap": {"provider": "p", "model": "m-cheap"},
            },
            "prices": {"m-strong": {"input": 3.0, "output": 15.0, "cached_input": 0.3}},
            "retry": {"attempts": 3, "base_delay_s": 1, "max_delay_s": 10},
            "cache": {"enabled": True, "dir": str(tmp_path / "cache")},
        }
        | llm
    )


def client(
    tmp_path: Path, fake: FakeProvider, *, ledger: MemoryLedger | None = None, **llm: Any
) -> tuple[LLMClient, list[float]]:
    sleeps: list[float] = []
    c = LLMClient(
        config(tmp_path, **llm),
        providers={"p": fake},
        trace=TraceWriter(tmp_path / "trace.jsonl", "t"),
        ledger=ledger,
        sleep=sleeps.append,
    )
    return c, sleeps


def ask(c: LLMClient, text: str = "hi", **kw: Any) -> Any:
    return c.call(
        agent="test",
        tier="strong",
        system="sys",
        messages=[Message("user", text)],
        output_schema=SCHEMA,
        **kw,
    )


def events(tmp_path: Path, kind: str) -> list[dict[str, Any]]:
    return [e for e in read_trace(tmp_path / "trace.jsonl") if e["type"] == kind]


def test_a_valid_answer_comes_back_parsed_with_usage_and_cost(tmp_path: Path) -> None:
    fake = FakeProvider.from_json(
        [json_response({"value": 3, "rationale": "r"}, input_tokens=1000, output_tokens=100)]
    )
    c, _ = client(tmp_path, fake)
    result = ask(c)
    assert result.value == {"value": 3, "rationale": "r"}
    assert result.usage == Usage(1000, 100)
    assert result.cost_usd == pytest.approx((1000 * 3 + 100 * 15) / 1e6)
    assert result.attempts == 1 and not result.cached
    assert fake.requests[0].model == "m-strong", "模型名来自 config 的档位"
    assert "JSON Schema" in fake.requests[0].system


def test_schema_failures_are_retried_with_the_errors_and_each_attempt_is_traced(
    tmp_path: Path,
) -> None:
    fake = FakeProvider.from_json(
        [
            text_response("not json"),
            json_response({"value": "three", "rationale": "r"}),
            json_response({"value": 3, "rationale": "r"}),
        ]
    )
    c, _ = client(tmp_path, fake)
    result = ask(c)
    assert result.value["value"] == 3 and result.attempts == 3
    # 第 2 次请求里带着第 1 次的错误
    retry_text = fake.requests[1].messages[-1].content
    assert "不符合要求" in retry_text and "JSON" in retry_text
    assert "value" in fake.requests[2].messages[-1].content
    attempts = events(tmp_path, "structured_attempt")
    assert [a["ok"] for a in attempts] == [False, False, True]


def test_three_bad_answers_raise(tmp_path: Path) -> None:
    fake = FakeProvider.from_json([text_response("x")] * 3)
    c, _ = client(tmp_path, fake)
    with pytest.raises(StructuredOutputError, match="3 次"):
        ask(c)
    assert fake.remaining == 0


def test_a_local_validator_counts_as_a_failed_attempt(tmp_path: Path) -> None:
    fake = FakeProvider.from_json(
        [
            json_response({"value": -1, "rationale": "r"}),
            json_response({"value": 1, "rationale": "r"}),
        ]
    )
    c, _ = client(tmp_path, fake)
    result = ask(c, validate=lambda v: ["value 必须是正数"] if v["value"] < 0 else [])
    assert result.value["value"] == 1 and result.attempts == 2


def test_rate_limits_and_5xx_back_off_and_retry(tmp_path: Path) -> None:
    good = json_response({"value": 1, "rationale": "r"})
    fake = FakeProvider.from_json([good])
    fake.responses = [
        LLMError("HTTP 429", status=429, retryable=True, retry_after_s=5),
        LLMError("HTTP 503", status=503, retryable=True),
        *fake.responses,
    ]
    c, sleeps = client(tmp_path, fake)
    assert ask(c).value["value"] == 1
    assert len(sleeps) == 2 and sleeps[0] >= 5, "Retry-After 优先"
    errors = events(tmp_path, "llm_error")
    assert [e["status"] for e in errors] == [429, 503]


def test_4xx_is_not_retried(tmp_path: Path) -> None:
    fake = FakeProvider([LLMError("HTTP 400", status=400, retryable=False)])
    c, sleeps = client(tmp_path, fake)
    with pytest.raises(LLMError, match="400"):
        ask(c)
    assert sleeps == [] and len(fake.requests) == 1


def test_retries_stop_at_the_configured_count(tmp_path: Path) -> None:
    fake = FakeProvider([LLMError("net", retryable=True)] * 3)
    c, sleeps = client(tmp_path, fake)
    with pytest.raises(LLMError, match="net"):
        ask(c)
    assert len(fake.requests) == 3 and len(sleeps) == 2


def test_the_same_request_hits_the_disk_cache_at_zero_cost(tmp_path: Path) -> None:
    fake = FakeProvider.from_json([json_response({"value": 1, "rationale": "r"})])
    c, _ = client(tmp_path, fake)
    first = ask(c)
    second = ask(c)
    assert len(fake.requests) == 1
    assert second.cached and second.cost_usd == 0 and second.value == first.value
    calls = events(tmp_path, "llm_call")
    assert [e["cached"] for e in calls] == [False, True]
    assert calls[1]["usd"] == 0 and calls[0]["cache_key"] == calls[1]["cache_key"]
    assert len(events(tmp_path, "cost")) == 1, "命中缓存不记费用"


def test_cache_can_be_kept_per_branch(tmp_path: Path) -> None:
    good = json_response({"value": 1, "rationale": "r"})
    shared = FakeProvider.from_json([good, good])
    c, _ = client(tmp_path, shared)
    ask(c, branch=0)
    ask(c, branch=1)
    assert len(shared.requests) == 1, "缺省跨路共享"
    separate = FakeProvider.from_json([good, good])
    c2, _ = client(
        tmp_path / "b",
        separate,
        cache={"enabled": True, "dir": str(tmp_path / "c2"), "share_across_branches": False},
    )
    ask(c2, branch=0)
    ask(c2, branch=1)
    assert len(separate.requests) == 2


def test_a_different_request_misses_the_cache(tmp_path: Path) -> None:
    good = json_response({"value": 1, "rationale": "r"})
    fake = FakeProvider.from_json([good, good])
    c, _ = client(tmp_path, fake)
    ask(c, "a")
    ask(c, "b")
    assert len(fake.requests) == 2


def test_cost_goes_to_the_ledger_and_the_budget_stops_new_calls(tmp_path: Path) -> None:
    ledger = MemoryLedger(limit=0.004)
    good = json_response({"value": 1, "rationale": "r"}, input_tokens=1000, output_tokens=100)
    fake = FakeProvider.from_json([good, good])
    c, _ = client(tmp_path, fake, ledger=ledger)
    ask(c, "a", branch=0)
    assert ledger.by_branch == {"0": pytest.approx(0.0045)}
    with pytest.raises(BudgetExceeded):
        ask(c, "b")
    cost = events(tmp_path, "cost")[0]
    assert cost["branch"] == 0 and cost["priced"] is True


def test_unpriced_models_cost_zero_and_say_so(tmp_path: Path) -> None:
    fake = FakeProvider.from_json([json_response({"value": 1, "rationale": "r"})])
    c, _ = client(tmp_path, fake)
    c.call(
        agent="t", tier="cheap", system="s", messages=[Message("user", "x")], output_schema=SCHEMA
    )
    assert events(tmp_path, "cost")[0]["priced"] is False


def test_tool_calls_are_answered_by_the_handler_then_the_final_answer_is_parsed(
    tmp_path: Path,
) -> None:
    fake = FakeProvider.from_json(
        [
            tool_response("lookup", {"q": "x"}),
            json_response({"value": 7, "rationale": "from tool"}),
        ]
    )
    c, _ = client(tmp_path, fake)
    seen: list[str] = []

    def handler(call: Any) -> str:
        seen.append(call.name)
        return "42"

    result = ask(
        c,
        tools=(ToolSpec("lookup", "查", {"type": "object"}),),
        tool_handler=handler,
    )
    assert seen == ["lookup"] and result.value["value"] == 7
    second = fake.requests[1].messages
    assert second[-1].role == "tool" and second[-1].content == "42"
    assert events(tmp_path, "agent_tool")[0]["tool"] == "lookup"


def test_tool_rounds_are_capped(tmp_path: Path) -> None:
    fake = FakeProvider.from_json([tool_response("lookup", {})] * 5)
    c, _ = client(tmp_path, fake)
    with pytest.raises(LLMError, match="上限"):
        ask(
            c,
            tools=(ToolSpec("lookup", "查", {"type": "object"}),),
            tool_handler=lambda call: "x",
            max_tool_rounds=2,
        )


def test_trace_events_validate_against_the_schema(
    tmp_path: Path, trace_validator: Draft202012Validator
) -> None:
    fake = FakeProvider.from_json(
        [text_response("bad"), json_response({"value": 1, "rationale": "r"})]
    )
    fake.responses.insert(0, LLMError("HTTP 500", status=500, retryable=True))
    c, _ = client(tmp_path, fake)
    ask(c, branch=0)
    ask(c, branch=0)  # 命中缓存
    for event in read_trace(tmp_path / "trace.jsonl"):
        trace_validator.validate(event)


def test_missing_keys_names_the_variables_without_reading_them(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    assert missing_keys(cfg, {}) == ["TEST_KEY"]
    assert missing_keys(cfg, {"TEST_KEY": "x"}) == []
    with pytest.raises(LLMError, match="TEST_KEY"):
        LLMClient(cfg, environ={}).provider("p")


def test_cost_formula() -> None:
    cfg = LlmConfig.model_validate({"prices": {"m": {"input": 2, "output": 10}}})
    price = cfg.prices["m"]
    # 没写 cached_input / cache_write 时按 input 价算
    assert cost_usd(Usage(1_000_000, 0, 1_000_000, 0), price) == pytest.approx(4.0)
    assert cost_usd(Usage(0, 1_000_000), price) == pytest.approx(10.0)
    assert cost_usd(Usage(1, 1), None) == 0


@pytest.mark.parametrize(
    "text",
    ['{"a": 1}', 'here:\n```json\n{"a": 1}\n```', 'prefix {"a": 1} suffix'],
)
def test_json_is_found_in_common_wrappings(text: str) -> None:
    assert extract_json(text) == {"a": 1}


def test_config_has_no_model_names_in_code() -> None:
    """模型名只出现在 config.yaml（AGENTS.md）：eda_agent/ 下的 .py 里不许出现常见的模型名前缀。"""
    from eda_agent.config import REPO_ROOT

    bad = ("claude-", "gpt-", "deepseek-", "qwen-")
    for path in (REPO_ROOT / "eda_agent").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in bad:
            assert f'"{token}' not in text and f"'{token}" not in text, (path, token)


def test_provider_config_rejects_unknown_kinds() -> None:
    with pytest.raises(ValueError):
        ProviderConfig.model_validate({"kind": "gemini", "base_url": "x", "api_key_env": "K"})
    assert TierConfig(provider="p", model="m").max_tokens == 8192
