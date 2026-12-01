""" payment 全量 【Decimal 精确求和】 vs 【Float 求和】

用法：
    python -m pipeline.amount_precision
    python -m pipeline.amount_precision --csv data/raw/olist_order_payments_dataset.csv
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

import pandas as pd

CSV_PATH = Path("data/raw/olist_order_payments_dataset.csv")
COL = "payment_value"


def load_amount(path: Path) -> list[str]:
    """按字符串读入，不让pandas先转float64，避免精度丢失"""
    df = pd.read_csv(path, usecols=[COL], dtype={COL: "str"})
    return df[COL].tolist()


def sum_decimal(values: list[str]) -> Decimal:
    """逐笔 Decimal 累加，全程无浮点中间态。"""
    total = Decimal("0.00")
    for v in values:
        total += Decimal(v)
    return total


def sum_float_naive(values: list[str]) -> float:
    """逐笔转 float 再累加。"""
    total = 0.0
    for v in values:
        total += float(v)
    return total


def sum_float_pandas(values: list[str]) -> float:
    """转成 float64 后交给 pandas 求和，模拟 【dataframe.sum()】"""
    return float(pd.Series([float(v) for v in values], dtype="float64").sum())


def main() -> int:
    parser = argparse.ArgumentParser(description="payment 全量 Decimal vs float 求和差异")
    parser.add_argument("--csv", type=Path, default=CSV_PATH)
    args = parser.parse_args()

    values = load_amount(args.csv)
    dec = sum_decimal(values)
    flt_naive = sum_float_naive(values)
    flt_pandas = sum_float_pandas(values)

    diff_naive = Decimal(repr(flt_naive)) - dec
    diff_pandas = Decimal(repr(flt_pandas)) - dec

    print(f"文件            : {args.csv}")
    print(f"行数            : {len(values)}")
    print(f"Decimal 求和    : {dec}")
    print(f"float 求和(naive): {flt_naive!r}")
    print(f"float 求和(pandas): {flt_pandas!r}")
    print(f"差值 naive  - Decimal : {diff_naive}")
    print(f"差值 pandas - Decimal : {diff_pandas}")
    print(f"相对误差 naive         : {abs(diff_naive) / dec:.3e}")
    print(f"相对误差 pandas        : {abs(diff_pandas) / dec:.3e}")

    return 0

if __name__ == "__main__":
    raise SystemExit(main())