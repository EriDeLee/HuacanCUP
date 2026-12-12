"""智能体的共同部分（PLAN §6）：提示词文件、输出 Schema、必须写 rationale、只返回结构化结果。

一个智能体 = prompts/<role>.md + 输出的 pydantic 模型 + 可用工具清单 + 模型档位。
它不写文件、不改 spec、不判定通过：
- 输出里出现 passed / pass / verdict / approved 这类「宣布通过」的字段，在交给编排器之前就被删掉，
  并记一条 warning（AGENTS.md 原则 1）。输出 Schema 本身也不含这些字段。
- 补丁要动 /spec_sha256 的，同样丢掉并记 warning（spec 冻结后智能体不能改，原则 2）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from eda_agent.config import REPO_ROOT, Tier
from eda_agent.llm.client import CallResult, LLMClient
from eda_agent.llm.types import Message, ToolCall, ToolSpec
from eda_agent.trace import TraceWriter

PROMPTS_DIR = REPO_ROOT / "prompts"

# 智能体不能写的「判定」字段：出现在输出的任何一层都删掉
VERDICT_KEYS = frozenset({"passed", "pass", "verdict", "approved", "gate_passed", "all_passed"})


def prompt_text(role: str) -> str:
    return (PROMPTS_DIR / f"{role}.md").read_text(encoding="utf-8")


def prompt_hashes() -> dict[str, str]:
    """每个提示词文件的 sha256，记进每次运行（review-queue P1 第 9 条）。"""
    return {
        p.stem: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(PROMPTS_DIR.glob("*.md"))
    }


def strip_verdicts(
    value: Any, path: str = "", keys: frozenset[str] = VERDICT_KEYS
) -> tuple[Any, list[str]]:
    """删掉任何一层里的判定字段（keys），返回（干净的值，被删的路径）。"""
    removed: list[str] = []
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            here = f"{path}/{key}"
            if key in keys:
                removed.append(here)
                continue
            clean, more = strip_verdicts(item, here, keys)
            out[key] = clean
            removed += more
        return out, removed
    if isinstance(value, list):
        items = []
        for i, item in enumerate(value):
            clean, more = strip_verdicts(item, f"{path}/{i}", keys)
            items.append(clean)
            removed += more
        return items, removed
    return value, removed


def strip_forbidden_patch_ops(
    patch: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """智能体的设计补丁不能动 spec_sha256（spec 冻结后不可改）。"""
    kept, dropped = [], []
    for op in patch:
        target = str(op.get("path", ""))
        source = str(op.get("from") or "")
        if (
            target.startswith("/spec_sha256")
            or source.startswith("/spec_sha256")
            or target == ""
            or (op.get("op") in ("move", "copy") and not source)
        ):
            dropped.append(f"{op.get('op')} {target}")
        else:
            kept.append(op)
    return kept, dropped


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(by_alias=True, mode="validation")
    return schema


def pydantic_errors(model: type[BaseModel]) -> Callable[[Any], list[str]]:
    def check(value: Any) -> list[str]:
        try:
            model.model_validate(value)
        except ValidationError as exc:
            return [
                f"{'.'.join(str(x) for x in e['loc']) or '（根）'}: {e['msg']}"
                for e in exc.errors(include_url=False)[:10]
            ]
        return []

    return check


@dataclass
class ToolBox:
    """智能体可以调用的只读工具：名字 → (说明, 输入 Schema, 实现)。实现由编排器给出。"""

    tools: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], Any]]] = field(
        default_factory=dict
    )
    remaining: int = 6

    def add(
        self,
        name: str,
        description: str,
        schema: dict[str, Any],
        func: Callable[[dict[str, Any]], Any],
    ) -> None:
        self.tools[name] = (description, schema, func)

    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(ToolSpec(n, d, s) for n, (d, s, _) in self.tools.items())

    def handle(self, call: ToolCall) -> str:
        if self.remaining <= 0:
            return '{"error":"工具次数已用完，请给出最终结果"}'
        self.remaining -= 1
        entry = self.tools.get(call.name)
        if entry is None:
            return json.dumps({"error": f"没有工具 {call.name}"}, ensure_ascii=False)
        try:
            Draft202012Validator(entry[1]).validate(call.arguments)
            result = entry[2](call.arguments)
        except Exception as exc:  # 工具出错如实告诉模型，不让整次调用崩掉
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return text[:20000]


@dataclass
class AgentRun[Output: BaseModel]:
    output: Output
    call: CallResult
    warnings: list[str]


@dataclass
class Agent[Output: BaseModel]:
    """role：提示词文件名，也是 trace 里的 agent 名。"""

    role: str
    output_model: type[Output]
    tier: Tier
    forbidden: frozenset[str] = VERDICT_KEYS

    def run(
        self,
        client: LLMClient,
        payload: Mapping[str, Any],
        *,
        tools: ToolBox | None = None,
        branch: int | None = None,
        trace: TraceWriter | None = None,
        max_tool_rounds: int = 6,
        extra_validate: Callable[[Any], list[str]] | None = None,
    ) -> AgentRun[Output]:
        check = pydantic_errors(self.output_model)
        warnings: list[str] = []

        def clean(value: Any) -> Any:
            # 必须先过滤再校验，否则 extra="forbid" 会把越权字段当成格式错误，白花一次重试。
            data, removed = strip_verdicts(value, keys=self.forbidden)
            if self.role in ("schematic", "layout") and isinstance(data, dict):
                ops = data.get("patch")
                if isinstance(ops, list) and all(isinstance(op, dict) for op in ops):
                    data["patch"], dropped = strip_forbidden_patch_ops(ops)
                    removed.extend(dropped)
            for path in removed:
                warning = f"{self.role} 的输出里有不许它写的字段或操作，已丢弃：{path}"
                warnings.append(warning)
                if trace is not None:
                    trace.emit("warning", message=warning, agent=self.role, branch=branch)
            return data

        def validate(value: Any) -> list[str]:
            errors = check(value)
            if not errors and extra_validate is not None:
                errors = extra_validate(value)
            return errors

        result = client.call(
            agent=self.role,
            tier=self.tier,
            system=prompt_text(self.role),
            messages=[
                Message(
                    "user",
                    "输入（JSON）：\n" + json.dumps(payload, ensure_ascii=False, indent=1),
                )
            ],
            output_schema=schema_for(self.output_model),
            schema_name=self.role,
            tools=tools.specs() if tools else (),
            tool_handler=tools.handle if tools else None,
            max_tool_rounds=max_tool_rounds,
            branch=branch,
            normalize=clean,
            validate=validate,
        )
        return AgentRun(self.output_model.model_validate(result.value), result, warnings)


def load_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
