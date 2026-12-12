"""M3 的手写小器件表（stub_catalog.yaml）和假库存。M4 换成真实目录和库存。

给 Selector 智能体用的两个工具在这里实现（catalog.search、inventory.query），
只读，返回摘要；三种选型策略（优先库存 / 优先 JLC 基础件 / 优先最小面积）的排序也在这里，
策略只在底线之内排序（PLAN §8：额定值和封装可装配先满足，Gate 检查）。
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from eda_agent.ir.models import Spice

STUB_PATH = Path(__file__).with_name("stub_catalog.yaml")
Strategy = Literal["inventory", "jlc_basic", "min_area"]
STRATEGIES: tuple[Strategy, ...] = ("inventory", "jlc_basic", "min_area")


class CatalogPart(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    category: str
    description: str
    symbol: str
    footprint: str
    value: str | None = None
    value_any: bool = Field(default=False, description="阻容感、连接器：value 由设计决定")
    mpn: str | None = None
    ratings: dict[str, float] = Field(default_factory=dict)
    ratings_note: str = ""
    spice: Spice | None = None
    notes: str = ""
    price_cny: float = Field(ge=0)
    jlc_basic: bool = False
    area_mm2: float = Field(gt=0)
    estimated: bool = True


class InventoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    part: str
    qty: int = Field(ge=0)
    location: str = ""


class StubCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    parts: list[CatalogPart]
    inventory: list[InventoryItem] = Field(default_factory=list)

    def get(self, part_id: str) -> CatalogPart | None:
        return next((p for p in self.parts if p.id == part_id), None)

    def in_stock(self, part_id: str) -> int:
        return sum(i.qty for i in self.inventory if i.part == part_id)

    def match(self, symbol: str, footprint: str) -> CatalogPart | None:
        """设计里的一个元件对应表里的哪一项（按符号 + 封装）。"""
        return next(
            (p for p in self.parts if p.symbol == symbol and p.footprint == footprint), None
        )

    def ranked(self, parts: list[CatalogPart], strategy: Strategy) -> list[CatalogPart]:
        def key(p: CatalogPart) -> tuple[Any, ...]:
            if strategy == "inventory":
                return (self.in_stock(p.id) == 0, not p.jlc_basic, p.price_cny, p.id)
            if strategy == "jlc_basic":
                return (not p.jlc_basic, p.price_cny, p.id)
            return (p.area_mm2, p.price_cny, p.id)

        return sorted(parts, key=key)

    def search(
        self,
        *,
        category: str | None = None,
        text: str | None = None,
        strategy: Strategy = "inventory",
    ) -> list[dict[str, Any]]:
        hits = [
            p
            for p in self.parts
            if (category is None or p.category == category)
            and (text is None or text.lower() in (p.description + p.id + (p.value or "")).lower())
        ]
        return [self.summary(p) for p in self.ranked(hits, strategy)]

    def summary(self, p: CatalogPart) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": p.id,
            "category": p.category,
            "description": p.description,
            "symbol": p.symbol,
            "footprint": p.footprint,
            "ratings": p.ratings,
            "price_cny_estimated": p.price_cny,
            "jlc_basic": p.jlc_basic,
            "area_mm2": p.area_mm2,
            "in_stock": self.in_stock(p.id),
        }
        if p.value:
            data["value"] = p.value
        if p.spice is not None:
            data["spice"] = p.spice.model_dump(mode="json", exclude_none=True)
        if p.notes:
            data["notes"] = p.notes
        return data

    def categories(self) -> list[str]:
        return sorted({p.category for p in self.parts})


@cache
def _load(path: str, mtime: int) -> StubCatalog:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return StubCatalog.model_validate(raw)


def load_stub_catalog(path: Path = STUB_PATH) -> StubCatalog:
    return _load(str(path), path.stat().st_mtime_ns)
