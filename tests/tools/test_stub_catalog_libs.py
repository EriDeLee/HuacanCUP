"""手写器件表里的符号和封装在 KiCad 自带库里都找得到（需要 KiCad 的库）。"""

from __future__ import annotations

import pytest

from eda_agent.config import load_config
from eda_agent.emit.kicad_sym import load_symbol
from eda_agent.parts.stub import load_stub_catalog

pytestmark = pytest.mark.tools


@pytest.mark.parametrize("part", load_stub_catalog().parts, ids=lambda p: p.id)
def test_symbol_and_footprint_exist(part) -> None:  # type: ignore[no-untyped-def]
    share = load_config().tools.kicad_share
    load_symbol(part.symbol, (share / "symbols",))
    lib, name = part.footprint.split(":", 1)
    assert (share / "footprints" / f"{lib}.pretty" / f"{name}.kicad_mod").exists()
