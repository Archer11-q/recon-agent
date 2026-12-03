"""三账构造——订单账应收额、支付账实收额，落parquet。

用法：
    puthon -m pipeline.build
    python -m pipeline.build --raw data/raw --out data --period-days 1 --fee-rate 0

口径见data/PROVENANCE.md §3：
    订单账 应收额 = Σ(price) + Σ(freight)，按 order_id 聚合；无 items 的订单标 gap
    支付账 实收额 = Σ(payment_value)，按 order_id 聚合
    支付日 = order_approved_at，缺失回退order_purchase_timestamp
    凭证账 入账日 = 支付日 + period_days；入账额 = 实收 × (1 - fee_rate)，基准费率 0
    批次表 按入账日聚合，批次号 GL-YYYYMMDD
金额全程以【分】为单位的 int64 存储，不出现浮点。
"""
from __future__ import annotations

import argparse
import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pandas
import pandas as pd

RAW_DIR = Path('data/raw')
OUT_DIR = Path("data")

ORDERS_CSV = "olist_orders_dataset.csv"
ITEMS_CSV = "olist_order_items_dataset.csv"
PAYMENTS_CSV = "olist_order_payments_dataset.csv"

PERIOD_DAYS = 1
FEE_RATE_BASE = Decimal("0")


class DataQualityError(ValueError):
    """数据质量问题：文件缺失 / 空文件 / 缺必需列。"""


def read_table(path: Path, column: list[str]) -> pd.DataFrame:
    """读 CSV 并校验必需列，异常统一成可读的 DataQualityError。

    - 文件不存在        → DataQualityError
    - 空文件（无表头）   → DataQualityError
    - 缺必需列          → DataQualityError，消息里点名缺哪几列
    - 只有表头没有数据行 → 返回空 DataFrame（合法，交给上层标 gap）
    """
    # 文件不存在
    if not path.exists():
        raise DataQualityError(f"数据文件不存在：{path}")

    # 只拿表头，拿不到就是空文件
    try:
        header = pd.read_csv(path, nrows=0).columns.tolist()
    except pd.errors.EmptyDataError as e:
        raise DataQualityError(f"数据文件为空（无表头）：{path}") from e

    # 判断 csv 是否缺少必需列
    missing = [c for c in column if c not in header]
    if missing:
        raise DataQualityError(f"{path.name} 缺少必需列：{missing}")

    return pd.read_csv(path, dtype="str", usecols=column)


def to_cents(series: pd.Series) -> pd.Series:
    """把"99.33"这种字符精确转成 9933 分，绕开 float"""
    return series.map(lambda v: int(Decimal(v) * 100)).astype("int64")


def yuan(cents: int) -> str:
    return str((Decimal(int(cents)) / 100).quantize(Decimal("0.01")))


def load_orders(raw: Path) -> pandas.DataFrame:
    """读订单表，解析时间列。"""
    orders = read_table(
        raw / ORDERS_CSV,
        [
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
    items = read_table(
        raw / ITEMS_CSV,
        ["order_id", "order_item_id", "price", "freight_value"],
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
    pay = read_table(
        raw / PAYMENTS_CSV,
        ["order_id", "payment_sequential", "payment_value"],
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


def build_gl_ledger(
        received: pd.DataFrame, *,
        period_days: int = PERIOD_DAYS,
        fee_rate: Decimal = FEE_RATE_BASE,
) -> pd.DataFrame:
    """凭证账：有支付的订单，一单一凭证。"""
    df = received[received["has_payment"]].copy()  # 拷贝True副本

    df["entry_date"] = df["pay_date"] + pd.Timedelta(days=period_days)
    df["fee_cents"] = [
        int((Decimal(int(c)) * fee_rate).quantize(Decimal("1"),
                                                  rounding=ROUND_HALF_UP))
        for c in df["received_cents"]
    ]
    df["amount_cents"] = (df["received_cents"].astype("int64") - df["fee_cents"]).astype("Int64")
    df["batch_id"] = df["entry_date"].dt.strftime("GL-%Y%m%d")

    return df[["order_id", "entry_date", "batch_id", "amount_cents", "fee_cents"]]


def build_batch_meta(gl: pd.DataFrame) -> pd.DataFrame:
    """批次表：按入账日聚合。"""
    meta = gl.groupby("batch_id", as_index=False).agg(
        entry_date=("entry_date", "min"),
        n_entries=("order_id", "count"),
        total_amount_cents=("amount_cents", "sum"),
    )
    return meta[["batch_id", "entry_date", "n_entries", "total_amount_cents"]]


def build_stats(
        receivable: pd.DataFrame, received: pd.DataFrame,
        gl: pd.DataFrame, meta: pd.DataFrame, *,
        out: Path, period_days: int, fee_rate: Decimal,
) -> dict:
    """构建统计：各账行数 / 金额合计 / 时间范围 / gap笔数。"""

    def entry(df: pd.DataFrame, file_name: str, amount_col: str,
              date_col: str, gap_col: str | None = None) -> dict:
        return {
            "file": str(out / file_name),
            "rows": int(len(df)),
            "amount_cents": int(df[amount_col].sum()),
            "amount_yuan": yuan(df[amount_col].sum()),
            "date_min": f"{df[date_col].min():%Y-%m-%d}",
            "date_max": f"{df[date_col].max():%Y-%m-%d}",
            "gap_rows": int((~df[gap_col]).sum()) if gap_col else 0,
        }

    return {
        "params": {"period_days": period_days, "fee_rate": str(fee_rate)},
        "ledger": {
            "orders": entry(receivable, "orders.parquet", "receivable_cents",
                            "order_date", "has_items"),
            "payments": entry(received, "payments.parquet", "received_cents",
                              "pay_date", "has_payment"),
            "gl_ledger": entry(gl, "gl_ledger.parquet", "amount_cents", "entry_date"),
            "batch_meta": entry(meta, "batch_meta.parquet", "total_amount_cents", "entry_date"),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="构建订单账与支付账，落parquet")
    parser.add_argument("--raw", type=Path, default=RAW_DIR)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--period-days", type=int, default=PERIOD_DAYS, help="入账日 = 支付日 + N天")
    parser.add_argument("--fee-rate", type=str, default=str(FEE_RATE_BASE), help="基准手续费率，如 0 或 0.025")
    args = parser.parse_args()

    if not args.raw.is_dir():
        print(f"[build] 数据目录不存在：{args.raw}")
        return 1

    fee_rate = Decimal(args.fee_rate)
    if not Decimal("0") <= fee_rate < Decimal("1"):
        print(f"[build] fee-rate 必须在 [0, 1) 内，收到 {fee_rate}")
        return 1

    # 加载订单 → 构建订单应收账 → 构建支付实收账 → 生成凭证账 → 生成批次汇总
    orders = load_orders(args.raw)
    receivable = build_receivable(args.raw, orders)
    received = build_received(args.raw, orders)
    gl = build_gl_ledger(received, period_days=args.period_days, fee_rate=fee_rate)
    meta = build_batch_meta(gl)

    # 创建输出目录，父目录不存在自动创建，目录已存在不报错
    args.out.mkdir(parents=True, exist_ok=True)
    receivable.to_parquet(args.out / "orders.parquet", index=False)
    received.to_parquet(args.out / "payments.parquet", index=False)
    gl.to_parquet(args.out / "gl_ledger.parquet", index=False)
    meta.to_parquet(args.out / "batch_meta.parquet", index=False)

    # 构建统计：行数 / 金额统计 / 时间范围 / gap笔数
    stats = build_stats(receivable, received, gl, meta,
                        out=args.out, period_days=args.period_days, fee_rate=fee_rate)
    (args.out / "build_stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"订单账 {args.out / 'orders.parquet'}：{len(receivable)} 行")
    print(f"  应收额合计 : {yuan(receivable['receivable_cents'].sum())}")
    print(f"  无 items 订单 : {int((~receivable['has_items']).sum())} 笔（标 gap）")
    print(f"  订单日解析失败 : {int(receivable['order_date'].isna().sum())} 笔")

    print(f"支付账 {args.out / 'payments.parquet'}：{len(received)} 行")
    print(f"  实收额合计 : {yuan(received['received_cents'].sum())}")
    print(f"  无支付订单 : {int((~received['has_payment']).sum())} 笔（标 gap）")
    print(f"  多笔支付订单 : {int((received['n_payments'] > 1).sum())} 笔")
    print(f"  支付日回退 : {int(orders['approved_fallback'].sum())} 笔")

    print(f"凭证账 {args.out / 'gl_ledger.parquet'}：{len(gl)} 行（period_days={args.period_days}, fee_rate={fee_rate}）")
    print(f"  入账额合计 : {yuan(gl['amount_cents'].sum())}")
    print(f"  手续费合计 : {yuan(gl['fee_cents'].sum())}")
    print(f"  入账日范围 : {gl['entry_date'].min():%Y-%m-%d} ~ {gl['entry_date'].max():%Y-%m-%d}")
    print(f"  入账日缺失 : {int(gl['entry_date'].isna().sum())} 笔")

    print(f"批次表 {args.out / 'batch_meta.parquet'}：{len(meta)} 个批次")
    print(f"  单批最大笔数 : {int(meta['n_entries'].max())}")
    print(f"  批次合计校验 : {yuan(meta['total_amount_cents'].sum())}（应等于凭证账入账额合计）")

    print(f"构建统计 {args.out / 'build_stats.json'}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
