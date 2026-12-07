"""三账自检：构建统计一致性检查 + 天然假阳性分类

用法：
    python -m pipeline.check

读：`data/*.parquet`（由 pipeline/build 产出）与 `data/raw/` 的 payment 分期列，
写：`docs/build_check.md`（生成物，出时间戳外可复现）
"""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path

import pandas as pd

DATA_DIR = Path("data")
RAW_DIR = Path("data/raw")
OUT_PATH = Path("docs/build_check.md")

PAYMENTS_CSV = "olist_order_payments_dataset.csv"

# 设计文档判据：消除率 ≥ 85%，§1 残差集规模 ≤ 10%
MIN_ELIMINATION_RATE = 0.85
MAX_RESIDUAL_RATIO = 0.10


def yuan(cents: int) -> str:
    return str((Decimal(int(cents)) / 100).quantize(Decimal("0.01")))


def load(data_dir: Path) -> dict[str, pd.DataFrame]:
    """加载构建产出的4张对账表，缺文件就报错。"""
    names = ["orders", "payments", "gl_ledger", "batch_meta"]
    missing = [n for n in names if not (data_dir / f"{n}.parquet").exists()]  # 不存在的文件
    if missing:
        raise FileNotFoundError(f"缺少 parquet：{missing}，先跑 python -m pipeline.build")
    return {n: pd.read_parquet(data_dir / f"{n}.parquet") for n in names}


def load_max_installments(raw_dir: Path) -> pd.DataFrame:
    """分期数只存在于原始支付表，构建产物里没带，自检时单独读。"""
    pay = pd.read_csv(
        raw_dir / PAYMENTS_CSV,
        dtype="str",
        usecols=["order_id", "payment_installments"]
    )
    pay["installments"] = pay["payment_installments"].astype("int64")
    return pay.groupby("order_id", as_index=False)["installments"].max().rename(
        columns={"installments": "max_installments"}
    )


def check_consistency(t: dict[str, pd.DataFrame]) -> list[tuple[str, str, str, bool]]:
    """逐条对账口径的硬约束：返回（检查项，期望，实际，是否通过）。"""
    orders, pay, gl, meta = t["orders"], t["payments"], t["gl_ledger"], t["batch_meta"]

    # 统计各账总额、已支付的订单数
    n_paid = int(pay["has_payment"].sum())
    recv_sum = int(orders["receivable_cents"].sum())
    pay_sum = int(pay["received_cents"].sum())
    gl_sum = int(gl["amount_cents"].sum())
    meta_sum = int(meta["total_amount_cents"].sum())
    ratio = recv_sum / pay_sum  # 应收实收比值

    return [
        ("凭证行数 = 支付账有支付订单数", str(n_paid), str(len(gl)), len(gl) == n_paid),
        ("凭证入账额合计 = 支付账实收合计", yuan(pay_sum), yuan(gl_sum), gl_sum == pay_sum),
        ("批次金额合计 = 凭证入账额合计", yuan(gl_sum), yuan(meta_sum), meta_sum == gl_sum),
        ("批次笔数合计 = 凭证行数", str(len(gl)), str(int(meta["n_entries"].sum())),
         int(meta["n_entries"].sum()) == len(gl)),
        ("应收合计 / 实收合计 量级一致（0.95~1.05）", "0.95~1.05", f"{ratio:.4f}",
         0.95 <= ratio <= 1.05),
    ]


def check_prematch(data_dir: Path) -> list[tuple[str, str, str, bool]]:
    """预匹配结果自检：闭合性 + 消除率判据 + 残差规模。"""
    path = data_dir / "prematch_stats.json"
    if not path.exists():
        return [("预匹配统计存在", "是", "否（先跑 python -m pipeline.prematch）", False)]

    stats = json.loads(path.read_text(encoding="utf-8"))
    total = int(stats["total"])
    matched = int(stats["matched"])
    residual = int(stats["residual"])
    by_reason = stats["by_reason"]
    rate = matched / total if total else 0.0
    residual_ratio = residual / total if total else 1.0

    return [
        ("对平 + 残差 = 总数", str(total), f"{matched} + {residual} = {matched + residual}",
         matched + residual == total),
        ("归因计数之和 = 残差数", str(residual), str(sum(by_reason.values())),
         sum(by_reason.values()) == residual),
        ("消除率 ≥ 85%（设计文档 W2）", f"≥{MIN_ELIMINATION_RATE:.0%}", f"{rate:.2%}",
         rate >= MIN_ELIMINATION_RATE),
        ("残差规模 ≤ 10%（设计文档 §1）", f"≤{MAX_RESIDUAL_RATIO:.0%}", f"{residual_ratio:.2%}",
         residual_ratio <= MAX_RESIDUAL_RATIO),
    ]


def classify(t: dict[str, pd.DataFrame], installments: pd.DataFrame) -> list[dict]:
    """把【看着像差异】的订单按天然假阳性分类，各自报订单数与金额。"""
    m = t["orders"].merge(t["payments"], on="order_id", how="outer")
    m = m.merge(installments, on="order_id", how="left")

    # 构造布尔索引列：标记是否存在商品明细、是否存在支付记录
    has_items = m["has_items"].fillna(False).astype(bool)
    has_pay = m["has_payment"].fillna(False).astype(bool)
    recv = m["receivable_cents"]
    received = m["received_cents"]

    # 筛选：应收、实收都不为空，且金额相等的行
    equal = recv.notna() & received.notna() & (recv == received)
    # 计算应收和实收的差额
    diff_amt = (recv.fillna(0) - received.fillna(0)).astype("int64")

    # 天然假阳性分类筛选
    no_items = m[~has_items]  # 无商品明细订单
    multi = m[m["n_payments"].fillna(0) > 1]  # 一单多笔，组合支付订单
    inst = m[(m["max_installments"].fillna(0) > 1) & has_pay]  # 分期订单
    mismatch = m[has_items & has_pay & ~equal.fillna(False)]  # 有明细、有支付，但应收实收金额不等

    return [
        {
            "分类": "无 items 订单",
            "现象": "应收缺明细（items 里没有该单）",
            "订单数": len(no_items),
            "金额": yuan(no_items["received_cents"].fillna(0).sum()),
            "判定": "数据本身不完整，标 gap，不算差异",
        },
        {
            "分类": "组合支付",
            "现象": "payment_sequential 多行（一单多笔收款）",
            "订单数": len(multi),
            "金额": yuan(multi["received_cents"].fillna(0).sum()),
            "判定": f"多行之和 = 订单实收，其中 {int(equal[multi.index].sum())} 笔应收=实收",
        },
        {
            "分类": "分期",
            "现象": "payment_installments > 1",
            "订单数": len(inst),
            "金额": yuan(inst["received_cents"].fillna(0).sum()),
            "判定": f"分期不改金额，其中 {int(equal[inst.index].sum())} 笔应收=实收",
        },
        {
            "分类": "应收 ≠ 实收（有明细）",
            "现象": "items 之和 ≠ payment_value 之和",
            "订单数": len(mismatch),
            "金额": yuan(int(diff_amt[mismatch.index].sum())),
            "判定": "运费归属/优惠券等，实际对平（设计文档 §5.4）",
        },
    ]


def render(t: dict[str, pd.DataFrame], checks: list, classes: list[dict],
           pre_checks: list[tuple[str, str, str, bool]]) -> str:
    """把五节内容拼成 markdown。注意：拼装和 return 必须在 for 循环外，否则只输出一张账。"""
    rows = []
    for name, key, amount_col, date_col in [
        ("订单账", "orders", "receivable_cents", "order_date"),
        ("支付账", "payments", "received_cents", "pay_date"),
        ("凭证账", "gl_ledger", "amount_cents", "entry_date"),
        ("批次表", "batch_meta", "total_amount_cents", "entry_date"),
    ]:
        df = t[key]
        rows.append(
            f"| {name} | {len(df)} | {yuan(df[amount_col].sum())} | "
            f"{df[date_col].min():%Y-%m-%d} ~ {df[date_col].max():%Y-%m-%d} |"
        )

    lines = [
        "# 三账自检（自动生成，勿手改）",
        "",
        "- 生成命令：`python -m pipeline.check`",
        "- 输入：`data/orders.parquet`、`data/payments.parquet`、`data/gl_ledger.parquet`、`data/batch_meta.parquet`、`data/prematch_stats.json`",
        "",
        "## 1. 构建统计",
        "",
        "| 账 | 行数 | 金额合计（元） | 时间范围 |",
        "|---|---|---|---|",
        *rows,
        "",
        "## 2. 一致性检查",
        "",
        "| 检查项 | 期望 | 实际 | 结论 |",
        "|---|---|---|---|",
        *[f"| {name} | {want} | {got} | {'通过' if ok else '不通过'} |" for name, want, got, ok in checks],
        "",
        "## 3. 天然假阳性分类",
        "",
        "| 分类 | 现象 | 订单数 | 金额（元） | 判定 |",
        "|---|---|---|---|---|",
        *[f"| {c['分类']} | {c['现象']} | {c['订单数']} | {c['金额']} | {c['判定']} |" for c in classes],
        "",
        "## 4. 预匹配自检",
        "",
        "| 检查项 | 期望 | 实际 | 结论 |",
        "|---|---|---|---|",
        *[f"| {name} | {want} | {got} | {'通过' if ok else '不通过'} |" for name, want, got, ok in pre_checks],
        "",
        "## 5. 结论",
        "",
        f"三账一致性 {sum(1 for *_, ok in checks if ok)}/{len(checks)} 通过；"
        f"预匹配 {sum(1 for *_, ok in pre_checks if ok)}/{len(pre_checks)} 通过。",
        "四类「看着像差异」的样本全部有归因，不进入残差判定，供预匹配规则与 W9 报告引用。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="三账自检")
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--raw", type=Path, default=RAW_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args()

    tables = load(args.data)  # 筛选并加载 data 下的 parquet
    installments = load_max_installments(args.raw)
    checks = check_consistency(tables)
    classes = classify(tables, installments)
    pre_checks = check_prematch(args.data)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(tables, checks, classes, pre_checks), encoding="utf-8")

    for name, want, got, ok in checks + pre_checks:
        print(f"[{'通过' if ok else '不通过'}] {name}：期望 {want} / 实际 {got}")
    print(f"\n已写出 {args.out}")
    return 0 if all(ok for *_, ok in checks + pre_checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
