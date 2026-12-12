"""手写小器件表：格式、三种策略的排序、模型文件都在仓库里（lm393 除外，要下载）。"""

from __future__ import annotations

import pytest

from eda_agent.config import REPO_ROOT
from eda_agent.ir.models import Part
from eda_agent.ir.parts import is_connector, passive_kind
from eda_agent.parts.stub import STRATEGIES, load_stub_catalog
from eda_agent.sim.spice_lib import scan_library


def test_the_table_loads_and_ids_are_unique() -> None:
    cat = load_stub_catalog()
    ids = [p.id for p in cat.parts]
    assert len(ids) == len(set(ids))
    assert all(i.part in ids for i in cat.inventory), "库存只引用表里的器件"
    assert all(p.estimated for p in cat.parts), "M3 的价格都是估计，要标出来"


def test_every_part_can_be_simulated_or_is_a_connector() -> None:
    """G2 不会因为模型缺失变成 sim_error：要么有 spice，要么是阻容感，要么是连接器（不进网表）。"""
    for p in load_stub_catalog().parts:
        part = Part(ref="X1", symbol=p.symbol, footprint=p.footprint, value=p.value or "1k")
        assert p.spice is not None or passive_kind(part) or is_connector(part), p.id


def test_model_files_exist_and_contain_the_model() -> None:
    for p in load_stub_catalog().parts:
        if p.spice is None or p.spice.lib == "models/lm393.lib":
            continue
        assert p.spice.lib is not None
        entries = scan_library(REPO_ROOT / p.spice.lib)
        assert p.spice.model.lower() in entries, p.id


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_strategies_order_the_same_hits_differently(strategy: str) -> None:
    cat = load_stub_catalog()
    hits = cat.search(category="resistor", strategy=strategy)  # type: ignore[arg-type]
    assert {h["id"] for h in hits} == {"res_0805", "res_1206", "res_2512_shunt"}


def test_strategy_orders() -> None:
    cat = load_stub_catalog()
    connectors = [h["id"] for h in cat.search(category="connector", strategy="inventory")]
    assert connectors[0] in {"header_1x02", "screw_terminal_2p"}, "有库存的排前面"
    assert [h["id"] for h in cat.search(category="connector", strategy="min_area")][0] == (
        "header_1x02"
    )
    jlc = cat.search(category="connector", strategy="jlc_basic")
    assert jlc[0]["jlc_basic"] is True and jlc[-1]["jlc_basic"] is False


def test_match_by_symbol_and_footprint() -> None:
    cat = load_stub_catalog()
    found = cat.match("Transistor_FET:IRLZ44N", "Package_TO_SOT_THT:TO-220-3_Vertical")
    assert found is not None and found.id == "irlz44n"
    assert cat.match("Device:R", "nope:nope") is None
