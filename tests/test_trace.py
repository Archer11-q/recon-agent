"""本地 JSONL trace 与 holdout 统计单侧。

覆盖；run/steps/tool_call 三层 span、判定依据 basis、gap/abstain/degraded 标签、
客户 ID 脱敏、按标签过滤、事后重放与 holdout 检出/弃权率计算。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from agent.loop import run_episode
from agent.run import evaluate_holdout, main as run_main
from agent.scoring import build_params, load_config
from agent.trace import (
    episode_to_spans,
    filter_runs_by_tag,
    load_trace,
    mask_customer_id,
    replay_run,
    write_trace,
)
from tests.test_loop import CLEAN_ROW, CROSS_DAY_ROW, GAP, make_call, order, payments, refunds

CFG = load_config()
PARAMS = build_params(CFG)


def test_trace_jsonl_roundtrip_has_span_hierarchy_and_basis(tmp_path: Path) -> None:
    """写出的 JSONL 必须含 run/step/tool_call 三层，且 step 带判定依据 basis。"""
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    spans = episode_to_spans("run-001", {**CROSS_DAY_ROW, "customer_id": "cust-secret-123"}, ep)
    trace_file = tmp_path / "trace.jsonl"
    write_trace(trace_file, spans, append=False)

    loaded = load_trace(trace_file)
    types = {rec["span_type"] for rec in loaded}
    assert types == {"run", "step", "tool_call"}

    step1 = next(rec for rec in loaded if rec["span_type"] == "step" and rec["step"] == 1)
    assert "cross_day" in step1["basis"]
    assert step1["basis"]["cross_day"]["verdict"] == "support"
    assert step1["basis"]["cross_day"]["fields"]
    assert step1["basis"]["cross_day"]["rule"]


def test_trace_tags_and_filter_abstain_and_gap(tmp_path: Path) -> None:
    """按标签过滤能在多笔混合 trace 里精准定位 abstain / gap / degraded。"""
    ep_ok = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    ep_abstain_gap = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    ep_degraded = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_steps=1,
        call=make_call(get_payments=payments((1, 3871))),
    )

    trace_file = tmp_path / "mixed.jsonl"
    write_trace(trace_file, episode_to_spans("r-ok", CROSS_DAY_ROW, ep_ok), append=False)
    write_trace(trace_file, episode_to_spans("r-gap", CROSS_DAY_ROW, ep_abstain_gap), append=True)
    write_trace(trace_file, episode_to_spans("r-deg", CROSS_DAY_ROW, ep_degraded), append=True)

    records = load_trace(trace_file)
    assert filter_runs_by_tag(records, "abstain") == ["r-gap", "r-deg"]
    assert filter_runs_by_tag(records, "gap") == ["r-gap"]
    assert filter_runs_by_tag(records, "degraded") == ["r-deg"]


def test_trace_masks_customer_id() -> None:
    """客户 ID 只保留 8 位 hash，绝不落原文（设计 §8.3）。"""
    hashed = mask_customer_id("real_customer_999")
    assert hashed is not None
    assert len(hashed) == 8
    assert hashed != "real_customer_999"
    assert mask_customer_id(None) is None


def test_replay_run_reconstructs_full_decision(tmp_path: Path) -> None:
    """只凭 JSONL trace 就能事后重放完整决策过程（打分 / 工具 / 依据 / 弃权上下文）。"""
    ep = run_episode(
        CLEAN_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    trace_file = tmp_path / "replay.jsonl"
    write_trace(trace_file, episode_to_spans("r-clean", CLEAN_ROW, ep), append=False)

    text = replay_run(load_trace(trace_file), "r-clean")
    assert "第 1 轮：调用" in text
    assert "判定" in text and "依据：" in text
    assert "出口：弃权（all_refuted）" in text
    assert "建议查：" in text


def test_cli_replay_filters_by_tag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI --replay --tag abstain 能直接过滤并打印弃权轨迹。"""
    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    trace_file = tmp_path / "cli.jsonl"
    write_trace(trace_file, episode_to_spans("r-abstain", CROSS_DAY_ROW, ep), append=False)

    code = run_main(["--replay", str(trace_file), "--tag", "abstain"])
    out = capsys.readouterr().out
    assert code == 0
    assert "run=r-abstain" in out
    assert "出口：弃权" in out


def test_holdout_evaluation_counts_detection_and_abstain() -> None:
    """holdout 统计函数正确汇总 3 类检出率与弃权率，并生成对应 trace spans。"""
    rows = []
    manifest = []
    for idx, htype in enumerate(("precision_truncation", "fx_rounding", "partial_refund"), start=1):
        oid = f"{idx:032x}"
        rows.append({**CLEAN_ROW, "order_id": oid})
        manifest.append({"order_id": oid, "is_holdout": True, "type": htype})

    residual_by_id = pd.DataFrame(rows).set_index("order_id", drop=False)
    summary, spans = evaluate_holdout(
        manifest,
        residual_by_id,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
        per_type=1,
        seed=42,
    )
    assert summary["total"] == 3
    assert summary["detection_rate"] == 1.0
    assert summary["abstain_rate"] == 1.0
    assert len([s for s in spans if s["span_type"] == "run"]) == 3
