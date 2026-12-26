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
)
from eval.report import render_report
from eval.run import evaluate_dataset, main as eval_main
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
