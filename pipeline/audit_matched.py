"""假对平抽查：从 [已对平] 里分层抽样 20 条，出人工核对清单。

用法：
    python -m pipeline.audit_matched
    python -m pipeline.audit_matched --data data --out docs/false_match_audit.md

分层的作用：纯随机 20 条几乎无法抽到风险样本，风险样本总体很少；
当前抽查按风险特征分层，保证 20 条里一定包含 「作废单仍收款」「差 1 分贴容差」「付款延迟贴窗口上限」「多笔支付」四类可疑样本。
"""

import argparse
from decimal import Decimal
from pathlib import Path

import pandas as pd
import yaml

DATA_DIR = Path("data")
CONFIG_PATH = Path("configs/prematch.yaml")
OUT_PATH = Path("docs/false_match_audit.md")

SAMPLE_SIZE = 20
SEED = 42

# 每层的抽样配额；四层加起来 20 条
LAYER_QUOTAS = {
    "status_void": 5,  # 订单已作废/不可用，但仍有支付且金额匹配
    "cent_boundary": 5,  # 应收与实收差恰好 1 分（贴着容差边界）
    "delay_at_limit": 5,  # 付款延迟正好等于窗口上限
    "multi_payment": 5,  # 一单多笔支付（组合支付）
}


def yuan(cents: int) -> str:
    return str((Decimal(int(cents)) / 100).quantize(Decimal("0.01")))


def load_matched(data_dir: Path) -> pd.DataFrame:
    """读已对平的单，并算出延迟天数与金额差。"""
    path = data_dir / "matched.parquet"
    if not path.exists():
        raise SystemExit(f"[audit] 缺少 {path}，先跑 python -m pipeline.prematch")
    m = pd.read_parquet(path)
    m["delay_days"] = (m["pay_date"] - m["order_date"]).dt.days
    m["diff_cents"] = (m["received_cents"] - m["receivable_cents"]).astype("Int64")
    return m


def mark_risk(m: pd.DataFrame, window_days: int) -> pd.DataFrame:
    """打上四类风险标记（布尔列），供分层抽样用。"""
    m = m.copy()
    m["status_void"] = m["order_status"].isin(["canceled", "unavailable"])
    m["cent_boundary"] = m["diff_cents"].abs().eq(1).fillna(False)
    m["delay_at_limit"] = m["delay_days"].eq(window_days).fillna(False)
    m["multi_payment"] = m["n_payments"].gt(1).fillna(False)
    return m


def stratified_sample(m: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    """先按层配额抽，再用随机样本补齐到 SAMPLE_SIZE，返回（样本，每层统计）。"""
    picked: list[dict] = []  # 抽取的样本
    used: set[str] = set()  # 已抽走的 order_id 集合，避免同一个单被两个层重复抽中
    layer_stats: list[dict] = []  # 每层的统计

    for layer, quota in LAYER_QUOTAS.items():
        pool = m[m[layer] & ~m["order_id"].isin(used)]  # 去掉已被前面层抽走的
        take = pool.sample(n=min(quota, len(pool)), random_state=SEED)
        used |= set(take["order_id"])
        picked.extend(take.to_dict("records"))  # 按行组织拆分为字典
        layer_stats.append({"层": layer, "全量笔数": int(m[layer].sum()), "抽样条数": len(take)})

    # 不足 20 条时从剩余里随机补齐（seed 固定，每次都是同一批）
    shortfall = SAMPLE_SIZE - len(picked)
    if shortfall > 0:
        rest = m[~m["order_id"].isin(used)]
        fill = rest.sample(n=min(shortfall, len(rest)), random_state=SEED)
        picked.extend(fill.to_dict("records"))
        layer_stats.append({"层": "random_fill", "全量笔数": len(rest), "抽样条数": len(fill)})

    return pd.DataFrame(picked).reset_index(drop=True), layer_stats


def load_existing_conclusions(path: Path) -> dict[str, str]:
    """从已有报告里读出「order_id 前 12 位 -> 核对结论」，重跑时保留人工填写的内容。"""
    if not path.exists():
        return {}
    kept: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ") or "order_id" in line:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 10:
            continue
        oid = cells[1].strip("`").rstrip("…")
        conclusion = cells[-1]
        if oid and conclusion:
            kept[oid] = conclusion
    return kept


def risk_tags(row: pd.Series) -> str:
    """把布尔标记翻成一行可读标签，人工核对时一眼看到可疑点。"""
    tags = []
    if row["status_void"]:
        tags.append("作废单仍收款")
    if row["cent_boundary"]:
        tags.append("差1分")
    if row["delay_at_limit"]:
        tags.append("延迟贴上限")
    if row["multi_payment"]:
        tags.append("多笔支付")
    return "、".join(tags) if tags else "—"


def render(sample: pd.DataFrame, layer_stats: list[dict], total: int,
           conclusions: dict[str, str] | None = None) -> str:
    rows = []
    for i, row in sample.iterrows():
        rows.append(
            f"| {i + 1} | `{row['order_id'][:12]}…` | {row['order_status']} | "
            f"{yuan(row['receivable_cents'])} | {yuan(row['received_cents'])} | "
            f"{int(row['diff_cents'])} | {int(row['delay_days'])} | "
            f"{int(row['n_payments'])} | {risk_tags(row)} | "
            f"{(conclusions or {}).get(row['order_id'][:12], '')} |"
        )

    lines = [
        "# 假对平抽查清单（自动生成，人工填写「核对结论」列）",
        "",
        "- 生成命令：`python -m pipeline.audit_matched`",
        f"- 抽样总体：`data/matched.parquet` 共 {total} 笔已对平",
        f"- 抽样量：{len(sample)} 条（分层配额 + 随机补齐，seed={SEED}）",
        "",
        "## 1. 抽样设计",
        "",
        "| 层 | 该层全量笔数 | 抽样条数 |",
        "|---|---|---|",
        *[f"| {s['层']} | {s['全量笔数']} | {s['抽样条数']} |" for s in layer_stats],
        "",
        "## 2. 待核对明细",
        "",
        "| # | order_id | 订单状态 | 应收（元） | 实收（元） | 差（分） | 延迟（天） | 支付笔数 | 风险标记 | 核对结论 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "## 3. 判读规则",
        "",
        "- 逐条看：这一笔「金额一致 + 时间在窗内」是否真的等于业务上对平（不存在退款、作废、重复扣款、少记）。",
        "- 任一条判为「假对平」即触发 R2 告警：假对平率 = 假对平数 / 消除量，阈值 1%（当前消除量 "
        f"{total}，即 > {int(total * 0.01)} 笔）。",
        "- 20 条样本只能发现**系统性**问题，不能证明假对平率 < 1%：0 命中时 95% 置信上界约 3/20 = 15%，"
        "要证明 < 1% 需要样本量 ≥ 300。",
        "",
        "## 4. 填写方式",
        "",
        "把「核对结论」列填成 `真对平` / `假对平` / `存疑`，存疑为「证据不足以判断」；"
        "假对平与存疑都要在 `docs/NOTES.md` 记下可疑特征（状态、金额差、支付方式、时间差）。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="假对平抽查（R2）")
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args()

    # 窗口天数从 config 读，避免这里再抄一份 3 导致漂移
    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    window_days = int(cfg["time"]["order_to_pay_days"])

    m = mark_risk(load_matched(args.data), window_days)
    sample, layer_stats = stratified_sample(m)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    conclusions = load_existing_conclusions(args.out)
    args.out.write_text(render(sample, layer_stats, len(m), conclusions), encoding="utf-8")

    print(f"已对平 {len(m)} 笔｜抽样 {len(sample)} 条")
    for s in layer_stats:
        print(f"  {s['层']:<16} 全量 {s['全量笔数']:>6}  抽 {s['抽样条数']}")
    print(f"已写出 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
