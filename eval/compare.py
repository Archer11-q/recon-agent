"""数据驱动优化轮 v1 → v2 同 seed 对比脚本（D53，设计文档 W7）。

读取优化前（v1）与优化后（v2）的全量 eval_stats JSON，输出逐项对比表，
确保至少 1 项核心指标可复现提升且关键指标无回归下滑。

用法：
    python -m eval.compare --v1 data/eval_stats_v1.json --v2 data/eval_stats_v2.json --out data/d53_compare.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

def _delta(v1: float | None, v2: float | None) -> float | None:
    if v1 is None or v2 is None:
        return None
    return round(v2 - v1, 4)


def compare_runs(v1: dict, v2: dict) -> dict:
    """对比两次同 seed 全量评测的核心指标变化。"""
    s1, s2 = v1["summary"], v2["summary"]
    l1, l2 = s1["l2"], s2["l2"]
    g1, g2 = s1["by_group"], s2["by_group"]
    gm1, gm2 = v1.get("global_metrics") or {}, v2.get("global_metrics") or {}
    rc1, rc2 = (v1.get("risk_coverage") or {}).get("overall") or {}, (v2.get("risk_coverage") or {}).get("overall") or {}

    metrics = {
        "l2_precision": {"v1": l1.get("precision"), "v2": l2.get("precision"), "delta": _delta(l1.get("precision"), l2.get("precision"))},
        "l2_recall": {"v1": l1.get("recall"), "v2": l2.get("recall"), "delta": _delta(l1.get("recall"), l2.get("recall"))},
        "abstain_rate": {"v1": l1.get("abstain_rate"), "v2": l2.get("abstain_rate"), "delta": _delta(l1.get("abstain_rate"), l2.get("abstain_rate"))},
        "single_exact": {"v1": g1["single"].get("exact_rate"), "v2": g2["single"].get("exact_rate"), "delta": _delta(g1["single"].get("exact_rate"), g2["single"].get("exact_rate"))},
        "double_set_f1": {"v1": g1["compound_double"].get("avg_set_f1"), "v2": g2["compound_double"].get("avg_set_f1"), "delta": _delta(g1["compound_double"].get("avg_set_f1"), g2["compound_double"].get("avg_set_f1"))},
        "triple_set_f1": {"v1": g1["compound_triple"].get("avg_set_f1"), "v2": g2["compound_triple"].get("avg_set_f1"), "delta": _delta(g1["compound_triple"].get("avg_set_f1"), g2["compound_triple"].get("avg_set_f1"))},
        "holdout_abstain_rate": {"v1": g1["holdout"].get("abstain_rate"), "v2": g2["holdout"].get("abstain_rate"), "delta": _delta(g1["holdout"].get("abstain_rate"), g2["holdout"].get("abstain_rate"))},
        "failures_count": {"v1": v1.get("failures_count"), "v2": v2.get("failures_count"), "delta": int(v2.get("failures_count", 0)) - int(v1.get("failures_count", 0))},
        "global_fp_per_10k": {"v1": gm1.get("false_positive_per_10k"), "v2": gm2.get("false_positive_per_10k"), "delta": _delta(gm1.get("false_positive_per_10k"), gm2.get("false_positive_per_10k"))},
        "global_fn_per_10k": {"v1": gm1.get("false_negative_per_10k"), "v2": gm2.get("false_negative_per_10k"), "delta": _delta(gm1.get("false_negative_per_10k"), gm2.get("false_negative_per_10k"))},
        "rc_monotonic": {"v1": rc1.get("monotonic"), "v2": rc2.get("monotonic"), "delta": None},
    }

    improved = any(
        (metrics[k]["delta"] is not None and metrics[k]["delta"] > 0)
        for k in ("l2_recall", "double_set_f1", "triple_set_f1")
    ) or (metrics["failures_count"]["delta"] < 0)

    no_regression = (
        (metrics["l2_precision"]["delta"] is None or metrics["l2_precision"]["delta"] >= -0.005)
        and (metrics["l2_recall"]["delta"] is None or metrics["l2_recall"]["delta"] >= 0.0)
        and (metrics["holdout_abstain_rate"]["delta"] is None or metrics["holdout_abstain_rate"]["delta"] >= 0.0)
    )

    return {
        "seed_v1": v1["meta"]["seed"],
        "seed_v2": v2["meta"]["seed"],
        "same_seed": v1["meta"]["seed"] == v2["meta"]["seed"],
        "improved": improved,
        "no_regression": no_regression,
        "metrics": metrics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="优化轮 v1 → v2 同 seed 对比")
    parser.add_argument("--v1", type=Path, required=True, help="优化前 eval_stats JSON")
    parser.add_argument("--v2", type=Path, required=True, help="优化后 eval_stats JSON")
    parser.add_argument("--out", type=Path, default=Path("data/d53_compare.json"), help="对比结果输出路径")
    args = parser.parse_args(argv)

    v1 = json.loads(args.v1.read_text(encoding="utf-8"))
    v2 = json.loads(args.v2.read_text(encoding="utf-8"))
    res = compare_runs(v1, v2)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"=== 优化轮 v1 → v2 对比（same_seed={res['same_seed']}, improved={res['improved']}, no_regression={res['no_regression']}） ===")
    for name, item in res["metrics"].items():
        print(f"  {name:22s} v1={item['v1']}  ->  v2={item['v2']}  (delta={item['delta']})")
    print(f"[compare] 已写入 {args.out}")
    return 0 if (res["improved"] and res["no_regression"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())