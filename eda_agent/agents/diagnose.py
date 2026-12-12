"""S6：只提诊断假设与回退建议。探针由编排器执行。"""

from eda_agent.agents.base import Agent
from eda_agent.agents.schemas import DiagnoseOut

diagnose = Agent("diagnose", DiagnoseOut, "strong")
