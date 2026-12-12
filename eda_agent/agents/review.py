"""总审只能补风险和淘汰理由，单路不采纳淘汰理由。"""

from eda_agent.agents.base import VERDICT_KEYS, Agent
from eda_agent.agents.schemas import ReviewOut

review = Agent(
    "review",
    ReviewOut,
    "strong",
    VERDICT_KEYS
    | {"rank", "ranking", "score", "winner", "weights", "branches", "user_choice", "gates"},
)
