"""单路方案 → 选型 → 电路补丁。这个阶段结束时只有待检查的设计。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from eda_agent.agents.architect import architect, validate_topologies
from eda_agent.agents.schemas import ArchitectOut, SchematicOut, Topology
from eda_agent.agents.schematic import apply_proposal, schematic, skeleton
from eda_agent.agents.selector import catalog_tools, selected_parts, selector
from eda_agent.config import Config
from eda_agent.ir.models import Design
from eda_agent.llm.client import LLMClient
from eda_agent.orchestrator.intake import checked_spec
from eda_agent.orchestrator.rundir import RunDir
from eda_agent.parts.stub import STRATEGIES, Strategy, load_stub_catalog


def single_strategy(cfg: Config) -> Strategy:
    plan = cfg.orchestrator
    if plan.topologies != 1 or len(plan.strategies) != 1:
        raise ValueError("当前阶段只支持 1x1，请使用一种拓扑和一种选型策略")
    for strategy in STRATEGIES:
        if strategy == plan.strategies[0]:
            return strategy
    raise ValueError(f"不认识选型策略 {plan.strategies[0]}，可选：{', '.join(STRATEGIES)}")


def _check(func: Callable[[Any], object]) -> Callable[[Any], list[str]]:
    """把目录和补丁的具体错误交回同一个智能体，沿用结构化输出重试上限。"""

    def validate(value: Any) -> list[str]:
        try:
            func(value)
        except ValueError as exc:
            return [str(exc)]
        return []

    return validate


def propose(run: RunDir, cfg: Config, client: LLMClient) -> str:
    spec = checked_spec(run)
    shared: dict[str, Any] = {
        "spec": spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    }
    catalog = load_stub_catalog()
    strategy = single_strategy(cfg)
    if run.state().state == "S2":
        run.trace.emit("state", state="S2", status="start")
        result = architect.run(
            client,
            {**shared, "categories": catalog.categories(), "count": 1},
            trace=run.trace,
            extra_validate=validate_topologies,
        )
        state = run.state()
        state.data["architecture"] = result.output.model_dump(mode="json")
        state.done.append("S2")
        state.state = "S2b"
        run.save_state(state)
        run.trace.emit("state", state="S2", status="done")
    state = run.state()
    if state.state == "S2b":
        run.trace.emit("state", state="S2b", status="start")
        plan = ArchitectOut.model_validate(state.data["architecture"])
        branch = state.branch(0)
        run.ensure_branch(0)
        branch.data.update(topology=plan.topologies[0].model_dump(), strategy=strategy)
        state.done.append("S2b")
        state.state = branch.state = "S3"
        run.save_state(state)
        run.trace.emit("state", state="S2b", status="done", detail={"branches": [0]})
    if state.state not in ("S3", "S4"):
        return state.state
    topology = Topology.model_validate(state.branch(0).data["topology"])
    shared.update(topology=topology.model_dump(), strategy=strategy)
    trace = run.trace_of(0)
    if state.state == "S3":
        trace.emit("state", state="S3", status="start")
        picked = selector.run(
            client,
            {
                **shared,
                "categories": catalog.categories(),
                "derating": cfg.gates.derating,
            },
            tools=catalog_tools(catalog, strategy),
            trace=trace,
            branch=0,
            extra_validate=_check(lambda v: selected_parts(v, topology, catalog, strategy)),
        )
        state = run.state()
        state.branch(0).data["selection"] = picked.output.model_dump(mode="json")
        state.done.append("S3")
        state.state = state.branch(0).state = "S4"
        run.save_state(state)
        trace.emit("state", state="S3", status="done")
    selection = state.branch(0).data["selection"]
    parts = selected_parts(selection, topology, catalog, strategy)
    base = skeleton(spec, topology, parts)

    def build(value: Any) -> Design:
        proposed = SchematicOut.model_validate(value)
        return apply_proposal(base, proposed.patch, catalog)

    trace.emit("state", state="S4", status="start")
    answer = schematic.run(
        client,
        {**shared, "design": base, "selection": selection},
        trace=trace,
        branch=0,
        extra_validate=_check(build),
    )
    design = build(answer.call.value)
    if design.spec_sha256 != checked_spec(run).frozen_sha256:
        raise ValueError("规格确认记录已改变")
    trace.emit("patch", by="schematic", ok=True, ops=len(answer.output.patch), errors=[])
    run.snapshot(design, by="schematic", note=answer.output.rationale, next_state="G1")
    trace.emit("state", state="S4", status="done")
    return "G1"
