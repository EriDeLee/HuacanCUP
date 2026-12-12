"""S0 需求草案、S1 人工确认。状态指向下一步，续跑不重复请求模型。"""

from __future__ import annotations

import hashlib
import math
from dataclasses import asdict
from pathlib import Path

from eda_agent.agents.base import prompt_hashes
from eda_agent.agents.requirement import draft_errors, requirement, validate_draft
from eda_agent.agents.schemas import RequirementOut
from eda_agent.config import Config
from eda_agent.gateway.events import ApprovalReply, ApprovalRequest, Gateway
from eda_agent.ir.spec import Spec, load_spec
from eda_agent.llm.cache import canonical
from eda_agent.llm.client import LLMClient
from eda_agent.orchestrator.rundir import RunDir, _dump, _write_atomic
from eda_agent.parts.stub import STUB_PATH


def spec_hash(spec: Spec) -> str:
    content = spec.model_dump(mode="json", by_alias=True, exclude={"frozen_sha256"})
    return hashlib.sha256(canonical(content).encode()).hexdigest()


def checked_spec(run: RunDir) -> Spec:
    spec = load_spec(run.path / "spec.json")
    if (
        spec.frozen_sha256 != run.state().versions.get("spec")
        or spec_hash(spec) != spec.frozen_sha256
    ):
        raise ValueError("冻结的 spec.json 与确认记录不一致，请恢复原件或重新确认需求")
    return spec


def versions(cfg: Config, config_hash: str) -> dict[str, str]:
    return {
        "config": config_hash,
        "backend": cfg.llm.backend,
        "catalog": hashlib.sha256(STUB_PATH.read_bytes()).hexdigest(),
        **{f"prompt:{role}": digest for role, digest in prompt_hashes().items()},
    }


def start(run: RunDir, cfg: Config, config_hash: str) -> None:
    state = run.state()
    current = versions(cfg, config_hash)
    if state.versions:
        if {k: v for k, v in state.versions.items() if k != "spec"} != current:
            raise ValueError("配置、后端、提示词或器件表已变化，请用原版本续跑")
        if "spec" in state.versions:
            checked_spec(run)
        status = "resume"
    else:
        state.versions = current
        state.data["budget_usd"] = cfg.orchestrator.budget_usd
        run.save_state(state)
        status = "start"
    run.trace.emit(
        "run",
        status=status,
        versions=state.versions,
        exchange=cfg.swarm.exchange,
        backend=cfg.llm.backend,
    )


def ask(run: RunDir, gateway: Gateway, request: ApprovalRequest) -> ApprovalReply:
    run.trace.emit("human", node=request.node, kind="request", detail=asdict(request))
    reply = gateway.ask(request)
    run.trace.emit("human", node=request.node, kind="reply", detail=asdict(reply))
    return reply


def extend_budget(run: RunDir, gateway: Gateway, cfg: Config) -> bool:
    state = run.state()
    proposed = math.ceil((state.cost_usd + cfg.orchestrator.budget_usd) * 100) / 100
    request = ApprovalRequest(
        "budget",
        "费用已到上限",
        f"已用 ${state.cost_usd:.4f}。是否把本次总上限提高到 ${proposed:.2f}？拒绝可暂停。",
        {"budget_usd": proposed},
    )
    reply = ask(run, gateway, request)
    if reply.decision == "reject":
        run.trace.emit("run", status="paused", reason="预算")
        return False
    if reply.decision == "edit":
        proposed = float((reply.edited or {}).get("budget_usd", 0))
    if not math.isfinite(proposed) or proposed <= state.cost_usd:
        raise ValueError("新预算须高于已用费用")
    state.data["budget_usd"] = proposed
    run.save_state(state)
    return True


def draft(run: RunDir, client: LLMClient) -> RequirementOut:
    source = (run.path / "request.md").read_text(encoding="utf-8").strip()
    output = requirement.run(
        client, {"request": source}, trace=run.trace, extra_validate=validate_draft
    ).output
    save_draft(run, output)
    return output


def save_draft(run: RunDir, output: RequirementOut) -> None:
    _write_atomic(run.path / "draft.json", output.model_dump_json(by_alias=True, indent=2) + "\n")


def draft_at(path: Path) -> RequirementOut:
    return RequirementOut.model_validate_json((path / "draft.json").read_text(encoding="utf-8"))


def spec_markdown(spec: Spec, questions: list[str]) -> str:
    lines = [f"# {spec.summary}", "", "## 接口和约束"]
    data = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    for key in ("interfaces", "constraints"):
        lines.extend(["```json", _dump(data[key]).rstrip(), "```"])
    lines += ["", "## 验收条件"]
    for a in spec.acceptance:
        p = a.pass_
        limit = f"{p.low} 至 {p.high}" if p.op == "between" else f"{p.op} {p.value}"
        lines.append(f"- {a.id} {a.text}：{a.measure.signal} {limit} {p.unit}")
    for title, items in [
        ("假设", spec.assumptions),
        ("无法验证", spec.untestable),
        ("待确认", questions),
    ]:
        if items:
            lines += ["", f"## {title}", *(f"- {item}" for item in items)]
    if spec.frozen_sha256:
        lines.extend(["", f"确认记录：`{spec.frozen_sha256}`"])
    return "\n".join(lines) + "\n"


def confirm(run: RunDir, gateway: Gateway) -> Spec | None:
    output = draft_at(run.path)
    while True:
        spec = output.spec
        payload = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
        reply = ask(
            run,
            gateway,
            ApprovalRequest("S1", "确认需求", spec_markdown(spec, output.questions), payload),
        )
        if reply.decision == "reject":
            return None
        try:
            candidate = Spec.model_validate(reply.edited) if reply.decision == "edit" else spec
            errors = draft_errors(candidate)
            if errors:
                raise ValueError("；".join(errors))
        except ValueError as exc:
            gateway.notify(f"草案无效：{exc}")
            continue
        if reply.decision == "edit":
            output = output.model_copy(update={"spec": candidate})
            save_draft(run, output)
            continue
        frozen = spec.model_copy(update={"frozen_sha256": spec_hash(spec)})
        _write_atomic(
            run.path / "spec.json", frozen.model_dump_json(by_alias=True, indent=2) + "\n"
        )
        _write_atomic(run.path / "spec.md", spec_markdown(frozen, []))
        return frozen


def intake(run: RunDir, client: LLMClient, gateway: Gateway) -> str:
    """共享阶段的入口；只在落盘后推进状态。"""
    if run.state().state == "S0":
        run.trace.emit("state", state="S0", status="start")
        draft(run, client)
        state = run.state()  # 调用期间 Ledger 更新了费用，不能用旧快照覆盖
        state.done.append("S0")
        state.state = "S1"
        run.save_state(state)
        run.trace.emit("state", state="S0", status="done")
    if run.state().state == "S1":
        run.trace.emit("state", state="S1", status="start")
        approved = confirm(run, gateway)
        state = run.state()
        if approved is None:
            state.state = "stopped"
            state.data["stop_reason"] = "用户拒绝需求"
            run.save_state(state)
            run.trace.emit("state", state="S1", status="stop")
            run.trace.emit("run", status="stopped", reason=state.data["stop_reason"])
        else:
            state.versions["spec"] = spec_hash(approved)
            state.done.append("S1")
            state.state = "S2"
            run.save_state(state)
            run.trace.emit(
                "state", state="S1", status="done", detail={"sha256": spec_hash(approved)}
            )
    return run.state().state
