"""测试用的假供应商：按顺序回放录好的响应，不联网（AGENTS.md：单元测试不调用真实模型）。

录好的响应放在 tests/fixtures/llm/<名字>.json：
    {"responses": [ {"text": "...", "tool_calls": [...], "usage": {...}, "stop": "end"}, ... ]}
每个元素就是 ProviderResponse.to_json() 的格式（raw 可省略）。

RecordingProvider 包住一个真的供应商，把每次的响应追加写进这样一个文件，
用真实运行录下来以后，测试拿 FakeProvider 回放。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eda_agent.llm.providers import Provider
from eda_agent.llm.types import LLMError, ProviderRequest, ProviderResponse


@dataclass
class FakeProvider:
    responses: list[ProviderResponse | LLMError]
    name: str = "fake"
    requests: list[ProviderRequest] = field(default_factory=list)

    @classmethod
    def from_json(cls, items: Sequence[dict[str, Any]]) -> FakeProvider:
        return cls([ProviderResponse.from_json(item) for item in items])

    @classmethod
    def load(cls, path: Path) -> FakeProvider:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_json(data["responses"])

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        if len(self.requests) > len(self.responses):
            raise AssertionError(
                f"假供应商只录了 {len(self.responses)} 个响应，"
                f"第 {len(self.requests)} 次调用没有可回放的"
            )
        item = self.responses[len(self.requests) - 1]
        if isinstance(item, LLMError):
            raise item
        return item

    @property
    def remaining(self) -> int:
        return len(self.responses) - len(self.requests)


@dataclass
class RecordingProvider:
    inner: Provider
    path: Path
    name: str = "recording"

    def complete(self, request: ProviderRequest) -> ProviderResponse:
        response = self.inner.complete(request)
        data: dict[str, Any] = {"responses": []}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
        item = response.to_json()
        item.pop("raw", None)
        data["responses"].append(item)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        return response


def text_response(text: str, *, input_tokens: int = 100, output_tokens: int = 50) -> dict[str, Any]:
    """测试里手写响应用：一段文本回答。"""
    return {
        "text": text,
        "tool_calls": [],
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        "stop": "end",
    }


def json_response(value: Any, **usage: int) -> dict[str, Any]:
    return text_response(json.dumps(value, ensure_ascii=False), **usage)


def tool_response(name: str, arguments: dict[str, Any], call_id: str = "call_1") -> dict[str, Any]:
    return {
        "text": "",
        "tool_calls": [{"id": call_id, "name": name, "arguments": arguments}],
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "stop": "tool_use",
    }
