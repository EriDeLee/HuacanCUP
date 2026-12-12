"""同一块板连续建两次、摆两次、导出两次 .dsn，逐字节一样（M3 0.1，review-queue D41）。

M2 里 li4s_protect 有一次 auto 摆放的 GND 没布通，之后没复现。查下来那两次的元件坐标、网络完全一样，
差在 .dsn 的写出顺序：pcbnew 给新建的封装随机分配 UUID，存盘按 UUID 排序，DSN 导出跟着板上的顺序写
摆放、封装图形和每个网络里的焊盘。fastroute 对输入顺序敏感，同一份 .dsn 连布 3 次结果一样，
换个顺序结果就变了。现在建板时固定 UUID 生成器的种子，.dsn 第一行也不再带绝对路径。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from eda_agent.config import REPO_ROOT, PlacementConfig, load_config
from eda_agent.emit.kicad_project import emit_kicad_project
from eda_agent.ir.models import load_design
from eda_agent.placement.run import place_board
from eda_agent.tools.kicad_python import run_kicad_script

pytestmark = pytest.mark.tools

CASES = ["led", "li4s_protect"]


def build_and_export(design_path: Path, out: Path, date: str) -> tuple[bytes, bytes]:
    tools = load_config().tools
    name = design_path.parent.name
    emitted = emit_kicad_project(
        design_path, out / "kicad", name, tools, log_dir=out / "logs", date=date
    )
    place_board(
        tools,
        emitted.pcb,
        load_design(design_path),
        PlacementConfig(),
        mode="auto",
        work_dir=out / "placement",
        log_dir=out / "logs",
    )
    dsn = emitted.pcb.with_suffix(".dsn")
    run_kicad_script(
        tools,
        "specctra.py",
        ["export", "--pcb", emitted.pcb, "--dsn", dsn],
        cwd=emitted.pcb.parent,
        log_dir=out / "logs",
    )
    return emitted.pcb.read_bytes(), dsn.read_bytes()


@pytest.mark.parametrize("name", CASES)
def test_same_board_exports_byte_identical_dsn(name: str, tmp_path: Path) -> None:
    path = REPO_ROOT / "examples" / name / "design.json"
    date = f"{datetime.now():%Y-%m-%d}"
    pcb_a, dsn_a = build_and_export(path, tmp_path / "a", date)
    pcb_b, dsn_b = build_and_export(path, tmp_path / "b", date)
    assert pcb_a == pcb_b
    assert dsn_a == dsn_b
    assert dsn_a.startswith(f'(pcb "{name}.dsn"'.encode())
