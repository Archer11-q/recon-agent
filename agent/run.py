"""Agent 运行与可观测入口：单笔诊断 + holdout 60 条初测 + JSONL trace 事后重放。

常用示例：
    1. 单笔诊断并输出 trace：
        python -m agent.run --order-id dc839b5e01c6cbfab1c06a366e70e9e6 --trace data/traces.jsonl
    2. holdout 60 条初测（3 类各 20 条）并落盘统计 + trace
        python -m agent.run --holdout --per-type 20 --trace data/holdout_traces.jsonl --out
    3. 10s 内按标签过滤并重放弃权单
        python -m agent.run --replay data/holdout_traces.jsonl --tag abstain --limit 2
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Callable

import pandas as pd

from agent.loop import ABSTAIN, CONCLUSION, REJECT, render, run_episode
from agent.scoring import build_params, load_config
from agent.trace import episode_to_spans, filter_runs_by_tag, load_trace, replay_run, write_trace
from agent.observability import export_episode
from tools import TOOLS, EvidenceSources, call_tool

HOLDOUT_TYPES = (
    "precision_truncation",
    "fx_rounding",
    "partial_refund",
)


def evaluate_holdout(
        manifest: list[dict],
        residual_by_id: pd.DataFrame,
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
        per_type: int = 20,
        seed: int = 42,
) -> tuple[dict, list[dict]]:
    """3 类 holdout 检出率 + 弃权率初测，同时产出完整 JSONL spans 供事后重放。"""
    rng = random.Random(seed)
    by_type: dict[str, dict] = {}
    all_spans: list[dict] = []

    total_n = total_detected = total_abstain = total_false_conclude = total_reject = 0

    for htype in HOLDOUT_TYPES:
        pool = [m for m in manifest if m.get("is_holdout") and m.get("type") == htype]
        chosen = rng.sample(pool, per_type) if 0 < per_type < len(pool) else list(pool)

        detected = abstain = false_conclude = reject = 0
        false_reasons: Counter = Counter()

        for idx, item in enumerate(chosen, start=1):
            oid = item["order_id"]
            if oid not in residual_by_id.index:
                continue
            detected += 1
            row = residual_by_id.loc[oid].to_dict()
            ep = run_episode(row, cfg=cfg, params=params, call=call)
            run_id = f"holdout-{htype}-{idx:03d}"
            all_spans.extend(episode_to_spans(run_id, row, ep))

            if ep.status == ABSTAIN:
                abstain += 1
            elif ep.status == CONCLUSION:
                false_conclude += 1
                false_reasons["+".join(ep.reasons)] += 1
            elif ep.status == REJECT:
                reject += 1

        n = len(chosen)
        by_type[htype] = {
            "pool_size": len(pool),
            "evaluated": n,
            "detected": detected,
            "detection_rate": round(detected / n, 4) if n else 0.0,
            "abstain": abstain,
            "abstain_rate": round(abstain / n, 4) if n else 0.0,
            "false_conclude": false_conclude,
            "false_conclude_reasons": dict(false_reasons),
            "reject": reject,
        }
        total_n += n
        total_detected += detected
        total_abstain += abstain
        total_false_conclude += false_conclude
        total_reject += reject

    summary = {
        "seed": seed,
        "per_type": per_type,
        "total": total_n,
        "detected": total_detected,
        "detection_rate": round(total_detected / total_n, 4) if total_n else 0.0,
        "abstain": total_abstain,
        "abstain_rate": round(total_abstain / total_n, 4) if total_n else 0.0,
        "false_conclude": total_false_conclude,
        "reject": total_reject,
        "by_type": by_type,
    }
    return summary, all_spans


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="诊断 Agent 运行入口：单笔 / holdout 初测 / trace 重放")
    parser.add_argument("--data", type=Path, default=Path("data/injected"))
    parser.add_argument("--order-id", help="单笔残差单号")
    parser.add_argument("--holdout", action="store_true", help="运行 3 类 holdout 检出率与弃权率初测")
    parser.add_argument("--per-type", type=int, default=20, help="每类 holdout 抽样数（0=全量）")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--trace", type=Path, help="输出 JSONL trace 路径")
    parser.add_argument("--langfuse", action="store_true", help="上报调用树到 Langfuse（未配 key 自动降级 JSONL）")
    parser.add_argument("--out", type=Path, default=Path("data/d39_holdout_stats.json"), help="holdout 统计落盘路径")
    parser.add_argument("--replay", type=Path, help="从 JSONL trace 文件重放决策过程")
    parser.add_argument("--tag", help="重放时按标签过滤（如 abstain / gap / degraded）")
    parser.add_argument("--limit", type=int, default=3, help="重放最多打印几笔 run")
    args = parser.parse_args(argv)

    # 模式 1：事后重放 JSONL trace
    if args.replay:
        records = load_trace(args.replay)
        if args.tag:
            run_ids = filter_runs_by_tag(records, args.tag)
        else:
            run_ids = [rec["run_id"] for rec in records if rec.get("span_type") == "run"]
        if args.order_id:
            run_ids = [
                rid for rid in run_ids
                if any(
                    rec.get("span_type") == "run"
                    and rec["run_id"] == rid
                    and rec.get("order_id") == args.order_id
                    for rec in records
                )
            ]
        if not run_ids:
            print(f"[replay] 未找到匹配记录（tag={args.tag}, order_id={args.order_id}）")
            return 1
        for rid in run_ids[: max(1, args.limit)]:
            print(replay_run(records, rid))
            print()
        return 0

    residual_path = args.data / "residual.parquet"
    if not residual_path.exists():
        print(f"[run] 找不到 {residual_path}")
        return 1

    cfg = load_config()
    params = build_params(cfg)

    # 模式 2：holdout 60 条初测
    if args.holdout:
        manifest_path = args.data / "manifest.jsonl"
        if not manifest_path.exists():
            print(f"[run] 找不到 {manifest_path}")
            return 1
        manifest = [
            json.loads(line)
            for line in manifest_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        residual_by_id = pd.read_parquet(residual_path).set_index("order_id", drop=False)
        sources = EvidenceSources(args.data, cache=True)
        call = lambda name, payload: call_tool(TOOLS[name], sources, payload)

        summary, spans = evaluate_holdout(
            manifest,
            residual_by_id,
            cfg=cfg,
            params=params,
            call=call,
            per_type=args.per_type,
            seed=args.seed,
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.trace:
            write_trace(args.trace, spans, append=False)

        print(f"=== Holdout 初测（每类 {args.per_type} 条，总计 {summary['total']} 条，seed={args.seed}） ===")
        for htype, item in summary["by_type"].items():
            print(
                f"  {htype:22s} 检出={item['detected']:2d}/{item['evaluated']} ({item['detection_rate']:.1%}) "
                f"| 弃权={item['abstain']:2d}/{item['evaluated']} ({item['abstain_rate']:.1%}) "
                f"| 误判={item['false_conclude']:2d} {item['false_conclude_reasons']}"
            )
        print(
            f"  {'OVERALL':22s} 检出={summary['detected']:2d}/{summary['total']} ({summary['detection_rate']:.1%}) "
            f"| 弃权={summary['abstain']:2d}/{summary['total']} ({summary['abstain_rate']:.1%}) "
            f"| 误判={summary['false_conclude']:2d}"
        )
        print(f"\n[run] 统计已写入 {args.out}" + (f"；trace 已写入 {args.trace}" if args.trace else ""))
        return 0

    # 模式 3：单笔诊断（可选写 trace）
    if not args.order_id:
        parser.error("必须指定 --order-id、--holdout 或 --replay 之一")

    residual = pd.read_parquet(residual_path)
    matched = residual.loc[residual["order_id"] == args.order_id]
    if matched.empty:
        print(f"[run] {args.order_id} 不在残差集里")
        return 1
    row = matched.iloc[0].to_dict()
    sources = EvidenceSources(args.data)
    ep = run_episode(
        row,
        cfg=cfg,
        params=params,
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )
    print(render(ep))
    run_id = f"single-{args.order_id[:8]}"
    if args.trace:
        spans = episode_to_spans(f"single-{args.order_id[:8]}", row, ep)
        write_trace(args.trace, spans, append=True)
        print(f"\n[run] trace 已追加到 {args.trace}")
    if args.langfuse:
        exp = export_episode(
            run_id,
            row,
            ep,
            use_langfuse=True,
            fallback_jsonl=args.trace or Path("data/langfuse_fallback.json"),
        )
        print(f"[run] 可观测导出完成：backend={exp.backend} ({exp.detail})")

    if ep.status == CONCLUSION:
        return 0
    if ep.status == REJECT:
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
