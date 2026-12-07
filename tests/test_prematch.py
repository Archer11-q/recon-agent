"""预匹配归因顺序测试"""

from __future__ import annotations

import pandas as pd

from pipeline.prematch import (
    REASON_AMOUNT,
    REASON_STATUS_VOID,
    REASON_LEDGER_AMOUNT,
    REASON_LEDGER_OFFSET,
    REASON_NO_ITEMS,
    REASON_TIME,
    classify,
)

CFG = {
    "amount": {
        "order_vs_payment_tolerance_cents": 1,
        "ledger_vs_payment_tolerance_cents": 0,
    },
    "time": {"order_to_pay_days": 3, "ledger_offset_days": 1},
    "preconditions": {
        "require_items": True,
        "require_payment": True,
        "exclude_status": ["canceled", "unavailable"],
    },
    "checks": {"ledger": True},
}


def make_order(
        order_id: str,
        *,
        has_items: bool = True,
        has_payment: bool = True,
        receivable: int = 10000,
        received: int = 10000,
        delay_days: int = 0,
        entry_days: int = 1,
        ledger_adjust: int = 0,  # 模拟差异偏移量
) -> dict:
    """造一行「三账对齐后」的数据：金额用分，时间用天数差。"""
    pay_date = pd.Timestamp("2018-03-02 10:00:00") + pd.Timedelta(days=delay_days)
    entry_date = None if not has_payment else pay_date + pd.Timedelta(days=entry_days)  # 入账日 = 支付日 + entry_days 天

    return {
        "order_id": order_id,
        "has_items": has_items,
        "has_payment": has_payment,
        "receivable_cents": pd.NA if not has_items else receivable,
        "received_cents": pd.NA if not has_payment else received,
        "order_date": pd.Timestamp("2018-03-01 10:00:00"),
        "pay_date": None if not has_payment else pay_date,
        "entry_date": entry_date,
        "amount_cents": pd.NA if not has_payment else received + ledger_adjust,  # 凭证账 = 实收 + 偏移量
    }


def reason_of(rows: list[dict]) -> list[str | None]:
    out = classify(pd.DataFrame(rows), CFG)
    return [None if pd.isna(r) else str(r) for r in out["reason"]]


def test_all_match() -> None:
    """三账齐、金额相等、付款当日 → 对平（reason 为空）。"""
    assert reason_of([make_order("o1")]) == [None]


def test_first_failure_wins() -> None:
    """无明细 + 金额也不等：必须归因到 gap_no_items（前置先于金额）。"""
    rows = [make_order("o2", has_items=False, receivable=pd.NA, received=5000)]
    assert reason_of(rows) == [REASON_NO_ITEMS]


def test_amount_before_time() -> None:
    """金额不等 + 付款延迟 10 天：必须归因到 amount（金额先于时间）。"""
    rows = [make_order("o3", receivable=10000, received=9000, delay_days=10)]
    assert reason_of(rows) == [REASON_AMOUNT]


def test_time_only() -> None:
    """金额相等但付款延迟超窗 → time_out_of_window。"""
    rows = [make_order("o4", delay_days=10)]
    assert reason_of(rows) == [REASON_TIME]


def test_tolerance_boundary() -> None:
    """差 1 分在对平容差内，差 2 分超出：容差值本身要被测到。"""
    assert reason_of([make_order("o5", receivable=10000, received=10001)]) == [None]
    assert reason_of([make_order("o6", receivable=10000, received=10002)]) == [REASON_AMOUNT]


def test_ledger_amount_broken() -> None:
    """凭证金额比实收少 2.50 元（模拟扣手续费）→ ledger_amount_mismatch。"""
    rows = [make_order("o7", ledger_adjust=-250)]
    assert reason_of(rows) == [REASON_LEDGER_AMOUNT]


def test_ledger_offset_broken() -> None:
    """入账日 = 支付日（模拟跨日切单注入）→ ledger_offset_mismatch。"""
    rows = [make_order("o8", entry_days=0)]
    assert reason_of(rows) == [REASON_LEDGER_OFFSET]


def test_ledger_row_missing() -> None:
    """有支付但凭证行缺失（entry_date 为 NaT）→ 不许当成对平，归因账期不符。"""
    row = make_order("o9")
    row["entry_date"] = pd.NaT
    row["amount_cents"] = pd.NA
    assert reason_of([row]) == [REASON_LEDGER_OFFSET]


def test_ledger_amount_before_offset() -> None:
    """凭证金额与账期同时异常：按 R3 先于 R5，归因 ledger_amount_mismatch。"""
    rows = [make_order("o10", ledger_adjust=-250, entry_days=0)]
    assert reason_of(rows) == [REASON_LEDGER_AMOUNT]


def test_status_void_goes_residual() -> None:
    """作废单即使金额一致也不判对平（P3），归因 status_void。"""
    row = make_order("o11")
    row["order_status"] = "canceled"
    assert reason_of([row]) == [REASON_STATUS_VOID]


def test_status_void_rule_can_be_disabled() -> None:
    """清空 exclude_status 后作废单按金额/时间判 —— 说明 P3 是参数，不是硬编码。"""
    row = make_order("o12")
    row["order_status"] = "canceled"
    cfg = {**CFG, "preconditions": {**CFG["preconditions"], "exclude_status": []}}
    out = classify(pd.DataFrame([row]), cfg)
    assert pd.isna(out["reason"].iloc[0])
