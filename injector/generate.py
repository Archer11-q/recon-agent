"""注入生成器骨架：跨日切单 + 组合支付

用法：
    python -m injector.generate --seed 42
    python -m injector.generate --config injector/config.yaml --out data/injected

做什么：
    读基线三账（data/*parquet) + 已对平清单(data/matched.parquet)
    按 config 抽样并施加注入，写出一份 [被注入过的三账快照] 到 data/injected/，
    同时产出 manifest.jsonl（逐条清单）与 MANIFEST.sha256（清单哈希）。

选择 [已对平] 清单原因：
    注入的目的是制造一个可归因的差异。如果拿本来就对不平的单开刀，
    残差里分不清是原有差异还是注入的，回收率没法统计。

可复现：
    抽样用 random.Random(seed)，注入时间戳取 config 里的固定值，
    因此同一 seed 生成的 manifest 逐字节一致
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

import pandas as pd
import yaml

CONFIG_PATH = Path("injector/config.yaml")
GENERATOR_VERSION = "1.0"

# 两类注入的归因码，要和 docs/prematch_rules.md 的枚举对得上
TYPE_CROSS_DAY = "cross_day"
TYPE_COMBO_PAYMENT = "combo_payment"


def load_config(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"[injector] 找不到配置：{path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_tables(data_dir: Path) -> dict[str, pd.DataFrame]:
    names = ["orders", "payments", "gl_ledger", "batch_meta"]
    missing = [n for n in names if not (data_dir / f"{n}.parquet").exists()]
    if missing:
        raise SystemExit(f"[injector] 缺少 {missing}，先跑 python -m pipeline.build")
    return {n: pd.read_parquet(data_dir / f"{n}.parquet") for n in names}


def load_matched_ids(data_dir: Path) -> list[str]:
    """只从「已对平」里抽，保证注入后新增的残差能唯一归因到注入。"""
    path = data_dir / "matched.parquet"
    if not path.exists():
        raise SystemExit(f"[injector] 缺少 {path}，先跑 python -m pipeline.prematch")
    return pd.read_parquet(path)["order_id"].tolist()


def rebuild_batch_meta(gl: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """改了入账日就必须重算批次：batch_id 与批汇总都是从 entry_date 派生的。"""
    gl = gl.copy()
    gl["batch_id"] = gl["entry_date"].dt.strftime("GL-%Y%m%d")
    meta = gl.groupby("batch_id", as_index=False).agg(
        entry_date=("entry_date", "min"),
        n_entries=("order_id", "count"),
        total_amount_cents=("amount_cents", "sum"),
    )
    return gl, meta[["batch_id", "entry_date", "n_entries", "total_amount_cents"]]


def inject_cross_day(
        tables: dict[str, pd.DataFrame],
        order_ids: list[str],
        params: dict,
) -> list[dict]:
    """跨日切单：凭证入账日偏移 offset_days 天（默认 −1），其余不动。

    效果：支付日 → 入账日 不再等于账期，预匹配 R5（账期偏移）会把它拦进残差。
    """
    gl = tables["gl_ledger"]
    offset = int(params.get("offset_days", -1))
    mask = gl["order_id"].isin(order_ids)

    gl.loc[mask, "entry_date"] = gl.loc[mask, "entry_date"] + pd.Timedelta(days=offset)
    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)

    return [
        {
            "type": TYPE_CROSS_DAY,
            "order_id": oid,
            "params": {"offset_days": offset},
            "expected_reason": TYPE_CROSS_DAY,
            "expected_evidence": ["gl_ledger.entry_date", "payments.pay_date"],
        }
        for oid in order_ids
    ]


def inject_combo_payment(
        tables: dict[str, pd.DataFrame],
        order_ids: list[str],
        params: dict,
) -> list[dict]:
    """组合支付：把一笔收款拆成 2 笔不同支付方式，凭证只入账第一笔。

    效果：支付账多行（n_payments +1）且支付额不变，凭证金额少一截 → 预匹配 R3 触发。
    归因靠「n_payments 多行 + 多行之和 = 订单额」这条判定依据。

    注：当前 payments.parquet 是订单级聚合，拆行只体现在 n_payments 上，
    支付方式明细等 D32 的 get_payments 工具需要时再补 lines 表。
    """
    pay = tables["payments"]
    gl = tables["gl_ledger"]
    parts = int(params.get("parts", 2))
    types = params.get("payment_types", ["credit_card", "voucher"])

    lines = []
    for oid in order_ids:
        row = pay.loc[pay["order_id"] == oid]
        if row.empty:
            continue
        received = int(row["received_cents"].iloc[0])
        first = received // parts  # 第一笔（凭证只认这一笔）
        gap = received - first

        pay.loc[pay["order_id"] == oid, "n_payments"] = (
                pay.loc[pay["order_id"] == oid, "n_payments"].astype("Int64") + (parts - 1)
        )
        gl.loc[gl["order_id"] == oid, "amount_cents"] = pd.array([first], dtype="Int64")

        lines.append({
            "type": TYPE_COMBO_PAYMENT,
            "order_id": oid,
            "params": {
                "parts": parts,
                "payment_types": types,
                "first_cents": first,
                "unposted_cents": gap,
            },
            "expected_reason": TYPE_COMBO_PAYMENT,
            "expected_evidence": [
                "order_payments.payment_sequential",
                "order_payments.payment_value",
                "gl_ledger.amount_cents",
            ],
        })

    tables["payments"] = pay
    # 凭证金额变了，批次汇总也要跟着重算
    tables["gl_ledger"], tables["batch_meta"] = rebuild_batch_meta(gl)
    return lines


def build_manifest(rows: list[dict], seed: int, injected_at: str) -> str:
    """每行一条 JSON：diff_id / type / params / 期望原因与证据 / seed。"""
    out = []
    for i, row in enumerate(rows, start=1):
        out.append(
            json.dumps(
                {
                    "diff_id": f"{row['type']}-{i:04d}",
                    "order_id": row["order_id"],
                    "type": row["type"],
                    "subtype": None,  # 二级类标签
                    "is_compound": False,  # 复合注入
                    "params": row["params"],
                    "expected_reason": row["expected_reason"],
                    "expected_evidence": row["expected_evidence"],
                    "injected_at": injected_at,  # 注入时间
                    "generator_version": GENERATOR_VERSION,
                    "seed": seed,
                },
                ensure_ascii=False,
            )
        )
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="注入生成器")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--data", type=Path, default=None, help="基线目录，默认取 config.base_dir")
    parser.add_argument("--out", type=Path, default=None, help="输出目录，默认取 config.out_dir")
    parser.add_argument("--seed", type=int, default=None, help="覆盖 config 里的 seed")
    args = parser.parse_args()

    cfg = load_config(args.config)
    seed = int(args.seed if args.seed is not None else cfg["seed"])
    data_dir = args.data or Path(cfg["base_dir"])
    out_dir = args.out or Path(cfg["out_dir"])

    tables = load_tables(data_dir)
    candidates = load_matched_ids(data_dir)

    rng = random.Random(seed)
    picked: set[str] = set()
    manifest_rows: list[dict] = []

    for name, spec in cfg["classes"].items():
        if not spec.get("enabled", True):
            continue
        count = int(spec["count"])
        pool = [oid for oid in candidates if oid not in picked]  # 各类不重叠，保证单因
        take = rng.sample(pool, k=min(count, len(pool)))
        picked |= set(take)

        if name == TYPE_CROSS_DAY:
            manifest_rows += inject_cross_day(tables, take, spec.get("params", {}))
        elif name == TYPE_COMBO_PAYMENT:
            manifest_rows += inject_combo_payment(tables, take, spec.get("params", {}))
        else:
            print(f"[injector] 跳过未实现的类：{name}")

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_parquet(out_dir / f"{name}.parquet", index=False)

    # build_stats.json 一起带过去，prematch 的账期断言要用
    stats_src = data_dir / "build_stats.json"
    if stats_src.exists():
        (out_dir / "build_stats.json").write_text(stats_src.read_text(encoding="utf-8"), encoding="utf-8")

    manifest = build_manifest(manifest_rows, seed, cfg["injected_at"])
    (out_dir / "manifest.jsonl").write_text(manifest, encoding="utf-8")
    digest = hashlib.sha256(manifest.encode("utf-8")).hexdigest()
    (out_dir / "MANIFEST.sha256").write_text(digest + "\n", encoding="utf-8")

    print(f"注入 {len(manifest_rows)} 条 → {out_dir}/manifest.jsonl")
    for name in cfg["classes"]:
        n = sum(1 for r in manifest_rows if r["type"] == name)
        print(f"  {name:<14} {n}")
    print(f"manifest sha256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
