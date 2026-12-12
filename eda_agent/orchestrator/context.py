"""上下文取舍（PLAN §3.1 第 1、3 点；review-queue P1 第 5 条「先给摘要和编号，要细节再按编号读」）。

每次调用智能体，只给它：
- 上一版设计到这一版的差异（JSON Patch 形式），不给全量设计；第一次（没有上一版）才给全量；
- 相关失败项的摘要，每条一个编号（gate:id），要细节时用 `finding_detail` 按编号取；
- ERC / DRC 这类长报告同样是「摘要 + 编号」。

这里都是纯函数，不碰文件、不调模型，单测覆盖。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from eda_agent.gates.report import Finding, GateReport
from eda_agent.ir.models import Design
from eda_agent.ir.patch import design_document

# 每个智能体关心哪些 Gate（PLAN §6）。Gate 名就是 GateReport.gate。
RELEVANT_GATES: dict[str, tuple[str, ...]] = {
    "schematic": ("static", "erc", "netlist_equivalence", "schematic_layout", "sim"),
    "diagnose": ("sim", "static"),
    "selector": ("static", "sim"),
    "layout": ("drc",),
    "review": ("static", "erc", "sim", "drc"),
}

MAX_FINDINGS = 25
MAX_MESSAGE = 240


def diff(old: Any, new: Any, path: str = "") -> list[dict[str, Any]]:
    """两个 JSON 值的差异，写成 RFC 6902 JSON Patch（add / remove / replace），可以直接应用。

    对象逐键比；数组里的对象如果都有 ref 或 name（元件、网络），按这个键配对比较，
    这样插入一个元件不会让后面每个元件都显示成「被替换」。配不上的才整体 replace。
    """
    if isinstance(old, dict) and isinstance(new, dict):
        ops: list[dict[str, Any]] = []
        for key in old:
            here = f"{path}/{_escape(key)}"
            if key not in new:
                ops.append({"op": "remove", "path": here})
            else:
                ops += diff(old[key], new[key], here)
        for key in new:
            if key not in old:
                ops.append({"op": "add", "path": f"{path}/{_escape(key)}", "value": new[key]})
        return ops
    if isinstance(old, list) and isinstance(new, list):
        keyed = _keyed_list_diff(old, new, path)
        if keyed is not None:
            return keyed
        if old == new:
            return []
        return [{"op": "replace", "path": path, "value": new}]
    if old == new and type(old) is type(new):
        return []
    return [{"op": "replace", "path": path, "value": new}]


def _escape(key: str) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


def _item_key(item: Any) -> str | None:
    if isinstance(item, dict):
        for k in ("ref", "name", "id"):
            if isinstance(item.get(k), str):
                return f"{k}={item[k]}"
    return None


def _keyed_list_diff(old: list[Any], new: list[Any], path: str) -> list[dict[str, Any]] | None:
    """数组元素都有唯一键时按键配对；顺序变了就整体 replace（顺序在 IR 里有意义：原理图按它排）。"""
    old_keys = [_item_key(x) for x in old]
    new_keys = [_item_key(x) for x in new]
    if not old or not new or None in old_keys or None in new_keys:
        return None
    if len(set(old_keys)) != len(old_keys) or len(set(new_keys)) != len(new_keys):
        return None
    kept_old = [k for k in old_keys if k in set(new_keys)]
    kept_new = [k for k in new_keys if k in set(old_keys)]
    if kept_old != kept_new:
        return None
    ops: list[dict[str, Any]] = []
    # 先删（从后往前，下标不乱），再就地比较，最后按新顺序插入新增的
    for i in reversed(range(len(old))):
        if old_keys[i] not in set(new_keys):
            ops.append({"op": "remove", "path": f"{path}/{i}"})
    survivors = [x for x, k in zip(old, old_keys, strict=True) if k in set(new_keys)]
    by_key = dict(zip(new_keys, new, strict=True))
    for i, item in enumerate(survivors):
        ops += diff(item, by_key[_item_key(item) or ""], f"{path}/{i}")
    current = [_item_key(x) for x in survivors]
    for j, key in enumerate(new_keys):
        if key not in current:
            ops.append({"op": "add", "path": f"{path}/{j}", "value": new[j]})
            current.insert(j, key)
    return ops


def design_diff(old: Design | None, new: Design) -> list[dict[str, Any]]:
    if old is None:
        return [{"op": "replace", "path": "", "value": design_document(new)}]
    return diff(design_document(old), design_document(new))


# ---------------------------------------------------------------- GateReport 摘要


@dataclass(frozen=True)
class FindingRef:
    """摘要里的一条：编号、关、严重程度、一句话。细节用编号去取。"""

    ref: str  # gate:id[#n]，同一个 id 出现多次时加序号
    gate: str
    id: str
    severity: str
    status: str
    message: str
    margin: float | None


def _numbered(report: GateReport) -> list[tuple[str, Finding]]:
    seen: Counter[str] = Counter()
    out = []
    for f in report.findings:
        seen[f.id] += 1
        suffix = "" if seen[f.id] == 1 else f"#{seen[f.id]}"
        out.append((f"{report.gate}:{f.id}{suffix}", f))
    return out


def summarize(
    reports: Iterable[GateReport],
    *,
    include_passing: bool = False,
    limit: int = MAX_FINDINGS,
) -> dict[str, Any]:
    """多个报告合成一份摘要：每个关是否通过、计数、失败项（编号 + 一句话）。

    失败项按 error → warning 排，同类重复的只列前几条并写明一共多少条。
    include_passing：G2 通过的验收标准也列出来（带余量），诊断时有用。
    """
    gates: list[dict[str, Any]] = []
    items: list[FindingRef] = []
    for report in reports:
        gates.append({"gate": report.gate, "passed": report.passed, "counts": report.counts})
        for ref, f in _numbered(report):
            if f.severity == "info" and not include_passing:
                continue
            items.append(
                FindingRef(
                    ref,
                    report.gate,
                    f.id,
                    f.severity,
                    f.status,
                    f.message[:MAX_MESSAGE],
                    f.margin,
                )
            )
    order = {"error": 0, "warning": 1, "info": 2}
    items.sort(key=lambda x: (order.get(x.severity, 3), x.ref))
    per_id: Counter[tuple[str, str]] = Counter()
    shown: list[dict[str, Any]] = []
    folded: Counter[tuple[str, str]] = Counter()
    for item in items:
        key = (item.gate, item.id)
        per_id[key] += 1
        if per_id[key] > 3 or len(shown) >= limit:
            folded[key] += 1
            continue
        entry: dict[str, Any] = {
            "ref": item.ref,
            "severity": item.severity,
            "status": item.status,
            "message": item.message,
        }
        if item.margin is not None:
            entry["margin"] = round(item.margin, 4)
        shown.append(entry)
    return {
        "gates": gates,
        "findings": shown,
        "folded": [{"gate": g, "id": i, "more": n} for (g, i), n in sorted(folded.items())],
        "how_to_get_detail": "要某一条的细节，调用 finding_detail 工具，参数 ref 填上面的编号",
    }


def finding_detail(reports: Sequence[GateReport], ref: str) -> dict[str, Any] | None:
    """按编号取一条 finding 的全部字段（工具 finding_detail 的实现）。"""
    for report in reports:
        for r, f in _numbered(report):
            if r == ref:
                data: dict[str, Any] = f.model_dump(mode="json")
                # 原始条目可能很大（KiCad 的违规项带坐标列表），截一下
                text = json.dumps(data.get("detail", {}), ensure_ascii=False)
                if len(text) > 4000:
                    data["detail"] = {"truncated": text[:4000]}
                return data
    return None


def relevant(reports: Iterable[GateReport], agent: str) -> list[GateReport]:
    wanted = RELEVANT_GATES.get(agent)
    return [r for r in reports if wanted is None or r.gate in wanted]


# ---------------------------------------------------------------- 给下一个智能体的输入


def next_agent_input(
    agent: str,
    *,
    previous: Design | None,
    current: Design,
    reports: Sequence[GateReport],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """由两版设计和最近的 GateReport 产出下一个智能体的输入（PLAN §3.1 第 1、3 点）。

    - design_changes：上一版 → 这一版的 JSON Patch（第一次给全量）；
    - design_outline：这一版设计的提纲（元件位号、值、封装，网络名和连了几个脚），不是全量；
    - gate_summary：和这个智能体有关的 Gate 的摘要和编号。
    """
    mine = relevant(reports, agent)
    return {
        "agent": agent,
        "design_changes": design_diff(previous, current),
        "design_outline": outline(current),
        "gate_summary": summarize(mine, include_passing=agent in ("diagnose", "review")),
        **(extra or {}),
    }


def outline(design: Design) -> dict[str, Any]:
    return {
        "blocks": [b.id for b in design.blocks],
        "parts": [
            {"ref": p.ref, "value": p.value, "symbol": p.symbol, "footprint": p.footprint}
            for p in design.parts
        ],
        "nets": [{"name": n.name, "pins": len(n.nodes)} for n in design.nets],
        "board": {"size_mm": list(design.board.size_mm), "layers": design.board.layers},
    }
