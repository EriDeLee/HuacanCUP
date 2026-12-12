"""运行目录（PLAN §5.4）：快照编号、补丁成败、检查报告、断点续跑、每路的费用；
事件都符合 trace.schema.json。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from eda_agent.gates.report import GateReport
from eda_agent.ir.models import load_design
from eda_agent.orchestrator.rundir import RunDir
from eda_agent.trace import read_trace

NOW = datetime(2026, 11, 1, 8, 0, 0)


def _run(tmp_path: Path, branches: int = 1) -> RunDir:
    return RunDir.create(
        tmp_path, "在电池和负载之间接一个过流保护器", prefix="demo", now=NOW, branches=branches
    )


def test_create_lays_out_the_plan_5_4_directories(tmp_path: Path) -> None:
    run = _run(tmp_path)
    assert run.run_id == "demo-20261101-080000"
    for sub in ("final", "logs", "branches/0/sim", "branches/0/iterations", "branches/0/kicad"):
        assert (run.path / sub).is_dir(), sub
    assert not (run.path / "iterations").exists() and not (run.path / "kicad").exists()
    assert run.sim_dir == run.path / "branches" / "0" / "sim"
    assert run.kicad_dir == run.path / "branches" / "0" / "kicad"
    assert run.sim_dir_of(2) == run.path / "branches" / "2" / "sim"
    assert (run.path / "request.md").read_text(encoding="utf-8").startswith("在电池")
    assert run.state().branches["0"].iteration == -1
    assert run.latest_design() is None


def test_several_branches_get_their_own_folders_and_state(tmp_path: Path) -> None:
    run = _run(tmp_path, branches=3)
    assert sorted(run.state().branches) == ["0", "1", "2"]
    for k in range(3):
        assert (run.path / "branches" / str(k) / "iterations").is_dir()


def test_two_runs_in_the_same_second_get_different_folders(tmp_path: Path) -> None:
    assert _run(tmp_path).path != _run(tmp_path).path


def test_snapshots_are_numbered_per_branch_and_reload_identically(
    tmp_path: Path, led_design_path: Path
) -> None:
    run = _run(tmp_path, branches=2)
    design = load_design(led_design_path)
    assert run.snapshot(design, by="example", note="手写样例") == 0
    assert run.snapshot(design, by="example") == 1
    assert run.snapshot(design, by="example", branch=1) == 0
    assert (run.path / "branches" / "0" / "iterations" / "00" / "notes.md").exists()
    assert not (run.path / "branches" / "0" / "iterations" / "01" / "notes.md").exists()
    assert (run.path / "branches" / "1" / "iterations" / "00" / "design.json").exists()
    assert run.latest_design() == design
    assert run.state().branches["0"].iteration == 1
    assert run.state().branches["1"].iteration == 0


def test_a_good_patch_becomes_a_new_snapshot(tmp_path: Path, led_design_path: Path) -> None:
    run = _run(tmp_path)
    run.snapshot(load_design(led_design_path), by="example")

    result = run.apply_patch(
        [{"op": "replace", "path": "/parts/1/value", "value": "470"}], by="SchematicAgent"
    )

    assert result.ok
    assert run.latest_iteration() == 1
    latest = run.latest_design()
    assert latest is not None and latest.parts[1].value == "470"


def test_a_bad_patch_is_recorded_but_changes_nothing(tmp_path: Path, led_design_path: Path) -> None:
    run = _run(tmp_path)
    run.snapshot(load_design(led_design_path), by="example")

    result = run.apply_patch([{"op": "remove", "path": "/parts/9"}], by="SchematicAgent")

    assert not result.ok
    assert run.latest_iteration() == 0
    patch_events = [e for e in read_trace(run.path / "trace.jsonl") if e["type"] == "patch"]
    assert patch_events[-1]["ok"] is False
    assert patch_events[-1]["errors"][0]["op_index"] == 0


def test_patching_before_any_snapshot_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        _run(tmp_path).apply_patch([], by="x")


def test_gate_reports_go_next_to_their_design_in_the_branch(
    tmp_path: Path, led_design_path: Path
) -> None:
    run = _run(tmp_path)
    run.snapshot(load_design(led_design_path), by="example")
    report = GateReport(gate="erc", passed=True, counts={"errors": 0, "warnings": 2})

    path = run.record_gate(report)
    named = run.record_gate(report, name="drc-fastroute")

    assert path == run.path / "branches" / "0" / "iterations" / "00" / "gates" / "erc.json"
    assert named.name == "drc-fastroute.json"
    assert json.loads(path.read_text(encoding="utf-8"))["passed"] is True


def test_state_survives_reopening(tmp_path: Path, led_design_path: Path) -> None:
    run = _run(tmp_path)
    run.snapshot(load_design(led_design_path), by="example")
    state = run.state()
    state.state = "G1"
    state.branch(0).retries["g1"] = 2
    run.save_state(state)

    again = RunDir.open(run.path)

    assert again.state().state == "G1"
    assert again.state().branches["0"].retries == {"g1": 2}
    assert again.latest_design() == run.latest_design()
    with pytest.raises(FileNotFoundError):
        RunDir.open(tmp_path / "nowhere")


def test_costs_are_kept_per_branch_with_a_total(tmp_path: Path) -> None:
    run = _run(tmp_path, branches=2)
    ledger = run.ledger(limit_usd=5.0)
    ledger.add(0.5, None)
    ledger.add(0.25, 0)
    ledger.add(1.0, 1)
    state = run.state()
    assert state.shared_cost_usd == 0.5
    assert (state.branches["0"].cost_usd, state.branches["1"].cost_usd) == (0.25, 1.0)
    assert state.cost_usd == pytest.approx(1.75) and ledger.spent_usd() == pytest.approx(1.75)


def test_every_event_carries_a_branch_and_matches_the_trace_schema(
    tmp_path: Path, led_design_path: Path, trace_validator: Draft202012Validator
) -> None:
    run = _run(tmp_path)
    run.snapshot(load_design(led_design_path), by="example")
    run.apply_patch([{"op": "replace", "path": "/parts/1/value", "value": "1k"}], by="a")
    run.apply_patch([{"op": "add", "path": "/parts/0/lcsc", "value": "bad"}], by="a")
    run.record_gate(GateReport(gate="erc", passed=False, counts={"errors": 1}))
    run.trace.emit("state", state="S0", status="start")

    events = read_trace(run.path / "trace.jsonl")

    assert [e["type"] for e in events] == [
        "snapshot",
        "patch",
        "snapshot",
        "patch",
        "gate",
        "state",
    ]
    assert [e["branch"] for e in events] == [0, 0, 0, 0, 0, None]
    for event in events:
        trace_validator.validate(event)


def test_sequence_numbers_continue_after_reopening(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run.trace.emit("state", state="S0", status="start")
    again = RunDir.open(run.path)
    again.trace.emit("state", state="S0", status="done")
    assert [e["seq"] for e in read_trace(run.path / "trace.jsonl")] == [0, 1]
