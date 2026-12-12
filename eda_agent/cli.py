"""M3：检查后端、确认规格、生成待检查的单路设计。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from eda_agent.config import REPO_ROOT, config_sha256, load_config
from eda_agent.gateway.events import ApprovalReply, ApprovalRequest, Gateway
from eda_agent.llm.client import LLMClient, missing_keys
from eda_agent.llm.types import BudgetExceeded, LLMError
from eda_agent.orchestrator.intake import checked_spec, extend_budget, intake, start
from eda_agent.orchestrator.propose import propose, single_strategy
from eda_agent.orchestrator.rundir import RunDir


class ConsoleGateway:
    def notify(self, text: str) -> None:
        print(text, flush=True)

    def ask(self, request: ApprovalRequest) -> ApprovalReply:
        self.notify(f"\n{request.title}\n{request.body}")
        self.notify(json.dumps(request.payload, ensure_ascii=False, indent=2))
        while True:
            choice = input("确认 [y] / 修改 [e] / 拒绝 [n]：").strip().lower()
            if choice in ("y", "确认"):
                return ApprovalReply("approve")
            if choice in ("n", "拒绝"):
                return ApprovalReply("reject")
            if choice in ("e", "改", "修改"):
                try:
                    data = json.loads(input("粘贴修改后的完整 JSON（单行）："))
                    if isinstance(data, dict):
                        return ApprovalReply("edit", edited=data)
                except ValueError:
                    pass
                self.notify("请输入一个 JSON 对象。")


def _args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="eda-agent", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("check", "只检查模型档位和环境变量，不发请求"),
        ("draft", "起草需求并人工确认，冻结规格后暂停"),
        ("prepare", "从需求到第一版设计，停在 G1 检查前"),
    ):
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("--config", type=Path)
        sub.add_argument("--backend", help="例如 openai_responses；默认使用配置文件")
        if command != "check":
            sub.add_argument("request", nargs="?")
            sub.add_argument("--resume", metavar="RUN_ID")
            sub.add_argument("--branches", choices=["1x1"], default="1x1")
    return parser.parse_args(argv)


def execute(args: argparse.Namespace, gateway: Gateway, runs: Path) -> int:
    run = None
    if args.command != "check":
        if bool(args.resume) == bool(args.request and args.request.strip()):
            raise ValueError("请给出需求原话或 --resume RUN_ID，二选一")
        if args.resume:
            if not re.fullmatch(r"run-[0-9-]+", args.resume):
                raise ValueError("运行编号无效")
            run = RunDir.open(runs / args.resume)
            if args.backend is None:
                args.backend = run.state().versions.get("backend")
    cfg = load_config(args.config, backend=args.backend)
    if not cfg.llm.tiers:
        raise ValueError("配置缺少 llm.tiers")
    gateway.notify(f"后端：{cfg.llm.backend}")
    for tier, entry in cfg.llm.tiers.items():
        provider = cfg.llm.providers.get(entry.provider)
        if provider is None:
            raise ValueError(f"未配置供应商：{entry.provider}")
        gateway.notify(f"{tier}：{provider.kind} / {entry.model}")
    missing = missing_keys(cfg.llm)
    if missing:
        raise ValueError(f"缺少环境变量：{', '.join(missing)}")
    if args.command == "check":
        gateway.notify("配置和环境变量已就绪。未发送 API 请求。")
        return 0
    single_strategy(cfg)
    run = run or RunDir.create(runs, args.request, branches=0)
    gateway.notify(f"运行目录：{run.path}")
    start(run, cfg, config_sha256(args.config))
    while True:
        client = LLMClient(
            cfg.llm, trace=run.trace, ledger=run.ledger(run.state().data["budget_usd"])
        )
        try:
            state = intake(run, client, gateway)
            if args.command == "prepare" and state in ("S2", "S2b", "S3", "S4"):
                state = propose(run, cfg, client)
            break
        except BudgetExceeded:
            if not extend_budget(run, gateway, cfg):
                return 1
        except (LLMError, EOFError, KeyboardInterrupt, ValueError, OSError):
            run.trace.emit("run", status="paused", state=run.state().state)
            flag = f' --config "{args.config}"' if args.config else ""
            gateway.notify(
                f"续跑：python -m eda_agent.cli {args.command} --resume {run.run_id}{flag}"
            )
            raise
    if state == "stopped":
        gateway.notify("已停止：用户拒绝需求。")
        return 1
    run.trace.emit("run", status="paused", state=state)
    gateway.notify(f"冻结规格：{run.path / 'spec.json'}")
    if state == "G1":
        design = run.latest_design()
        if design is None or design.spec_sha256 != checked_spec(run).frozen_sha256:
            raise ValueError("设计快照与冻结规格不一致")
        path = run.iteration_dir(run.latest_iteration()) / "design.json"
        gateway.notify(f"待检查设计：{path}（未做 G1/G2/G3）")
    gateway.notify(f"下一步：{state}；累计费用：${run.state().cost_usd:.6f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return execute(_args(argv), ConsoleGateway(), REPO_ROOT / "runs")
    except (EOFError, KeyboardInterrupt):
        return 130
    except (LLMError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
