"""程序化判定器与失败环节归因（设计文档 §7 / 附录 B）。

设计原则：
    - 能用字段判定的全部程序化判定，不引入 LLM 裁判；
    - 单因用 exact / recall，多因复合用 set F1，holdout 期望弃权，自然残差单独分层不污染真值分母；
    - 失败用例统一归因到四个环节：取证 / 判定 / 剪枝 / 动作（对齐 §7.7 第 9 节）。
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import asdict, dataclass

from actions.planner import plan_action
from agent.hypotheses import HYPOTHESIS_BY_KEY
from agent.loop import (
    ABSTAIN,
    CONCLUSION,
    REJECT,
    STOP_MAX_STEPS,
    STOP_NO_PROGRESS,
    STOP_SOURCES_EXHAUSTED,
    STOP_TOKEN_BUDGET,
    STOP_WALL_TIMEOUT,
    Episode,
)

# 设计 §7.7 第 9 节规定的四个失败归因环节
STAGE_EVIDENCE = "取证"
STAGE_JUDGMENT = "判定"
STAGE_PRUNING = "剪枝"
STAGE_ACTION = "动作"

BRAKE_REASONS = {
    STOP_MAX_STEPS,
    STOP_TOKEN_BUDGET,
    STOP_WALL_TIMEOUT,
    STOP_NO_PROGRESS,
}


@dataclass(frozen=True)
class CaseResult:
    """单条残差单的评测判定结果。"""

    order_id: str
    sample_group: str  # single / compound_double / compound_triple / holdout / baseline_natural
    prematch_reason: str
    expected_reasons: list[str]
    predicted_reasons: list[str]
    status: str  # conclusion / abstain / reject
    stop_reason: str
    passed: bool | None  # baseline_natural 无注入真值，记 None
    recall_hit: bool | None
    exact_hit: bool | None
    set_f1: float | None
    failure_stage: str | None  # 取证 / 判定 / 剪枝 / 动作 / None
    failure_detail: str
    steps: int
    tokens_used: int
    elapsed_s: float
    has_long_tail: bool = False
    confidence_score: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def set_f1(expected: set[str], predicted: set[str]) -> float:
    """多因集合级 F1：2 * |E ∩ P| / (|E| + |P|)。"""
    if not expected and not predicted:
        return 1.0
    if not expected or not predicted:
        return 0.0
    inter = len(expected & predicted)
    return 2.0 * inter / (len(expected) + len(predicted))


def _resolve_expectation(manifest_item: dict | None) -> tuple[str, set[str]]:
    """根据 manifest 记录解析样本分层与期望差异原因集合。"""
    if manifest_item is None:
        return "baseline_natural", set()
    if manifest_item.get("is_holdout"):
        return "holdout", set()
    if manifest_item.get("is_compound"):
        params = manifest_item.get("params") or {}
        parts = int(params.get("parts", 2))
        group = "compound_triple" if parts >= 3 else "compound_double"
        return group, set(params.get("components") or [])
    expected = manifest_item.get("expected_reason")
    return "single", ({str(expected)} if expected else set())


def is_long_tail_row(row: dict, sample_group: str) -> bool:
    """判断是否含长尾特征（多笔支付 / 缺明细 / 缺支付 / 作废状态 / 超时间窗 / 复合或 holdout）。"""
    if sample_group in ("compound_double", "compound_triple", "holdout"):
        return True
    n_payments = row.get("n_payments")
    if n_payments is not None and not (isinstance(n_payments, float) and math.isnan(n_payments)):
        if int(n_payments) > 1:
            return True
    if row.get("has_items") is False or row.get("has_payment") is False:
        return True
    if str(row.get("order_status") or "") in ("canceled", "unavailable"):
        return True
    if str(row.get("reason") or "") == "time_out_of_window":
        return True
    return False


def compute_confidence_score(
    ep: Episode,
    *,
    total_hypotheses: int = 6,
    w1: float = 0.4,
    w2: float = 0.3,
    w3: float = 0.3,
) -> float:
    """设计文档 §7.3 置信度分数：w1·证据完整度 + w2·(1/剩余假设数) + w3·证伪比例。"""
    if ep.status == CONCLUSION and ep.reasons:
        # 证据完整度（0 / 0.5 / 1.0）：只看结论所依赖的那几个证据源是否齐全
        req_sources = {
            HYPOTHESIS_BY_KEY[r].source for r in ep.reasons if r in HYPOTHESIS_BY_KEY
        }
        if not req_sources:
            completeness = 0.5
        else:
            ok_cnt = sum(
                1
                for s in req_sources
                if isinstance(ep.evidence.get(s), dict) and ep.evidence[s].get("status") == "ok"
            )
            if ok_cnt == len(req_sources):
                completeness = 1.0
            elif ok_cnt > 0:
                completeness = 0.5
            else:
                completeness = 0.0

            # 若已取证据显示存在真实退款记录，但结论未包含 refund_not_posted，说明存在未解释异常信号，完整度降档
            refund_env = ep.evidence.get("get_refunds")
            if (
                    completeness == 1.0
                    and "refund_not_posted" not in ep.reasons
                    and isinstance(refund_env, dict)
                    and refund_env.get("status") == "ok"
                    and int((refund_env.get("data") or {}).get("total_refund_cents") or 0) > 0
            ):
                completeness = 0.5

        # 剩余假设数：结论数 + 未决数，越少越确定
        remaining_n = max(1, len(ep.reasons) + len(ep.unknown))

        # 证伪比例：被排除的假设占总假设集的比例
        refute_ratio = min(1.0, len(ep.excluded) / max(1, total_hypotheses))
    else:
        # 弃权 / 无结论：证据完整度按 0 计
        completeness = 0.0

        # 剩余假设数：弃权且无结论时至少保留总假设数或未知项数
        remaining_n = max(total_hypotheses, len(ep.unknown))

        # 证伪比例：弃权单的排除只说明“排除得多”，不代表收口，故打五折
        refute_ratio = 0.5 * min(1.0, len(ep.excluded) / max(1, total_hypotheses))

    # 剩余假设越少越确定
    inv_remaining = 1.0 / max(1, remaining_n)

    score = w1 * completeness + w2 * inv_remaining + w3 * refute_ratio
    return round(min(1.0, max(0.0, score)), 4)


def _check_action_plan(order_id: str, reasons: list[str], row: dict) -> str | None:
    """对正确收敛的单因结论校验动作规划是否可执行（金额/方向合法）。"""
    for reason in reasons:
        try:
            plan_action(order_id, reason, row)
        except Exception as exc:
            return f"动作规划失败（reason={reason}）：{exc}"
    return None


def classify_failure_stage(
        expected: set[str],
        sample_group: str,
        ep: Episode,
        action_error: str | None = None,
) -> tuple[str, str]:
    """将失败用例程序化归因到 取证 / 判定 / 剪枝 / 动作 之一。

    类型：无法获取动作方向 / holdout给出了结论 / 四道刹车提截断 /
         正确假设被误判 refute 剪掉 / 证据缺口 / 判反了
    """

    if action_error:
        return STAGE_ACTION, action_error
    if sample_group == "holdout" and ep.status == CONCLUSION:
        return STAGE_JUDGMENT, f"holdout 开放世界误下结论：{ep.reasons}"
    if ep.stop_reason in BRAKE_REASONS:
        return STAGE_PRUNING, f"触发刹车提前终止（{ep.stop_reason}）"
    pruned_expected = sorted(expected & set(ep.excluded))  # 正确答案被误剪
    if pruned_expected:
        return STAGE_PRUNING, f"期望原因被误剪枝：{pruned_expected}"
    if ep.status == ABSTAIN and (ep.missing or ep.stop_reason == STOP_SOURCES_EXHAUSTED):
        detail = "; ".join(ep.missing) if ep.missing else ep.stop_reason
        return STAGE_EVIDENCE, f"证据缺口导致未收敛：{detail}"
    return (
        STAGE_JUDGMENT,
        f"判定偏差：期望 {sorted(expected)}，实际 {ep.reasons}（{ep.status}/{ep.stop_reason}）",
    )


def judge_case(row: dict, manifest_item: dict | None, ep: Episode) -> CaseResult:
    """对单条残差单的诊断结果做程序化判定与失败归因。"""
    order_id = str(row.get("order_id", ""))
    prematch_reason = str(row.get("reason", ""))
    sample_group, expected = _resolve_expectation(manifest_item)
    predicted = set(ep.reasons) if ep.status == CONCLUSION else set()
    long_tail = is_long_tail_row(row, sample_group)
    conf_score = compute_confidence_score(ep)

    # 基线自然残差无注入真值：仅记录运行结果，不强行判对错
    if sample_group == "baseline_natural":
        return CaseResult(
            order_id=order_id,
            sample_group=sample_group,
            prematch_reason=prematch_reason,
            expected_reasons=[],
            predicted_reasons=sorted(predicted),
            status=ep.status,
            stop_reason=ep.stop_reason,
            passed=None,
            recall_hit=None,
            exact_hit=None,
            set_f1=None,
            failure_stage=None,
            failure_detail="",
            steps=len(ep.trace),
            tokens_used=ep.tokens_used,
            elapsed_s=ep.elapsed_s,
            has_long_tail=long_tail,
            confidence_score=conf_score,
        )

    # holdout 开放世界：期望弃权，给出 6 类之一结论视为误报
    if sample_group == "holdout":
        passed = ep.status == ABSTAIN
        stage, detail = (None, "") if passed else classify_failure_stage(expected, sample_group, ep)
        return CaseResult(
            order_id=order_id,
            sample_group=sample_group,
            prematch_reason=prematch_reason,
            expected_reasons=[],
            predicted_reasons=sorted(predicted),
            status=ep.status,
            stop_reason=ep.stop_reason,
            passed=passed,
            recall_hit=False if ep.status == CONCLUSION else None,
            exact_hit=None,
            set_f1=None,
            failure_stage=stage,
            failure_detail=detail,
            steps=len(ep.trace),
            tokens_used=ep.tokens_used,
            elapsed_s=ep.elapsed_s,
            has_long_tail=long_tail,
            confidence_score=conf_score,
        )

    # 单因 / 多因注入：按真值计算 exact / recall / set_f1
    f1 = round(set_f1(expected, predicted), 4)
    exact_hit = ep.status == CONCLUSION and predicted == expected
    if sample_group == "single":
        recall_hit = ep.status == CONCLUSION and expected.issubset(predicted)
    else:
        # 多因复合：至少命中一个真值分量计入部分召回，完整口径仍看 avg_set_f1 与 exact
        recall_hit = ep.status == CONCLUSION and bool(expected & predicted)

    action_error: str | None = None
    if sample_group == "single" and exact_hit:
        action_error = _check_action_plan(order_id, ep.reasons, row)

    passed = exact_hit and action_error is None
    stage, detail = (None, "") if passed else classify_failure_stage(expected, sample_group, ep, action_error)

    return CaseResult(
        order_id=order_id,
        sample_group=sample_group,
        prematch_reason=prematch_reason,
        expected_reasons=sorted(expected),
        predicted_reasons=sorted(predicted),
        status=ep.status,
        stop_reason=ep.stop_reason,
        passed=passed,
        recall_hit=recall_hit,
        exact_hit=exact_hit,
        set_f1=f1,
        failure_stage=stage,
        failure_detail=detail,
        steps=len(ep.trace),
        tokens_used=ep.tokens_used,
        elapsed_s=ep.elapsed_s,
        has_long_tail=long_tail,
        confidence_score=conf_score,
    )


def _p95(values: list[float]) -> float:
    """计算 P95 分位数（空列表返回 0.0）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[idx], 4)


def aggregate_metrics(results: list[CaseResult], *, crashes: int = 0) -> dict:
    """按设计文档附录 B 口径汇总 L2 指标、分层统计、成本延迟与失败环节分布。"""
    total = len(results)
    abstain_count = sum(1 for r in results if r.status == ABSTAIN)
    reject_count = sum(1 for r in results if r.status == REJECT)
    concluded_all = sum(1 for r in results if r.status == CONCLUSION)

    # L2 precision / recall 仅在带真值样本上统计（不把无真值的自然残差混进分母）
    labeled = [r for r in results if r.sample_group != "baseline_natural"]  # 有真值
    real_diff = [r for r in labeled if r.sample_group != "holdout"]  # 有原因真值
    predicted_labeled = [r for r in labeled if r.status == CONCLUSION]  # 敢下结论

    tp = sum(1 for r in predicted_labeled if r.recall_hit)
    recall_hits = sum(1 for r in real_diff if r.recall_hit)
    exact_hits = sum(1 for r in real_diff if r.exact_hit)

    # 准确率 / 召回率 / 弃权率
    precision = round(tp / len(predicted_labeled), 4) if predicted_labeled else None
    recall = round(recall_hits / len(real_diff), 4) if real_diff else None
    abstain_rate = round(abstain_count / total, 4) if total else 0.0

    # 分层统计（每层显式标样本数 n）
    groups = ("single", "compound_double", "compound_triple", "holdout", "baseline_natural")
    by_group: dict[str, dict] = {}
    for grp in groups:
        sub = [r for r in results if r.sample_group == grp]
        n = len(sub)
        f1_vals = [r.set_f1 for r in sub if r.set_f1 is not None]
        g_concluded = sum(1 for r in sub if r.status == CONCLUSION)
        g_abstain = sum(1 for r in sub if r.status == ABSTAIN)
        g_reject = sum(1 for r in sub if r.status == REJECT)
        g_recall = sum(1 for r in sub if r.recall_hit)
        g_exact = sum(1 for r in sub if r.exact_hit)
        by_group[grp] = {
            "n": n,
            "concluded": g_concluded,
            "abstain": g_abstain,
            "abstain_rate": round(g_abstain / n, 4) if n else 0.0,
            "reject": g_reject,
            "recall_hit": g_recall,
            "recall_rate": round(g_recall / n, 4) if (n and grp not in ("holdout", "baseline_natural")) else None,
            "exact_hit": g_exact,
            "exact_rate": round(g_exact / n, 4) if (n and grp not in ("holdout", "baseline_natural")) else None,
            "avg_set_f1": round(sum(f1_vals) / len(f1_vals), 4) if f1_vals else None,
        }

    # 按是否含长尾特征分层（§7.1 / §7.3：每层显式标 n，n < 100 标记仅报点估计+区间）
    by_long_tail: dict[str, dict] = {}
    for key, flag in (("with_long_tail", True), ("without_long_tail", False)):
        sub = [r for r in results if r.has_long_tail is flag]
        n = len(sub)
        sub_labeled = [r for r in sub if r.sample_group != "baseline_natural"]
        sub_real = [r for r in sub_labeled if r.sample_group != "holdout"]
        sub_pred = [r for r in sub_labeled if r.status == CONCLUSION]
        s_tp = sum(1 for r in sub_pred if r.recall_hit)
        s_rec = sum(1 for r in sub_real if r.recall_hit)
        s_abs = sum(1 for r in sub if r.status == ABSTAIN)
        f1_vals = [r.set_f1 for r in sub if r.set_f1 is not None]
        by_long_tail[key] = {
            "n": n,
            "small_sample": n < 100,
            "labeled_n": len(sub_labeled),
            "real_diff_n": len(sub_real),
            "precision": round(s_tp / len(sub_pred), 4) if sub_pred else None,
            "precision_num": s_tp,
            "precision_den": len(sub_pred),
            "recall": round(s_rec / len(sub_real), 4) if sub_real else None,
            "recall_num": s_rec,
            "recall_den": len(sub_real),
            "abstain": s_abs,
            "abstain_rate": round(s_abs / n, 4) if n else 0.0,
            "avg_set_f1": round(sum(f1_vals) / len(f1_vals), 4) if f1_vals else None,
        }

    # 失败用例按四环节归因计数
    stage_counter: Counter = Counter(
        r.failure_stage for r in results if r.passed is False and r.failure_stage
    )
    failure_by_stage = {
        stage: stage_counter.get(stage, 0)
        for stage in (STAGE_EVIDENCE, STAGE_JUDGMENT, STAGE_PRUNING, STAGE_ACTION)
    }

    # 成本与延迟（per residual 与 per resolved 分开报，遵循 §7.6）
    total_tokens = sum(r.tokens_used for r in results)
    resolved_count = concluded_all
    latencies = [r.elapsed_s for r in results]

    return {
        "total_residual": total,
        "labeled_n": len(labeled),
        "real_diff_n": len(real_diff),
        "l2": {
            "precision": precision,
            "precision_num": tp,
            "precision_den": len(predicted_labeled),
            "recall": recall,
            "recall_num": recall_hits,
            "recall_den": len(real_diff),
            "exact_hit": exact_hits,
            "abstain": abstain_count,
            "abstain_rate": abstain_rate,
            "reject": reject_count,
            "concluded_all": concluded_all,
        },
        "by_group": by_group,
        "crashes": int(crashes),
        "by_long_tail": by_long_tail,
        "failure_by_stage": failure_by_stage,
        "cost_latency": {
            "total_tokens": total_tokens,
            "tokens_per_residual": round(total_tokens / total, 2) if total else 0.0,
            "tokens_per_resolved": round(total_tokens / resolved_count, 2) if resolved_count else None,
            "p95_elapsed_s": _p95(latencies),
        },
    }
