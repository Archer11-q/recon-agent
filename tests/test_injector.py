"""注入生成器的参数化测试 + 校验器冒烟。

设计：
    - 不碰 118MB 真实数据，用 40 条手造的最小三账当基线，跑一次 generate
    - parametrize 逐个类断言：清单里有它、归因桶符合预期；
    - 再验一次同 seed 复现、哈希一致、verify 通过。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

# 每类注入 → 预匹配应该把它拦在哪个桶
CASES = [
    ("cross_day", "ledger_offset_mismatch"),
    ("combo_payment", "ledger_amount_mismatch"),
    ("installment_fee", "ledger_amount_mismatch"),
    ("refund_not_posted", "amount_mismatch"),
    ("duplicate_charge", "amount_mismatch"),
    ("order_void", "status_void"),
    ("precision_truncation", "ledger_amount_mismatch"),
    ("fx_rounding", "ledger_amount_mismatch"),
    ("partial_refund", "amount_mismatch"),
    # 复合单的桶取决于抽到哪些分量，四选一
    ("compound", "status_void|amount_mismatch|ledger_amount_mismatch|ledger_offset_mismatch"),
]

N = 40  # 基线订单数：6 类×2 + holdout 3 类×2 + 复合 2 = 20 ≤ 40
PER_CLASS = 2


def build_baseline(root: Path) -> None:
    """造一份最小三账：每单一条支付、金额带零头（保证精度截断类有差额）。"""
    root.mkdir(parents=True, exist_ok=True)
    orders, order_items, payments, payment_lines, gl = [], [], [], [], []

    for i in range(N):
        oid = f"o{i:03d}"
        received = 10_000 + i * 137  # 带角分，precision_truncation 才有差额
        entry = pd.Timestamp("2018-03-02 10:00:00") + pd.Timedelta(days=i)
        order_items.append({
            "order_id": oid, "order_item_id": 1,
            "price_cents": received, "freight_cents": 0
        })
        orders.append({
            "order_id": oid, "order_date": entry - pd.Timedelta(days=1),
            "order_status": "delivered", "customer_id": f"c{i}",
            "n_items": 1, "has_items": True, "receivable_cents": received,
        })
        payments.append({
            "order_id": oid, "pay_date": entry - pd.Timedelta(days=1),
            "n_payments": 1, "has_payment": True, "received_cents": received,
        })
        # 支付账是 payment_lines 的派生视图，基线必须同时给出行表
        payment_lines.append({
            "order_id": oid, "payment_sequential": 1, "payment_type": "credit_card",
            "payment_installments": 1, "value_cents": received,
            "pay_date": entry - pd.Timedelta(days=1),
        })
        gl.append({
            "order_id": oid, "entry_date": entry, "batch_id": f"GL-{entry:%Y%m%d}",
            "amount_cents": received, "fee_cents": 0,
        })

    pd.DataFrame(order_items).to_parquet(root / "order_items.parquet", index=False)
    pd.DataFrame(orders).to_parquet(root / "orders.parquet", index=False)
    pd.DataFrame(payments).to_parquet(root / "payments.parquet", index=False)
    pd.DataFrame(payment_lines).to_parquet(root / "payment_lines.parquet", index=False)
    gl_df = pd.DataFrame(gl)
    gl_df.to_parquet(root / "gl_ledger.parquet", index=False)

    # batch_meta 按 entry_date 聚合，和 build.py 的口径一致
    meta = gl_df.groupby("batch_id", as_index=False).agg(
        entry_date=("entry_date", "min"),
        n_entries=("order_id", "count"),
        total_amount_cents=("amount_cents", "sum"),
    )
    meta.to_parquet(root / "batch_meta.parquet", index=False)

    pd.DataFrame({"order_id": [f"o{i:03d}" for i in range(N)]}).to_parquet(
        root / "matched.parquet", index=False)
    (root / "build_stats.json").write_text(
        json.dumps({"params": {"period_days": 1}}), encoding="utf-8")


def write_config(path: Path, base_dir: Path, out_dir: Path) -> None:
    """每类只取 2 条：测试要的是「机制对不对」，不是样本量。"""
    cfg = {
        "version": 1,
        "seed": 7,
        "injected_at": "2026-12-25T00:00:00",
        "base_dir": str(base_dir),
        "out_dir": str(out_dir),
        "classes": {name: {"enabled": True, "count": PER_CLASS, "params": {}}
                    for name in ("cross_day", "combo_payment", "installment_fee",
                                 "refund_not_posted", "duplicate_charge", "order_void")},
        "holdout": {
            "precision_truncation": {"enabled": True, "count": PER_CLASS, "params": {}},
            "fx_rounding": {"enabled": True, "count": PER_CLASS, "params": {}},
            "partial_refund": {"enabled": True, "count": PER_CLASS, "params": {}},
        },
        "compound": {
            "double": {"count": 1, "params": {"components": 2}},
            "triple": {"count": 1, "params": {"components": 3}},
        },
    }
    path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")


@pytest.fixture(scope="module")
def generated(tmp_path_factory) -> dict:
    """跑一次 generate，返回清单、输出目录、配置与基线路径。"""
    tmp = tmp_path_factory.mktemp("injector")
    base, out = tmp / "baseline", tmp / "injected"
    build_baseline(base)
    cfg = tmp / "config.yaml"
    write_config(cfg, base, out)

    subprocess.run(
        [sys.executable, "-m", "injector.generate", "--config", str(cfg),
         "--data", str(base), "--out", str(out)],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True,
    )
    rows = [json.loads(line) for line in (out / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    return {"rows": rows, "out": out, "cfg": cfg, "base": base}


@pytest.mark.parametrize("kind,expected", CASES)
def test_each_class_injected(kind: str, expected: str, generated: dict) -> None:
    """每类都必须真的产出一条清单，且归因桶与预期一致。"""
    rows = [r for r in generated["rows"] if r["type"] == kind]
    assert rows, f"{kind} 没有产出清单"
    assert rows[0]["expected_prematch_reason"] in expected.split("|")


def test_reproducible_hash(tmp_path, generated: dict) -> None:
    """同 seed 再跑一次，清单必须逐字节一致。"""
    out2 = tmp_path / "again"
    subprocess.run(
        [sys.executable, "-m", "injector.generate", "--config", str(generated["cfg"]),
         "--data", str(generated["base"]), "--out", str(out2)],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True,
    )
    m1 = (generated["out"] / "manifest.jsonl").read_bytes()
    m2 = (out2 / "manifest.jsonl").read_bytes()
    assert hashlib.sha256(m1).hexdigest() == hashlib.sha256(m2).hexdigest()


def test_verify_passes(generated: dict) -> None:
    """verify 在小样本下也要全过（样本量区间按测试配置放宽）。"""
    result = subprocess.run(
        [sys.executable, "-m", "injector.verify", "--dir", str(generated["out"]),
         "--config", str(generated["cfg"]),
         "--main-range", str(PER_CLASS), str(PER_CLASS),
         "--holdout-range", str(PER_CLASS), str(PER_CLASS)],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
