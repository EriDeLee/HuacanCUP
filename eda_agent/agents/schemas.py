"""各智能体的输出格式（PLAN §6）。都有 rationale；都没有 passed 之类的判定字段。

补丁一律是 RFC 6902 JSON Patch（操作的数组），由编排器用 ir/patch.py 应用并校验。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eda_agent.ir.spec import Spec


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rationale: str = Field(min_length=1, description="为什么这样做，会写进文档")


class PatchOp(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    op: Literal["add", "remove", "replace", "move", "copy", "test"]
    path: str
    value: Any = None
    from_: str | None = Field(default=None, alias="from")

    @model_validator(mode="after")
    def _required_keys(self) -> PatchOp:
        if self.op in ("add", "replace", "test") and "value" not in self.model_fields_set:
            raise ValueError(f"{self.op} 缺少 value")
        if self.op in ("move", "copy") and self.from_ is None:
            raise ValueError(f"{self.op} 缺少 from")
        return self

    def as_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"op": self.op, "path": self.path}
        if self.op in ("add", "replace", "test"):
            data["value"] = self.value
        if self.op in ("move", "copy"):
            data["from"] = self.from_
        return data


# ---------------------------------------------------------------- S0 需求


class RequirementOut(_Out):
    spec: Spec = Field(description="spec 草案，frozen_sha256 留 null")
    questions: list[str] = Field(
        default_factory=list, max_length=3, description="需要用户确认的问题，最多 3 个"
    )


# ---------------------------------------------------------------- S2 方案


class BlockPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    purpose: str = Field(min_length=1)


class Topology(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="简短的拓扑名，如「比较器 + 低边 MOSFET」")
    principle: str = Field(min_length=1, description="工作原理，一两句")
    blocks: list[BlockPlan] = Field(min_length=1)
    key_parts: list[str] = Field(
        default_factory=list,
        description="关键器件的类别（器件表的 category），如 comparator、mosfet_n",
    )
    tradeoffs: str = Field(min_length=1, description="成本、精度、面积、焊接难度上的取舍")
    differs_by: str = Field(
        default="", description="和其他拓扑明显不同在哪（多路时用作差异约束，ADR-0016）"
    )


class ArchitectOut(_Out):
    topologies: list[Topology] = Field(min_length=1, max_length=5)


# ---------------------------------------------------------------- S3 选型


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    block: str
    role: str = Field(min_length=1, description="这个器件在块里干什么，如「低边开关」「采样电阻」")
    catalog_id: str = Field(min_length=1, description="器件表里的 id（只能从表里选）")
    value: str | None = Field(default=None, description="阻容感、连接器的值；其余器件不填")
    quantity: int = Field(default=1, ge=1)
    why: str = Field(min_length=1)


class SelectorOut(_Out):
    selections: list[Selection] = Field(min_length=1)


# ---------------------------------------------------------------- S4 原理图


class SchematicOut(_Out):
    patch: list[PatchOp] = Field(
        min_length=1,
        description="对 design.json 的 JSON Patch；第一次用 replace 写入 nets",
    )


# ---------------------------------------------------------------- S6 诊断


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    acceptance: str = Field(description="对哪条验收标准追加探针")
    signals: list[str] = Field(min_length=1, max_length=8, description="V(网络) 或 I(位号) 形式")


class DiagnoseOut(_Out):
    root_cause: str = Field(min_length=1, description="根因假设（是假设，不是结论）")
    evidence: list[str] = Field(default_factory=list, description="依据：引用 finding 编号和数值")
    back_to: Literal["S2", "S3", "S4"] = Field(
        description="回到哪个阶段：S4 改连接或参数；S3 换器件；S2 拓扑本身不行"
    )
    suggestions: list[str] = Field(min_length=1, description="给下一个智能体的具体修改建议")


# ---------------------------------------------------------------- S7 版图


class LayoutOut(_Out):
    patch: list[PatchOp] = Field(
        default_factory=list,
        description="只能改 /board 下面的字段（线宽、间距、网络类、摆放提示、板尺寸）",
    )
    give_up: bool = Field(
        default=False, description="认为调规则、摆放、板尺寸都解决不了（例如板子太小放不下）"
    )


# ---------------------------------------------------------------- S10 文档、S7b/S10 总审


class DocOut(_Out):
    readme_md: str = Field(min_length=1, description="README.md 全文：原理说明、设计取舍、风险")
    bringup_md: str = Field(min_length=1, description="bringup.md：上电步骤和每步期望读数")


class Risk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: str = Field(min_length=1)
    why: str = Field(min_length=1)
    suggested_check: str = ""


class Elimination(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: int = Field(ge=0)
    reason: str = Field(min_length=1)


class ReviewOut(_Out):
    """只能新增风险 / 未验证项、写淘汰理由。不能改名次，不能宣布通过（PLAN §6）。"""

    risks: list[Risk] = Field(default_factory=list)
    eliminations: list[Elimination] = Field(default_factory=list)
