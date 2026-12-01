"""三账构造——订单账应收额、支付账实收额，落parquet。

用法：
    puthon -m pipeline.build
    python -m pipeline.build --raw data/raw --out data

口径见data/PROVENANCE.md §3：
    订单账应收额 = Σ(price) + Σ(freight)，按 order_id 聚合；无 items 的订单标 gap
    支付日 = order_approved_at，缺失回退order_purchase_timestamp
金额全程以【分】为单位的 int64 存储，不出现浮点。
"""
from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

import pandas
import pandas as pd

RAW_DIR = Path('data/raw')
OUT_DIR = Path("data")

ORDERS_CSV = "olist_orders_dataset.csv"
ITEMS_CSV = "olist_order_items_dataset.csv"
PAYMENTS_CSV = "olist_order_payments_dataset.csv"


def to_cents(series: pd.Series) -> pd.Series:
    """把"99.33"这种字符精确转成 9933 分，绕开 float"""
    return series.map(lambda v: int(Decimal(v) * 100)).astype("int64")


def yuan(cents: int) -> str:
    return str((Decimal(int(cents)) / 100).quantize(Decimal("0.01")))


def load_orders(raw: Path) -> pandas.DataFrame:
    """读订单表，解析时间列。"""
    orders = pd.read_csv(
        raw / ORDERS_CSV,
        dtype="str",
        usecols=[
            "order_id",
            "customer_id",
            "order_status",
            "order_purchase_timestamp",
            "order_approved_at",
        ],
    )
    # 下单时间：字符串转时间类型，格式非法的脏数据转NaT
    orders["order_date"] = pd.to_datetime(orders["order_purchase_timestamp"], errors="coerce")  # 下单提交订单时间
    approved = pd.to_datetime(orders["order_approved_at"], errors="coerce")  # 订单审核通过时间

    # 支付日：审批时间优先，为空回退下单时间
    orders["pay_date"] = approved.fillna(orders["order_date"])  # 支付日
    orders["approved_fallback"] = approved.isna() & orders["order_date"].notna()  # 触发回退

    return orders


def build_receivable(raw: Path, orders: pd.DataFrame) -> pd.DataFrame:
    """订单账：orders 左连接 items 聚合。"""
    items = pd.read_csv(
        raw / ITEMS_CSV,
        dtype="str",
        usecols=["order_id", "order_item_id", "price", "freight_value"],
    )
    # item表商品单价和运费：元转分
    items["price_cents"] = to_cents(items["price"])
    items["freight_cents"] = to_cents(items["freight_value"])

    # 按订单order_id聚合：同订单多条商品汇总
    agg = items.groupby("order_id", as_index=False).agg(
        items_price_cents=("price_cents", "sum"),  # 对 price_cents 列求和
        items_freight_cents=("freight_cents", "sum"),
        n_items=("order_item_id", "count"),  # 件数汇总
    )

    df = orders.merge(agg, on="order_id", how="left")
    df["has_items"] = df["n_items"].notna()
    total = df["items_price_cents"].fillna(0) + df["items_freight_cents"].fillna(0)
    df["receivable_cents"] = total.astype("Int64")
    df.loc[~df["has_items"], "receivable_cents"] = pd.NA  # 没有商品明细订单的receivable_cents列置空NA
    df["n_items"] = df["n_items"].astype("Int64")

    return df[
        [
            "order_id",
            "order_date",
            "order_status",
            "customer_id",
            "n_items",
            "has_items",
            "receivable_cents",
        ]
    ]


def build_received(raw: Path, orders: pd.DataFrame) -> pd.DataFrame:
    """支付账：payment 聚合后按 order_id 挂回订单（没有支付的也保留，标 gap）。"""
    pay = pd.read_csv(
        raw / PAYMENTS_CSV,
        dtype="str",
        usecols=["order_id", "payment_sequential", "payment_value"],
    )
    # 支付金额：元转分
    pay["value_cents"] = to_cents(pay["payment_value"])

    # 按订单聚合：同一订单多条支付流水汇总
    agg = pay.groupby("order_id", as_index=False).agg(
        received_cents=("value_cents", "sum"),  # 实收额
        n_payments=("payment_sequential", "count"),  # 该订单一共几笔支付
    )

    df = orders[["order_id", "pay_date"]].merge(agg, on="order_id", how="left")
    df["has_payment"] = df["n_payments"].notna()
    df["received_cents"] = df["received_cents"].astype("Int64")
    df["n_payments"] = df["n_payments"].astype("Int64")

    return df[["order_id", "pay_date", "n_payments", "has_payment", "received_cents"]]


def main() -> int:
    parser = argparse.ArgumentParser(description="构建订单账与支付账，落parquet")
    parser.add_argument("--raw", type=Path, default=RAW_DIR)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    args = parser.parse_args()

    if not args.raw.is_dir():
        print(f"[build] 数据目录不存在：{args.raw}")
        return 1

    # 依次加载订单、构建应收表、构建实收表
    orders = load_orders(args.raw)
    receivable = build_receivable(args.raw, orders)
    received = build_received(args.raw, orders)

    # 创建输出目录，父目录不存在自动创建，目录已存在不报错
    args.out.mkdir(parents=True, exist_ok=True)
    receivable.to_parquet(args.out / "orders.parquet", index=False)
    received.to_parquet(args.out / "payments.parquet", index=False)

    print(f"订单账 {args.out / 'orders.parquet'}：{len(receivable)} 行")
    print(f"  应收额合计 : {yuan(receivable['receivable_cents'].sum())}")
    print(f"  无 items 订单 : {int((~receivable['has_items']).sum())} 笔（标 gap）")
    print(f"  订单日解析失败 : {int(receivable['order_date'].isna().sum())} 笔")

    print(f"支付账 {args.out / 'payments.parquet'}：{len(received)} 行")
    print(f"  实收额合计 : {yuan(received['received_cents'].sum())}")
    print(f"  无支付订单 : {int((~received['has_payment']).sum())} 笔（标 gap）")
    print(f"  多笔支付订单 : {int((received['n_payments'] > 1).sum())} 笔")
    print(f"  支付日回退 : {int(orders['approved_fallback'].sum())} 笔")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
