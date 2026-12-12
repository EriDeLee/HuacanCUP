"""单路前半程：用同一批固定回复覆盖真实 Responses 请求格式和本地断点恢复。"""

from __future__ import annotations

import io
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import yaml

from eda_agent.agents.review import review
from eda_agent.cli import _args, execute
from eda_agent.config import REPO_ROOT, config_sha256, load_config
from eda_agent.gateway.events import ApprovalReply, ScriptedGateway, approve_all
from eda_agent.llm.client import LLMClient, missing_keys
from eda_agent.llm.fake import FakeProvider, json_response
from eda_agent.llm.types import LLMError
from eda_agent.orchestrator.intake import checked_spec, intake, start
from eda_agent.orchestrator.propose import propose
from eda_agent.orchestrator.rundir import RunDir
from eda_agent.trace import read_trace

EXAMPLE = REPO_ROOT / "config.example.yaml"
FIXTURE = REPO_ROOT / "tests/fixtures/llm/led_proposal.json"
LED = json.loads(FIXTURE.read_text(encoding="utf-8"))
ROLES = ("requirement", "architect", "selector", "schematic")


def config_file(tmp_path: Path) -> Path:
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    data["llm"]["cache"] = {"enabled": False, "dir": str(tmp_path / "cache")}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_profile_is_opt_in_and_checks_only_its_own_environment(tmp_path: Path) -> None:
    path = config_file(tmp_path)
    assert missing_keys(load_config(path).llm, {}) == ["ANTHROPIC_API_KEY"]
    cfg = load_config(path, backend="openai_responses")
    assert missing_keys(cfg.llm, {}) == ["OPENAI_API_KEY"]
    assert {cfg.llm.providers[t.provider].kind for t in cfg.llm.tiers.values()} == {
        "openai_responses"
    }
    assert all(t.model in cfg.llm.prices for t in cfg.llm.tiers.values())
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["llm"]["backend"] = "openai_responses"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_config(path) == cfg
    assert missing_keys(load_config(path, backend="default").llm, {}) == ["ANTHROPIC_API_KEY"]
    with pytest.raises(ValueError, match="未配置模型后端"):
        load_config(path, backend="wrong")
    del data["llm"]["backends"]["openai_responses"]["mid"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="mid"):
        load_config(path)


def test_cli_responses_tool_loop_freeze_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trace_validator: Any
) -> None:
    config = config_file(tmp_path)
    runs = tmp_path / "runs"
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    requests = []

    class Response(io.BytesIO):
        status = 200
        headers: dict[str, str] = {}

    def transport(req: urllib.request.Request, timeout: float) -> io.BytesIO:
        assert req.full_url == "https://api.openai.com/v1/responses"
        assert req.data is not None
        body = json.loads(req.data)
        requests.append(body)
        assert body["store"] is False and "messages" not in body
        role = body["text"]["format"]["name"]
        if role == "selector" and len(body["input"]) == 1:
            assert "catalog_search" in {t["name"] for t in body["tools"]}
            output = [
                {"type": "reasoning", "id": "rs1", "encrypted_content": "opaque", "summary": []},
                {
                    "type": "function_call",
                    "name": "catalog_search",
                    "call_id": "c7",
                    "arguments": '{"category":"led"}',
                },
            ]
        else:
            if role == "selector":
                assert body["input"][1]["encrypted_content"] == "opaque"
                assert body["input"][-2]["call_id"] == body["input"][-1]["call_id"] == "c7"
                assert "led_red_0805" in body["input"][-1]["output"]
            text = json.dumps({**LED[role], "passed": True})
            output = [{"type": "message", "content": [{"type": "output_text", "text": text}]}]
        result = {
            "output": output,
            "status": "completed",
            "usage": {"input_tokens": 120, "output_tokens": 20},
        }
        return Response(json.dumps(result).encode())

    monkeypatch.setattr(urllib.request, "urlopen", transport)
    args = ["--config", str(config), "--backend", "openai_responses"]
    gateway = approve_all()
    assert execute(_args(["check", *args]), gateway, runs) == 0
    assert not requests and not runs.exists()
    assert execute(_args(["draft", "设计指示灯", *args]), gateway, runs) == 0
    run = RunDir.open(next(runs.iterdir()))
    spec = checked_spec(run)
    assert spec.acceptance[0].pass_.low == 0.00855
    assert len(requests) == 1 and run.state().state == "S2"
    resume = _args(["prepare", "--config", str(config), "--resume", run.run_id])
    assert execute(resume, gateway, runs) == 0
    assert execute(resume, gateway, runs) == 0
    assert [r["text"]["format"]["name"] for r in requests] == [
        "requirement",
        "architect",
        "selector",
        "selector",
        "schematic",
    ]
    assert [r.node for r in gateway.asked] == ["S1"]
    design = run.latest_design()
    assert design is not None and design.spec_sha256 == spec.frozen_sha256
    assert design.parts[2].spice is not None and design.parts[2].ratings == {"i_max": 0.02}
    state = run.state()
    assert state.state == "G1" and state.branch(0).iteration == 0
    assert 0 < state.shared_cost_usd < state.cost_usd
    events = read_trace(run.trace.path)
    for event in events:
        trace_validator.validate(event)
    assert len([e for e in events if e["type"] == "warning"]) == 4
    assert not any(e["type"] == "gate" for e in events)
    assert [e["branch"] for e in events if e["type"] == "llm_call"] == [None, None, 0, 0, 0]


def test_interrupted_selection_reuses_human_edit_and_architecture(tmp_path: Path) -> None:
    path = config_file(tmp_path)
    cfg = load_config(path)
    run = RunDir.create(tmp_path, "灯", branches=0)
    start(run, cfg, config_sha256(path))
    fake = FakeProvider.from_json([json_response(LED[k]) for k in ROLES[:2]])
    fake.responses.append(LLMError("网络中断"))
    client = LLMClient(cfg.llm, providers={"anthropic": fake})
    edited = {**LED["requirement"]["spec"], "summary": "人工修改"}
    gateway = ScriptedGateway([ApprovalReply("edit", edited), ApprovalReply("approve")])
    assert intake(run, client, gateway) == "S2"
    assert checked_spec(run).summary == "人工修改"
    with pytest.raises(LLMError, match="网络中断"):
        propose(run, cfg, client)
    resumed = RunDir.open(run.path)
    assert resumed.state().state == "S3"
    start(resumed, cfg, config_sha256(path))
    fake = FakeProvider.from_json([json_response(LED[k]) for k in ROLES[2:]])
    client = LLMClient(cfg.llm, providers={"anthropic": fake})
    assert intake(resumed, client, gateway) == "S3"
    assert propose(resumed, cfg, client) == "G1"
    assert [r.schema_name for r in fake.requests] == ["selector", "schematic"]
    (run.path / "spec.json").write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(ValueError, match="冻结"):
        start(resumed, cfg, config_sha256(path))


def test_reject_does_not_freeze_or_propose(tmp_path: Path) -> None:
    cfg = load_config(config_file(tmp_path))
    fake = FakeProvider.from_json([json_response(LED["requirement"])])
    run = RunDir.create(tmp_path, "灯", branches=0)
    gateway = ScriptedGateway([ApprovalReply("reject")])
    assert intake(run, LLMClient(cfg.llm, providers={"anthropic": fake}), gateway) == "stopped"
    assert not (run.path / "spec.json").exists() and not run.state().branches


def test_review_drops_verdict_and_rank_before_schema_validation(tmp_path: Path) -> None:
    run = RunDir.create(tmp_path, "审查")
    cfg = load_config(config_file(tmp_path))
    bad = {
        "rationale": "复核",
        "rank": 1,
        "winner": 2,
        "passed": True,
        "risks": [{"item": "估价", "why": "无实价", "score": 1}],
    }
    fake = FakeProvider.from_json([json_response(bad)])
    answer = review.run(LLMClient(cfg.llm, providers={"anthropic": fake}), {}, trace=run.trace)
    assert answer.call.attempts == 1 and len(answer.warnings) == 4
    assert len(read_trace(run.trace.path)) == 4
    assert answer.output.risks[0].item == "估价" and "winner" not in answer.call.value


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "other"])
def test_incomplete_response_cannot_supply_a_design(tmp_path: Path, reason: str) -> None:
    cfg = load_config(config_file(tmp_path))
    fake = FakeProvider.from_json([{**json_response(LED["requirement"]), "stop": reason}])
    run = RunDir.create(tmp_path, "灯")
    with pytest.raises(LLMError, match=reason):
        intake(run, LLMClient(cfg.llm, providers={"anthropic": fake}), approve_all())
    assert run.state().state == "S0" and not (run.path / "spec.json").exists()
