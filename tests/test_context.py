"""上下文取舍：设计差异、Gate 摘要和编号、给下一个智能体的输入。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eda_agent.gates.report import (
    Finding,
    GateReport,
    error_finding,
    make_report,
    margin_fields,
    warning_finding,
)
from eda_agent.ir.models import load_design
from eda_agent.ir.patch import apply_patch, design_document
from eda_agent.orchestrator.context import (
    design_diff,
    diff,
    finding_detail,
    next_agent_input,
    summarize,
)


def test_diff_of_equal_documents_is_empty() -> None:
    assert diff({"a": [1, {"b": 2}]}, {"a": [1, {"b": 2}]}) == []


def test_diff_applies_back_to_the_new_document(led_design_path: Path) -> None:
    old = design_document(load_design(led_design_path))
    new = json.loads(json.dumps(old))
    new["parts"][1]["value"] = "470"
    new["parts"].insert(1, {**new["parts"][1], "ref": "R9"})
    new["nets"].pop()
    new["board"]["size_mm"] = [40, 30]
    new["notes"] = ["改了限流电阻"]
    ops = diff(old, new)
    assert apply_patch(old, ops) == new


def test_keyed_lists_give_small_diffs(led_design_path: Path) -> None:
    old = design_document(load_design(led_design_path))
    new = json.loads(json.dumps(old))
    new["parts"][-1]["value"] = "999"
    ops = diff(old, new)
    assert ops == [
        {"op": "replace", "path": f"/parts/{len(old['parts']) - 1}/value", "value": "999"}
    ]


def test_reordering_a_keyed_list_replaces_it_whole() -> None:
    old = {"parts": [{"ref": "R1"}, {"ref": "R2"}]}
    new = {"parts": [{"ref": "R2"}, {"ref": "R1"}]}
    assert diff(old, new) == [{"op": "replace", "path": "/parts", "value": new["parts"]}]
    assert apply_patch(old, diff(old, new)) == new


def test_the_first_call_gets_the_whole_design(led_design_path: Path) -> None:
    design = load_design(led_design_path)
    ops = design_diff(None, design)
    assert ops[0]["path"] == "" and ops[0]["value"] == design_document(design)


def reports() -> list[GateReport]:
    drc = make_report(
        "drc",
        [error_finding("clearance", f"间距不够 #{i}", detail={"pos": [i, i]}) for i in range(6)]
        + [warning_finding("silk_overlap", "丝印重叠")],
    )
    sim = make_report(
        "sim",
        [
            error_finding("A1", "切断时间 4.2 ms 超过 1 ms", **margin_fields(0.0042, "<=", 0.001)),
            Finding(
                id="A2",
                severity="info",
                status="pass",
                message="ok",
                **margin_fields(5.0, "between", 4.5, 5.5),
            ),
        ],
    )
    return [drc, sim]


def test_summary_numbers_findings_folds_repeats_and_hides_passing_by_default() -> None:
    s = summarize(reports())
    refs = [f["ref"] for f in s["findings"]]
    assert refs[:3] == ["drc:clearance", "drc:clearance#2", "drc:clearance#3"]
    assert "sim:A1" in refs and "drc:silk_overlap" in refs
    assert "sim:A2" not in refs, "通过的不列"
    assert {"gate": "drc", "id": "clearance", "more": 3} in s["folded"]
    a1 = next(f for f in s["findings"] if f["ref"] == "sim:A1")
    assert a1["margin"] == pytest.approx(-3.2)
    assert [g["passed"] for g in s["gates"]] == [False, False]


def test_passing_criteria_can_be_included_for_diagnosis() -> None:
    refs = [f["ref"] for f in summarize(reports(), include_passing=True)["findings"]]
    assert "sim:A2" in refs


def test_detail_is_fetched_by_ref() -> None:
    detail = finding_detail(reports(), "drc:clearance#5")
    assert detail is not None and detail["detail"] == {"pos": [4, 4]}
    assert finding_detail(reports(), "drc:nope") is None


def test_the_summary_is_much_smaller_than_the_reports() -> None:
    big = make_report(
        "drc",
        [error_finding("clearance", "x", detail={"items": list(range(200))}) for _ in range(80)],
    )
    full = len(big.model_dump_json())
    short = len(json.dumps(summarize([big]), ensure_ascii=False))
    assert short < full / 10


def test_next_agent_input_has_the_diff_and_only_the_relevant_gates(led_design_path: Path) -> None:
    old = load_design(led_design_path)
    doc = design_document(old)
    doc["parts"][1]["value"] = "470"
    new = type(old).model_validate(doc)
    data = next_agent_input("layout", previous=old, current=new, reports=reports())
    assert data["design_changes"] == [{"op": "replace", "path": "/parts/1/value", "value": "470"}]
    assert [g["gate"] for g in data["gate_summary"]["gates"]] == ["drc"], "版图只看 G3"
    schematic = next_agent_input("schematic", previous=old, current=new, reports=reports())
    assert [g["gate"] for g in schematic["gate_summary"]["gates"]] == ["sim"]
    assert {p["ref"] for p in data["design_outline"]["parts"]} == {p.ref for p in new.parts}
