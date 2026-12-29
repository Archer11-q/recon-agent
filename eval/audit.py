"""评测口径自查器与 95% Wilson 置信区间（设计文档 §7.3 / §7.8）。

把《常见作弊口径自查表》8 条红线程序化，每次产出评测报告时自动逐条核验：
  1. 只报残差集 precision → 必须同时存在全局误报/漏报口径节点
  2. 把超时算成功 → 所有 wall_timeout 样本必须为 abstain 且不计成功
  3. 弃权率不报 → abstain_rate 必须与 recall 同列
  4. 测试集 50/50 平衡 → 必须携带真实基底率（prematch 消除率 ≥ 85%）
  5. 分层后不标 n → by_group 每层必须显式带整数 n
  6. 只报单因素 → by_group 必须单列 compound_double 与 compound_triple
  7. 只测单因 → 多因分层有样本时必须输出 avg_set_f1
  8. ECE 单个数字 → 禁止输出孤立的 ece 单数指标（v1.0 不做 ECE 正式指标）
"""

from __future__ import annotations

import math

from agent.loop import ABSTAIN, STOP_WALL_TIMEOUT
from eval.judge import CaseResult


def wilson_ci(k: int, n: int, *, z: float = 1.96) -> tuple[float, float] | None:
    """计算二项比例 k/n 的 95% Wilson 置信区间（n=0 返回 None）。"""
    if n <= 0:
        return None
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def format_wilson_ci(k: int, n: int) -> str:
    """格式化 95% Wilson 区间为可读文本，供报告小节展示。"""
    ci = wilson_ci(k, n)
    if ci is None:
        return "-"
    return f"[{ci[0]:.2%}, {ci[1]:.2%}]"


def audit_eval_stats(stats: dict, results: list[CaseResult]) -> dict:
    """对照设计文档 §7.8 逐条核验 8 条口径红线，返回汇总与明细。"""
    summary = stats.get("summary") or {}
    l2 = summary.get("l2") or {}
    by_group = summary.get("by_group") or {}
    prematch = stats.get("prematch") or {}

    checks: list[dict] = []

    def _add(key: str, rule: str, passed: bool, detail: str) -> None:
        checks.append({"key": key, "rule": rule, "passed": bool(passed), "detail": detail})

    # 1. 只报残差集 precision → 加报全局误报/漏报
    has_global = isinstance(stats.get("global_metrics"), dict)
    _add(
        "global_metrics_present",
        "加报全局误报/漏报（不只报残差 precision）",
        has_global,
        "已包含 global_metrics 节点" if has_global else "缺少 global_metrics 节点",
    )

    # 2. 把超时算成功 → 超时计为弃权
    timeout_cases = [r for r in results if r.stop_reason == STOP_WALL_TIMEOUT]
    bad_timeouts = [r.order_id for r in timeout_cases if r.status != ABSTAIN or r.passed is True]
    _add(
        "timeout_is_abstain",
        "超时计为弃权，不算成功",
        len(bad_timeouts) == 0,
        f"超时样本 {len(timeout_cases)} 条，全部计为弃权" if not bad_timeouts else f"违规超时单：{bad_timeouts[:3]}",
    )

    # 3. 弃权率不报 → 弃权率与 recall 一起报
    has_both = ("abstain_rate" in l2) and ("recall" in l2)
    _add(
        "abstain_reported_with_recall",
        "弃权率与 recall 一起报",
        has_both,
        f"abstain_rate={l2.get('abstain_rate')}, recall={l2.get('recall')}" if has_both else "缺少 abstain_rate 或 recall",
    )

    # 4. 测试集 50/50 平衡 → 按真实基底率（对平 ≥ 85%）
    elim = prematch.get("elimination_rate")
    real_base = isinstance(elim, (int, float)) and elim >= 0.85
    _add(
        "real_base_rate",
        "按真实基底率评测（非 50/50 平衡）",
        real_base,
        f"L1 消除率 {elim:.2%}（真实长尾残差分布）" if real_base else "缺少 prematch_stats.json 或消除率低于 85%",
    )

    # 5. 分层后不标 n → 每格标 n
    all_have_n = bool(by_group) and all(isinstance(v.get("n"), int) for v in by_group.values())
    _add(
        "stratified_has_n",
        "每个分层显式标注样本数 n",
        all_have_n,
        f"共 {len(by_group)} 个分层均已标注 n" if all_have_n else "存在未标注整数 n 的分层",
    )

    # 6. 只报单因素 → 复合故障单独一行
    has_compound = ("compound_double" in by_group) and ("compound_triple" in by_group)
    _add(
        "compound_separated",
        "复合故障（双因/三因）单独成行",
        has_compound,
        "已单列 compound_double 与 compound_triple" if has_compound else "缺少复合故障分层",
    )

    # 7. 只测单因 → 多因用 set F1
    compound_groups = [by_group[k] for k in ("compound_double", "compound_triple") if k in by_group]
    multi_ok = all(g.get("avg_set_f1") is not None for g in compound_groups if g.get("n", 0) > 0)
    _add(
        "multi_cause_uses_set_f1",
        "多因复合使用 set F1（不只用 exact）",
        multi_ok,
        "多因分层均已输出 avg_set_f1" if multi_ok else "存在多因分层缺少 avg_set_f1",
    )

    # 8. ECE 单个数字 → 禁止输出孤立 ECE 单数（V2 不做）
    no_ece = ("ece" not in l2) and ("ece" not in summary)
    _add(
        "no_standalone_ece",
        "不报孤立 ECE 单数指标",
        no_ece,
        "未输出孤立 ECE 单数" if no_ece else "检测到孤立 ece 字段",
    )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "passed_count": passed_count,
        "total_count": len(checks),
        "all_passed": passed_count == len(checks),
        "checks": checks,
    }


def render_audit_section(audit: dict) -> list[str]:
    """将自查结果渲染为 Markdown 小节，嵌入评测报告。"""
    status_label = f"{audit['passed_count']}/{audit['total_count']} PASS"
    lines = [
        "",
        f"## 附：§7.8 常见作弊口径自查表（{status_label}）",
                "",
        "| 检查项 | 结果 | 复核状态 | 核验说明 |",
        "|---|---|---|---|",
    ]
    for item in audit.get("checks") or []:
        badge = "PASS" if item["passed"] else "FAIL"
        sign = "已核" if item["passed"] else "待修"
        lines.append(f"| {item['rule']} | **{badge}** | {sign} | {item['detail']} |")
    return lines
