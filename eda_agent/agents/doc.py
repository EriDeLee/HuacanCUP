"""S10：输出两份 Markdown 内容，编排器负责写文件。"""

from eda_agent.agents.base import Agent
from eda_agent.agents.schemas import DocOut

doc = Agent("doc", DocOut, "mid")
