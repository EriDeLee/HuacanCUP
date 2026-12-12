"""S2：方案保留数组；单路只取第一个。"""

from typing import Any

from eda_agent.agents.base import Agent
from eda_agent.agents.schemas import ArchitectOut

architect = Agent("architect", ArchitectOut, "strong")


def validate_topologies(value: Any) -> list[str]:
    return [
        f"{t.name} 的功能块编号重复"
        for t in ArchitectOut.model_validate(value).topologies
        if len({b.id for b in t.blocks}) != len(t.blocks)
    ]
