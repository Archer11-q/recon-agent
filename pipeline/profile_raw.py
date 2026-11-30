""" 原始 CSV 探查。产出 docs/data_profile.md

用法：
    python -m pipeline.profile_raw
    python -m pipeline.profile_raw --raw data/raw --out docs/data_profile.md
"""

from __future__ import annotations

import argparse
import platform
import sys
from pathlib import Path

import pandas as pd

RAW_DIR = Path("data/raw")
OUT_PATH = Path("docs/data_profile.md")

# 候选键
CANDIDATE_KEYS: dict[str, list[str]] = {
    "olist_orders_dataset.csv": ["order_id"],
    "olist_order_items_dataset.csv": ["order_id", "order_item_id"],
    "olist_order_payments_dataset.csv": ["order_id", "payment_sequential"],
    "olist_customers_dataset.csv": ["customer_id"],
    "olist_sellers_dataset.csv": ["seller_id"],
    "olist_products_dataset.csv": ["product_id"],
    "product_category_name_translation.csv": ["product_category_name"],
}


def profile_table(path: Path, key_cols: list[str] | None) -> dict:
    """ 读一张 CSV，返回行数/列数/字段清单/空值统计/候选键重复数。"""
    df = pd.read_csv(path)
    rows = len(df)
    nulls = df.isna().sum()
    dups = int(df.duplicated(subset=key_cols).sum()) if key_cols else None

    return {
        "name": path.name,
        "rows": rows,
        "ncols": len(df.columns),
        "key": key_cols,
        "dups": dups,  # 候选键下重复行数
        "columns": [  # 每一列的详情列表
            {
                "name": col,
                "dtype": str(df[col].dtype),
                "nonnull": int(rows - int(nulls[col])),
                "nulls": int(nulls[col])
            }
            for col in df.columns
        ]
    }


def render_markdown(profiles: list[dict], raw_dir: Path) -> str:
    """把探查结果渲染成markdown文本"""
    lines = [
        "# 原始数据探查（自动生成，勿手改）",
        "",
        "- 生成命令：`python -m pipeline.profile_raw`",
        f"- 环境：Python {platform.python_version()} / pandas {pd.__version__}",
        f"- 数据目录：`{raw_dir.as_posix()}/`",
        f"- 表数：{len(profiles)}",
        "",
        "## 汇总",
        "",
        "| 文件 | 行数 | 列数 | 候选键 | 候选键唯一 | 候选键重复行数 | 含空值列数 |",
        "|---|---|---|---|---|---|---|",
    ]
    for p in profiles:
        key = " + ".join(p["key"]) if p["key"] else "无"
        unique = "—" if p["dups"] is None else ("是" if p["dups"] == 0 else "否")
        dups = "—" if p["dups"] is None else str(p["dups"])
        null_cols = sum(1 for c in p["columns"] if c["nulls"] > 0)
        lines.append(
            f"| {p['name']} | {p['rows']} | {p['ncols']} | {key} | {unique} | {dups} | {null_cols} |"
        )

    lines += ["", "## 逐表字段", ""]
    for p in profiles:
        key = " + ".join(p["key"]) if p["key"] else "无"
        lines += [
            f"### {p['name']}",
            "",
            f"- 行数：{p['rows']} · 列数：{p['ncols']} · 候选键：{key}",
            "",
            "| 列名 | dtype | 非空数 | 空值数 | 空值率 |",
            "|---|---|---|---|---|",
        ]
        for c in p["columns"]:
            rate = f"{c['nulls'] / p['rows']:.2%}" if p["rows"] else "0.00%"
            lines.append(f"| {c['name']} | {c['dtype']} | {c['nonnull']} | {c['nulls']} | {rate} |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"

def main()->int:
    parser=argparse.ArgumentParser(description="探查 data/raw 下的原始 CSV，生成数据画像 markdown")
    parser.add_argument("--raw",type=Path,default=RAW_DIR,help="CSV 所在目录")
    parser.add_argument("--out",type=Path,default=OUT_PATH,help="生成的markdown路径")
    args=parser.parse_args()

    if not args.raw.is_dir():
        print(f"[profile_raw] 数据目录不存在：{args.raw}", file=sys.stderr)
        return 1

    csvs=sorted(args.raw.glob("*.csv"))
    if not csvs:
        print(f"[profile_raw] {args.raw} 下没有 csv 文件", file=sys.stderr)
        return 1

    profiles = []
    for path in csvs:
        if path.name not in CANDIDATE_KEYS:
            print(f"[profile_raw] {path.name}: 未登记候选键，跳过唯一性检查", flush=True)
            key_cols=None
        else:
            key_cols=CANDIDATE_KEYS[path.name]
            if key_cols is None:
                print(f"[profile_raw] {path.name}: 按设计无候选键", flush=True)

        print(f"[profile_raw] 读取 {path.name} ...", flush=True)
        profiles.append(profile_table(path, key_cols))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_markdown(profiles, args.raw), encoding="utf-8")
    print(f"[profile_raw] 已写出 {args.out}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())