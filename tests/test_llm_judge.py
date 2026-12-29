"""DeepSeek LLM 诊断客户端与对照评测离线单测（全程假 post_fn，零真实网络调用）。"""

from __future__ import annotations

import json

from agent.llm_judge import LLMConfig, run_llm_episode
from agent.loop import ABSTAIN, CONCLUSION
from eval.judge import CaseResult
from eval.llm_benchmark import render_benchmark_markdown, summarize_benchmark
from tests.test_loop import CLEAN_ROW, CROSS_DAY_ROW, make_call, order, payments, refunds

FAKE_CFG = LLMConfig(api_key="test-key", base_url="https://api.deepseek.com", model="deepseek-chat")


def _fake_resp(content: str, *, prompt_tok: int = 300, comp_tok: int = 40) -> dict:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": prompt_tok, "completion_tokens": comp_tok},
    }


def test_llm_judge_parses_json_and_tracks_tokens() -> None:
    """正常返回 JSON 时产出 CONCLUSION 与真实 token/成本估算，且不泄露 customer_id。"""
    captured: list[dict] = []

    def _post(_url: str, _headers: dict, payload: dict, _timeout: float) -> dict:
        captured.append(payload)
        return _fake_resp(json.dumps({"status": "conclusion", "reasons": ["cross_day"], "rationale": "T+0"}))

    ep, usage = run_llm_episode(
        {**CROSS_DAY_ROW, "customer_id": "secret-cust-999"},
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
        llm_cfg=FAKE_CFG,
        post_fn=_post,
    )
    assert ep.status == CONCLUSION
    assert ep.reasons == ("cross_day",)
    assert ep.tokens_used == 340
    assert usage["cost_cny"] > 0
    assert "secret-cust-999" not in json.dumps(captured[0])


def test_llm_judge_retries_on_bad_json_and_abstains_on_exhaustion() -> None:
    """首次返回非法 JSON 时自动重试；全部失败安全降级为 ABSTAIN 不抛异常。"""
    calls = {"n": 0}

    def _flaky_post(_url: str, _headers: dict, _payload: dict, _timeout: float) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            return _fake_resp("not-json-at-all")
        return _fake_resp('```json\n{"status": "abstain", "reasons": [], "rationale": "unknown"}\n```')

    ep, _ = run_llm_episode(
        CLEAN_ROW,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
        llm_cfg=FAKE_CFG,
        post_fn=_flaky_post,
    )
    assert calls["n"] == 2
    assert ep.status == ABSTAIN


def test_summarize_and_render_benchmark_markdown() -> None:
    """对照汇总正确统计逐笔胜负、成本与 Markdown 表格。"""
    def _cr(oid: str, passed: bool, pred: list[str]) -> CaseResult:
        return CaseResult(
            order_id=oid,
            sample_group="single",
            prematch_reason="ledger_offset_mismatch",
            expected_reasons=["cross_day"],
            predicted_reasons=pred,
            status="conclusion" if pred else "abstain",
            stop_reason="concluded" if pred else "all_refuted",
            passed=passed,
            recall_hit=passed,
            exact_hit=passed,
            set_f1=1.0 if passed else 0.0,
            failure_stage=None if passed else "判定",
            failure_detail="",
            steps=1,
            tokens_used=200,
            elapsed_s=0.5,
        )

    rule_res = [_cr("1" * 32, False, []), _cr("2" * 32, True, ["cross_day"])]
    llm_res = [_cr("1" * 32, True, ["cross_day"]), _cr("2" * 32, True, ["cross_day"])]
    usages = [{"prompt_tokens": 500, "completion_tokens": 50, "cost_cny": 0.0014}] * 2

    rep = summarize_benchmark(rule_res, llm_res, usages, llm_model="deepseek-chat", seed=42)
    assert rep["head_to_head"]["llm_wins_count"] == 1
    assert rep["head_to_head"]["rule_wins_count"] == 0
    md = render_benchmark_markdown(rep)
    assert "`deepseek-chat`" in md and "`rule-judge-v1`" in md
