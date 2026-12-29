"""假设集与取证排序的单测

覆盖三块：
    1.六条判定条件各自能给出 support / refute
    2.证据是 gap 或字段缺失时必须给 unknow
    3.排序里成本、可得1性、归因桶 boost 都真的参与计算，且同分顺序稳定
"""

from __future__ import annotations

import pytest

from agent.hypotheses import HYPOTHESES, HYPOTHESIS_BY_KEY, REFUTE, SUPPORT, UNKNOWN, Hypothesis
from agent.scoring import build_params, load_config, next_source, rank, score, source_costs, source_order

OID = "e481f51cbdc54678b7cc49136f2d6af7"

# 参数直接从两份真配置拼出来：顺便验证 agent.yaml 能解析、账期确实取自 prematch.yaml
CFG = load_config()
PARAMS = build_params(CFG)
COSTS = source_costs()


def line(sequential: int, value_cents: int, *, installments: int = 1, kind: str = "credit_card") -> dict:
    return {"sequential": sequential, "type": kind, "installments": installments, "value_cents": value_cents}


def payments_evidence(lines: list[dict], *, pay_date: str = "2017-10-02 11:07:15") -> dict:
    return {
        "status": "ok",
        "data": {
            "order_id": OID,
            "pay_date": pay_date,
            "n_payments": len(lines),
            "received_cents": sum(item["value_cents"] for item in lines),
            "lines": lines,
        },
    }


def refunds_evidence(total_cents: int) -> dict:
    return {
        "status": "ok",
        "data": {
            "order_id": OID,
            "total_refund_cents": total_cents,
            "refunds": [{"refund_id": "R-0001", "amount_cents": total_cents,
                         "refund_date": "2017-10-07 09:00:00"}],
        },
    }


def order_evidence(status: str) -> dict:
    return {
        "status": "ok",
        "data": {
            "order_id": OID,
            "order_status": status,
            "order_date": "2017-10-02 10:56:33",
            "customer_id": "c1",
            "n_items": 1,
            "has_items": True,
            "receivable_cents": 3871,
        },
    }


def make_row(
        *,
        receivable: int = 3871,
        received: int = 3871,
        amount: int = 3871,
        pay: str = "2017-10-02 11:07:15",
        entry: str | None = "2017-10-03 11:07:15",
        has_payment: bool = True,
        status: str = "delivered",
        reason: str = "amount_mismatch",
) -> dict:
    return {
        "order_id": OID,
        "order_date": "2017-10-02 10:56:33",
        "order_status": status,
        "receivable_cents": receivable,
        "received_cents": received,
        "amount_cents": amount,
        "pay_date": pay,
        "entry_date": entry,
        "has_payment": has_payment,
        "reason": reason,
    }


def judge(key: str, evidence: dict, row: dict) -> str:
    return HYPOTHESIS_BY_KEY[key].judge(evidence, {"row": row, "params": PARAMS})


# ---------- 跨日切单 ----------


def test_cross_day_support() -> None:
    """入账日 = 支付日（差 0 天，不是账期 1 天），金额一致 → 成立。"""
    row = make_row(entry="2017-10-02 11:07:15")
    assert judge("cross_day", payments_evidence([line(1, 3871)]), row) == SUPPORT


def test_cross_day_refute_on_normal_offset() -> None:
    row = make_row(entry="2017-10-03 11:07:15")
    assert judge("cross_day", payments_evidence([line(1, 3871)]), row) == REFUTE


# ---------- 组合支付 ----------


def test_combo_payment_support() -> None:
    """两行、和 = 订单应收且凭证漏记了部分行（amount < pos_total）→ 组合支付。"""
    evidence = payments_evidence([line(1, 2000), line(2, 1871)])
    assert judge("combo_payment", evidence, make_row(amount=2000)) == SUPPORT


def test_combo_payment_refute_single_line() -> None:
    assert judge("combo_payment", payments_evidence([line(1, 3871)]), make_row()) == REFUTE


# ---------- 分期手续费 ----------


def test_installment_fee_support() -> None:
    """3 期，差额 97 分 ≈ 2.5% → 分期手续费。"""
    evidence = payments_evidence([line(1, 3871, installments=3)])
    row = make_row(amount=3871 - 97)
    assert judge("installment_fee", evidence, row) == SUPPORT


def test_installment_fee_refute_without_installments() -> None:
    evidence = payments_evidence([line(1, 3871)])
    row = make_row(amount=3871 - 97)
    assert judge("installment_fee", evidence, row) == REFUTE


def test_installment_fee_refute_when_diff_too_small() -> None:
    """差额只有 1 分（0.03%），落在费率区间外 → 不算手续费（更像精度截断）。"""
    evidence = payments_evidence([line(1, 3871, installments=3)])
    assert judge("installment_fee", evidence, make_row(amount=3870)) == REFUTE


# ---------- 退款未回写 ----------


def test_refund_not_posted_support() -> None:
    """有退款、凭证金额没减 → 未回写。"""
    assert judge("refund_not_posted", refunds_evidence(500), make_row()) == SUPPORT


def test_refund_not_posted_refute_when_reversed() -> None:
    """凭证金额已减少 → 已回写，这条假设被否。"""
    assert judge("refund_not_posted", refunds_evidence(500), make_row(amount=3371)) == REFUTE


def test_refund_not_posted_refute_without_refund() -> None:
    assert judge("refund_not_posted", refunds_evidence(0), make_row()) == REFUTE


# ---------- 重复扣款 ----------


def test_duplicate_charge_support() -> None:
    """两条同额、实收翻倍 > 应收 → 重复扣款。"""
    evidence = payments_evidence([line(1, 3871), line(2, 3871)])
    row = make_row(received=7742, amount=3871)
    assert judge("duplicate_charge", evidence, row) == SUPPORT


def test_duplicate_charge_refute_when_sum_matches() -> None:
    """两行但不超额 → 是组合支付，不是重复扣款。"""
    evidence = payments_evidence([line(1, 2000), line(2, 1871)])
    assert judge("duplicate_charge", evidence, make_row()) == REFUTE


# ---------- 订单作废 ----------


def test_order_void_support() -> None:
    assert judge("order_void", order_evidence("canceled"), make_row(status="canceled")) == SUPPORT


def test_order_void_refute_when_delivered() -> None:
    assert judge("order_void", order_evidence("delivered"), make_row()) == REFUTE


# ---------- 缺口一律 unknown ----------


@pytest.mark.parametrize("key", [hypothesis.key for hypothesis in HYPOTHESES])
def test_gap_is_unknown_not_refute(key: str) -> None:
    """证据是 gap 时只能是 unknown：拿不到证据 ≠ 证伪。"""
    evidence = {"status": "gap", "reason": "table_missing", "what_is_missing": "x"}
    assert HYPOTHESIS_BY_KEY[key].judge(evidence, {"row": make_row(), "params": PARAMS}) == UNKNOWN


def test_missing_field_is_unknown() -> None:
    """字段缺失（没有入账日）→ 判不了，不许当成"差 0 天所以成立"。"""
    row = make_row(entry=None)
    assert judge("cross_day", payments_evidence([line(1, 3871)]), row) == UNKNOWN


def test_all_hypotheses_have_field_level_conditions() -> None:
    """每条假设都必须写得出字段与判定条件，否则不许进集合（设计 §4.1 原文）。"""
    assert {h.key for h in HYPOTHESES} == {
        "cross_day", "combo_payment", "installment_fee",
        "refund_not_posted", "duplicate_charge", "order_void",
    }
    for hypothesis in HYPOTHESES:
        assert hypothesis.fields, f"{hypothesis.key} 没有字段级判定依据"
        assert hypothesis.describe, f"{hypothesis.key} 没有判定条件描述"
        assert hypothesis.source in COSTS, f"{hypothesis.key} 指向了不存在的证据源"


def test_params_come_from_prematch_config() -> None:
    """账期与作废状态必须与预匹配共用一份口径，不许各写一遍。"""
    assert PARAMS["ledger_offset_days"] == 1
    assert PARAMS["void_statuses"] == ("canceled", "unavailable")


# ---------- 排序 ----------


def fake(key: str, source: str) -> Hypothesis:
    return Hypothesis(key=key, name=key, source=source, fields=("x",),
                      describe="测试用", judge=lambda evidence, ctx: UNKNOWN)


def test_cost_participates() -> None:
    """增益相同，低成本源必须排在前面（贵的源排不进第一步）。"""
    cheap = fake("a_cheap", "get_order")  # low = 1
    pricey = fake("b_pricey", "get_batch_meta")  # high = 3
    ranked = rank([pricey, cheap], prior_gain={"a_cheap": 1.0, "b_pricey": 1.0},
                  costs=COSTS, default_availability=1.0)
    assert [h.key for h in ranked] == ["a_cheap", "b_pricey"]
    assert score(cheap, prior_gain=1.0, availability=1.0, cost_rank=1) > \
           score(pricey, prior_gain=1.0, availability=1.0, cost_rank=3)


def test_availability_discount_flips_order() -> None:
    """便宜源已经 gap 过 → 提到 0.2 的可得性后应被另一个源反超。"""
    cheap = fake("a_cheap", "get_order")
    mid = fake("b_mid", "get_items_total")
    ranked = rank([cheap, mid], prior_gain={"a_cheap": 1.0, "b_mid": 1.0}, costs=COSTS,
                  availability={"get_order": 0.2}, default_availability=1.0)
    assert [h.key for h in ranked] == ["b_mid", "a_cheap"]


def test_reason_boost_flips_order() -> None:
    """残差桶是 status_void 时，订单作废必须被抬到第一（否则排序恒定不变）。"""
    ranked = rank(HYPOTHESES, prior_gain=CFG["prior_gain"], costs=COSTS,
                  boost=CFG["reason_boost"], reason="status_void")
    assert ranked[0].key == "order_void"

    ranked = rank(HYPOTHESES, prior_gain=CFG["prior_gain"], costs=COSTS,
                  boost=CFG["reason_boost"], reason="ledger_offset_mismatch")
    assert ranked[0].key == "cross_day"


def test_tie_break_is_stable() -> None:
    """同分按 key 字典序：同一输入两次排序必须完全一致。"""
    a = fake("b_key", "get_order")
    b = fake("a_key", "get_order")
    gains = {"a_key": 1.0, "b_key": 1.0}
    first = rank([a, b], prior_gain=gains, costs=COSTS)
    second = rank([b, a], prior_gain=gains, costs=COSTS)
    assert [h.key for h in first] == [h.key for h in second] == ["a_key", "b_key"]


def test_next_source_is_one_at_a_time_and_deduped() -> None:
    """同源的 4 条假设只算一次调用：源序列里 get_payments 只出现一次。"""
    ranked = rank(HYPOTHESES, prior_gain=CFG["prior_gain"], costs=COSTS, reason="amount_mismatch")
    order = source_order(ranked)
    assert len(order) == len(set(order)) == 3  # 6 条假设只用 3 个源：payments / refunds / order
    assert next_source(ranked) == order[0]
    assert next_source(ranked, tried=(order[0],)) == order[1]
    assert next_source(ranked, tried=tuple(order)) is None


def test_score_rejects_zero_cost() -> None:
    with pytest.raises(ValueError):
        score(fake("x", "get_order"), prior_gain=1.0, availability=1.0, cost_rank=0)
