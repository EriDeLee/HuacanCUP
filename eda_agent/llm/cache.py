"""模型调用的磁盘缓存（PLAN §3.1 第 4 点）：一个请求一个 JSON 文件，不用数据库。

key = 规范化请求的 sha256：供应商种类、地址、模型、系统提示、消息、工具、输出 Schema、
max_tokens、温度，按键排序后序列化（不含密钥）。缓存不跨路共享时，key 里再加上路号（D44）。
写文件先写临时文件再改名，进程中途被打断也不会留下半个文件。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from eda_agent.llm.types import ProviderRequest, ProviderResponse


def canonical(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_key(
    provider_kind: str, base_url: str, request: ProviderRequest, scope: str = ""
) -> str:
    payload = {
        "provider": provider_kind,
        "base_url": base_url.rstrip("/"),
        "request": request.to_json(),
        "scope": scope,
    }
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


class DiskCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"

    def get(self, key: str) -> ProviderResponse | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return ProviderResponse.from_json(data["response"])

    def put(self, key: str, request: ProviderRequest, response: ProviderResponse) -> Path:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(
                {"key": key, "request": request.to_json(), "response": response.to_json()},
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, path)
        return path
