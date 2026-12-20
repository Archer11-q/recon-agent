"""D38 循环收口初测：单因 6 类 recall/exact + 双因复合抽测 set F1。

单因煜多因口径分离：
    - 单因（600）条：报 recall（命中目标原因）与 exact match（原因集完全相等，多报不算对）
    - 多因（双因素 60 条，默认抽 20 条），报 set F1（衡量集合重合度，避免 2 缺 1 直接记 0 分）
与 exact 所有结果落盘到 data/d38_recall_stats.json，供 NOTES.md 追溯引用。
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Callable

import pandas as pd

from agent.loop import ABSTAIN, CONCLUSION, run_episode
from agent.scoring import build_params, load_config
from tools import TOOLS, EvidenceSources, call_tool


def set_f1(expected: set[str], predicted: set[str]) -> float:
    """多因集合 F1：2 * |E ∩ P| / (|E| + |P|)。"""
    if not expected and not predicted:
        return 1.0
    if not expected or not predicted:
        return 0.0
    inter = len(expected & predicted)
    return 2.0 * inter / (len(expected) + len(predicted))


def evaluate_single(
        manifest: list[dict],
        residual_by_id: pd.DataFrame,
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
) -> dict:
    """单因 6 类在残差集上的 recall 与 exact match 初测。"""
    single = [m for m in manifest if not m.get("is_compound") and not m.get("is_holdout")]
    by_class: dict[str, Counter] = {}  # 注入类型 -> 计数器

    for item in single:
        expected = item["expected_reason"]
        row = residual_by_id.loc[item["order_id"]].to_dict()
        ep = run_episode(row, cfg=cfg, params=params, call=call)
        stat = by_class.setdefault(expected, Counter())
        stat["total"] += 1
        if ep.status == CONCLUSION and expected in ep.reasons:
            stat["recall_hit"] += 1
        if ep.status == CONCLUSION and set(ep.reasons) == {expected}:
            stat["exact_hit"] += 1
        if ep.status == ABSTAIN:
            stat["abstain"] += 1
        if ep.status == CONCLUSION and expected not in ep.reasons:
            stat["wrong_conclusion"] += 1

    per_class = {}
    for cls, stat in sorted(by_class.items()):
        total = stat["total"]
        per_class[cls] = {
            "total": total,
            "recall_hit": stat["recall_hit"],
            "recall": round(stat["recall_hit"] / total, 4),
            "exact_hit": stat["exact_hit"],
            "exact_match": round(stat["exact_hit"] / total, 4),
            "abstain": stat["abstain"],
            "wrong_conclusion": stat["wrong_conclusion"],
        }

    total_all = sum(stat["total"] for stat in by_class.values())
    recall_all = sum(stat["recall_hit"] for stat in by_class.values())
    exact_all = sum(stat["exact_hit"] for stat in by_class.values())
    return {
        "total": total_all,
        "recall_hit": recall_all,
        "recall": round(recall_all / total_all, 4) if total_all else 0.0,
        "exact_hit": exact_all,
        "exact_match": round(exact_all / total_all, 4) if total_all else 0.0,
        "by_class": per_class,
    }


def evaluate_compound(
        manifest: list[dict],
        residual_by_id: pd.DataFrame,
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
        parts: int = 2,
        sample: int = 20,
        seed: int = 42,
) -> dict:
    """多因复合单初测（默认双因素 60 条抽 20 条，sample=0 表示全量）。"""
    pool = [
        m for m in manifest
        if m.get("is_compound") and int((m.get("params") or {}).get("parts", 0)) == parts
    ]
    if sample > 0 and sample < len(pool):
        chosen = random.Random(seed).sample(pool, sample)
    else:
        chosen = list(pool)

    exact_hit = 0
    f1_sum = 0.0
    details: list[dict] = []

    for item in chosen:
        expected = set(item["params"]["components"])
        row = residual_by_id.loc[item["order_id"]].to_dict()
        ep = run_episode(row, cfg=cfg, params=params, call=call)
        predicted = set(ep.reasons) if ep.status == CONCLUSION else set()
        score = set_f1(expected, predicted)
        if predicted == expected:
            exact_hit += 1
        f1_sum += score
        details.append({
            "order_id": item["order_id"],
            "expected": sorted(expected),
            "predicted": sorted(predicted),
            "status": ep.status,
            "stop_reason": ep.stop_reason,
            "set_f1": round(score, 4),
        })

    n = len(chosen)
    return {
        "parts": parts,
        "pool_size": len(pool),
        "evaluated": n,
        "seed": seed,
        "exact_hit": exact_hit,
        "exact_rate": round(exact_hit / n, 4) if n else 0.0,
        "avg_set_f1": round(f1_sum / n, 4) if n else 0.0,
        "examples": details[:10],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="D38 初测：单因 6 类 recall + 双因复合 set F1")
    parser.add_argument("--data", type=Path, default=Path("data/injected"))
    parser.add_argument("--compound-sample", type=int, default=20, help="双因素抽样数，0 表示全量 60 条")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=Path("data/d38_recall_stats.json"))
    args = parser.parse_args(argv)

    manifest_path = args.data / "manifest.jsonl"
    residual_path = args.data / "residual.parquet"
    if not manifest_path.exists() or not residual_path.exists():
        print(f"[eval_d38] 缺少 {args.data} 下的 manifest.jsonl 或 residual.parquet")
        return 1

    manifest = [
        json.loads(line)
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    residual_by_id = pd.read_parquet(residual_path).set_index("order_id", drop=False)

    cfg = load_config()
    params = build_params(cfg)
    sources = EvidenceSources(args.data, cache=True)
    call = lambda name, payload: call_tool(TOOLS[name], sources, payload)

    single_stats = evaluate_single(manifest, residual_by_id, cfg=cfg, params=params, call=call)
    compound_stats = evaluate_compound(
        manifest,
        residual_by_id,
        cfg=cfg,
        params=params,
        call=call,
        parts=2,
        sample=args.compound_sample,
        seed=args.seed,
    )

    report = {
        "data_dir": str(args.data),
        "single_cause": single_stats,
        "compound_double": compound_stats,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== 单因 6 类初测（Exact Match 与 Recall 分离） ===")
    for cls, item in single_stats["by_class"].items():
        print(
            f"  {cls:20s} recall={item['recall_hit']:3d}/{item['total']} ({item['recall']:.1%}) "
            f"| exact={item['exact_hit']:3d}/{item['total']} ({item['exact_match']:.1%}) "
            f"| abstain={item['abstain']:2d} | wrong={item['wrong_conclusion']:2d}"
        )
    print(
        f"  {'OVERALL':20s} recall={single_stats['recall_hit']:3d}/{single_stats['total']} "
        f"({single_stats['recall']:.1%}) | exact={single_stats['exact_hit']:3d}/{single_stats['total']} "
        f"({single_stats['exact_match']:.1%})"
    )

    print(
        f"\n=== 双因复合初测（抽样 {compound_stats['evaluated']}/{compound_stats['pool_size']}，seed={args.seed}） ==="
    )
    print(
        f"  exact={compound_stats['exact_hit']}/{compound_stats['evaluated']} "
        f"({compound_stats['exact_rate']:.1%}) | avg_set_f1={compound_stats['avg_set_f1']:.3f}"
    )
    for ex in compound_stats["examples"][:5]:
        print(
            f"  {ex['order_id'][:8]} expected={ex['expected']} -> "
            f"predicted={ex['predicted']} (set_f1={ex['set_f1']:.2f})"
        )
    print(f"\n[eval_d38] 已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
