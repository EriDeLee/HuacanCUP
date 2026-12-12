"""运行事件流 runs/<id>/trace.jsonl：每行一个 JSON 事件，格式见 schemas/trace.schema.json。

网页回放完全依赖这个文件；改字段时要同步改 schema 和回放代码。

每条事件都带 branch（M3，D46）：调用方没给时用这个 TraceWriter 的缺省值（共享阶段为 None）；
`for_branch(k)` 得到一个缺省写第 k 路、写同一个文件的写入器。
续跑时序号接着文件里最后一条往下数。
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _last_seq(path: Path) -> int:
    if not path.exists():
        return -1
    last = -1
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    last = max(last, int(json.loads(line).get("seq", -1)))
                except (ValueError, TypeError):
                    continue
    return last


class _Shared:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.seq = _last_seq(path) + 1


class TraceWriter:
    """只追加写；每写一行立即 flush，进程中途退出也不会丢已发生的事件。"""

    def __init__(
        self, path: Path, run_id: str, *, branch: int | None = None, _shared: _Shared | None = None
    ) -> None:
        self.path = path
        self.run_id = run_id
        self.branch = branch
        path.parent.mkdir(parents=True, exist_ok=True)
        self._shared = _shared or _Shared(path)

    def for_branch(self, branch: int | None) -> TraceWriter:
        return TraceWriter(self.path, self.run_id, branch=branch, _shared=self._shared)

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]:
        with self._shared.lock:
            event: dict[str, Any] = {
                "ts": datetime.now(UTC).isoformat(),
                "run_id": self.run_id,
                "seq": self._shared.seq,
                "type": event_type,
                "branch": self.branch,
                **fields,
            }
            self._shared.seq += 1
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
                f.flush()
        return event


def read_trace(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                events.append(json.loads(line))
    return events
