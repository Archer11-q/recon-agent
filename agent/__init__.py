"""诊断层（L2）：假设集与取证顺序。

把 6 类假设协程可执行的判定条件，以及决定 [下一个查1哪个源]。
循环主体：取证 -> 回灌 -> 判定 -> 剪枝；一次只调一个源，gap 只降权不当否定
"""

from agent.hypotheses import HYPOTHESES, HYPOTHESIS_BY_KEY, REFUTE, SUPPORT, UNKNOWN, Hypothesis
from agent.scoring import (
    build_params,
    load_config,
    next_source,
    rank,
    score,
    score_all,
    source_costs,
    source_order,
)
# 注意：此处不导入 agent.loop 包，避免同一文件被加载两次报预警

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
    "score_all",
    "source_costs",
    "source_order",
]
