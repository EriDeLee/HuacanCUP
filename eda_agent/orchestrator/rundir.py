"""运行目录 runs/<run_id>/（PLAN §5.4）和断点续跑用的 state.json。

    runs/<run_id>/
      request.md                                用户原话
      spec.json / spec.md                       冻结的需求规格，各路共用
      branches/<k>/iterations/NN/design.json    第 k 路每次设计改动后的快照，NN 从 00 开始
      branches/<k>/iterations/NN/gates/*.json   这一版设计的检查报告
      branches/<k>/iterations/NN/notes.md       这一版是谁、为什么改的
      branches/<k>/sim/                         这一路的测试台 .cir、.raw、plots/
      branches/<k>/kicad/                       这一路的 KiCad 工程（每次 layout 重生成）
      ranking.json                              汇合选优的结果（格式见 orchestrator/ranking.py）
      final/                                    交付物
      logs/                                     外部工具的 stdout / stderr
      trace.jsonl                               事件流（schemas/trace.schema.json）
      state.json                                当前状态、每一路的回退计数和费用、总计

单路运行只有 branches/0/（ADR-0016）。M3 起 iterations/、kicad/ 都在 branches/<k>/ 下
（review-queue P6）。

设计只能通过 apply_patch（JSON Patch，PLAN §5.2）或 snapshot 改动，每次改动都留快照，
随时可以回滚。这里只负责把东西存好、记进事件流；「通过不通过」只由 eda_agent/gates/ 的代码给出
（AGENTS.md 原则 1）。
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from eda_agent.gates.report import GateReport
from eda_agent.ir.models import Design
from eda_agent.ir.patch import PatchResult, apply_design_patch, design_document
from eda_agent.trace import TraceWriter


class BranchState(BaseModel):
    """一路的状态。retries 的键是回退边（g1、g2、g3、layout……），每路各自计数（PLAN §4）。"""

    model_config = ConfigDict(extra="forbid")

    state: str = Field(default="S3", description="这一路当前所在的状态")
    iteration: int = Field(default=-1, description="最新快照的编号；-1 = 还没有快照")
    retries: dict[str, int] = Field(default_factory=dict)
    cost_usd: float = Field(default=0.0, ge=0)
    status: Literal["running", "done", "stopped", "merged"] = "running"
    stop_reason: str = ""
    data: dict[str, Any] = Field(
        default_factory=dict,
        description="编排器为续跑保存的这一路的中间结果（拓扑、策略、布线器序号…）",
    )


class RunState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    state: str = Field(default="S0", description="共享阶段当前所在的状态（PLAN §4 的 S0…S10）")
    done: list[str] = Field(default_factory=list, description="已完成的步骤，续跑时跳过")
    shared_cost_usd: float = Field(default=0.0, ge=0, description="共享阶段（S0–S2、汇合）的费用")
    cost_usd: float = Field(default=0.0, ge=0, description="全部路合计")
    branches: dict[str, BranchState] = Field(default_factory=dict)
    versions: dict[str, str] = Field(
        default_factory=dict,
        description="规则版本（review-queue P1 第 9 条）：spec、提示词、配置的 sha256",
    )
    data: dict[str, Any] = Field(default_factory=dict, description="共享阶段为续跑保存的中间结果")
    updated: str = ""

    def branch(self, k: int) -> BranchState:
        return self.branches.setdefault(str(k), BranchState())


def _write_atomic(path: Path, text: str) -> None:
    """先写临时文件再改名：进程中途被打断时，旧文件要么完整保留，要么已被完整替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


class RunDir:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.run_id = path.name
        self.trace = TraceWriter(path / "trace.jsonl", self.run_id)

    # ---------------------------------------------------------------- 建立、打开

    @classmethod
    def create(
        cls,
        runs_dir: Path,
        request: str,
        *,
        prefix: str = "run",
        now: datetime | None = None,
        branches: int = 1,
    ) -> RunDir:
        stamp = f"{prefix}-{(now or datetime.now()):%Y%m%d-%H%M%S}"
        path = runs_dir / stamp
        n = 2
        while path.exists():
            path = runs_dir / f"{stamp}-{n}"
            n += 1
        path.mkdir(parents=True)
        run = cls(path)
        for sub in ("final", "logs"):
            (path / sub).mkdir()
        state = RunState(run_id=run.run_id)
        for k in range(branches):
            run.ensure_branch(k)
            state.branch(k)
        _write_atomic(path / "request.md", request.rstrip("\n") + "\n")
        run.save_state(state)
        return run

    @classmethod
    def open(cls, path: Path) -> RunDir:
        """接着跑一个已有的运行（断点续跑）。"""
        if not (path / "state.json").exists():
            raise FileNotFoundError(f"{path} 不是运行目录（没有 state.json）")
        return cls(path)

    def ensure_branch(self, k: int) -> Path:
        for sub in ("iterations", "sim", "kicad"):
            (self.branch_dir(k) / sub).mkdir(parents=True, exist_ok=True)
        return self.branch_dir(k)

    def trace_of(self, k: int | None) -> TraceWriter:
        """写第 k 路（None = 共享阶段）的事件流写入器，写的是同一个 trace.jsonl。"""
        return self.trace.for_branch(k)

    # ---------------------------------------------------------------- 路径

    def branch_dir(self, k: int = 0) -> Path:
        return self.path / "branches" / str(k)

    def sim_dir_of(self, k: int = 0) -> Path:
        """第 k 路的仿真目录 branches/<k>/sim（测试台 .cir、.raw、plots/）。"""
        return self.branch_dir(k) / "sim"

    def kicad_dir_of(self, k: int = 0) -> Path:
        return self.branch_dir(k) / "kicad"

    @property
    def sim_dir(self) -> Path:
        """单路运行的仿真目录，也就是 branches/0/sim。"""
        return self.sim_dir_of(0)

    @property
    def kicad_dir(self) -> Path:
        return self.kicad_dir_of(0)

    @property
    def final_dir(self) -> Path:
        return self.path / "final"

    @property
    def logs_dir(self) -> Path:
        return self.path / "logs"

    @property
    def ranking_path(self) -> Path:
        return self.path / "ranking.json"

    # ---------------------------------------------------------------- 状态

    def state(self) -> RunState:
        return RunState.model_validate_json((self.path / "state.json").read_text(encoding="utf-8"))

    def save_state(self, state: RunState) -> None:
        state.cost_usd = round(
            state.shared_cost_usd + sum(b.cost_usd for b in state.branches.values()), 9
        )
        stamped = state.model_copy(update={"updated": datetime.now(UTC).isoformat()})
        _write_atomic(self.path / "state.json", stamped.model_dump_json(indent=2) + "\n")

    def update_state(self, **changes: Any) -> RunState:
        state = self.state().model_copy(update=changes)
        self.save_state(state)
        return self.state()

    # ---------------------------------------------------------------- 设计快照

    def iteration_dir(self, n: int, branch: int = 0) -> Path:
        return self.branch_dir(branch) / "iterations" / f"{n:02d}"

    def snapshot(
        self,
        design: Design,
        *,
        by: str,
        note: str = "",
        branch: int = 0,
        next_state: str | None = None,
    ) -> int:
        state = self.state()
        b = state.branch(branch)
        n = b.iteration + 1
        folder = self.iteration_dir(n, branch)
        folder.mkdir(parents=True, exist_ok=True)
        _write_atomic(folder / "design.json", _dump(design_document(design)))
        if note:
            _write_atomic(folder / "notes.md", note.rstrip("\n") + "\n")
        b.iteration = n
        if next_state is not None:
            state.done.append(state.state)
            state.state = b.state = next_state
        self.save_state(state)
        self.trace_of(branch).emit(
            "snapshot",
            iteration=n,
            by=by,
            path=str((folder / "design.json").relative_to(self.path).as_posix()),
        )
        return n

    def latest_iteration(self, branch: int = 0) -> int:
        return self.state().branch(branch).iteration

    def design_at(self, n: int, branch: int = 0) -> Design:
        text = (self.iteration_dir(n, branch) / "design.json").read_text(encoding="utf-8")
        return Design.model_validate_json(text)

    def latest_design(self, branch: int = 0) -> Design | None:
        n = self.latest_iteration(branch)
        return None if n < 0 else self.design_at(n, branch)

    def apply_patch(self, patch: Any, *, by: str, note: str = "", branch: int = 0) -> PatchResult:
        """把补丁应用到这一路的最新快照上；成功就存成新快照。不论成败都记进事件流，失败的错误原样记下。"""
        design = self.latest_design(branch)
        if design is None:
            raise RuntimeError("还没有设计快照，先用 snapshot 存第一版")
        result = apply_design_patch(design, patch)
        ops = len(patch) if isinstance(patch, list) else 0
        self.trace_of(branch).emit("patch", by=by, ok=result.ok, ops=ops, errors=result.errors)
        if result.design is not None:
            self.snapshot(result.design, by=by, note=note, branch=branch)
        return result

    # ---------------------------------------------------------------- 检查报告

    def record_gate(
        self,
        report: GateReport,
        iteration: int | None = None,
        *,
        branch: int = 0,
        name: str | None = None,
    ) -> Path:
        """写 branches/<k>/iterations/NN/gates/<name>.json，记一条 gate 事件。
        name 缺省是 report.gate；同一种检查跑几次（例如两个布线器的 DRC）时用不同的 name 区分。"""
        n = self.latest_iteration(branch) if iteration is None else iteration
        if n < 0:
            raise RuntimeError("还没有设计快照，检查报告没有地方放")
        folder = self.iteration_dir(n, branch) / "gates"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name or report.gate}.json"
        _write_atomic(path, _dump(report.model_dump(mode="json")))
        self.trace_of(branch).emit(
            "gate",
            gate=report.gate,
            name=name or report.gate,
            passed=report.passed,
            counts=report.counts,
            iteration=n,
            path=str(path.relative_to(self.path).as_posix()),
        )
        return path

    def gates_dir(self, branch: int = 0, iteration: int | None = None) -> Path:
        n = self.latest_iteration(branch) if iteration is None else iteration
        folder = self.iteration_dir(max(n, 0), branch) / "gates"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # ---------------------------------------------------------------- 费用（LLM 层的 Ledger）

    def ledger(self, limit_usd: float) -> RunLedger:
        return RunLedger(self, limit_usd)


class RunLedger:
    """把每次模型调用的费用记进 state.json：每一路一份，另有共享阶段和总计（review-queue P6 ④）。"""

    def __init__(self, run: RunDir, limit: float) -> None:
        self.run = run
        self.limit = limit

    def spent_usd(self) -> float:
        return self.run.state().cost_usd

    def limit_usd(self) -> float:
        return self.limit

    def add(self, usd: float, branch: int | None) -> None:
        state = self.run.state()
        if branch is None:
            state.shared_cost_usd += usd
        else:
            state.branch(branch).cost_usd += usd
        self.run.save_state(state)
