"""诊断层（L2）：假设集与取证顺序。

把 6 类假设协程可执行的判定条件，以及决定 [下一个查1哪个源]。
循环主体：取证 -> 回灌 -> 剪枝 暂未实现
"""

from agent.hypotheses import HYPOTHESES, HYPOTHESIS_BY_KEY, REFUTE, SUPPORT, UNKNOWN, Hypothesis
from agent.scoring import (
    build_params,
    load_config,
    next_source,
    rank,
    score,
    source_costs,
    source_order,
)

__all__ = [
    "HYPOTHESES",
    "HYPOTHESIS_BY_KEY",
    "REFUTE",
    "SUPPORT",
    "UNKNOWN",
    "Hypothesis",
    "build_params",
    "load_config",
    "next_source",
    "rank",
    "score",
    "source_costs",
    "source_order",
]
