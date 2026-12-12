"""人和编排器之间的消息、审批事件（PLAN §3 的 Gateway；ADR-0015）。

编排器只认这里的事件，不直接调 input()：M3 用命令行实现（cli.py 的 ConsoleGateway），
M5 换成网页卡片，编排器不用改。每一个请求、回答都先写进运行目录（trace 的 human 事件），
重启也不丢（review-queue P1 第 3 条「先记下来再做」）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Node = Literal["S1", "S9", "budget"]
Decision = Literal["approve", "edit", "reject"]


@dataclass(frozen=True)
class ApprovalRequest:
    """node：人工节点。title、body：说明。payload：可以改的数据（例如 spec 草案）。"""

    node: Node
    title: str
    body: str
    payload: dict[str, Any] = field(default_factory=dict)
    options: tuple[str, ...] = ()  # 额外的选项，例如 S9 可改选的路


@dataclass(frozen=True)
class ApprovalReply:
    decision: Decision
    edited: dict[str, Any] | None = None  # decision 为 edit 时：改过的 payload
    choice: str | None = None  # 选了 options 里的哪一个
    note: str = ""


class Gateway(Protocol):
    def ask(self, request: ApprovalRequest) -> ApprovalReply: ...

    def notify(self, text: str) -> None: ...


@dataclass
class ScriptedGateway:
    """测试和无人值守运行用：按顺序交出准备好的回答。"""

    replies: list[ApprovalReply]
    asked: list[ApprovalRequest] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def ask(self, request: ApprovalRequest) -> ApprovalReply:
        self.asked.append(request)
        if not self.replies:
            raise RuntimeError(f"没有准备好的回答：{request.node} {request.title}")
        return self.replies.pop(0)

    def notify(self, text: str) -> None:
        self.notes.append(text)


def approve_all(n: int = 20) -> ScriptedGateway:
    return ScriptedGateway([ApprovalReply("approve") for _ in range(n)])
