"""置信度分箱单调性、risk–coverage（含 R6 降级）与全局每万笔口径单测（D51）。"""

from __future__ import annotations

from agent.loop import run_episode
from agent.scoring import build_params, load_config
from eval.judge import CaseResult, aggregate_metrics, compute_confidence_score, judge_case
from eval.report import render_report
from eval.risk_coverage import compute_global_metrics, evaluate_risk_coverage
from tests.test_loop import CROSS_DAY_ROW, make_call, order, payments, refunds

CFG = load_config()
PARAMS = build_params(CFG)


def _case(oid: str, *, score: float, passed: bool, status: str = "conclusion", long_tail: bool = False) -> CaseResult:
    """构造最小 CaseResult，确定性测试分箱单调性与 risk–coverage 计算。"""
    return CaseResult(
        order_id=oid,
        sample_group="single",
        prematch_reason="ledger_offset_mismatch",
        expected_reasons=["cross_day"],
        predicted_reasons=["cross_day"] if (status == "conclusion" and passed) else [],
        status=status,
        stop_reason="concluded" if status == "conclusion" else "sources_exhausted",
        passed=passed,
        recall_hit=passed if status == "conclusion" else False,
        exact_hit=passed,
        set_f1=1.0 if passed else 0.0,
        failure_stage=None if passed else "剪枝",
        failure_detail="",
        steps=2,
        tokens_used=100,
        elapsed_s=0.01,
        has_long_tail=long_tail,
        confidence_score=score,
    )


def test_confidence_score_higher_for_converged_than_gap_abstain() -> None:
    """完整证据收敛单的置信度分数必须高于全缺口弃权单，且两者均在 [0, 1]。"""
    ep_ok = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    ep_gap = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    s_ok = compute_confidence_score(ep_ok)
    s_gap = compute_confidence_score(ep_gap)
    assert 0.0 <= s_gap < s_ok <= 1.0


def test_monotonic_bins_compute_risk_at_80_and_coverage_at_5pct() -> None:
    """高分箱错误率更低（单调非增）时通过验证，并正确产出 risk@80% 与 coverage@5%risk。"""
    cases = [
        _case("a1", score=0.92, passed=True),
        _case("a2", score=0.90, passed=True),
        _case("a3", score=0.88, passed=True),
        _case("a4", score=0.85, passed=True),
        _case("b1", score=0.70, passed=True),
        _case("b2", score=0.65, passed=True),
        _case("b3", score=0.62, passed=False, status="abstain"),
        _case("c1", score=0.30, passed=False, status="abstain"),
        _case("c2", score=0.25, passed=False, status="abstain"),
        _case("c3", score=0.20, passed=False, status="abstain"),
    ]
    rc = evaluate_risk_coverage(cases)
    ov = rc["overall"]
    assert ov["monotonic"] is True
    assert ov["r6_degraded"] is False
    # 前 80% = 前 8 条（含 6 对 2 错 → risk@80% = 2/8 = 0.25）
    assert ov["risk_at_80"] == 0.25
    # 前 6 条全对（0% <= 5%），第 7 条错误率 1/7=14.3% > 5% → coverage@5%risk = 0.6
    assert ov["coverage_at_5pct_risk"] == 0.6


def test_non_monotonic_bins_trigger_r6_degradation() -> None:
    """高分箱错误率反高于低分箱时必须触发 R6 降级，不输出伪造的 risk@80%。"""
    cases = [
        _case("hi1", score=0.90, passed=False),
        _case("hi2", score=0.88, passed=False),
        _case("lo1", score=0.25, passed=True),
        _case("lo2", score=0.20, passed=True),
    ]
    rc = evaluate_risk_coverage(cases)
    ov = rc["overall"]
    assert ov["monotonic"] is False
    assert ov["r6_degraded"] is True
    assert ov["risk_at_80"] is None
    assert "R6" in ov["r6_note"]


def test_global_metrics_includes_l1_blind_spot() -> None:
    """全局每万笔漏报必须把 L1 预匹配假对平盲区加上，分母为原始单总数。"""
    summary = {
        "l2": {
            "precision_num": 18,
            "precision_den": 20,  # FP = 2
            "recall_num": 18,
            "recall_den": 25,     # L2 FN = 7
        }
    }
    gm = compute_global_metrics(
        summary,
        prematch={"total": 10000},
        prematch_eval={"false_match_on_injected": {"numerator": 3}},
    )
    assert gm["status"] == "computed"
    assert gm["false_positive_per_10k"] == 2.0
    assert gm["l2_false_negative_count"] == 7
    assert gm["l1_blind_false_negative_count"] == 3
    assert gm["total_false_negative_count"] == 10
    assert gm["false_negative_per_10k"] == 10.0


def test_report_renders_section_4_and_8_with_real_metrics() -> None:
    """报告第 4 节与第 8 节应展示分箱明细、R6/单调性结果与全局每万笔口径。"""
    cases = [
        _case("ok1", score=0.90, passed=True, long_tail=False),
        _case("ok2", score=0.85, passed=True, long_tail=True),
        _case("er1", score=0.25, passed=False, status="abstain", long_tail=True),
    ]
    summary = aggregate_metrics(cases)
    rc = evaluate_risk_coverage(cases)
    gm = compute_global_metrics(summary, {"total": 10000}, {"false_match_on_injected": {"numerator": 0}})
    stats = {
        "meta": {
            "generated_at": "2026-12-28T20:00:00",
            "git_commit": "abc1234",
            "data_dir": "data/injected",
            "seed": 42,
            "sample_requested": 0,
            "model": "rule-judge-v1",
            "temperature": 0.0,
            "disabled_sources": [],
        },
        "prematch": {"total": 10000, "matched": 9700, "residual": 300, "elimination_rate": 0.97},
        "risk_coverage": rc,
        "global_metrics": gm,
        "summary": summary,
    }
    md = render_report(stats, [])
    assert "### 置信度分箱明细" in md
    assert "每万笔全局误报" in md
    assert "每万笔全局漏报（含 L1 盲区）" in md
    assert "待 W9 全量评测回填" not in md


def test_confidence_score_penalizes_unexplained_refund_evidence() -> None:
    """当 get_refunds 查到退款记录但结论未含 refund_not_posted 时，完整度降档以消除高分箱误判。"""
    ep_conflict = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(500)),
    )
    # 存在未解释退款信号 → 分数应落出 [0.80, 1.00] 高分箱
    assert compute_confidence_score(ep_conflict) < 0.80
