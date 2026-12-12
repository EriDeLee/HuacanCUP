"""S4：选型产生的骨架尚未接线，只有补丁应用后才可以成为 Design。"""

from typing import Any

from eda_agent.agents.base import Agent
from eda_agent.agents.schemas import PatchOp, SchematicOut, Topology
from eda_agent.ir.models import Board, Design, Part
from eda_agent.ir.parts import edge_refs, is_connector, passive_kind
from eda_agent.ir.patch import apply_patch
from eda_agent.ir.spec import Spec
from eda_agent.parts.stub import StubCatalog
from eda_agent.units import parse_si

schematic = Agent("schematic", SchematicOut, "strong")


def skeleton(spec: Spec, topology: Topology, parts: list[Part]) -> dict[str, Any]:
    board = Board(size_mm=spec.constraints.board_max_mm or (60, 40))
    return {
        "spec_sha256": spec.frozen_sha256,
        "blocks": [b.model_dump() for b in topology.blocks],
        "parts": [p.model_dump(mode="json", exclude_none=True) for p in parts],
        "nets": [],
        "board": board.model_dump(mode="json", exclude_none=True),
        "notes": [],
    }


def apply_proposal(
    base: dict[str, Any], ops: list[PatchOp], cat: StubCatalog, *, board_only: bool = False
) -> Design:
    for op in ops:
        paths = [op.path]
        if op.op in ("move", "copy"):
            paths.append(op.from_ or "")
        for path in paths:
            if not path or path.split("/")[1:2] == ["spec_sha256"]:
                raise ValueError("不能替换整个设计或修改冻结的规格")
            if board_only and path != "/board" and not path.startswith("/board/"):
                raise ValueError(f"版图只能修改 /board，收到 {path}")
    design = Design.model_validate(apply_patch(base, [op.as_json() for op in ops]))
    if design.spec_sha256 != base["spec_sha256"]:
        raise ValueError("设计与已冻结的规格不符")
    original = {p["ref"]: Part.model_validate(p) for p in base["parts"]}
    if set(original) != {p.ref for p in design.parts}:
        raise ValueError("增删器件或更换位号须回到选型")
    for part in design.parts:
        source = original[part.ref]
        entry = cat.match(source.symbol, source.footprint)
        if entry is None:
            raise ValueError(f"{part.ref} 不在器件表里")
        editable = {"anchor", "role", "nc_pins"}
        if entry.value_any:
            editable.add("value")
        if part.model_dump(exclude=editable) != source.model_dump(exclude=editable):
            raise ValueError(f"{part.ref} 必须沿用选型指定的器件、功能块、额定值和模型")
        if is_connector(part, edge_refs(design)) != (entry.category == "connector"):
            raise ValueError(f"{part.ref} 不是连接器，不能标为连接器或放入 edge_connectors")
        if passive_kind(part) and parse_si(part.value) <= 0:
            raise ValueError(f"{part.ref} 的参数必须为正")
    return design
