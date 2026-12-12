"""LLM 调用的唯一入口（AGENTS.md）。

一次 `LLMClient.call(...)`：
1. 按档位（cheap / mid / strong）从 config.yaml 找到供应商和模型名，代码里不写模型名；
2. 规范化请求、算缓存 key；命中缓存就直接用，trace 里记一笔 cached、费用 0；
3. 否则发请求：网络错误、限流（429）、5xx 退避重试；其余 4xx 直接失败；
4. 要结构化输出时，从回答里取 JSON、按 Schema 校验；不合格把错误原样告诉模型重来，
   最多 3 次（AGENTS.md），每次尝试都进 trace；
5. 按 config.yaml 的单价算费用，交给 Ledger 累计（state.json），写 llm_call 和 cost 事件；
6. 返回解析好的结构化结果、token 用量、费用、原始响应。

工具调用（模型要读数据）走 `call` 的 tools + tool_handler：模型请求工具，编排器执行、把结果交回去，
直到模型给出最终回答；工具轮数有上限。工具本身由调用方（编排器）实现，模型不直接跑命令。
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from eda_agent.config import LlmConfig, Price, ProviderConfig, Tier
from eda_agent.llm.cache import DiskCache, request_key
from eda_agent.llm.providers import (
    AnthropicProvider,
    OpenAIChatProvider,
    OpenAIResponsesProvider,
    Provider,
    assistant_message,
)
from eda_agent.llm.types import (
    BudgetExceeded,
    LLMError,
    Message,
    ProviderRequest,
    ProviderResponse,
    StructuredOutputError,
    ToolCall,
    ToolSpec,
    Usage,
)
from eda_agent.trace import TraceWriter

ToolHandler = Callable[[ToolCall], str]


class Ledger(Protocol):
    """记账：每次调用的费用交给它，它负责累计（state.json）并在超限时拒绝。"""

    def spent_usd(self) -> float: ...

    def add(self, usd: float, branch: int | None) -> None: ...

    def limit_usd(self) -> float: ...


@dataclass
class MemoryLedger:
    limit: float = float("inf")
    total: float = 0.0
    by_branch: dict[str, float] = field(default_factory=dict)

    def spent_usd(self) -> float:
        return self.total

    def add(self, usd: float, branch: int | None) -> None:
        self.total += usd
        key = "shared" if branch is None else str(branch)
        self.by_branch[key] = self.by_branch.get(key, 0.0) + usd

    def limit_usd(self) -> float:
        return self.limit


def cost_usd(usage: Usage, price: Price | None) -> float:
    if price is None:
        return 0.0
    cached = price.cached_input if price.cached_input is not None else price.input
    write = price.cache_write if price.cache_write is not None else price.input
    return (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cached_input_tokens * cached
        + usage.cache_write_tokens * write
    ) / 1_000_000


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """从回答里取 JSON：整段就是 JSON，或者在 ```json 代码块里，或者第一个 { 到最后一个 }。"""
    stripped = text.strip()
    candidates = [stripped]
    candidates += [m.group(1).strip() for m in _FENCE.finditer(text)]
    start, end = stripped.find("{"), stripped.rfind("}")
    if 0 <= start < end:
        candidates.append(stripped[start : end + 1])
    last: ValueError | None = None
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError as exc:
            last = exc
    raise ValueError(f"回答里没有能解析的 JSON（{last}）")


def schema_errors(schema: dict[str, Any], value: Any, limit: int = 10) -> list[str]:
    validator = Draft202012Validator(schema)
    out = []
    for error in sorted(validator.iter_errors(value), key=lambda e: list(e.path)):
        where = "/".join(str(p) for p in error.path) or "（根）"
        out.append(f"{where}: {error.message}")
        if len(out) >= limit:
            break
    return out


@dataclass(frozen=True)
class CallResult:
    """value：结构化结果（给了 output_schema 时）或文本；raw：最后一次原始响应。"""

    value: Any
    text: str
    usage: Usage
    cost_usd: float
    cached: bool
    attempts: int
    raw: dict[str, Any]
    messages: tuple[Message, ...]


def make_provider(
    cfg: ProviderConfig, api_key: str, timeout_s: float, transport: Any = None
) -> Provider:
    extra: dict[str, Any] = {} if transport is None else {"transport": transport}
    if cfg.kind == "anthropic":
        return AnthropicProvider(
            base_url=cfg.base_url,
            api_key=api_key,
            api_version=cfg.anthropic_version,
            auth=cfg.auth,
            structured=cfg.structured,
            timeout_s=timeout_s,
            **extra,
        )
    if cfg.kind == "openai_chat":
        return OpenAIChatProvider(
            base_url=cfg.base_url,
            api_key=api_key,
            structured=cfg.structured,
            max_tokens_field=cfg.max_tokens_field,
            timeout_s=timeout_s,
            **extra,
        )
    return OpenAIResponsesProvider(
        base_url=cfg.base_url,
        api_key=api_key,
        structured=cfg.structured,
        timeout_s=timeout_s,
        **extra,
    )


def missing_keys(cfg: LlmConfig, environ: Mapping[str, str] | None = None) -> list[str]:
    """档位用到的供应商里，哪些环境变量没设（只看有没有，不读出值）。"""
    env = os.environ if environ is None else environ
    used = {t.provider for t in cfg.tiers.values()}
    return sorted(
        {cfg.providers[p].api_key_env for p in used if p in cfg.providers}
        - {k for k in env if env.get(k)}
    )


class LLMClient:
    def __init__(
        self,
        cfg: LlmConfig,
        *,
        providers: Mapping[str, Provider] | None = None,
        environ: Mapping[str, str] | None = None,
        trace: TraceWriter | None = None,
        ledger: Ledger | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.cfg = cfg
        self.trace = trace
        self.ledger = ledger or MemoryLedger()
        self.sleep = sleep
        self.rng = rng or random.Random(0)
        self.cache = DiskCache(cfg.cache.dir) if cfg.cache.enabled else None
        self._environ = os.environ if environ is None else environ
        self._providers: dict[str, Provider] = dict(providers or {})

    # ---------------------------------------------------------------- 供应商
    def provider(self, name: str) -> Provider:
        if name not in self._providers:
            pcfg = self.cfg.providers.get(name)
            if pcfg is None:
                raise LLMError(f"config.yaml 的 llm.providers 里没有 {name}")
            key = self._environ.get(pcfg.api_key_env, "")
            if not key:
                raise LLMError(f"环境变量 {pcfg.api_key_env} 没有设置（供应商 {name}）")
            self._providers[name] = make_provider(pcfg, key, self.cfg.timeout_s)
        return self._providers[name]

    def _provider_identity(self, name: str) -> tuple[str, str]:
        pcfg = self.cfg.providers.get(name)
        if pcfg is None:
            return name, ""
        return pcfg.kind, pcfg.base_url

    # ---------------------------------------------------------------- 一次请求（含退避重试和缓存）
    def _send(
        self, provider_name: str, request: ProviderRequest, *, agent: str, branch: int | None
    ) -> tuple[ProviderResponse, bool, float]:
        kind, base_url = self._provider_identity(provider_name)
        scope = "" if self.cfg.cache.share_across_branches or branch is None else f"b{branch}"
        if pcfg := self.cfg.providers.get(provider_name):
            scope += f":{pcfg.structured}"
        key = request_key(kind, base_url, request, scope)
        if self.cache is not None:
            hit = self.cache.get(key)
            if hit is not None:
                self._emit_call(agent, branch, provider_name, request, hit, key, True, 0.0, 0)
                return hit, True, 0.0
        if self.ledger.spent_usd() >= self.ledger.limit_usd():
            raise BudgetExceeded(self.ledger.spent_usd(), self.ledger.limit_usd())
        provider = self.provider(provider_name)
        retry = self.cfg.retry
        for attempt in range(1, retry.attempts + 1):
            started = time.monotonic()
            try:
                response = provider.complete(request)
            except LLMError as exc:
                self._emit_error(agent, branch, provider_name, request, exc, attempt)
                if not exc.retryable or attempt == retry.attempts:
                    raise
                delay = min(retry.max_delay_s, retry.base_delay_s * 2 ** (attempt - 1))
                delay = max(delay * (0.5 + self.rng.random()), exc.retry_after_s or 0.0)
                self.sleep(delay)
                continue
            price = self.cfg.prices.get(request.model)
            usd = cost_usd(response.usage, price)
            self.ledger.add(usd, branch)
            elapsed = time.monotonic() - started
            self._emit_call(
                agent, branch, provider_name, request, response, key, False, usd, attempt, elapsed
            )
            if self.trace is not None:
                self.trace.emit(
                    "cost",
                    branch=branch,
                    agent=agent,
                    model=request.model,
                    usd=round(usd, 6),
                    total_usd=round(self.ledger.spent_usd(), 6),
                    priced=price is not None,
                )
            if self.cache is not None:
                self.cache.put(key, request, response)
            return response, False, usd
        raise AssertionError("unreachable")

    def _emit_call(
        self,
        agent: str,
        branch: int | None,
        provider: str,
        request: ProviderRequest,
        response: ProviderResponse,
        key: str,
        cached: bool,
        usd: float,
        attempt: int,
        elapsed: float = 0.0,
    ) -> None:
        if self.trace is None:
            return
        self.trace.emit(
            "llm_call",
            branch=branch,
            agent=agent,
            provider=provider,
            model=request.model,
            cached=cached,
            cache_key=key,
            http_attempt=attempt,
            usage=response.usage.to_json(),
            usd=round(usd, 6),
            stop=response.stop,
            duration_s=round(elapsed, 3),
            tool_calls=[c.name for c in response.tool_calls],
        )

    def _emit_error(
        self,
        agent: str,
        branch: int | None,
        provider: str,
        request: ProviderRequest,
        exc: LLMError,
        attempt: int,
    ) -> None:
        if self.trace is None:
            return
        self.trace.emit(
            "llm_error",
            branch=branch,
            agent=agent,
            provider=provider,
            model=request.model,
            http_attempt=attempt,
            status=exc.status,
            retryable=exc.retryable,
            message=str(exc)[:500],
        )

    # ---------------------------------------------------------------- 对外：一次智能体调用
    def call(
        self,
        *,
        agent: str,
        tier: Tier,
        system: str,
        messages: list[Message],
        output_schema: dict[str, Any] | None = None,
        schema_name: str = "result",
        tools: tuple[ToolSpec, ...] = (),
        tool_handler: ToolHandler | None = None,
        max_tool_rounds: int = 8,
        branch: int | None = None,
        normalize: Callable[[Any], Any] | None = None,
        validate: Callable[[Any], list[str]] | None = None,
    ) -> CallResult:
        """validate：Schema 之外的本地检查（例如 pydantic 模型），返回错误列表；
        有错误同样算一次失败尝试。"""
        tier_cfg = self.cfg.tiers.get(tier)
        if tier_cfg is None:
            raise LLMError(f"config.yaml 的 llm.tiers 里没有档位 {tier}")
        system_text = system
        if output_schema is not None:
            system_text += (
                "\n\n最终回答只输出一个 JSON 对象，符合下面的 JSON Schema，不要输出别的文字：\n"
                + json.dumps(output_schema, ensure_ascii=False)
            )
        history = list(messages)
        total = Usage()
        total_usd = 0.0
        all_cached = True
        attempts = 0
        tool_rounds = 0
        last: ProviderResponse | None = None
        while True:
            request = ProviderRequest(
                model=tier_cfg.model,
                system=system_text,
                messages=tuple(history),
                tools=tools,
                output_schema=output_schema,
                schema_name=schema_name,
                max_tokens=tier_cfg.max_tokens,
            )
            response, cached, usd = self._send(
                tier_cfg.provider, request, agent=agent, branch=branch
            )
            last = response
            total = total + (Usage() if cached else response.usage)
            total_usd += usd
            all_cached = all_cached and cached
            if response.stop in ("max_tokens", "refusal", "other"):
                raise LLMError(f"{agent} 未得到完整回答：{response.stop}")
            if response.tool_calls:
                if tool_handler is None:
                    raise LLMError(f"{agent} 请求了工具，但这次调用没有提供工具")
                tool_rounds += 1
                history.append(assistant_message(response))
                for call in response.tool_calls:
                    if tool_rounds > max_tool_rounds:
                        result = f"工具调用已达上限 {max_tool_rounds} 轮，请直接给出最终回答。"
                    else:
                        result = tool_handler(call)
                    if self.trace is not None:
                        self.trace.emit(
                            "agent_tool",
                            branch=branch,
                            agent=agent,
                            tool=call.name,
                            arguments=call.arguments,
                            result_chars=len(result),
                        )
                    history.append(
                        Message(
                            role="tool",
                            content=result,
                            tool_call_id=call.id,
                            tool_name=call.name,
                        )
                    )
                if tool_rounds > max_tool_rounds + 1:
                    raise LLMError(f"{agent} 超过工具调用上限 {max_tool_rounds} 轮仍不停")
                continue
            if output_schema is None:
                return CallResult(
                    response.text,
                    response.text,
                    total,
                    total_usd,
                    all_cached,
                    1,
                    response.raw,
                    tuple(history),
                )
            attempts += 1
            errors: list[str]
            value: Any = None
            try:
                value = extract_json(response.text)
                if normalize is not None:
                    value = normalize(value)
                errors = schema_errors(output_schema, value)
                if not errors and validate is not None:
                    errors = validate(value)
            except ValueError as exc:
                errors = [str(exc)]
            if self.trace is not None:
                self.trace.emit(
                    "structured_attempt",
                    branch=branch,
                    agent=agent,
                    attempt=attempts,
                    ok=not errors,
                    errors=errors[:10],
                )
            if not errors:
                return CallResult(
                    value,
                    response.text,
                    total,
                    total_usd,
                    all_cached,
                    attempts,
                    response.raw,
                    tuple(history),
                )
            if attempts >= self.cfg.structured_attempts:
                raise StructuredOutputError(
                    f"{agent} 的输出 {attempts} 次都不符合 Schema：{errors[:3]}",
                    body=response.text[-2000:],
                )
            history.append(assistant_message(response))
            history.append(
                Message(
                    role="user",
                    content="上面的输出不符合要求，错误如下，请改正后只输出完整的 JSON：\n"
                    + "\n".join(f"- {e}" for e in errors),
                )
            )
        raise AssertionError(f"unreachable {last}")
