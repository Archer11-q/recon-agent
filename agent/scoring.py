"""取证排序（设计文档 §4.2）：分数 = 先验增益 × 证据可得性 / 查询成本。

按分数而不是固定顺序查：
    - 避免高成本先查
    - 避免 6 条假设分数一致导致顺序恒定不变
因此引入公式：假设测的先验增益、状态测可得性、证据源的成本。
排序只是“下一个查什么”，不产出结论；结论只能由 hypotheses.judge 给。
"""

from __future__ import annotations

from pathlib import Path

import yaml

from agent.hypotheses import Hypothesis
from pipeline.prematch import CONFIG_PATH as PREMATCH_CONFIG_PATH
from pipeline.prematch import load_config as load_prematch_config
from tools.registry import COST_RANK, TOOLS

CONFIG_PATH = Path("configs/agent.yaml")


def load_config(path: Path = CONFIG_PATH) -> dict:
    """读 configs/agent.yaml。缺文件直接报清楚，不要静默用默认值。"""
    if not path.exists():
        raise SystemExit(f"[agent] 找不到配置：{path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def build_params(agent_cfg: dict, prematch_cfg: dict | None = None) -> dict:
    """拼出判定用参数。

    账期与作废状态跟预匹配是同一份口径，所以从 configs/prematch.yaml 读，
    不在这里复制一份——复制了就会有一天两边对不上，而且没人发现。
    """
    if prematch_cfg is None:
        prematch_cfg = load_prematch_config(PREMATCH_CONFIG_PATH)
    thresholds = agent_cfg["thresholds"]
    return {
        "ledger_offset_days": int(prematch_cfg["time"]["ledger_offset_days"]),  # 1
        "void_statuses": tuple(prematch_cfg["preconditions"]["exclude_status"]),  # ("canceled", "unavailable")
        "combo_amount_tolerance_cents": int(thresholds["combo_amount_tolerance_cents"]),  # 1
        "duplicate_amount_tolerance_cents": int(thresholds["duplicate_amount_tolerance_cents"]),  # 0
        "installment_fee_rate_min": float(thresholds["installment_fee_rate_min"]),  # 0.005
        "installment_fee_rate_max": float(thresholds["installment_fee_rate_max"]),  # 0.06
        "availability_after_gap": float(agent_cfg["availability_after_gap"]),  # 0.2
        "default_availability": float(agent_cfg["default_availability"]),  # 1.0
    }


def source_costs() -> dict[str, int]:
    """证据源成本：直接取工具元数据里的 cost_level，不在排序层再维护一张表。"""
    return {name: COST_RANK[tool.cost_level] for name, tool in TOOLS.items()}


def score(
        hypothesis: Hypothesis,
        *,
        prior_gain: float,
        availability: float,
        cost_rank: int,
) -> float:
    """分数 = 先验增益 × 可得性 / 成本等级。

    成本是分母：贵一倍，分数就掉一半，所以贵的源排不进第一步（设计 §6 的用途）。
    成本 ≤ 0 是配置错误，直接抛，不静默兜底。
    """
    if cost_rank <= 0:
        raise ValueError(f"cost_rank 必须为正：{hypothesis.key} -> {cost_rank}")
    return float(prior_gain) * float(availability) / float(cost_rank)


def score_all(
        hypotheses: tuple[Hypothesis, ...] | list[Hypothesis],
        *,
        prior_gain: dict[str, float],
        costs: dict[str, int],
        availability: dict[str, float] | None = None,
        boost: dict[str, dict[str, float]] | None = None,
        reason: str | None = None,
        default_availability: float = 1.0,
) -> list[tuple[Hypothesis, float]]:
    """按分数降序返回 (假设, 分数)，同分按 key 字典序保证可复现。

    供循环写入 trace（打印每轮打分演化），避免在 loop.py 里重复一遍打分公式。
    """
    availability = availability or {}
    matched_boost = (boost or {}).get(reason or "", {})

    scored: list[tuple[float, str, Hypothesis]] = []
    for hypothesis in hypotheses:
        gain = float(prior_gain[hypothesis.key]) * float(matched_boost.get(hypothesis.key, 1.0))
        available = float(availability.get(hypothesis.source, default_availability))
        value = score(
            hypothesis,
            prior_gain=gain,
            availability=available,
            cost_rank=costs[hypothesis.source],
        )
        scored.append((value, hypothesis.key, hypothesis))

    scored.sort(key=lambda item: (-item[0], item[1]))  # 分数不同降序；相同按字典序升序
    return [(hypothesis, value) for value, _, hypothesis in scored]


def rank(
        hypotheses: tuple[Hypothesis, ...] | list[Hypothesis],
        *,
        prior_gain: dict[str, float],
        costs: dict[str, int],
        availability: dict[str, float] | None = None,
        boost: dict[str, dict[str, float]] | None = None,
        reason: str | None = None,
        default_availability: float = 1.0,
) -> list[Hypothesis]:
    """按分数降序排；同分按 key 字典序，保证同一输入永远同一顺序（可复现）。"""
    return [
        hypothesis
        for hypothesis, _ in score_all(
            hypotheses,
            prior_gain=prior_gain,
            costs=costs,
            availability=availability,
            boost=boost,
            reason=reason,
            default_availability=default_availability,
        )
    ]


def next_source(ranked: list[Hypothesis], *, tried: tuple[str, ...] = ()) -> str | None:
    """一次只调一个源：返回排最前、且还没调用过的那个源。

    同源的多个假设共用一次调用（get_payments 一次就能喂 4 条假设），
    所以这里按源去重，不是按假设去重。
    """
    for hypothesis in ranked:
        if hypothesis.source not in tried:
            return hypothesis.source
    return None


def source_order(ranked: list[Hypothesis]) -> list[str]:
    """把排序结果压成"按顺序该调的源"列表，供 trace 记录决策过程。"""
    order: list[str] = []
    for hypothesis in ranked:
        if hypothesis.source not in order:
            order.append(hypothesis.source)
    return order
