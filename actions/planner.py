"""结论 → 动作映射表（设计文档 §4.7 / §7.5 方向断言的唯一依据）。

明确每类主线差异对应的调账方向与目标账本，避免把“补记”和“冲正”写反：
  - installment_fee   : 凭证少记手续费 → 补记(post) gl_ledger，金额 = received - amount
  - combo_payment     : 凭证漏记部分组合支付行 → 补记(post) gl_ledger，金额 = received - amount
  - refund_not_posted : 渠道已退款但凭证未冲减 → 冲正(reverse) gl_ledger，金额 = amount - received
  - duplicate_charge  : 支付账重复扣款超收 → 冲正(reverse) payments，金额 = received - receivable
  - order_void        : 作废订单仍存在收款 → 冲正(reverse) payments，金额 = received
  - cross_day         : 仅入账日期错位、金额已平 → 无需金额调账（返回 None）
"""

from __future__ import annotations

from actions.idempotency import POST, REVERSE, PendingAction

# 原因 → (期望方向, 目标账本)；cross_day 金额无差异，不进金额调账表
ACTION_DIRECTION_MAP: dict[str, tuple[str, str]] = {
    "installment_fee": (POST, "gl_ledger"),
    "combo_payment": (POST, "gl_ledger"),
    "refund_not_posted": (REVERSE, "gl_ledger"),
    "duplicate_charge": (REVERSE, "payments"),
    "order_void": (REVERSE, "payments"),
}


def plan_action(diff_id: str, reason: str, row: dict) -> PendingAction | None:
    """按诊断结论与残差行金额，生成带幂等键的待确认动作；无需调账则返回 None。"""
    if reason == "cross_day":
        return None
    if reason not in ACTION_DIRECTION_MAP:
        raise ValueError(f"未知或不支持自动调账的差异类型：{reason!r}")

    action_type, target_ledger = ACTION_DIRECTION_MAP[reason]
    order_id = str(row["order_id"])
    receivable = int(row["receivable_cents"])
    received = int(row["received_cents"])
    amount = int(row["amount_cents"])

    if reason in ("installment_fee", "combo_payment"):
        delta = received - amount
    elif reason == "refund_not_posted":
        delta = amount - received
    elif reason == "duplicate_charge":
        delta = received - receivable
    elif reason == "order_void":
        delta = received
    else:  # pragma: no cover
        return None

    if delta <= 0:
        raise ValueError(f"{reason} 计算出的调账金额非正（delta={delta}），拒绝生成反向动作")

    return PendingAction.create(
        diff_id=diff_id,
        order_id=order_id,
        action_type=action_type,
        amount_cents=delta,
        target_ledger=target_ledger,
        reason=reason,
    )
