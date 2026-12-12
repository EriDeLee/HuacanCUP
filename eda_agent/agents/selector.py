"""S3：把目录编号展开成可接线的元件。额定值、模型和料号由目录提供。"""

from collections import Counter
from typing import Any

from eda_agent.agents.base import Agent, ToolBox
from eda_agent.agents.schemas import SelectorOut, Topology
from eda_agent.ir.models import Part
from eda_agent.parts.stub import Strategy, StubCatalog

selector = Agent("selector", SelectorOut, "mid")
PREFIXES = {
    "resistor": "R",
    "capacitor": "C",
    "inductor": "L",
    "connector": "J",
    "mosfet_n": "Q",
    "led": "D",
}


def catalog_tools(cat: StubCatalog, strategy: Strategy) -> ToolBox:
    box = ToolBox()
    box.add(
        "catalog_search",
        "按类别或关键词查目录，按本路策略排序；留空列出全部。",
        {
            "type": "object",
            "properties": {"category": {"type": "string"}, "text": {"type": "string"}},
            "additionalProperties": False,
        },
        lambda args: cat.search(strategy=strategy, **args),
    )
    box.add(
        "inventory_query",
        "按目录编号查测试库存数量。",
        {
            "type": "object",
            "properties": {"catalog_id": {"type": "string"}},
            "required": ["catalog_id"],
            "additionalProperties": False,
        },
        lambda args: {"quantity": cat.in_stock(args["catalog_id"])},
    )
    return box


def selected_parts(
    value: Any, topology: Topology, cat: StubCatalog, strategy: Strategy
) -> list[Part]:
    numbers: Counter[str] = Counter()
    used: Counter[str] = Counter()
    parts = []
    for selection in SelectorOut.model_validate(value).selections:
        item = cat.get(selection.catalog_id)
        if item is None:
            raise ValueError(f"目录里没有 {selection.catalog_id}")
        if selection.block not in {b.id for b in topology.blocks}:
            raise ValueError(f"方案里没有功能块 {selection.block}")
        if item.value_any and not selection.value:
            raise ValueError(f"{item.id} 必须指定 value")
        if not item.value_any and selection.value not in (None, item.value):
            raise ValueError(f"{item.id} 的值只能是 {item.value}")
        prefix = PREFIXES.get(item.category, "U")
        for _ in range(selection.quantity):
            numbers[prefix] += 1
            used[item.id] += 1
            stock = strategy == "inventory" and used[item.id] <= cat.in_stock(item.id)
            parts.append(
                Part(
                    ref=f"{prefix}{numbers[prefix]}",
                    block=selection.block,
                    symbol=item.symbol,
                    footprint=item.footprint,
                    value=selection.value or item.value or "",
                    mpn=item.mpn,
                    source="inventory" if stock else "catalog",
                    spice=item.spice,
                    ratings=item.ratings,
                )
            )
    return parts
