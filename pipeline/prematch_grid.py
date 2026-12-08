"""消除率网格调优 —— 时间窗 × 金额容差，收益与盲区必须同时看。

用法：
    python -m pipeline.prematch_grid
    python -m pipeline.prematch_grid --data data --out docs/prematch_grid.md

为什么不能只看消除率：每多消掉一笔，要么靠“金额容差”把差额抹平，要么靠“付款延迟窗口”把时间差吞掉。
前者直接制造假对平（真差额被当舍入），后者把长尾延迟纳入对平。所以每个格子里面同时报三样：
    消除率               —— 越高越好
    靠容差对平数          —— gap > 0 的对平单（金额不是严格相等）
    延迟超 3 天的对平数    —— 超出文档给定窗口的那部分
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import pandas as pd

from pipeline.prematch import classify, load_config, load_tables, merge_ledgers

DATA_DIR = Path("data")
OUT_PATH = Path("docs/prematch_grid.md")
CONFIG_PATH = Path("configs/prematch.yaml")

WINDOWS = [0, 1, 2, 3, 5, 7]  # 付款延迟窗口（天），R1 授权最多放宽到 5
TOLS = [0, 1, 2]  # 金额容差（分）

DOC_WINDOW = 3  # 设计文档给定的窗口基准


def run_grid(m: pd.DataFrame, cfg: dict) -> list[dict]:
    """遍历参数组合，每个组合只跑一次 classify（纯函数，不改文件）。"""
    rows = []
    for window in WINDOWS:
        for tol in TOLS:
            c = copy.deepcopy(cfg)
            c["time"]["order_to_pay_days"] = window
            c["amount"]["order_vs_payment_tolerance_cents"] = tol

            labeled = classify(m, c)
            matched = labeled[labeled["reason"].isna()]

            delay = (matched["pay_date"] - matched["order_date"]).dt.days
            gap = (matched["received_cents"] - matched["receivable_cents"]).abs()

            rows.append({
                "window": window,
                "tol": tol,
                "matched": int(len(matched)),
                "residual": int(len(labeled) - len(matched)),
                "rate": len(matched) / len(labeled),
                "gap_positive": int(gap.gt(0).fillna(False).sum()),  # 金额不是严格相等的对平单
                "gap_at_tol": int(gap.eq(tol).fillna(False).sum()) if tol > 0 else 0,
                "delay_over_doc": int(delay.gt(DOC_WINDOW).fillna(False).sum()),
                "void_matched": int(matched["order_status"].isin(["canceled", "unavailable"]).sum()),
            })
    return rows


def render(rows: list[dict], cfg: dict) -> str:
    """三张矩阵表 + 选点结论。"""

    def table(key: str, fmt: str) -> list[str]:
        out = []
        for w in WINDOWS:
            cells = []
            for t in TOLS:
                r = next(r for r in rows if r["window"] == w and r["tol"] == t)
                cells.append(fmt.format(r[key]))
            out.append("| " + " | ".join([str(w), *cells]) + " |")
        return out

    base_w = int(cfg["time"]["order_to_pay_days"])
    base_t = int(cfg["amount"]["order_vs_payment_tolerance_cents"])
    base = next(r for r in rows if r["window"] == base_w and r["tol"] == base_t)
    wide = next(r for r in rows if r["window"] == 5 and r["tol"] == base_t)  # R1 放宽档

    delta_rate = wide["rate"] - base["rate"]
    delta_residual = base["residual"] - wide["residual"]

    lines = [
        "# 预匹配参数网格（D25，自动生成）",
        "",
        "- 生成命令：`python -m pipeline.prematch_grid`",
        f"- 参数范围：时间窗 {WINDOWS} 天 × 金额容差 {TOLS} 分（作废单已由 P3 拦在残差里）",
        f"- 当前 config：时间窗 **{base_w} 天** / 容差 **{base_t} 分**，"
        f"消除率 **{base['rate']:.2%}**，残差 {base['residual']}",
        "",
        "## 1. 消除率",
        "",
        "| 时间窗 \\ 容差 | " + " | ".join(f"{t} 分" for t in TOLS) + " |",
        "|---|---|---|",
        *table("rate", "{:.2%}"),
        "",
        "## 2. 靠容差对平的单（`|应收 − 实收| > 0`，金额不是严格相等）",
        "",
        "| 时间窗 \\ 容差 | " + " | ".join(f"{t} 分" for t in TOLS) + " |",
        "|---|---|---|",
        *table("gap_positive", "{}"),
        "",
        "## 3. 付款延迟超过 3 天的对平单（超出文档窗口的那部分）",
        "",
        "| 时间窗 \\ 容差 | " + " | ".join(f"{t} 分" for t in TOLS) + " |",
        "|---|---|---|",
        *table("delay_over_doc", "{}"),
        "",
        "## 4. 选点结论",
        "",
        f"- 当前点（{base_w} 天 / {base_t} 分）：消除率 {base['rate']:.2%}，残差 {base['residual']}，"
        f"靠容差对平 {base['gap_positive']} 笔，延迟超 3 天对平 {base['delay_over_doc']} 笔。",
        f"- R1 放宽档（5 天 / {base_t} 分）：消除率 {wide['rate']:.2%}，残差 {wide['residual']}。",
        f"- 放宽的边际收益：消除率 +{delta_rate * 100:.2f}pp，残差少 {delta_residual} 笔；"
        f"代价是新增 {wide['delay_over_doc'] - base['delay_over_doc']} 笔「延迟 4–5 天」的单进入对平。",
        f"- **R1 是否触发：{'否' if base['rate'] >= 0.85 else '是'}**。"
        f"当前点已 {base['rate']:.2%}，高于 85% 判据与 90% 目标；"
        "放宽到 ±5 天只换来一点几个百分点，却把长尾延迟的单全部纳入对平，"
        "按「宁可消除率低也不制造盲区」的原则，**维持 3 天 / 1 分**。",
        "",
        "## 5. 口径提醒",
        "",
        "- 「靠容差对平」是假对平的直接候选：差额被容差抹平，业务上可能就是一笔真差异。",
        "- 「延迟超 3 天」不是假对平本身，但它把「付款拖了很久」的单纳入了对平，"
        "其中可能混着退款后重付、补单等真差异。",
        "- 作废单已由 P3 前置条件拦在残差里，各格 `void_matched` 恒为 0；若不为 0 说明 P3 被关了。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="预匹配参数网格")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--json-out", type=Path, default=DATA_DIR / "prematch_grid.json")
    args = parser.parse_args()

    cfg = load_config(args.config)
    orders, payments, gl = load_tables(args.data)
    m = merge_ledgers(orders, payments, gl)

    rows = run_grid(m, cfg)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(rows, cfg), encoding="utf-8")
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for r in rows:
        print(f"window={r['window']} tol={r['tol']}  消除率 {r['rate']:.2%}  "
              f"残差 {r['residual']:>5}  靠容差 {r['gap_positive']:>5}  "
              f"延迟>3天 {r['delay_over_doc']:>5}  作废混入 {r['void_matched']}")
    print(f"\n已写出 {args.out}、{args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
