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

from collections.abc import Iterable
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
PAYMENT_COLUMNS = [
    "order_id", "pay_date", "n_payments",
    "has_payment", "received_cents"
]
ITEM_COLUMNS = [
    "order_id", "order_item_id",
    "price_cents", "freight_cents"
]
REFUND_COLUMNS = [
    "refund_id", "order_id",
    "refund_amount_cents", "refund_date"
]
BATCH_COLUMNS = [
    "batch_id", "entry_date",
    "n_entries", "total_amount_cents"
]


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

    def __init__(
        self,
        data_dir: Path | str = "data",
        *,
        cache: bool = False,
        disabled_sources: Iterable[str] = (),
    ) -> None:
        self.data_dir = Path(data_dir)
        # 批量评测（600+ 笔）时开启表级缓存，避免每笔重复读 10 万行 parquet；单笔/单测默认关闭
        self._cache_enabled = cache
        self._table_cache: dict[str, tuple[pd.DataFrame | None, dict | None]] = {}
        # 系统故障演练（设计 §7.4）：被拔掉的源统一走标准 gap 语义，绝不抛异常
        self.disabled_sources: frozenset[str] = frozenset(disabled_sources)

    def _disabled_gap(self, source_name: str) -> dict | None:
        """若该证据源已被配置禁用，返回符合 GAP_SCHEMA 的 table_missing 缺口。"""
        if source_name in self.disabled_sources:
            return gap("table_missing", f"证据源 {source_name} 不可用（已通过配置禁用）")
        return None

    def _read(self, name: str, columns: list[str]) -> tuple[pd.DataFrame | None, dict | None]:
        """读表并校验必需列；任何"读不到"都转成缺口，不让异常漏出去。"""
        if self._cache_enabled and name in self._table_cache:
            return self._table_cache[name]

        path = self.data_dir / f"{name}.parquet"
        if not path.exists():
            result = (None, gap("table_missing", f"{name}.parquet 不存在（{self.data_dir}）"))
        else:
            try:
                df = pd.read_parquet(path)
            except Exception as exc:  # 损坏的 parquet 同样是"这份证据拿不到"
                result = (None, gap("table_missing", f"{name}.parquet 读取失败：{exc}"))
            else:
                missing = [c for c in columns if c not in df.columns]
                if missing:
                    result = (None, gap("field_missing", f"{name}.parquet 缺少列 {missing}"))
                else:
                    result = (df, None)

        if self._cache_enabled:
            self._table_cache[name] = result
        return result

    def get_order(self, order_id: str) -> dict:
        """查订单状态、金额、下单时间（成本：低）。

        订单存在即返回 ok，即使 receivable_cents 为 null —— 那是"无 items 明细"
        这条证据本身，不是证据拿不到。缺的是明细，不是订单。
        """
        if g := self._disabled_gap("get_order"):
            return g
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
        if g := self._disabled_gap("get_payments"):
            return g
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

    def get_items_total(self, order_id: str) -> dict:
        """查该单商品明细合计（成本：中 —— 比订单账多一层行级明细）。

        无明细 → 缺口（设计文档 §6：无明细 → missing_evidence）。
        不许拿 orders.receivable_cents 兜底补数，
        兜底会把"没有商品行"伪装成"商品侧齐全"，缺口就查不出来了。
        Agent 会误以为商品侧是齐的。
        """
        if g := self._disabled_gap("get_items_total"):
            return g
        items, g = self._read("order_items", ITEM_COLUMNS)
        if g:
            return g

        rows = items.loc[items["order_id"] == order_id]
        if rows.empty:
            return gap("row_missing", f"order_items 中查不到订单 {order_id} 的商品明细")

        price = int(rows["price_cents"].sum())
        freight = int(rows["freight_cents"].sum())
        return {
            "status": "ok",
            "data": {
                "order_id": order_id,
                "n_items": int(rows.shape[0]),
                "items_price_cents": price,
                "items_freight_cents": freight,
                "total_cents": price + freight,
            },
        }

    def get_refunds(self, order_id: str) -> dict:
        """查该单退款记录（成本：中）。

        基线里根本没有退款表（Olist 无退款数据，全来自注入），所以"表不存在"是
        合法缺口；表在但该单没退款，同样算缺口（设计文档 §6：表空 → missing_evidence）。
        """
        if g := self._disabled_gap("get_refunds"):
            return g
        refunds, g = self._read("refunds", REFUND_COLUMNS)
        if g:
            return g

        rows = refunds.loc[refunds["order_id"] == order_id].sort_values("refund_date")
        if rows.empty:
            return gap("row_missing", f"refunds 中查不到订单 {order_id} 的退款记录")

        return {
            "status": "ok",
            "data": {
                "order_id": order_id,
                "total_refund_cents": int(rows["refund_amount_cents"].sum()),
                "refunds": [
                    {
                        "refund_id": str(row["refund_id"]),
                        "amount_cents": int(row["refund_amount_cents"]),
                        "refund_date": _iso(row["refund_date"]),
                    }
                    for _, row in rows.iterrows()
                ],
            },
        }

    def get_batch_meta(self, date: str) -> dict:
        """查某一天的入账批次号与汇总（成本：高 —— 按日全表扫一遍）。

        日期格式错在 registry 的 schema 层就被拦成 error(invalid_arguments)，
        这里只负责"批次查不到"这一种缺口，不重复校验格式。
        """
        if g := self._disabled_gap("get_batch_meta"):
            return g
        meta, g = self._read("batch_meta", BATCH_COLUMNS)
        if g:
            return g

        batch_id = f"GL-{date.replace('-', '')}"
        rows = meta.loc[meta["batch_id"] == batch_id]
        if rows.empty:
            return gap("row_missing", f"batch_meta 中查不到批次 {batch_id}")

        row = rows.iloc[0]
        return {
            "status": "ok",
            "data": {
                "batch_id": str(row["batch_id"]),
                "entry_date": _iso(row["entry_date"]),
                "n_entries": int(row["n_entries"]),
                "total_amount_cents": int(row["total_amount_cents"]),
            },
        }
