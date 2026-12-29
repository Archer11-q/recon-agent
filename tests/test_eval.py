"""评测框架单测（D47）：程序化判定、四环节失败归因、L2 指标口径、九节报告与 CLI 烟测。"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from agent.loop import run_episode
from agent.scoring import build_params, load_config
from eval.judge import (
    STAGE_ACTION,
    STAGE_EVIDENCE,
    STAGE_JUDGMENT,
    STAGE_PRUNING,
    aggregate_metrics,
    judge_case,
    is_long_tail_row,
)
from eval.report import render_report
from eval.audit import audit_eval_stats, wilson_ci
from eval.run import compare_stability, evaluate_dataset, main as eval_main
from agent.hypotheses import HYPOTHESIS_BY_KEY, SUPPORT
from eval.compare import compare_runs
from tests.test_loop import CLEAN_ROW, CROSS_DAY_ROW, GAP, make_call, order, payments, refunds

CFG = load_config()
PARAMS = build_params(CFG)


def test_judge_single_cause_pass_and_action_check() -> None:
    """单因命中且动作规划合法时通过判定（cross_day 无需调账返回 None 也合法）。"""
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False,
         "is_compound": False},
        ep,
    )
    assert res.sample_group == "single"
    assert res.passed is True
    assert res.exact_hit is True
    assert res.recall_hit is True
    assert res.failure_stage is None


def test_failure_attribution_evidence_and_pruning() -> None:
    """证据缺口归因到「取证」，触发步数刹车或误剪枝归因到「剪枝」。"""
    ep_gap = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    res_gap = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep_gap,
    )
    assert res_gap.passed is False
    assert res_gap.failure_stage == STAGE_EVIDENCE

    ep_brake = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_steps=1,
        call=make_call(get_payments=payments((1, 3871))),
    )
    res_brake = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep_brake,
    )
    assert res_brake.passed is False
    assert res_brake.failure_stage == STAGE_PRUNING


def test_failure_attribution_holdout_judgment_and_action_stage() -> None:
    """holdout 误下结论归因到「判定」；单因结论正确但金额非正导致动作规划报错归因到「动作」。"""
    ep_false = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    res_holdout = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "is_holdout": True, "type": "precision_truncation"},
        ep_false,
    )
    assert res_holdout.passed is False
    assert res_holdout.failure_stage == STAGE_JUDGMENT

    # 模拟 order_void 结论命中但实收为 0，触发 plan_action delta<=0 → 归因「动作」
    bad_void_row = {**CLEAN_ROW, "reason": "status_void", "order_status": "canceled", "received_cents": 0}
    ep_void = run_episode(
        bad_void_row,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_order=order("canceled"), get_payments=payments((1, 3871)), get_refunds=refunds(0)),
    )
    res_action = judge_case(
        bad_void_row,
        {"order_id": bad_void_row["order_id"], "expected_reason": "order_void", "is_holdout": False, "is_compound": False},
        ep_void,
    )
    assert res_action.passed is False
    assert res_action.failure_stage == STAGE_ACTION


def test_judge_baseline_natural_does_not_pollute_labeled_metrics() -> None:
    """自然残差（无 manifest）计入残差总弃权率，但不计入 L2 precision/recall 分母。"""
    ep_nat = run_episode(CLEAN_ROW, cfg=CFG, params=PARAMS, call=make_call())
    res_nat = judge_case(CLEAN_ROW, None, ep_nat)
    assert res_nat.sample_group == "baseline_natural"
    assert res_nat.passed is None

    ep_ok = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    res_ok = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep_ok,
    )
    summary = aggregate_metrics([res_nat, res_ok])
    assert summary["total_residual"] == 2
    assert summary["l2"]["precision"] == 1.0
    assert summary["l2"]["recall"] == 1.0
    assert summary["l2"]["abstain_rate"] == 0.5


def test_timeout_counts_as_abstain_not_success() -> None:
    """对照 §7.8 自查表：超时必须计为弃权（abstain），绝不算成功。"""
    ticks = iter([0.0, 0.0, 99.0])
    ep_to = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_wall_seconds=1.0,
        clock=lambda: next(ticks, 99.0),
        call=make_call(get_payments=GAP),
    )
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep_to,
    )
    summary = aggregate_metrics([res])
    assert res.passed is False
    assert summary["l2"]["abstain"] == 1
    assert summary["l2"]["abstain_rate"] == 1.0
    assert summary["l2"]["recall"] == 0.0


def test_report_contains_all_ten_sections_from_design_7_7() -> None:
    """报告骨架必须完整包含设计文档 §7.7 的 0–9 共十节与配置头字段。"""
    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep,
    )
    stats = {
        "meta": {
            "generated_at": "2026-12-26T20:00:00",
            "git_commit": "abc1234",
            "data_dir": "data/injected",
            "seed": 42,
            "sample_requested": 1,
            "model": "rule-judge-v1",
            "temperature": 0.0,
            "disabled_sources": [],
        },
        "prematch": {"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969},
        "summary": aggregate_metrics([res]),
        "failures_count": 1,
        "failures": [res.to_dict()],
    }
    md = render_report(stats, [res.to_dict()])
    for heading in (
        "## 0. 本次运行的配置",
        "## 1. 数据画像",
        "## 2. L1 预匹配",
        "## 3. L2 残差集",
        "## 4. risk–coverage 表",
        "## 5. 复合故障分层表",
        "## 6. L3 动作断言结果",
        "## 7. 成本与延迟",
        "## 8. 全局口径",
        "## 9. 失败用例清单",
    ):
        assert heading in md
    assert "`abc1234`" in md
    assert "**取证**" in md


def test_cli_eval_run_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI `python -m eval.run --sample 2` 离线烟测，校验报告与 JSON 产物落盘。"""
    oid = CROSS_DAY_ROW["order_id"]
    pd.DataFrame([CROSS_DAY_ROW]).to_parquet(tmp_path / "residual.parquet", index=False)
    (tmp_path / "manifest.jsonl").write_text(
        json.dumps({"order_id": oid, "expected_reason": "cross_day", "is_holdout": False, "is_compound": False}) + "\n",
        encoding="utf-8",
    )
    out_md = tmp_path / "eval_report.md"
    out_json = tmp_path / "eval_stats.json"

    code = eval_main(["--data", str(tmp_path), "--sample", "1", "--out-report", str(out_md), "--out-json", str(out_json)])
    out = capsys.readouterr().out
    assert code == 0
    assert "评测完成" in out
    assert out_md.exists() and out_json.exists()
    assert "## 9. 失败用例清单" in out_md.read_text(encoding="utf-8")


def test_wilson_ci_bounds_and_empty() -> None:
    """95% Wilson 置信区间在 n=0 返回 None，正常样本满足 0 <= lo <= p <= hi <= 1。"""
    assert wilson_ci(0, 0) is None
    ci = wilson_ci(26, 30)
    assert ci is not None
    lo, hi = ci
    assert 0.0 <= lo < (26 / 30) < hi <= 1.0


def test_audit_passes_all_eight_checks_on_valid_stats() -> None:
    """规范评测产物（含全局口径、真实基底率、超时计弃权等）必须 8/8 PASS。"""
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep,
    )
    stats = {
        "prematch": {"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969},
        "global_metrics": {"status": "placeholder_w9", "false_positive_per_10k": None, "false_negative_per_10k": None},
        "summary": aggregate_metrics([res]),
    }
    audit = audit_eval_stats(stats, [res])
    assert audit["all_passed"] is True
    assert audit["passed_count"] == 8


def test_audit_catches_cheating_violations() -> None:
    """故意制造口径作弊（缺全局口径、50/50 平衡、孤立 ECE、超时算成功）必须被自查器拦截。"""
    from dataclasses import replace

    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep,
    )
    cheating_timeout = replace(res, stop_reason="wall_timeout", status="conclusion", passed=True)
    summary = aggregate_metrics([cheating_timeout])
    summary["l2"]["ece"] = 0.05  # 故意塞入孤立 ECE
    stats = {
        "prematch": {"elimination_rate": 0.50},  # 故意 50/50 平衡
        "summary": summary,                      # 故意缺 global_metrics
    }
    audit = audit_eval_stats(stats, [cheating_timeout])
    failed_keys = {c["key"] for c in audit["checks"] if not c["passed"]}
    assert audit["all_passed"] is False
    assert {"global_metrics_present", "timeout_is_abstain", "real_base_rate", "no_standalone_ece"} <= failed_keys


def test_report_embeds_audit_table_and_wilson_ci() -> None:
    """报告渲染必须嵌入 95% Wilson 区间与 §7.8 自查表。"""
    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep,
    )
    stats = {
        "meta": {
            "generated_at": "2026-12-26T22:00:00",
            "git_commit": "abc1234",
            "data_dir": "data/injected",
            "seed": 42,
            "sample_requested": 1,
            "model": "rule-judge-v1",
            "temperature": 0.0,
            "disabled_sources": [],
        },
        "prematch": {"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969},
        "global_metrics": {"status": "placeholder_w9", "false_positive_per_10k": None, "false_negative_per_10k": None},
        "summary": aggregate_metrics([res]),
        "failures_count": 1,
        "failures": [res.to_dict()],
    }
    stats["audit"] = audit_eval_stats(stats, [res])
    md = render_report(stats, [res.to_dict()])
    assert "95% Wilson" in md
    assert "§7.8 常见作弊口径自查表（8/8 PASS）" in md


def test_long_tail_stratification_splits_and_aggregates() -> None:
    """D50：长尾特征判定与 by_long_tail 分层统计正确区分含/不含长尾两层并标注 n。"""
    assert is_long_tail_row(CROSS_DAY_ROW, "single") is False
    assert is_long_tail_row({**CROSS_DAY_ROW, "n_payments": 2}, "single") is True
    assert is_long_tail_row({**CLEAN_ROW, "order_status": "canceled"}, "single") is True
    assert is_long_tail_row(CROSS_DAY_ROW, "compound_double") is True

    # 不含长尾 cross_day
    ep_clean = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    r_plain = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep_clean,
    )
    # 含长尾
    lt_row = {**CLEAN_ROW, "reason": "status_void", "order_status": "canceled"}
    ep_lt = run_episode(
        lt_row,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_order=order("canceled"), get_payments=payments((1, 3871)), get_refunds=refunds(0)),
    )
    r_lt = judge_case(
        lt_row,
        {"order_id": lt_row["order_id"], "expected_reason": "order_void", "is_holdout": False, "is_compound": False},
        ep_lt,
    )

    summary = aggregate_metrics([r_plain, r_lt])
    assert summary["by_long_tail"]["without_long_tail"]["n"] == 1
    assert summary["by_long_tail"]["with_long_tail"]["n"] == 1
    assert summary["by_long_tail"]["without_long_tail"]["recall"] == 1.0
    assert summary["by_long_tail"]["with_long_tail"]["recall"] == 1.0


def test_report_renders_long_tail_table_and_dynamic_fault_drill() -> None:
    """D50：报告第 3 节渲染长尾分层表、第 5 节分列工程崩溃与质量指标并动态读 fault_drill。"""
    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    res = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep,
    )
    stats = {
        "meta": {
            "generated_at": "2026-12-28T15:00:00",
            "git_commit": "abc1234",
            "data_dir": "data/injected",
            "seed": 42,
            "sample_requested": 0,
            "model": "rule-judge-v1",
            "temperature": 0.0,
            "disabled_sources": [],
        },
        "prematch": {"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969},
        "global_metrics": {"status": "placeholder_w9", "false_positive_per_10k": None, "false_negative_per_10k": None},
        "fault_drill": {
            "fault": {
                "disabled_sources": ["get_payments"],
                "total": 600,
                "crashes": 0,
                "concluded": 200,
                "coverage_rate": 0.3333,
                "abstain_rate": 0.6667,
            }
        },
        "summary": aggregate_metrics([res], crashes=0),
    }
    md = render_report(stats, [res.to_dict()])
    assert "### L2 分层披露（按是否含长尾特征）" in md
    assert "崩溃数（工程）" in md
    assert "系统故障（拔源 `get_payments`） | 600 | 0 | 200/600" in md


def test_evaluate_dataset_records_crashes_and_passes_audit(tmp_path: Path) -> None:
    """D50：evaluate_dataset 在正常样本下 crashes=0 且口径自查 8/8 PASS。"""
    oid = CROSS_DAY_ROW["order_id"]
    residual = pd.DataFrame([CROSS_DAY_ROW])
    manifest_by_id = {
        oid: {"order_id": oid, "expected_reason": "cross_day", "is_holdout": False, "is_compound": False}
    }
    stats, _ = evaluate_dataset(
        residual,
        manifest_by_id,
        data_dir=tmp_path,
        cfg=CFG,
        params=PARAMS,
        sample=0,
        seed=42,
        prematch_stats={"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969},
    )
    assert stats["summary"]["crashes"] == 0
    assert stats["audit"]["all_passed"] is True


def test_report_section_6_embeds_action_assertions_and_audit_signoff(tmp_path: Path) -> None:
    """D52：报告第 6 节嵌入 4 条 L3 动作断言表格，且自查表逐条标注「已核」。"""
    oid = CROSS_DAY_ROW["order_id"]
    residual = pd.DataFrame([CROSS_DAY_ROW])
    manifest_by_id = {
        oid: {"order_id": oid, "expected_reason": "cross_day", "is_holdout": False, "is_compound": False}
    }
    stats, failures = evaluate_dataset(
        residual,
        manifest_by_id,
        data_dir=tmp_path,
        cfg=CFG,
        params=PARAMS,
        sample=0,
        seed=42,
        prematch_stats={"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969},
    )
    md = render_report(stats, failures)
    assert "4/4 PASS" in md
    assert "| 幂等 |" in md and "| 后置校验 |" in md
    assert "| 复核状态 |" in md and "| 已核 |" in md


def test_compare_stability_zero_drift_on_same_seed(tmp_path: Path) -> None:
    """D52：同一 seed 连续跑两次 evaluate_dataset，关键指标波动严格为 0。"""
    oid = CROSS_DAY_ROW["order_id"]
    residual = pd.DataFrame([CROSS_DAY_ROW])
    manifest_by_id = {
        oid: {"order_id": oid, "expected_reason": "cross_day", "is_holdout": False, "is_compound": False}
    }
    pm = {"total": 99441, "matched": 96357, "residual": 3084, "elimination_rate": 0.969}
    s1, _ = evaluate_dataset(residual, manifest_by_id, data_dir=tmp_path, cfg=CFG, params=PARAMS, sample=0, seed=42, prematch_stats=pm)
    s2, _ = evaluate_dataset(residual, manifest_by_id, data_dir=tmp_path, cfg=CFG, params=PARAMS, sample=0, seed=42, prematch_stats=pm)
    stab = compare_stability(s1, s2)
    assert stab["stable"] is True
    assert stab["deltas"]["failures_count_diff"] == 0


def test_d53_compound_unmasking_cross_day_and_combo_with_refund() -> None:
    """D53：多因叠加退款导致金额变化时，cross_day 与 combo_payment 不再被误剪枝。"""
    # cross_day + 金额被退款/手续费改动：offset=0 != 1，仍应 SUPPORT
    row_cd = {**CROSS_DAY_ROW, "amount_cents": 3500, "received_cents": 3871}
    ev_cd = payments((1, 3871))
    assert HYPOTHESIS_BY_KEY["cross_day"].judge(ev_cd, {"row": row_cd, "params": PARAMS}) == SUPPORT

    # combo_payment（两笔正向共 3871）+ 退款负行（-500）：正向行和仍等于应收，仍应 SUPPORT
    ev_combo_refund = {
        "status": "ok",
        "data": {
            "order_id": CROSS_DAY_ROW["order_id"],
            "pay_date": "2017-10-02 11:07:15",
            "n_payments": 3,
            "received_cents": 3371,
            "lines": [
                {"sequential": 1, "type": "credit_card", "installments": 1, "value_cents": 2000},
                {"sequential": 2, "type": "voucher", "installments": 1, "value_cents": 1871},
                {"sequential": 3, "type": "refund", "installments": 1, "value_cents": -500},
            ],
        },
    }
    row_combo_refund = {**CLEAN_ROW, "amount_cents": 2000}
    assert HYPOTHESIS_BY_KEY["combo_payment"].judge(ev_combo_refund, {"row": row_combo_refund, "params": PARAMS}) == SUPPORT


def test_d53_confidence_score_ranks_converged_above_abstain_even_with_unrelated_gap() -> None:
    """D53：非退款收敛单遇到无关 get_refunds gap 时，置信度仍显著高于全剪枝弃权单。"""
    from eval.judge import compute_confidence_score

    # 非退款收敛单 + 无关退款缺口
    ep_ok = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=GAP),
    )
    # 全部假设被证伪而弃权
    ep_abs = run_episode(
        CLEAN_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    assert compute_confidence_score(ep_ok) > 0.65
    assert compute_confidence_score(ep_abs) < 0.40


def test_d53_compare_runs_detects_improvement_without_regression() -> None:
    """D53：compare_runs 正确识别可复现提升且无回归。"""
    base = {
        "meta": {"seed": 42},
        "failures_count": 141,
        "global_metrics": {"false_positive_per_10k": 1.11, "false_negative_per_10k": 7.44},
        "risk_coverage": {"overall": {"monotonic": False}},
        "summary": {
            "l2": {"precision": 0.9825, "recall": 0.8928, "abstain_rate": 0.3933},
            "by_group": {
                "single": {"exact_rate": 0.9017},
                "compound_double": {"avg_set_f1": 0.6028},
                "compound_triple": {"avg_set_f1": 0.5367},
                "holdout": {"abstain_rate": 0.9244},
            },
        },
    }
    better = {
        "meta": {"seed": 42},
        "failures_count": 115,
        "global_metrics": {"false_positive_per_10k": 1.11, "false_negative_per_10k": 6.10},
        "risk_coverage": {"overall": {"monotonic": True}},
        "summary": {
            "l2": {"precision": 0.9830, "recall": 0.9150, "abstain_rate": 0.3800},
            "by_group": {
                "single": {"exact_rate": 0.9017},
                "compound_double": {"avg_set_f1": 0.7200},
                "compound_triple": {"avg_set_f1": 0.6500},
                "holdout": {"abstain_rate": 0.9244},
            },
        },
    }
    res = compare_runs(base, better)
    assert res["same_seed"] is True
    assert res["improved"] is True
    assert res["no_regression"] is True
    assert res["metrics"]["failures_count"]["delta"] == -26
