"""本地 JSONL trace 与 holdout 统计单侧。

覆盖；run/steps/tool_call 三层 span、判定依据 basis、gap/abstain/degraded 标签、
客户 ID 脱敏、按标签过滤、事后重放与 holdout 检出/弃权率计算。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from agent.loop import run_episode
from agent.observability import export_episode
from agent.run import evaluate_holdout, main as run_main, run_fault_drill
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
from tools import TOOLS, EvidenceSources, call_tool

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
    assert types == {"run", "step", "tool_call", "llm_call"}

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


class _FakeObs:
    """假 Langfuse observation 上下文，记录所有嵌套节点与 usage 供离线断言。"""

    def __init__(self, kind: str, name: str, kwargs: dict, log: list[dict]) -> None:
        self.record = {"kind": kind, "name": name, "init": kwargs, "updates": [], "trace_updates": []}
        log.append(self.record)

    def __enter__(self) -> _FakeObs:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def update(self, **kwargs: object) -> None:
        self.record["updates"].append(kwargs)

    def update_trace(self, **kwargs: object) -> None:
        self.record["trace_updates"].append(kwargs)


class _FakeLangfuseV3:
    """假 Langfuse v3 client：验证 run > step > (tool_call + llm_call) 调用树与 flush。"""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.flushed = False

    def start_as_current_span(self, *, name: str, **kwargs: object) -> _FakeObs:
        return _FakeObs("span", name, kwargs, self.events)

    def start_as_current_generation(self, *, name: str, **kwargs: object) -> _FakeObs:
        return _FakeObs("generation", name, kwargs, self.events)

    def flush(self) -> None:
        self.flushed = True


def test_langfuse_exporter_builds_full_tree_and_flushes() -> None:
    """D45 核心：假 Langfuse client 校验三层调用树、每步 token usage、客户脱敏与 flush。"""
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    fake = _FakeLangfuseV3()
    res = export_episode(
        "lf-run-001",
        {**CROSS_DAY_ROW, "customer_id": "raw-cust-secret"},
        ep,
        use_langfuse=True,
        client=fake,
    )

    assert res.backend == "langfuse"
    assert fake.flushed is True
    names = [ev["name"] for ev in fake.events]
    assert names[0] == "recon-run:lf-run-001"
    assert "step-1" in names
    assert "tool_call:get_payments" in names
    assert "llm_call:step-1" in names

    # 客户 ID 必须脱敏为 8 位 hash，绝不传原文
    root_meta = fake.events[0]["init"]["metadata"]
    assert root_meta["customer_hash"] != "raw-cust-secret"
    assert len(root_meta["customer_hash"]) == 8

    # 每步 generation 必须带正数 total token
    gens = [ev for ev in fake.events if ev["kind"] == "generation"]
    assert len(gens) == len(ep.trace)
    assert all(g["updates"][0]["usage_details"]["total"] > 0 for g in gens)


def test_export_episode_falls_back_to_jsonl_without_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置 LANGFUSE_* 环境变量时自动降级本地 JSONL，不抛异常。"""
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    # 屏蔽本地真实 .env，防止单测误连外部 Langfuse
    monkeypatch.setattr("agent.observability.load_dotenv_file", lambda *_a, **_kw: None)
    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    fallback = tmp_path / "fallback.jsonl"

    res = export_episode("fb-001", CROSS_DAY_ROW, ep, use_langfuse=True, fallback_jsonl=fallback)
    assert res.backend == "jsonl"
    assert fallback.exists()
    assert any(r["span_type"] == "llm_call" for r in load_trace(fallback))


def test_llm_call_span_records_incremental_step_tokens() -> None:
    """llm_call 子 span 需记录单步增量 step_tokens，且之和等于累计 tokens_used。"""
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    spans = episode_to_spans("tok-001", CROSS_DAY_ROW, ep)
    llms = [s for s in spans if s["span_type"] == "llm_call"]
    assert len(llms) == 3
    assert sum(s["step_tokens"] for s in llms) == ep.tokens_used


def test_export_episode_falls_back_to_pretty_json_dict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """降级路径为 .json 时输出缩进嵌套 dict（{run_id: run>steps>tool_call/llm_call}），易读且可解析。"""
    import json

    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.setattr("agent.observability.load_dotenv_file", lambda *_a, **_kw: None)
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    fallback = tmp_path / "langfuse_fallback.json"
    res = export_episode("fb-json-01", CROSS_DAY_ROW, ep, use_langfuse=True, fallback_jsonl=fallback)

    assert res.backend == "json"
    raw = fallback.read_text(encoding="utf-8")
    assert "\n  " in raw  # 缩进格式，非单行横向展开
    parsed = json.loads(raw)
    assert isinstance(parsed, dict) and "fb-json-01" in parsed
    node = parsed["fb-json-01"]
    assert len(node["steps_detail"]) == 3
    assert node["steps_detail"][0]["tool_call"]["tool"] == "get_payments"
    assert node["steps_detail"][0]["llm_call"]["step_tokens"] > 0


def test_retry_tag_and_abstain_handoff_in_trace_and_langfuse() -> None:
    """D46：重复选同一源触发 retry/degraded/abstain 标签，且 Langfuse 透传 tags 与 handoff_context。"""
    ep = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        no_progress_rounds=2,
        source_selector=lambda _ranked, _tried: "get_payments",
        call=make_call(get_payments=GAP),
    )
    spans = episode_to_spans("r-retry", CROSS_DAY_ROW, ep)
    assert filter_runs_by_tag(spans, "retry") == ["r-retry"]
    assert filter_runs_by_tag(spans, "gap") == ["r-retry"]
    assert filter_runs_by_tag(spans, "abstain") == ["r-retry"]
    assert filter_runs_by_tag(spans, "degraded") == ["r-retry"]

    fake = _FakeLangfuseV3()
    export_episode("r-retry", CROSS_DAY_ROW, ep, use_langfuse=True, client=fake)
    gens = [ev for ev in fake.events if ev["kind"] == "generation"]
    assert "retry" in gens[1]["init"]["metadata"]["tags"]
    root_out = fake.events[0]["updates"][0]["output"]
    assert "handoff_context" in root_out and root_out["handoff_context"]["missing_evidence"]


def test_replay_supports_pretty_json_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D46：降级写入的 .json 缩进 dict 同样支持 --replay --tag abstain 秒级定位。"""
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.setattr("agent.observability.load_dotenv_file", lambda *_a, **_kw: None)

    ep = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    fb = tmp_path / "fallback.json"
    export_episode("fb-abstain-01", CROSS_DAY_ROW, ep, use_langfuse=True, fallback_jsonl=fb)

    code = run_main(["--replay", str(fb), "--tag", "abstain"])
    out = capsys.readouterr().out
    assert code == 0
    assert "run=fb-abstain-01" in out
    assert "出口：弃权" in out
    assert "建议查：" in out


def test_disabled_source_returns_schema_valid_gap(tmp_path: Path) -> None:
    """D46：配置拔源后工具返回合法 gap(table_missing)，绝不抛异常。"""
    sources = EvidenceSources(tmp_path, disabled_sources=["get_payments"])
    res = call_tool(TOOLS["get_payments"], sources, {"order_id": "a" * 32})
    assert res["status"] == "gap"
    assert res["reason"] == "table_missing"
    assert "已通过配置禁用" in res["what_is_missing"]


def test_fault_drill_increases_abstain_without_crashing(tmp_path: Path) -> None:
    """D46：拔掉 get_payments 后 0 崩溃，且弃权率高于正常基线。"""
    oid1, oid2 = "1" * 32, "2" * 32
    pd.DataFrame([
        {
            "order_id": oid1, "order_status": "delivered", "order_date": "2018-01-01 00:00:00",
            "customer_id": "c1", "n_items": 1, "has_items": True, "receivable_cents": 3871,
        },
        {
            "order_id": oid2, "order_status": "canceled", "order_date": "2018-01-01 00:00:00",
            "customer_id": "c2", "n_items": 1, "has_items": True, "receivable_cents": 3871,
        },
    ]).to_parquet(tmp_path / "orders.parquet", index=False)
    pd.DataFrame([
        {"order_id": oid1, "pay_date": "2018-01-01 00:00:00", "n_payments": 1, "has_payment": True, "received_cents": 3871},
        {"order_id": oid2, "pay_date": "2018-01-01 00:00:00", "n_payments": 1, "has_payment": True, "received_cents": 3871},
    ]).to_parquet(tmp_path / "payments.parquet", index=False)
    pd.DataFrame([
        {"order_id": oid1, "payment_sequential": 1, "payment_type": "credit_card", "payment_installments": 1, "value_cents": 3871},
        {"order_id": oid2, "payment_sequential": 1, "payment_type": "credit_card", "payment_installments": 1, "value_cents": 3871},
    ]).to_parquet(tmp_path / "payment_lines.parquet", index=False)

    residual_by_id = pd.DataFrame([
        {**CROSS_DAY_ROW, "order_id": oid1},
        {**CLEAN_ROW, "order_id": oid2, "reason": "status_void", "order_status": "canceled"},
    ]).set_index("order_id", drop=False)
    manifest = [
        {"order_id": oid1, "type": "cross_day", "is_holdout": False, "is_compound": False},
        {"order_id": oid2, "type": "order_void", "is_holdout": False, "is_compound": False},
    ]

    summary, spans = run_fault_drill(
        manifest,
        residual_by_id,
        data_dir=tmp_path,
        cfg=CFG,
        params=PARAMS,
        disable_sources=["get_payments"],
        per_type=0,
        seed=42,
    )
    assert summary["normal"]["crashes"] == 0
    assert summary["fault"]["crashes"] == 0
    assert summary["fault"]["abstain_rate"] > summary["normal"]["abstain_rate"]
    assert len(filter_runs_by_tag(spans, "abstain")) == summary["fault"]["abstain"]
