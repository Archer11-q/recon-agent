"""L1 预匹配盲区评测单测（D49，设计文档 §7.2）。"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from eval.judge import aggregate_metrics, judge_case
from eval.prematch_eval import evaluate_prematch
from eval.report import render_report
from tests.test_loop import CLEAN_ROW, CROSS_DAY_ROW, make_call, order, payments, refunds
from agent.loop import run_episode
from agent.scoring import build_params, load_config

def _make_snapshot(tmp_path: Path) -> tuple[Path, Path]:
    """在 tmp_path 构造最小离线基线与注入目录，不依赖真实大表。"""
    base_dir = tmp_path / "base"
    inj_dir = tmp_path / "injected"
    base_dir.mkdir()
    inj_dir.mkdir()

    rows = []
    for i in range(12):
        oid = f"{i:032x}"
        dt = pd.Timestamp("2018-05-01")
        rows.append({
            "order_id": oid,
            "order_status": "delivered",
            "order_date": dt,
            "has_items": True,
            "receivable_cents": 10000 + i * 100,
            "pay_date": dt,
            "has_payment": True,
            "received_cents": 10000 + i * 100,
            "entry_date": dt + pd.Timedelta(days=1),
            "amount_cents": 10000 + i * 100,
        })
    matched_df = pd.DataFrame(rows)
    matched_df.to_parquet(base_dir / "matched.parquet", index=False)
    (base_dir / "prematch_stats.json").write_text(
        json.dumps({"total": 100, "matched": 97, "residual": 3, "elimination_rate": 0.97}),
        encoding="utf-8",
    )

    # 注入目录：前 10 条在 matched，后 2 条视为被注入并成功拦进残差
    matched_df.iloc[:10].to_parquet(inj_dir / "matched.parquet", index=False)
    (inj_dir / "prematch_stats.json").write_text(
        json.dumps({"total": 100, "matched": 95, "residual": 5, "elimination_rate": 0.95}),
        encoding="utf-8",
    )
    manifest_lines = [
        json.dumps({"order_id": f"{10:032x}", "type": "cross_day"}),
        json.dumps({"order_id": f"{11:032x}", "type": "order_void"}),
    ]
    (inj_dir / "manifest.jsonl").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
    return base_dir, inj_dir


def test_prematch_eval_zero_miss_and_zero_false_match_on_healthy_classifier(tmp_path: Path) -> None:
    """正常预匹配分类器在边界合法样本上 0 漏匹配、在越界探针与注入真值上 0 假对平。"""
    base_dir, inj_dir = _make_snapshot(tmp_path)
    res = evaluate_prematch(baseline_dir=base_dir, injected_dir=inj_dir, probe_n=12, seed=42)

    assert res["elimination_baseline"]["rate"] == 0.97
    assert res["elimination_injected"]["rate"] == 0.95
    assert res["miss_match"]["numerator"] == 0
    assert res["miss_match"]["denominator"] == 12
    assert res["miss_match"]["wilson_95"] is not None
    assert res["false_match_on_injected"]["numerator"] == 0
    assert res["false_match_on_injected"]["denominator"] == 10
    assert res["false_match_probes"]["numerator"] == 0
    assert res["false_match_probes"]["denominator"] == 12


def test_prematch_eval_detects_miss_match_when_classifier_over_rejects(tmp_path: Path) -> None:
    """若分类器把所有单都误判进残差，漏匹配率必须准确报 100%。"""
    base_dir, inj_dir = _make_snapshot(tmp_path)

    def _always_reject(df: pd.DataFrame, _cfg: dict) -> pd.DataFrame:
        out = df.copy()
        out["reason"] = "amount_mismatch"
        return out

    res = evaluate_prematch(
        baseline_dir=base_dir,
        injected_dir=inj_dir,
        probe_n=9,
        seed=42,
        classifier=_always_reject,
    )
    assert res["miss_match"]["numerator"] == 9
    assert res["miss_match"]["rate"] == 1.0


def test_prematch_eval_detects_false_match_when_classifier_under_rejects(tmp_path: Path) -> None:
    """若分类器把所有越界探针都放过判对平，探针假对平率必须准确报 100%。"""
    base_dir, inj_dir = _make_snapshot(tmp_path)

    def _always_match(df: pd.DataFrame, _cfg: dict) -> pd.DataFrame:
        out = df.copy()
        out["reason"] = pd.Series(pd.NA, index=df.index, dtype="string")
        return out

    res = evaluate_prematch(
        baseline_dir=base_dir,
        injected_dir=inj_dir,
        probe_n=8,
        seed=42,
        classifier=_always_match,
    )
    assert res["false_match_probes"]["numerator"] == 8
    assert res["false_match_probes"]["rate"] == 1.0

def test_report_section_2_renders_prematch_eval_metrics(tmp_path: Path) -> None:
    """报告第 2 节接入 prematch_eval 后应直接展示漏匹配率、假对平率与 Wilson 区间。"""
    base_dir, inj_dir = _make_snapshot(tmp_path)
    pe = evaluate_prematch(baseline_dir=base_dir, injected_dir=inj_dir, probe_n=12, seed=42)

    cfg = load_config()
    params = build_params(cfg)
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=cfg,
        params=params,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    case = judge_case(
        CROSS_DAY_ROW,
        {"order_id": CROSS_DAY_ROW["order_id"], "expected_reason": "cross_day", "is_holdout": False, "is_compound": False},
        ep,
    )
    stats = {
        "meta": {
            "generated_at": "2026-12-28T10:00:00",
            "git_commit": "abc1234",
            "data_dir": "data/injected",
            "seed": 42,
            "sample_requested": 1,
            "model": "rule-judge-v1",
            "temperature": 0.0,
            "disabled_sources": [],
        },
        "prematch": {"total": 100, "matched": 95, "residual": 5, "elimination_rate": 0.95},
        "prematch_eval": pe,
        "summary": aggregate_metrics([case]),
    }
    md = render_report(stats, [])
    assert "0.00%`（`0/12`" in md
    assert "假对平率（注入真值）" in md
    assert "待 W9 预匹配器盲区专项评测回填" not in md
