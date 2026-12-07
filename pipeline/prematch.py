"""预匹配：订单账 <--> 支付账逐单对比，输出 [已对平 / 残差] 两分支。

用法：
    python -m pipeline.prematch
    python -m pipeline.prematch --data data --out data

读 configs/prematch.yaml 的参数，产出：
    data/matched.parquet      已对平
    data/residual.parquet     残差（带 reason）
    data/prematch_stats.json  统计（消除率、按 reason 计数、假对平抽查样本）

判定顺序按 docs/prematch_rules.md §2 冻结：P1 → P2 → R2(金额) → R4(时间)。
第一个不通过的项即归因，后面的规则不再检查——顺序变了统计口径就漂了。
凭证账的两条规则暂不实现，本文件只留位置，不参与判定。
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

CONFIG_PATH = Path("configs/prematch.yaml")
DATA_DIR = Path("data")

# 残差归因码，必须与 docs/prematch_rules.md §3 的枚举一致
REASON_NO_ITEMS = "gap_no_items"  # 订单无 items 明细
REASON_NO_PAYMENT = "gap_no_payment"  # 订单无支付记录
REASON_STATUS_VOID = "status_void"  # 订单已作废/不可用，但仍保留支付（D23 发现）
REASON_AMOUNT = "amount_mismatch"  # 应收 ≠ 实收
REASON_LEDGER_AMOUNT = "ledger_amount_mismatch"  # 应收 ≠ 实收
REASON_TIME = "time_out_of_window"  # 付款延迟超窗口
REASON_LEDGER_OFFSET = "ledger_offset_mismatch"  # 入账日 ≠ 支付日 + N

REASON_CODES = (
    REASON_NO_ITEMS,
    REASON_NO_PAYMENT,
    REASON_STATUS_VOID,
    REASON_AMOUNT,
    REASON_LEDGER_AMOUNT,
    REASON_TIME,
    REASON_LEDGER_OFFSET,
)


def load_config(path: Path) -> dict:
    """读 YAML 参数。所有阈值只从这里来，代码里不出现魔数。"""
    if not path.exists():
        raise SystemExit(f"[prematch] 找不到配置文件：{path}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def assert_period_consistent(data_dir: Path, offset_days: int) -> None:
    """config 的账期必须和 build 时的 period_days 一致。

    不一致时：全量单都会被判成账期不符——所以宁可启动就失败。
    """
    stats_path = data_dir / "build_stats.json"
    if not stats_path.exists():
        print(f"[prematch] 未找到 {stats_path}，跳过账期一致性断言")
        return

    built = json.loads(stats_path.read_text(encoding="utf-8"))["params"]["period_days"]
    if int(built) != int(offset_days):
        raise SystemExit(
            f"[prematch] 账期不一致：config.ledger_offset_days={offset_days}，"
            f"build.period_days={built}。改 config 或重跑 python -m pipeline.build"
        )


def load_tables(data_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None]:
    """读三张账。凭证账只取列，暂不参与判定。

    - 返回：加载的 3 张表 orders,payments,gl
    """

    # 先判断两张基础表是否存在
    for name in ("orders", "payments"):
        if not (data_dir / f"{name}.parquet").exists():
            raise SystemExit(f"[prematch] 缺少 {data_dir / f'{name}.parquet'}，先跑 python -m pipeline.build")

    orders = pd.read_parquet(data_dir / "orders.parquet")
    payments = pd.read_parquet(data_dir / "payments.parquet")

    gl_path = data_dir / "gl_ledger.parquet"
    gl = pd.read_parquet(gl_path) if gl_path.exists() else None
    return orders, payments, gl


def merge_ledgers(
        orders: pd.DataFrame,
        payments: pd.DataFrame,
        gl: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """三账按 order_id 对齐。用 outer join，缺任何一方都要能被看见、被归因。"""
    m = orders.merge(payments, on="order_id", how="outer")
    if gl is not None:
        m = m.merge(gl[["order_id", "entry_date", "amount_cents"]], on="order_id", how="left")

    # 布尔列在 outer join 后可能变 NA，统一成纯 bool，避免 NA 传染后续比较
    m["has_items"] = m["has_items"].fillna(False).astype(bool)
    m["has_payment"] = m["has_payment"].fillna(False).astype(bool)
    return m


def classify(m: pd.DataFrame, cfg: dict, *, check_ledger: bool | None = None) -> pd.DataFrame:
    """给每笔单打 reason：None 表示对平，否则是第一个不通过的规则。

    纯函数：只读入 DataFrame 和参数字典，不碰文件，方便单测。
    """
    tol_amount = int(cfg["amount"]["order_vs_payment_tolerance_cents"])
    tol_ledger = int(cfg["amount"]["ledger_vs_payment_tolerance_cents"])
    window_days = int(cfg["time"]["order_to_pay_days"])
    offset_days = int(cfg["time"]["ledger_offset_days"])
    if check_ledger is None:
        check_ledger = bool(cfg.get("checks", {}).get("ledger", True))

    reason = pd.Series(pd.NA, index=m.index, dtype="string")

    def mark(mask: pd.Series, code: str) -> None:
        """只标注还没归因的行，即：已有归因则不会覆盖。"""
        reason[mask.fillna(False) & reason.isna()] = code

    # P1 / P2 前置：缺一方账，谈不上对平
    if cfg["preconditions"]["require_items"]:
        mark(~m["has_items"], REASON_NO_ITEMS)
    if cfg["preconditions"]["require_payment"]:
        mark(~m["has_payment"], REASON_NO_PAYMENT)

    # P3 作废单：订单已取消/不可用但仍有收款，属「订单作废」差异（设计文档 §4.2 假设 6）
    # 这类单被消掉会让 D25 注入的作废单同样消失，所以前置就拦在残差集里（D23 假对平抽查发现）
    excluded_status = set(cfg["preconditions"].get("exclude_status", []))
    if excluded_status and "order_status" in m.columns:
        mark(m["order_status"].isin(excluded_status), REASON_STATUS_VOID)

    # R2 金额：应收 vs 实收，容差按分算，整数相减不会引入浮点误差
    amount_gap = (m["receivable_cents"] - m["received_cents"]).abs()
    mark(amount_gap.gt(tol_amount), REASON_AMOUNT)

    # R3 凭证金额：入账额 vs 实收；基准费率 0 时恒等，注入"分期手续费"后才会触发
    if check_ledger:
        ledger_gap = (m["amount_cents"] - m["received_cents"]).abs()
        mark(ledger_gap.gt(tol_ledger), REASON_LEDGER_AMOUNT)

    # R4 时间：订单日 -> 支付日，允许付款延迟
    pay_delay = (m["pay_date"] - m["order_date"]).dt.days
    mark(pay_delay.abs().gt(window_days), REASON_TIME)

    # R5 账期偏移：入账日 - 支付日 必须精确等于 offset；缺凭证行（NaT）同样算不符
    if check_ledger:
        entry_offset = (m["entry_date"] - m["pay_date"]).dt.days
        mark(entry_offset.isna() | entry_offset.ne(offset_days), REASON_LEDGER_OFFSET)  # 没有支付日 | 不等于

    out = m.copy()
    out["reason"] = reason
    return out


def build_stats(labeled: pd.DataFrame, cfg: dict) -> dict:
    """统计：消除率 + 按 reason 计数 + 固定的假对平抽查样本。"""
    total = len(labeled)  # 总表的总行数
    residual = labeled[labeled["reason"].notna()]  # 残差表
    matched = labeled[labeled["reason"].isna()]  # 对平表

    # 六个归因码全部列出（没出现的记 0），保证 JSON 结构稳定，报告好引用
    by_reason = {code: int((residual["reason"] == code).sum()) for code in REASON_CODES}

    # 假对平抽查：固定 seed，每次抽到同一批，人工核对可复现（人工暂未实现）
    sample_n = int(cfg.get("false_match_sample", 0))
    sample_ids = (
        matched["order_id"].sample(n=min(sample_n, len(matched)), random_state=42).tolist()
        if sample_n and len(matched)
        else []
    )

    return {
        "config": {
            "order_vs_payment_tolerance_cents": cfg["amount"]["order_vs_payment_tolerance_cents"],
            "ledger_vs_payment_tolerance_cents": cfg["amount"]["ledger_vs_payment_tolerance_cents"],
            "order_to_pay_days": cfg["time"]["order_to_pay_days"],
            "ledger_offset_days": cfg["time"]["ledger_offset_days"],
            "exclude_status": list(cfg["preconditions"].get("exclude_status", [])),
        },
        "total": total,
        "matched": len(matched),
        "residual": len(residual),
        "elimination_rate": round(len(matched) / total, 4) if total else 0.0,  # 对平数占比
        "by_reason": {k: int(v) for k, v in by_reason.items()},
        "false_match_sample_ids": sample_ids,  # 抽样 order_id 列表
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="预匹配：订单账 vs 支付账")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--out", type=Path, default=None, help="输出目录，默认取 config 里 residual 的目录")
    args = parser.parse_args()

    cfg = load_config(args.config)
    offset = int(cfg["time"]["ledger_offset_days"])
    assert_period_consistent(args.data, offset)

    out_dir = args.out or Path(cfg["outputs"]["residual"]).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    orders, payments, gl = load_tables(args.data)
    labeled = classify(merge_ledgers(orders, payments, gl), cfg)

    matched = labeled[labeled["reason"].isna()].drop(columns=["reason"])
    residual = labeled[labeled["reason"].notna()]

    matched.to_parquet(out_dir / "matched.parquet", index=False)
    residual.to_parquet(out_dir / "residual.parquet", index=False)

    stats = build_stats(labeled, cfg)
    stats["generated_at"] = datetime.now().isoformat(timespec="seconds")
    (out_dir / "prematch_stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"总数 {stats['total']}｜对平 {stats['matched']}｜残差 {stats['residual']}")
    print(f"消除率 {stats['elimination_rate']:.2%}")
    for code in REASON_CODES:
        print(f"  {code:<24} {stats['by_reason'][code]}")
    print(f"已写出 {out_dir}/matched.parquet、residual.parquet、prematch_stats.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
