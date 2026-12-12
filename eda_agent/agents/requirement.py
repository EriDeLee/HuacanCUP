"""S0：pass 是验收阈值，不是通过与否。"""

from typing import Any

from eda_agent.agents.base import VERDICT_KEYS, Agent
from eda_agent.agents.schemas import RequirementOut
from eda_agent.ir.spec import Spec

requirement = Agent("requirement", RequirementOut, "strong", VERDICT_KEYS - {"pass"})


def draft_errors(spec: Spec) -> list[str]:
    errors = []
    if spec.frozen_sha256 is not None:
        errors.append("只有人工确认时才冻结，frozen_sha256 必须为空")
    if not spec.acceptance:
        errors.append("至少给一条能测的验收标准；未确认的前提写入 assumptions")
    if spec.constraints.board_max_mm and min(spec.constraints.board_max_mm) <= 0:
        errors.append("板尺寸必须为正")
    for iface in spec.interfaces:
        if (
            iface.kind == "power_in"
            and iface.nominal_v is None
            and any(iface.name not in a.testbench.stimulus.drive for a in spec.acceptance)
        ):
            errors.append(f"{iface.name} 需要电压或每个测试台的激励")
    return errors


def validate_draft(value: Any) -> list[str]:
    return draft_errors(RequirementOut.model_validate(value).spec)
