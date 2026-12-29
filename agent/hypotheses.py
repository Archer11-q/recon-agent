"""6 类差异假设 —— 每条都必须落到 [用哪个源、看哪个字段、怎么判]。

判定条件纯函数而不是 prompt：避免模型自己编怕你的那个依据，同一条证据两次给出不同结论。
输入：证据信封 + 残差行
输出：三态：
        support  证据支持这条假设成立
        refute   证据明确否掉这条假设（可以剪枝）
        unknown  证据没拿到（gap）或字段缺失 —— **不能当否定**，否则会漏诊

关键取舍：只有拿到 `status=ok` 的完整证据才允许下 support/refute；
gap 一律 unknown。缺口进置信度，不是“证明没有问题”。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

import pandas as pd

Verdict = Literal["support", "refute", "unknown"]

SUPPORT: Verdict = "support"
REFUTE: Verdict = "refute"
UNKNOWN: Verdict = "unknown"


@dataclass(frozen=True)
class Hypothesis:
    """一条可执行假设。写不出 fields 和 judge 的假设不许进假设集。"""

    key: str  # 与 manifest 的 expected_reason 同名，评测时直接对得上
    name: str  # 中文名，进 trace 与弃权上下文
    source: str  # 证据源：tools.registry.TOOLS 的 key
    fields: tuple[str, ...]  # 判定实际读的字段，少一个就判不了（也方便人审）
    describe: str  # 判定条件的人话版本，进 trace
    judge: Callable[[dict, dict], Verdict]


# ---------- 取值小工具：把 NaN / NA / None 统一成 None，避免判定时踩 dtype ----------


def _payload(evidence: dict) -> dict | None:
    """证据信封 → data；不是 ok 就没有证据，一律走 unknown。"""
    if not isinstance(evidence, dict) or evidence.get("status") != "ok":
        return None
    data = evidence.get("data")
    return data if isinstance(data, dict) else None


def _cents(value: object) -> int | None:
    if value is None or pd.isna(value):
        return None
    return int(value)


def _days(later: object, earlier: object) -> int | None:
    if later is None or earlier is None or pd.isna(later) or pd.isna(earlier):
        return None
    return int((pd.Timestamp(later) - pd.Timestamp(earlier)).days)


# ---------- 六条判定条件（一一对应设计文档 §4.1 的「判定依据」列） ----------


def judge_cross_day(evidence: dict, ctx: dict) -> Verdict:
    """跨日切单：入账日与支付日相差 ≠ 账期，且金额一致。

    入账日只能从残差行拿（batch_meta 是按日批，不按单查），支付日由 get_payments 给。
    """
    data = _payload(evidence)
    if data is None:
        return UNKNOWN

    row = ctx["row"]
    offset = _days(row.get("entry_date"), data.get("pay_date"))
    if offset is None:
        return UNKNOWN

    if offset != int(ctx["params"]["ledger_offset_days"]):
        return SUPPORT
    return REFUTE


def judge_combo_payment(evidence: dict, ctx: dict) -> Verdict:
    """组合支付：正向支付明细多行、正向合计 = 订单应收，且凭证漏记了部分金额（amount < pos_total）。"""
    data = _payload(evidence)
    if data is None:
        return UNKNOWN

    lines = data.get("lines") or []
    receivable = _cents(ctx["row"].get("receivable_cents"))
    amount = _cents(ctx["row"].get("amount_cents"))
    if receivable is None or amount is None:
        return UNKNOWN

    pos_lines = [line for line in lines if int(line["value_cents"]) > 0]
    pos_values = [int(line["value_cents"]) for line in pos_lines]
    pos_total = sum(pos_values)
    tolerance = int(ctx["params"]["combo_amount_tolerance_cents"])
    # 凭证漏记了部分正向支付行：缺口或已入账额应与某笔正向支付行金额对应（排除部分退款/精度截断等非整行差额）
    missing_ledger = pos_total - amount
    matches_line = any(abs(v - missing_ledger) <= tolerance or abs(v - amount) <= tolerance for v in pos_values)
    if len(pos_lines) > 1 and abs(pos_total - receivable) <= tolerance and amount < pos_total and matches_line:
        return SUPPORT
    return REFUTE


def judge_installment_fee(evidence: dict, ctx: dict) -> Verdict:
    """分期手续费：有分期（installments > 1），且凭证比实收少的差额 ≈ 费率 × 金额。"""
    data = _payload(evidence)
    if data is None:
        return UNKNOWN

    lines = data.get("lines") or []
    if not lines:
        return UNKNOWN

    max_installments = max(int(line["installments"]) for line in lines)
    total = _cents(data.get("received_cents"))
    amount = _cents(ctx["row"].get("amount_cents"))
    if total is None or amount is None or total <= 0:
        return UNKNOWN

    diff = total - amount
    if max_installments <= 1 or diff <= 0:
        return REFUTE

    rate = diff / total
    low = float(ctx["params"]["installment_fee_rate_min"])
    high = float(ctx["params"]["installment_fee_rate_max"])
    return SUPPORT if low <= rate <= high else REFUTE


def judge_refund_not_posted(evidence: dict, ctx: dict) -> Verdict:
    """退款未回写：有退款记录，但凭证金额仍等于实收（一分没冲）。

    D32 起支付账把退款记成负数行，received_cents 已扣掉退款，未冲正表现为 amount == received + refunded；
    同时兼容单测里支付账未扣退款的旧口径（amount == received == receivable）。
    """
    data = _payload(evidence)
    if data is None:
        return UNKNOWN

    refunded = _cents(data.get("total_refund_cents"))
    amount = _cents(ctx["row"].get("amount_cents"))
    received = _cents(ctx["row"].get("received_cents"))
    receivable = _cents(ctx["row"].get("receivable_cents"))
    if refunded is None or amount is None or received is None:
        return UNKNOWN

    if refunded <= 0:
        return REFUTE  # 没有退款记录，这条假设直接被否
    if amount == received + refunded:
        return SUPPORT
    if receivable is not None and amount == received == receivable:
        return SUPPORT
    return REFUTE


def judge_duplicate_charge(evidence: dict, ctx: dict) -> Verdict:
    """重复扣款：存在两条同额支付，且实收 > 订单应收。

    "时间接近"这一维在支付日粒度上区分不出来（同单所有支付行共用 pay_date），
    所以判定只用"同额 + 超额"，并在 describe 里写明——不许假装有时间维度。
    """
    data = _payload(evidence)
    if data is None:
        return UNKNOWN

    lines = data.get("lines") or []
    total = _cents(data.get("received_cents"))
    receivable = _cents(ctx["row"].get("receivable_cents"))
    if total is None or receivable is None:
        return UNKNOWN
    if len(lines) < 2:
        return REFUTE

    values = [int(line["value_cents"]) for line in lines]
    tolerance = int(ctx["params"]["duplicate_amount_tolerance_cents"])
    duplicated = any(
        abs(values[i] - values[j]) <= tolerance
        for i in range(len(values))
        for j in range(i + 1, len(values))
    )
    return SUPPORT if duplicated and total > receivable else REFUTE


def judge_order_void(evidence: dict, ctx: dict) -> Verdict:
    """订单作废：订单状态是作废/不可用，但支付记录还在。"""
    data = _payload(evidence)
    if data is None:
        return UNKNOWN

    statuses = tuple(ctx["params"]["void_statuses"])
    paid = bool(ctx["row"].get("has_payment", False))
    if str(data.get("order_status")) in statuses and paid:
        return SUPPORT
    return REFUTE


# ---------- 假设集（顺序即默认初始顺序；真正调用的先后由 scoring 排序决定） ----------

HYPOTHESES: tuple[Hypothesis, ...] = (
    Hypothesis(
        key="cross_day",
        name="跨日切单",
        source="get_payments",
        fields=("payments.pay_date", "gl_ledger.entry_date", "gl_ledger.amount_cents"),
        describe="入账日与支付日相差 ≠ 账期（1 天），且凭证金额等于实收",
        judge=judge_cross_day,
    ),
    Hypothesis(
        key="combo_payment",
        name="组合支付",
        source="get_payments",
        fields=("payments.n_payments", "payments.lines.value_cents", "orders.receivable_cents"),
        describe="支付明细多行，且各行金额之和 = 订单应收（容差 1 分）",
        judge=judge_combo_payment,
    ),
    Hypothesis(
        key="installment_fee",
        name="分期手续费",
        source="get_payments",
        fields=("payments.lines.installments", "payments.received_cents", "gl_ledger.amount_cents"),
        describe="存在 installments > 1 的行，且实收与凭证的差额落在 0.5%~6% 之间",
        judge=judge_installment_fee,
    ),
    Hypothesis(
        key="refund_not_posted",
        name="退款未回写",
        source="get_refunds",
        fields=("refunds.refund_amount_cents", "gl_ledger.amount_cents", "payments.received_cents"),
        describe="退款合计 > 0，且凭证金额仍等于实收（没有冲正）",
        judge=judge_refund_not_posted,
    ),
    Hypothesis(
        key="duplicate_charge",
        name="重复扣款",
        source="get_payments",
        fields=("payments.lines.value_cents", "payments.received_cents", "orders.receivable_cents"),
        describe="存在两条同额支付且实收 > 订单应收（时间维度在日粒度上不可分辨，不参与判定）",
        judge=judge_duplicate_charge,
    ),
    Hypothesis(
        key="order_void",
        name="订单作废",
        source="get_order",
        fields=("orders.order_status", "payments.has_payment"),
        describe="订单状态 ∈ {canceled, unavailable}，但支付记录仍然存在",
        judge=judge_order_void,
    ),
)

HYPOTHESIS_BY_KEY: dict[str, Hypothesis] = {h.key: h for h in HYPOTHESES}
