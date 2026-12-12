"""S7：给版图角色的线宽由 G3 所用的 IPC-2221 公式算出。"""

import math
from typing import Any

from eda_agent.agents.base import Agent
from eda_agent.agents.schemas import LayoutOut
from eda_agent.config import PcbConfig
from eda_agent.ir.models import Design
from eda_agent.pcb.trace_width import Layer, min_width_mm

layout = Agent("layout", LayoutOut, "mid")


def widths(amps: float, config: PcbConfig) -> dict[str, float]:
    def width(layer: Layer) -> float:
        mm = min_width_mm(
            amps,
            copper_um=config.copper_thickness_um,
            temp_rise_c=config.temp_rise_c,
            layer=layer,
        )
        return math.ceil(mm * 1000) / 1000

    return {"external_mm": width("external"), "internal_mm": width("internal")}


def layout_input(design: Design, currents: dict[str, float], config: PcbConfig) -> dict[str, Any]:
    return {
        "board": design.board.model_dump(mode="json", exclude_none=True),
        "currents": [
            {
                "net": net.name,
                "class": net.net_class,
                "amps": currents.get(net.name),
                "min_width": widths(currents[net.name], config) if net.name in currents else None,
            }
            for net in design.nets
        ],
        "copper": config.model_dump(),
    }
