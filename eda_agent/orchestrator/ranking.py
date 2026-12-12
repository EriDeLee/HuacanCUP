"""ranking.json 的格式（PLAN §1.2、§5.4、ADR-0016）。
汇合选优的计算在 swarm.py（第 10 节），这里只定格式。

名次只由程序算（score 和 rank 由 swarm.py 写）；ReviewAgent 只能填 eliminated_reason，
用户在 S9 改选只写 user_choice，程序算的名次不改。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

GateName = Literal["static", "sim", "drc"]


class BranchMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    margins: dict[str, float] = Field(
        default_factory=dict, description="G2 每条验收标准的有符号相对余量（PLAN §5.3）"
    )
    board_area_mm2: float | None = Field(default=None, ge=0)
    bom_cost_cny: float | None = Field(default=None, ge=0, description="来自器件表，可能是估计")
    inventory_share: float | None = Field(
        default=None, ge=0, le=1, description="库存件占比（按器件数）"
    )


class BranchEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: int = Field(ge=0)
    topology: str = Field(description="方案智能体给的拓扑名")
    strategy: str = Field(description="选型策略：inventory / jlc_basic / min_area")
    topology_fingerprint: str = ""
    bom_fingerprint: str = ""
    merged_into: int | None = Field(default=None, description="指纹重复被合并到哪一路")
    gates: dict[GateName, bool | None] = Field(
        default_factory=dict, description="每个 Gate 最后一次的结果；None = 没跑到"
    )
    failed_findings: list[str] = Field(
        default_factory=list, description="没过的 finding（gate:id），不得隐瞒"
    )
    status: Literal["passed_all", "failed", "stopped", "merged"] = "failed"
    stop_reason: str = ""
    metrics: BranchMetrics = BranchMetrics()
    score: float | None = Field(default=None, description="程序按权重算的分数；没全过的路为 None")
    rank: int | None = Field(default=None, ge=1, description="程序算的名次，1 是胜出")
    eliminated_reason: str = Field(
        default="", description="ReviewAgent 写的淘汰理由（只给被淘汰的路）"
    )
    cost_usd: float = Field(default=0.0, ge=0)


class UserChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: int = Field(ge=0)
    at: str = Field(description="ISO 时间")
    note: str = ""


class Ranking(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    weights: dict[str, float] = Field(
        default_factory=dict, description="排名权重（运行前固定，来自 config.yaml）"
    )
    exchange: Literal["on", "off"] = "on"
    winner: int | None = Field(
        default=None, description="程序选出的胜出路；一路都没全过时为当前最好"
    )
    all_failed: bool = Field(default=False, description="一路都没全过：winner 是「当前最好」")
    branches: list[BranchEntry] = Field(default_factory=list)
    user_choice: UserChoice | None = None


def ranking_json_schema() -> dict[str, Any]:
    schema = Ranking.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "ranking.schema.json"
    return schema


EXAMPLE = Ranking(
    run_id="run-20261111-090000",
    weights={"margin": 0.4, "area": 0.2, "cost": 0.2, "inventory": 0.2},
    winner=0,
    branches=[
        BranchEntry(
            branch=0,
            topology="比较器 + MOSFET",
            strategy="inventory",
            gates={"static": True, "sim": True, "drc": True},
            status="passed_all",
            metrics=BranchMetrics(
                margins={"A1": 0.35}, board_area_mm2=1200, bom_cost_cny=12.5, inventory_share=0.6
            ),
            score=0.71,
            rank=1,
        ),
        BranchEntry(
            branch=1,
            topology="专用保护芯片",
            strategy="jlc_basic",
            gates={"static": True, "sim": False, "drc": None},
            failed_findings=["sim:A1"],
            status="failed",
            eliminated_reason="G2 的 A1 切断时间 4.2 ms 超过 1 ms",
        ),
    ],
)
