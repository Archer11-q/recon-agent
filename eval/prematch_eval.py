"""预匹配盲区评测器（设计文档 §7.2 + 附录 B）。

量化 L1 预匹配的三个核心指标（全部分母可追溯 + 95% Wilson 区间）：
  1. 消除率（elimination_rate）   ：被判对平单数 / 原始单总数
  2. 漏匹配率（miss_match_rate）  ：应匹配却被误拦进残差的样本数 / 注入的"应匹配"样本数
  3. 假对平率（false_match_rate） ：被判对平但实际有差异的单数 / 被判对平的单数
     - 同步报告「越界 1 单位探针」被误判对平数，双重暴露盲区。

用法：
    python -m eval.prematch_eval --out data/d49_prematch_eval.json
"""


from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Callable

import pandas as pd

from eval.audit import format_wilson_ci, wilson_ci
from pipeline.prematch import CONFIG_PATH, classify, load_config


def build_should_match_probes(
    matched_df: pd.DataFrame,
    cfg: dict,
    *,
    n: int = 200,
    seed: int = 42,
) -> pd.DataFrame:
    """构造「本应被预匹配判为对平」的边界合法样本（全部落在 config 合法阈值内）。"""
    tol_amount = int(cfg["amount"]["order_vs_payment_tolerance_cents"])
    window_days = int(cfg["time"]["order_to_pay_days"])
    offset_days = int(cfg["time"]["ledger_offset_days"])

    sample_n = min(n, len(matched_df))
    probes = matched_df.sample(n=sample_n, random_state=seed).copy().reset_index(drop=True)
    probes["probe_type"] = "exact_clean"

    # 三等分：精确一致 / 付款延迟贴窗口上限（±3 天）/ 金额差贴容差上限（±1 分）
    for idx in range(sample_n):
        bucket = idx % 3
        order_dt = probes.at[idx, "order_date"]
        receivable = int(probes.at[idx, "receivable_cents"])
        if bucket == 0:
            pay_dt = order_dt
            received = receivable
            probes.at[idx, "probe_type"] = "exact_clean"
        elif bucket == 1:
            pay_dt = order_dt + pd.Timedelta(days=window_days)
            received = receivable
            probes.at[idx, "probe_type"] = "within_window_boundary"
        else:
            pay_dt = order_dt
            received = receivable + tol_amount
            probes.at[idx, "probe_type"] = "within_tol_boundary"

        probes.at[idx, "pay_date"] = pay_dt
        probes.at[idx, "entry_date"] = pay_dt + pd.Timedelta(days=offset_days)
        probes.at[idx, "received_cents"] = received
        probes.at[idx, "amount_cents"] = received

    return probes


def build_should_reject_probes(
    matched_df: pd.DataFrame,
    cfg: dict,
    *,
    n: int = 200,
    seed: int = 42,
) -> pd.DataFrame:
    """构造「刚好越界 1 单位、本应被拦进残差」的探针样本，检测假对平盲区。"""
    tol_amount = int(cfg["amount"]["order_vs_payment_tolerance_cents"])
    window_days = int(cfg["time"]["order_to_pay_days"])
    offset_days = int(cfg["time"]["ledger_offset_days"])
    excluded = list(cfg["preconditions"].get("exclude_status", ["canceled"]))
    void_status = excluded[0] if excluded else "canceled"

    sample_n = min(n, len(matched_df))
    probes = matched_df.sample(n=sample_n, random_state=seed + 1).copy().reset_index(drop=True)
    probes["probe_type"] = ""

    for idx in range(sample_n):
        bucket = idx % 4
        order_dt = probes.at[idx, "order_date"]
        pay_dt = probes.at[idx, "pay_date"]
        receivable = int(probes.at[idx, "receivable_cents"])
        if bucket == 0:
            # 延迟 = window + 1 天
            new_pay = order_dt + pd.Timedelta(days=window_days + 1)
            probes.at[idx, "pay_date"] = new_pay
            probes.at[idx, "entry_date"] = new_pay + pd.Timedelta(days=offset_days)
            probes.at[idx, "probe_type"] = "over_window"
        elif bucket == 1:
            # 应收与实收差 = tol + 1 分
            new_recv = receivable + tol_amount + 1
            probes.at[idx, "received_cents"] = new_recv
            probes.at[idx, "amount_cents"] = new_recv
            probes.at[idx, "probe_type"] = "over_amount_tol"
        elif bucket == 2:
            # 账期偏移 = offset + 1 天
            probes.at[idx, "entry_date"] = pay_dt + pd.Timedelta(days=offset_days + 1)
            probes.at[idx, "probe_type"] = "over_ledger_offset"
        else:
            # 作废状态但仍保留收款
            probes.at[idx, "order_status"] = void_status
            probes.at[idx, "probe_type"] = "status_void"

    return probes


def _ratio_block(num: int, den: int) -> dict:
    """统一产出「分子 / 分母 / 点估计 / 95% Wilson 区间」结构，保证所有数字可追溯。"""
    ci = wilson_ci(num, den)
    return {
        "numerator": int(num),
        "denominator": int(den),
        "rate": round(num / den, 6) if den else 0.0,
        "wilson_95": list(ci) if ci is not None else None,
        "wilson_95_str": format_wilson_ci(num, den),
    }


def evaluate_prematch(
    *,
    baseline_dir: Path = Path("data"),
    injected_dir: Path = Path("data/injected"),
    config_path: Path = CONFIG_PATH,
    probe_n: int = 200,
    seed: int = 42,
    classifier: Callable[[pd.DataFrame, dict], pd.DataFrame] = classify,
) -> dict:
    """执行 L1 预匹配盲区评测，产出消除率、漏匹配率、假对平率三大指标。"""
    cfg = load_config(config_path)

    # 1. L1 消除率（基线 + 注入两套，分母 = 原始单总数）
    base_pm = json.loads((baseline_dir / "prematch_stats.json").read_text(encoding="utf-8"))
    inj_pm = json.loads((injected_dir / "prematch_stats.json").read_text(encoding="utf-8"))

    # 2. 漏匹配率（注入"应匹配"边界样本 → 被误拦进残差计漏匹配）
    base_matched = pd.read_parquet(baseline_dir / "matched.parquet")
    should_match = build_should_match_probes(base_matched, cfg, n=probe_n, seed=seed)
    labeled_match = classifier(should_match, cfg)
    missed_mask = labeled_match["reason"].notna()
    miss_by_type: dict[str, dict] = {}
    for ptype, grp in labeled_match.groupby("probe_type"):
        m_cnt = int(grp["reason"].notna().sum())
        miss_by_type[str(ptype)] = _ratio_block(m_cnt, len(grp))

    # 3. 假对平率①：全量注入 manifest 真值落入 injected/matched.parquet（分母 = 被判对平单数）
    inj_matched = pd.read_parquet(injected_dir / "matched.parquet")
    manifest_ids = {
        str(json.loads(line)["order_id"])
        for line in (injected_dir / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    false_match_injected = int(inj_matched["order_id"].isin(manifest_ids).sum())

    # 4. 假对平率②：越界 1 单位探针被误判对平（reason.isna()）
    should_reject = build_should_reject_probes(base_matched, cfg, n=probe_n, seed=seed)
    labeled_reject = classifier(should_reject, cfg)
    probe_false_mask = labeled_reject["reason"].isna()
    probe_false_by_type: dict[str, dict] = {}
    for ptype, grp in labeled_reject.groupby("probe_type"):
        f_cnt = int(grp["reason"].isna().sum())
        probe_false_by_type[str(ptype)] = _ratio_block(f_cnt, len(grp))

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "seed": seed,
        "probe_n": probe_n,
        "config": {
            "order_vs_payment_tolerance_cents": int(cfg["amount"]["order_vs_payment_tolerance_cents"]),
            "ledger_vs_payment_tolerance_cents": int(cfg["amount"]["ledger_vs_payment_tolerance_cents"]),
            "order_to_pay_days": int(cfg["time"]["order_to_pay_days"]),
            "ledger_offset_days": int(cfg["time"]["ledger_offset_days"]),
            "exclude_status": list(cfg["preconditions"].get("exclude_status", [])),
        },
        "elimination_baseline": _ratio_block(int(base_pm["matched"]), int(base_pm["total"])),
        "elimination_injected": _ratio_block(int(inj_pm["matched"]), int(inj_pm["total"])),
        "miss_match": {
            **_ratio_block(int(missed_mask.sum()), len(labeled_match)),
            "by_probe_type": miss_by_type,
        },
        "false_match_on_injected": {
            **_ratio_block(false_match_injected, len(inj_matched)),
            "injected_total": len(manifest_ids),
            "caught_in_residual": len(manifest_ids) - false_match_injected,
        },
        "false_match_probes": {
            **_ratio_block(int(probe_false_mask.sum()), len(labeled_reject)),
            "by_probe_type": probe_false_by_type,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="L1 预匹配盲区评测（设计 §7.2）")
    parser.add_argument("--baseline-dir", type=Path, default=Path("data"))
    parser.add_argument("--injected-dir", type=Path, default=Path("data/injected"))
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--probe-n", type=int, default=200, help="每类探针样本量")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=Path("data/d49_prematch_eval.json"))
    args = parser.parse_args(argv)

    result = evaluate_prematch(
        baseline_dir=args.baseline_dir,
        injected_dir=args.injected_dir,
        config_path=args.config,
        probe_n=args.probe_n,
        seed=args.seed,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    eb = result["elimination_baseline"]
    ei = result["elimination_injected"]
    mm = result["miss_match"]
    fm = result["false_match_on_injected"]
    fp = result["false_match_probes"]

    print(f"=== L1 预匹配盲区评测（seed={args.seed}, probe_n={args.probe_n}） ===")
    print(f"  基线消除率       = {eb['rate']:.2%} ({eb['numerator']}/{eb['denominator']}, 95% Wilson {eb['wilson_95_str']})")
    print(f"  注入消除率       = {ei['rate']:.2%} ({ei['numerator']}/{ei['denominator']}, 95% Wilson {ei['wilson_95_str']})")
    print(f"  预匹配漏匹配率   = {mm['rate']:.2%} ({mm['numerator']}/{mm['denominator']}, 95% Wilson {mm['wilson_95_str']})")
    print(f"  注入假对平率     = {fm['rate']:.4%} ({fm['numerator']}/{fm['denominator']}, 95% Wilson {fm['wilson_95_str']})")
    print(f"  越界探针假对平率 = {fp['rate']:.2%} ({fp['numerator']}/{fp['denominator']}, 95% Wilson {fp['wilson_95_str']})")
    print(f"[prematch_eval] 已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())