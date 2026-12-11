"""证据源工具实现：get_order / get_payments 两个低成本工具。

失败语义按设计文档 §6：数据缺失**不是异常，是证据缺口**，统一返回
    {"status": "gap", "reason": ..., "what_is_missing": ...}
禁止 raise —— 异常会把 [假设-取证-证伪] 循环炸毁，而缺口本来就该进置信度计算（缺口越多越倾向弃权），并进 trace 供事后归因。

数据底层：
    orders.parquet           订单账（含订单状态、应收额、下单时间）
    payment_lines.parquet    支付行（一笔支付一行，支付账的唯一真源）
    payments.parquet         支付账汇总视图（一单一行，由 payment_lines 派生）

注意 payments.parquet 只是视图，不是支付账本身；支付明细必须查 payment_lines。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

# 工具只认这些列：列名漂移要当缺口报出来，而不是 KeyError
ORDER_COLUMNS = [
    "order_id", "order_status", "order_date",
    "customer_id", "n_items", "has_items", "receivable_cents",
]
LINE_COLUMNS = [
    "order_id", "payment_sequential", "payment_type",
    "payment_installments", "value_cents",
]
PAYMENT_COLUMNS = ["order_id", "pay_date", "n_payments", "has_payment", "received_cents"]


def gap(reason: str, what_is_missing: str) -> dict:
    """统一构造缺口响应。reason 只能是 row_missing / table_missing / field_missing。"""
    return {"status": "gap", "reason": reason, "what_is_missing": what_is_missing}


def _iso(value: object) -> str | None:
    """时间转 ISO 文本；NaT 保留为 None（模型比 pandas 的 NaT 认字）。"""
    return None if pd.isna(value) else pd.Timestamp(value).isoformat(sep=" ")


def _as_int(value: object) -> int | None:
    return None if pd.isna(value) else int(value)


class EvidenceSources:
    """把某个数据快照目录包成一组证据源。

    诊断时应指向注入后的快照（data/injected），否则查不到被注入的差异；
    单测直接传 tmp 目录，不依赖真实数据。
    """

    def __init__(self, data_dir: Path | str = "data") -> None:
        self.data_dir = Path(data_dir)

    def _read(self, name: str, columns: list[str]) -> tuple[pd.DataFrame | None, dict | None]:
        """读表并校验必需列；任何"读不到"都转成缺口，不让异常漏出去。"""
        path = self.data_dir / f"{name}.parquet"
        if not path.exists():
            return None, gap("table_missing", f"{name}.parquet 不存在（{self.data_dir}）")
        try:
            df = pd.read_parquet(path)
        except Exception as exc:  # 损坏的 parquet 同样是"这份证据拿不到"
            return None, gap("table_missing", f"{name}.parquet 读取失败：{exc}")
        missing = [c for c in columns if c not in df.columns]
        if missing:
            return None, gap("field_missing", f"{name}.parquet 缺少列 {missing}")
        return df, None

    def get_order(self, order_id: str) -> dict:
        """查订单状态、金额、下单时间（成本：低）。

        订单存在即返回 ok，即使 receivable_cents 为 null —— 那是"无 items 明细"
        这条证据本身，不是证据拿不到。缺的是明细，不是订单。
        """
        df, g = self._read("orders", ORDER_COLUMNS)
        if g:
            return g

        matched = df.loc[df["order_id"] == order_id]
        if matched.empty:
            return gap("row_missing", f"orders 中查不到订单 {order_id}")

        row = matched.iloc[0]
        return {
            "status": "ok",
            "data": {
                "order_id": str(row["order_id"]),
                "order_status": str(row["order_status"]),
                "order_date": _iso(row["order_date"]),
                "customer_id": None if pd.isna(row["customer_id"]) else str(row["customer_id"]),
                "n_items": _as_int(row["n_items"]),
                "has_items": bool(row["has_items"]),
                "receivable_cents": _as_int(row["receivable_cents"]),
            },
        }

    def get_payments(self, order_id: str) -> dict:
        """查该单全部支付行（成本：低），含 payment_sequential / 方式 / 期数 / 金额。

        空 → 缺口（设计文档 §6：空 → missing_evidence）。这里用 row_missing 表达
        "支付表里没有这单的收款"，比再造一个 no_payment 码更好对账。
        """
        view, g = self._read("payments", PAYMENT_COLUMNS)
        if g:
            return g
        lines_df, g = self._read("payment_lines", LINE_COLUMNS)
        if g:
            return g

        row = view.loc[view["order_id"] == order_id]
        if row.empty or not bool(row.iloc[0]["has_payment"]):
            return gap("row_missing", f"payments 中查不到订单 {order_id} 的收款记录")

        lines = lines_df.loc[lines_df["order_id"] == order_id].sort_values("payment_sequential")
        if lines.empty:
            # 汇总说有支付、行表却没有：两表不同源。当缺口上报，不猜金额。
            return gap("row_missing", f"payment_lines 中查不到订单 {order_id} 的支付行")

        return {
            "status": "ok",
            "data": {
                "order_id": order_id,
                "pay_date": _iso(row.iloc[0]["pay_date"]),
                "n_payments": int(lines.shape[0]),
                # 合计由行表现算：payments 视图只是缓存，行表才是真源
                "received_cents": int(lines["value_cents"].sum()),
                "lines": [
                    {
                        "sequential": int(line["payment_sequential"]),
                        "type": str(line["payment_type"]),
                        "installments": int(line["payment_installments"]),
                        "value_cents": int(line["value_cents"]),
                    }
                    for _, line in lines.iterrows()
                ],
            },
        }
