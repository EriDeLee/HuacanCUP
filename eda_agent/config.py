"""读取配置：EDA_AGENT_CONFIG 指定的文件，否则 config.yaml，再否则 config.example.yaml。

配置里的相对路径一律以仓库根目录为准。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parent.parent


class Timeouts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default_s: float = 300
    route_s: float = 900
    sim_s: float = 120


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sandbox_home: Path
    kicad_cli: Path
    kicad_python: Path
    kicad_share: Path
    ngspice_lib: Path
    fastroute: Path
    krt_python: Path
    krt_route: Path
    # 只在 Linux 的布线器对比里用（ADR-0004），没装就留空。
    tracemaker: Path | None = None
    timeouts: Timeouts = Timeouts()


class GatesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # G1 额定值检查：网络电压（电流、功耗）≤ 器件额定值 × 降额系数（PLAN §7）
    derating: float = Field(default=0.8, gt=0, le=1)


class PcbConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # G3 线宽检查和版图智能体定线宽用的铜厚、温升（IPC-2221，PLAN §7 G3）
    copper_thickness_um: float = Field(default=35.0, gt=0)  # 1 oz/ft²
    temp_rise_c: float = Field(default=10.0, gt=0)


class PlacementWeights(BaseModel):
    """自动摆放的打分权重（ADR-0018）。各项换算成 mm 量级，hpwl 是 1。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    hpwl: float = Field(default=1.0, ge=0, description="总线长 HPWL（mm）")
    block: float = Field(
        default=0.5, ge=0, description="同一功能块的元件聚在一起：块内元件中心外包框的半周长"
    )
    flow: float = Field(
        default=0.3, ge=0, description="信号按流向从左往右排：元件中心离它的流向位置的距离"
    )
    edge: float = Field(
        default=1.0, ge=0, description="离板边太近（比 edge_preferred_mm 近）的距离"
    )
    overlap: float = Field(default=40.0, gt=0, description="courtyard 重叠、出区域：每 mm 的惩罚")


class PlacementConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["auto", "rows"] = "auto"  # rows = 原来的按行排，用来对比
    seed: int = 1  # 同样的输入和种子得到同样的摆放
    restarts: int = Field(default=1, ge=1)  # 用 seed、seed+1… 各摆一次，取分数最好的
    iterations_per_part: int = Field(default=1500, ge=1)
    min_gap_mm: float = Field(default=1.0, ge=0)  # 元件 courtyard 之间留的最小间隙（给走线留通道）
    # courtyard 离板边的最小距离，板边连接器就贴在这条线上
    edge_margin_mm: float = Field(default=1.0, ge=0)
    edge_preferred_mm: float = Field(default=2.5, ge=0)  # 非连接器元件离板边最好不要比这更近
    weights: PlacementWeights = PlacementWeights()


ProviderKind = Literal["anthropic", "openai_chat", "openai_responses"]
Tier = Literal["cheap", "mid", "strong"]


class ProviderConfig(BaseModel):
    """一个供应商入口。密钥不写在这里，只写放密钥的环境变量名（AGENTS.md）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ProviderKind
    base_url: str
    api_key_env: str
    # 结构化输出：native = 用接口自带的 JSON Schema 约束；prompt = 只在提示里给 Schema、本地校验
    # （有的 OpenAI 兼容网关不支持 response_format）。两种都在本地再校验一次。
    structured: Literal["native", "prompt"] = "native"
    # Anthropic：x-api-key（官方）或 bearer（部分网关）
    auth: Literal["x-api-key", "bearer"] = "x-api-key"
    anthropic_version: str = "2023-06-01"
    # Chat Completions：新接口用 max_completion_tokens，老的兼容网关只认 max_tokens
    max_tokens_field: Literal["max_completion_tokens", "max_tokens"] = "max_completion_tokens"


class TierConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str  # providers 里的名字
    model: str  # 供应商那边的模型名
    max_tokens: int = Field(default=8192, gt=0)


class Price(BaseModel):
    """美元 / 百万 token。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cached_input: float | None = Field(default=None, ge=0)  # 缺省按 input 算
    cache_write: float | None = Field(default=None, ge=0)  # 缺省按 input 算
    estimated: bool = False  # 不是从官方价目表抄的，是估计


class RetryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attempts: int = Field(default=5, ge=1)  # 网络错误、限流、5xx 最多试几次（含第一次）
    base_delay_s: float = Field(default=2.0, ge=0)
    max_delay_s: float = Field(default=60.0, ge=0)


class LlmCacheConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = True
    dir: Path = Path("runs/.llm_cache")
    # 多路并行时缓存是否跨路共享（D44，默认共享）
    share_across_branches: bool = True


class LlmConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    tiers: dict[Tier, TierConfig] = Field(default_factory=dict)
    backend: str = "default"
    backends: dict[str, dict[Tier, TierConfig]] = Field(default_factory=dict)
    prices: dict[str, Price] = Field(default_factory=dict)  # 键是模型名
    timeout_s: float = Field(default=300, gt=0)
    retry: RetryConfig = RetryConfig()
    structured_attempts: int = Field(default=3, ge=1, le=3)  # AGENTS.md：校验失败重试 ≤3 次
    cache: LlmCacheConfig = LlmCacheConfig()

    def select(self, backend: str | None = None) -> LlmConfig:
        """整套切换，不能把未配置的档位悄悄发给默认供应商。"""
        name = self.backend if backend is None else backend
        if name == "default":
            return self.model_copy(update={"backend": name})
        if name not in self.backends:
            choices = ", ".join(["default", *self.backends])
            raise ValueError(f"未配置模型后端 {name}，可选：{choices}")
        tiers = self.backends[name]
        missing = {"strong", "mid", "cheap"} - tiers.keys()
        if missing:
            raise ValueError(f"后端 {name} 缺少档位：{', '.join(sorted(missing))}")
        unknown = {t.provider for t in tiers.values()} - self.providers.keys()
        if unknown:
            raise ValueError(f"后端 {name} 引用了未配置的供应商：{', '.join(sorted(unknown))}")
        return self.model_copy(update={"backend": name, "tiers": tiers})


class RetryLimits(BaseModel):
    """回退边的次数上限（PLAN §4），每一路各自计数。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    g1: int = Field(default=5, ge=0)  # S4 ↔ G1
    g2: int = Field(default=6, ge=0)  # G2 失败 → S6 → S3/S4
    g3: int = Field(default=4, ge=0)  # G3 失败 → 版图调整重布
    # 两层回退（ADR-0017/0018，D47）：同一个布线器内部，版图智能体最多调几次才换下一个布线器
    layout_per_router: int = Field(default=2, ge=0)


class OrchestratorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    budget_usd: float = Field(default=10.0, gt=0)  # 整次运行（全部路合计）的费用上限，D45
    retries: RetryLimits = RetryLimits()
    routers: tuple[str, ...] = ("tracemaker", "fastroute", "krt")  # 按顺序选第一个可用的
    topologies: int = Field(default=1, ge=1)  # 1 × 1 = 单路
    strategies: tuple[str, ...] = ("inventory",)


class SwarmConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    exchange: Literal["on", "off"] = "on"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tools: ToolsConfig
    gates: GatesConfig = GatesConfig()
    pcb: PcbConfig = PcbConfig()
    placement: PlacementConfig = PlacementConfig()
    llm: LlmConfig = LlmConfig()
    orchestrator: OrchestratorConfig = OrchestratorConfig()
    swarm: SwarmConfig = SwarmConfig()


def default_config_path() -> Path:
    env = os.environ.get("EDA_AGENT_CONFIG")
    if env:
        return Path(env)
    local = REPO_ROOT / "config.yaml"
    return local if local.exists() else REPO_ROOT / "config.example.yaml"


def _absolute(path: Path, root: Path = REPO_ROOT) -> Path:
    # 不能用 resolve()：Linux 上 venv 里的 bin/python 是指向系统 Python 的符号链接，
    # 跟过去就跑到了不带 venv 包的那个解释器（ADR-0012 第一次 CI 运行发现）。
    return path if path.is_absolute() else Path(os.path.abspath(root / path))


def load_config(path: Path | None = None, *, backend: str | None = None) -> Config:
    source = path or default_config_path()
    raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    cfg = Config.model_validate(raw)
    tools = cfg.tools
    resolved = tools.model_copy(
        update={
            name: _absolute(value)
            for name in ToolsConfig.model_fields
            if isinstance(value := getattr(tools, name), Path)
        }
    )
    cache = cfg.llm.cache.model_copy(update={"dir": _absolute(cfg.llm.cache.dir)})
    llm = cfg.llm.select(backend).model_copy(update={"cache": cache})
    return cfg.model_copy(update={"tools": resolved, "llm": llm})


def config_sha256(path: Path | None = None) -> str:
    """配置文件内容的哈希，记进每次运行（review-queue P1 第 9 条）。"""
    import hashlib

    return hashlib.sha256((path or default_config_path()).read_bytes()).hexdigest()
