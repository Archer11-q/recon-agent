"""置信度分箱单调性验证、risk–coverage 曲线与全局每万笔口径（设计文档 §7.3 / §7.1 / §10 R6）。

核心铁律（§10 降级铁律）：
  - 分箱验证必须检验「分数越高、实际错误率越低」是否单调；
  - 若不单调，严格触发 R6 降级为「弃权率 + 误报率」双指标，明确写「risk–coverage 未完成」，绝不画假曲线；
  - 全局漏报必须把 L1 预匹配盲区（注入假对平数）算进去，分母为原始单总数换算每万笔。
"""

from __future__ import annotations

import math

from eval.audit import format_wilson_ci, wilson_ci
from eval.judge import CaseResult

# 固定低/中/高 3 档置信度分箱边界（覆盖 [0, 1]，确保全量评测每箱样本量 n >= 100，避免极稀疏箱引入采样噪声）
SCORE_BINS: tuple[tuple[str, float, float], ...] = (
    ("[0.00, 0.60)", 0.00, 0.60),
    ("[0.60, 0.80)", 0.60, 0.80),
    ("[0.80, 1.00]", 0.80, 1.01),
)

def _bin_monotonicity(cases: list[CaseResult]) -> tuple[list[dict], bool]:
    """按置信度分箱统计每箱实际错误率，并检验非空箱错误率是否随分数升高单调非增。"""
    bins_out: list[dict] = []
    non_empty_rates: list[float] = []

    for label, lo, hi in SCORE_BINS:
        sub = [r for r in cases if lo <= r.confidence_score < hi]
        n = len(sub)
        errors = sum(1 for r in sub if r.passed is False)
        err_rate = round(errors / n, 4) if n else None
        bins_out.append({
            "bin": label,
            "n": n,
            "errors": errors,
            "error_rate": err_rate,
            "wilson_95_str": format_wilson_ci(errors, n),
        })
        if n > 0 and err_rate is not None:
            non_empty_rates.append(err_rate)

    # 至少 2 个非空箱且错误率随分数升高单调非增（允许相等）才视为有效排序信号
    monotonic = len(non_empty_rates) >= 2 and all(
        non_empty_rates[i + 1] <= non_empty_rates[i] + 1e-9
        for i in range(len(non_empty_rates) - 1)
    )
    return bins_out, monotonic


def _compute_stratum_rc(cases: list[CaseResult]) -> dict:
    """对单个分层（仅限有真值样本）计算分箱单调性、risk@80% 与 coverage@5%risk（或 R6 降级）。"""
    n = len(cases)
    bins_out, monotonic = _bin_monotonicity(cases)
    abstain_cnt = sum(1 for r in cases if r.status == "abstain")
    fp_cnt = sum(1 for r in cases if r.status == "conclusion" and not r.recall_hit)
    abstain_rate = round(abstain_cnt / n, 4) if n else 0.0
    fp_rate = round(fp_cnt / n, 4) if n else 0.0

    # 按分数从高到低排序（同分按 order_id 稳定排序）
    ordered = sorted(cases, key=lambda r: (-r.confidence_score, r.order_id))

    risk_at_80: float | None = None
    risk_at_80_num = 0
    risk_at_80_den = 0
    risk_at_80_ci = "-"
    cov_at_5_risk: float | None = None

    if monotonic and n > 0:
        k80 = max(1, math.ceil(0.8 * n))
        top80 = ordered[:k80]
        err80 = sum(1 for r in top80 if r.passed is False)
        risk_at_80 = round(err80 / k80, 4)
        risk_at_80_num = err80
        risk_at_80_den = k80
        risk_at_80_ci = format_wilson_ci(err80, k80)

        # 从高分到低分扫描，找错误率 <= 5% 时的最大覆盖率
        best_cov = 0.0
        cum_err = 0
        for idx, r in enumerate(ordered, start=1):
            if r.passed is False:
                cum_err += 1
            if (cum_err / idx) <= 0.05 + 1e-12:
                best_cov = idx / n
        cov_at_5_risk = round(best_cov, 4)

    r6_degraded = not monotonic
    return {
        "n": n,
        "small_sample": n < 100,
        "monotonic": monotonic,
        "r6_degraded": r6_degraded,
        "r6_note": (
            "risk–coverage 未完成（分箱不单调，按 R6 降级为弃权率 + 误报率）"
            if r6_degraded
            else "分箱单调验证通过"
        ),
        "risk_at_80": risk_at_80,
        "risk_at_80_num": risk_at_80_num,
        "risk_at_80_den": risk_at_80_den,
        "risk_at_80_wilson_95": risk_at_80_ci,
        "coverage_at_5pct_risk": cov_at_5_risk,
        "fallback_abstain_rate": abstain_rate,
        "fallback_fp_rate": fp_rate,
        "bins": bins_out,
    }


def evaluate_risk_coverage(results: list[CaseResult]) -> dict:
    """在有真值残差样本上做总体与含/不含长尾分层的 risk–coverage 与单调性验证。"""
    labeled = [r for r in results if r.sample_group != "baseline_natural"]
    with_lt = [r for r in labeled if r.has_long_tail]
    without_lt = [r for r in labeled if not r.has_long_tail]

    return {
        "overall": _compute_stratum_rc(labeled),
        "with_long_tail": _compute_stratum_rc(with_lt),
        "without_long_tail": _compute_stratum_rc(without_lt),
    }


def compute_global_metrics(
    summary: dict,
    prematch: dict | None,
    prematch_eval: dict | None = None,
) -> dict:
    """按设计 §7.1 与附录 B 计算全局每万笔误报 / 漏报（漏报必含 L1 预匹配盲区）。"""
    total_orders = int((prematch or {}).get("total") or 0)
    l2 = summary.get("l2") or {}

    if total_orders <= 0:
        return {
            "status": "missing_prematch_total",
            "total_orders": 0,
            "false_positive_count": 0,
            "false_positive_per_10k": None,
            "l2_false_negative_count": 0,
            "l1_blind_false_negative_count": 0,
            "total_false_negative_count": 0,
            "false_negative_per_10k": None,
        }

    # 全局误报：有真值样本中判为有结论但未命中真实差异（含 holdout 误判与单因错判）
    fp_count = max(0, int(l2.get("precision_den", 0)) - int(l2.get("precision_num", 0)))
    # L2 可见漏报：残差集内真实差异单未被正确召回的数量
    l2_fn_count = max(0, int(l2.get("recall_den", 0)) - int(l2.get("recall_num", 0)))
    # L1 盲区漏报：预匹配误判为对平的注入差异单数（来源 d49_prematch_eval.json）
    l1_blind_fn = int(((prematch_eval or {}).get("false_match_on_injected") or {}).get("numerator", 0))
    total_fn = l2_fn_count + l1_blind_fn

    scale = 10000.0 / total_orders
    fp_ci = wilson_ci(fp_count, total_orders)
    fn_ci = wilson_ci(total_fn, total_orders)

    return {
        "status": "computed",
        "total_orders": total_orders,
        "false_positive_count": fp_count,
        "false_positive_per_10k": round(fp_count * scale, 2),
        "false_positive_per_10k_wilson_95": (
            [round(fp_ci[0] * 10000.0, 2), round(fp_ci[1] * 10000.0, 2)] if fp_ci else None
        ),
        "l2_false_negative_count": l2_fn_count,
        "l1_blind_false_negative_count": l1_blind_fn,
        "total_false_negative_count": total_fn,
        "false_negative_per_10k": round(total_fn * scale, 2),
        "false_negative_per_10k_wilson_95": (
            [round(fn_ci[0] * 10000.0, 2), round(fn_ci[1] * 10000.0, 2)] if fn_ci else None
        ),
    }
