"""S0–S4 离线回放 + 真工具检查。只用于验证接线，不计入真实模型验收。"""

from __future__ import annotations

import json
import shutil

from eda_agent.config import REPO_ROOT, config_sha256, load_config
from eda_agent.gateway.events import approve_all
from eda_agent.llm.client import LLMClient
from eda_agent.llm.fake import FakeProvider, json_response
from eda_agent.orchestrator.intake import checked_spec, intake, start
from eda_agent.orchestrator.propose import propose
from eda_agent.orchestrator.rundir import RunDir
from eda_agent.smoke import Smoke


def main() -> int:
    config = REPO_ROOT / "config.example.yaml"
    example = load_config(config, backend="openai_responses")
    fixture = REPO_ROOT / "tests/fixtures/llm/led_proposal.json"
    responses = json.loads(fixture.read_text(encoding="utf-8"))
    fake = FakeProvider.from_json(
        [
            json_response(responses[role])
            for role in ("requirement", "architect", "selector", "schematic")
        ]
    )
    # 工具路径读当前平台配置；回复和审批全部是测试数据，禁用真实供应商和跨运行缓存。
    llm = example.llm.model_copy(
        update={"cache": example.llm.cache.model_copy(update={"enabled": False})}
    )
    cfg = load_config().model_copy(update={"llm": llm})
    runs = REPO_ROOT / "runs"
    run = RunDir.create(
        runs, "5 V 红色指示灯，输入电流 9.5 mA ±10%", prefix="offline-led", branches=0
    )
    start(run, cfg, config_sha256())
    run.trace.emit("warning", message="测试回放：手写的模型回复、模拟审批，未调用真实模型。")
    client = LLMClient(
        llm, providers={t.provider: fake for t in llm.tiers.values()}, environ={}, trace=run.trace
    )
    intake(run, client, approve_all())
    propose(run, cfg, client)
    design = run.latest_design()
    if design is None or design.spec_sha256 != checked_spec(run).frozen_sha256:
        raise ValueError("没有生成对应冻结规格的设计")
    run.trace.emit("run", status="paused", state="G1")
    # 冒烟从同一目录读取配对的设计和规格，保留原始快照。
    pair = run.path / "proposal"
    pair.mkdir()
    shutil.copy2(run.iteration_dir(run.latest_iteration()) / "design.json", pair)
    shutil.copy2(run.path / "spec.json", pair)
    print(f"离线回复与模拟审批：{run.path}", flush=True)
    smoke = Smoke(pair / "design.json", runs)
    summary = smoke.run(("fastroute",), "fastroute")
    print(f"真实工具报告：{smoke.run_dir / 'summary.json'}")
    for name, gate in smoke.gates.items():
        print(name, "通过" if gate.passed else "失败", gate.counts)
        for finding in gate.findings:
            print(f"  {finding.id}: {finding.message}")
    if not summary["passed"]:
        print(summary.get("error") or summary.get("router_errors") or "检查未通过")
        return 1
    print(f"导出目录：{smoke.rundir.final_dir}")
    return 0
