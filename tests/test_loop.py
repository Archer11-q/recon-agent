"""诊断循环的单测：收敛、剪枝、缺口降权、刹车与多因。

循环只依赖一个 `call(source, args)`，所以这里用假证据跑，不碰真实数据、不需要 LLM。
"""

from __future__ import annotations

from agent.loop import (
    ABSTAIN,
    CONCLUSION,
    REJECT,
    STOP_ALL_REFUTED,
    STOP_INVALID_INPUT,
    STOP_MAX_STEPS,
    STOP_NO_PROGRESS,
    STOP_SOURCES_EXHAUSTED,
    STOP_TOKEN_BUDGET,
    STOP_WALL_TIMEOUT,
    render,
    run_episode,
)
from agent.scoring import build_params, load_config

CFG = load_config()
PARAMS = build_params(CFG)

OID = "e481f51cbdc54678b7cc49136f2d6af7"

# 一笔"跨日切单"：入账日 = 支付日（差 0 天 ≠ 账期 1 天），金额一致
CROSS_DAY_ROW = {
    "order_id": OID,
    "order_date": "2017-10-02 10:56:33",
    "order_status": "delivered",
    "receivable_cents": 3871,
    "received_cents": 3871,
    "amount_cents": 3871,
    "pay_date": "2017-10-02 11:07:15",
    "entry_date": "2017-10-02 11:07:15",
    "has_payment": True,
    "reason": "ledger_offset_mismatch",
}

# 一笔"什么都没发生"的单：账期正常、单行支付、无分期、无退款
CLEAN_ROW = {
    **CROSS_DAY_ROW,
    "entry_date": "2017-10-03 11:07:15",
    "reason": "time_out_of_window",
}


def payments(*lines: tuple[int, int], installments: int = 1) -> dict:
    """lines = (顺序号, 金额分) 的元组列表。"""
    return {
        "status": "ok",
        "data": {
            "order_id": OID,
            "pay_date": CROSS_DAY_ROW["pay_date"],
            "n_payments": len(lines),
            "received_cents": sum(value for _, value in lines),
            "lines": [
                {"sequential": seq, "type": "credit_card",
                 "installments": installments, "value_cents": value}
                for seq, value in lines
            ],
        },
    }


def refunds(total_cents: int) -> dict:
    return {"status": "ok", "data": {"order_id": OID, "total_refund_cents": total_cents,
                                     "refunds": []}}


def order(status: str = "delivered") -> dict:
    return {"status": "ok", "data": {"order_id": OID, "order_status": status,
                                     "order_date": CROSS_DAY_ROW["order_date"],
                                     "customer_id": "c1", "n_items": 1, "has_items": True,
                                     "receivable_cents": 3871}}


GAP = {"status": "gap", "reason": "table_missing", "what_is_missing": "refunds.parquet 不存在"}


def make_call(**envelopes: dict):
    """按源名返回预置证据；没给的源一律 gap。"""

    def call(source: str, args: dict) -> dict:
        return envelopes.get(source, GAP)

    return call


def test_cross_day_converges_in_three_rounds() -> None:
    """判据：注入的跨日切单单，3 轮内收敛到正确假设。"""
    episode = run_episode(
        CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    assert episode.status == CONCLUSION
    assert episode.reasons == ("cross_day",)
    # 第 2 轮是 get_order：order_void 是低成本源（1），优先级高于 get_refunds（mid=2）
    assert [step["source"] for step in episode.trace] == ["get_payments", "get_order", "get_refunds"]
    assert len(episode.trace) == 3


def test_one_call_feeds_all_same_source_hypotheses() -> None:
    """一次 get_payments 就要把 4 条同源假设全判掉，不能一条一调。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871))))
    verdicts = episode.trace[0]["verdicts"]
    assert set(verdicts) == {"cross_day", "combo_payment", "installment_fee", "duplicate_charge"}
    assert verdicts["cross_day"] == "support"
    assert verdicts["combo_payment"] == "refute"


def test_refuted_hypothesis_never_comes_back() -> None:
    """剪枝是持久的：第 1 轮否掉的假设，后面每轮的剩余集合里都不许再出现。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871)), get_order=order(),
                                         get_refunds=refunds(0)))
    assert "combo_payment" in episode.excluded
    for step in episode.trace:
        assert "combo_payment" not in step["remaining"]


def test_all_hypotheses_refuted_abstains() -> None:
    """六条全被否：弃权，并且把已排除项交代清楚（转人工的上下文）。"""
    episode = run_episode(CLEAN_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871)), get_order=order(),
                                         get_refunds=refunds(0)))
    assert episode.status == ABSTAIN
    assert episode.reasons == ()
    assert set(episode.excluded) == {
        "cross_day", "combo_payment", "installment_fee",
        "refund_not_posted", "duplicate_charge", "order_void",
    }


def test_gap_lowers_availability_and_is_recorded() -> None:
    """退款表缺失：这一轮记缺口，之后不再把退款源排到前面。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871)), get_order=order()))
    assert any("get_refunds" in item for item in episode.missing)
    assert episode.evidence["get_refunds"]["status"] == "gap"


def test_all_sources_gap_abstains_with_missing_list() -> None:
    """三个源全缺：一条结论都给不出，弃权时必须说清缺哪几份证据。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    assert episode.status == ABSTAIN
    assert len(episode.missing) == 3
    assert len(episode.unknown) == 6


def test_max_steps_brake_stops_loop() -> None:
    """步数刹车：只给 1 轮就停，已证实的那条作为"当前进度"带出去。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, max_steps=1,
                          call=make_call(get_payments=payments((1, 3871))))
    assert episode.status == ABSTAIN
    assert len(episode.trace) == 1
    assert episode.reasons == ("cross_day",)


def test_same_source_is_never_called_twice() -> None:
    """一次源只取一次证：trace 里的源序列无重复。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871)), get_order=order(),
                                         get_refunds=refunds(0)))
    sources = [step["source"] for step in episode.trace]
    assert len(sources) == len(set(sources))


def test_multi_cause_returns_two_reasons() -> None:
    """复合单（跨日切单 + 退款未回写）：结论集允许多条，不是二选一。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871)), get_order=order(),
                                         get_refunds=refunds(500)))
    assert episode.status == CONCLUSION
    assert set(episode.reasons) == {"cross_day", "refund_not_posted"}


def test_render_prints_state_per_round() -> None:
    """判据要求的"每轮打印假设集状态"落在这里。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS,
                          call=make_call(get_payments=payments((1, 3871)), get_order=order(),
                                         get_refunds=refunds(0)))
    text = render(episode)
    assert "第 1 轮：get_payments" in text
    assert "剩余" in text and "已排除" in text
    assert "结论：cross_day" in text


def test_token_budget_brake_abstains() -> None:
    """token 超预算：立刻刹车弃权，stop_reason 可与正常弃权区分。"""
    episode = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_tokens=10,
        token_counter=lambda _env: 20,
        call=make_call(get_payments=payments((1, 3871))),
    )
    assert episode.status == ABSTAIN
    assert episode.stop_reason == STOP_TOKEN_BUDGET
    assert len(episode.trace) == 1
    assert episode.tokens_used == 20


def test_wall_timeout_brake_abstains() -> None:
    """墙钟超时：用假时钟推进超过阈值，触发 wall_timeout 弃权。"""
    ticks = iter([0.0, 0.0, 31.0, 31.0])
    episode = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_wall_seconds=30.0,
        clock=lambda: next(ticks),
        call=make_call(get_payments=payments((1, 3871))),
    )
    assert episode.status == ABSTAIN
    assert episode.stop_reason == STOP_WALL_TIMEOUT
    assert len(episode.trace) == 1


def test_invalid_row_rejects_without_calling_tools() -> None:
    """字段非法（单号 null / 负金额 / 空时间）→ 拒绝诊断，且绝不调证据源。"""
    called: list[str] = []
    bad_row = {
        **CROSS_DAY_ROW,
        "order_id": None,
        "order_date": "",
        "received_cents": -100,
    }
    episode = run_episode(
        bad_row,
        cfg=CFG,
        params=PARAMS,
        call=lambda src, _args: called.append(src) or GAP,
    )
    assert episode.status == REJECT
    assert episode.stop_reason == STOP_INVALID_INPUT
    assert not called
    assert len(episode.data_issues) >= 3
    assert "拒绝诊断" in render(episode)


def test_stop_reason_distinguishes_normal_vs_brake_abstain() -> None:
    """正常全否弃权与步数超限弃权的 stop_reason 必须可区分，且 render 会打印原因。"""
    normal = run_episode(
        CLEAN_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    capped = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_steps=1,
        call=make_call(get_payments=payments((1, 3871))),
    )
    assert normal.stop_reason == STOP_ALL_REFUTED
    assert capped.stop_reason == STOP_MAX_STEPS
    assert STOP_ALL_REFUTED in render(normal)
    assert STOP_MAX_STEPS in render(capped)


def test_no_progress_brake_abstains() -> None:
    """无进展判定：连续 2 轮调用同一源且结论不变 → 强制弃权，携带转人工上下文。"""
    episode = run_episode(
        CLEAN_ROW,
        cfg=CFG,
        params=PARAMS,
        # 模拟接 LLM 后模型遇到 gap 仍执意重试同一证据源
        source_selector=lambda _ranked, _tried: "get_refunds",
        call=make_call(),
    )
    assert episode.status == ABSTAIN
    assert episode.stop_reason == STOP_NO_PROGRESS
    assert len(episode.trace) == 2
    ctx = episode.handoff_context()
    assert ctx["missing_evidence"]
    assert any("无进展" in tip for tip in ctx["suggested_checks"])


def test_abstain_context_all_sources_gap() -> None:
    """必弃权场景①（证据永远缺口）：正确弃权且缺口列表、已取证据、建议核查齐全。"""
    episode = run_episode(CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=make_call())
    ctx = episode.handoff_context()

    assert episode.status == ABSTAIN
    assert episode.stop_reason == STOP_SOURCES_EXHAUSTED
    assert len(ctx["missing_evidence"]) == 3
    assert set(ctx["collected_evidence"]) == {"get_payments", "get_order", "get_refunds"}
    assert all(info["status"] == "gap" for info in ctx["collected_evidence"].values())
    assert any("补齐缺失证据源" in tip for tip in ctx["suggested_checks"])
    assert "建议查：" in render(episode)


def test_abstain_context_all_hypotheses_refuted() -> None:
    """必弃权场景②（假设全否）：6 类已排除项、已取证据、长尾排查建议齐全。"""
    episode = run_episode(
        CLEAN_ROW,
        cfg=CFG,
        params=PARAMS,
        call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
    )
    ctx = episode.handoff_context()

    assert episode.status == ABSTAIN
    assert episode.stop_reason == STOP_ALL_REFUTED
    assert len(ctx["excluded"]) == 6
    assert set(ctx["collected_evidence"]) == {"get_payments", "get_order", "get_refunds"}
    assert ctx["missing_evidence"] == []
    assert any("长尾" in tip for tip in ctx["suggested_checks"])


def test_abstain_context_max_steps_exhausted() -> None:
    """必弃权场景③（步数耗尽）：带当前已证实进度、已排除项、已取证据与剩余未查源建议。"""
    episode = run_episode(
        CROSS_DAY_ROW,
        cfg=CFG,
        params=PARAMS,
        max_steps=1,
        call=make_call(get_payments=payments((1, 3871))),
    )
    ctx = episode.handoff_context()

    assert episode.status == ABSTAIN
    assert episode.stop_reason == STOP_MAX_STEPS
    assert ctx["confirmed_so_far"] == ["cross_day"]
    assert {item["key"] for item in ctx["excluded"]} == {
        "combo_payment", "installment_fee", "duplicate_charge",
    }
    assert "get_payments" in ctx["collected_evidence"]
    assert any("get_order" in tip and "get_refunds" in tip for tip in ctx["suggested_checks"])


def test_abstain_is_normal_status_not_failure() -> None:
    """状态机口径：弃权是三级正常出口之一，不等于 failed/error。"""
    assert ABSTAIN == "abstain"
    assert len({CONCLUSION, ABSTAIN, REJECT}) == 3
