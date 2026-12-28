"""评测框架包（设计文档 §7 骨架）：判定器、四环节归因、九节报告与 CLI 入口。"""

from eval.judge import (
    STAGE_ACTION,
    STAGE_EVIDENCE,
    STAGE_JUDGMENT,
    STAGE_PRUNING,
    CaseResult,
    aggregate_metrics,
    judge_case,
    set_f1,
)
from eval.report import get_git_commit, render_report
from eval.audit import audit_eval_stats, render_audit_section, wilson_ci

__all__ = [
    "STAGE_ACTION",
    "STAGE_EVIDENCE",
    "STAGE_JUDGMENT",
    "STAGE_PRUNING",
    "CaseResult",
    "aggregate_metrics",
    "get_git_commit",
    "judge_case",
    "render_report",
    "set_f1",
    "audit_eval_stats",
    "render_audit_section",
    "wilson_ci",
]