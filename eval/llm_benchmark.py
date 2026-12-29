"""真实 LLM（DeepSeek）vs rule-judge-v1 同样本对照评测 CLI。

在完全相同的分层抽样残差集（默认 120 条：单因 60 + 双因 20 + 三因 10 + holdout 30）上，
分别运行规则判定器与 DeepSeek，共用 eval/judge.py 程序化判定器输出公平对照表与典型差异案例。

用法：
    python -m eval.llm_benchmark --seed 42 --concurrency 4 --out data/llm_benchmark_stats.json
"""

from __future__ import annotations

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

import pandas as pd

from agent.llm_judge import LLMConfig, load_llm_config, run_llm_episode
from agent.loop import Episode, run_episode
from agent.scoring import build_params, load_config
from eval.judge import CaseResult, aggregate_metrics, judge_case
from tools import TOOLS, EvidenceSources, call_tool


def select_stratified_sample(
    manifest: list[dict],
    residual_ids: set[str],
    *,
    n_single: int = 60,
    n_double: int = 20,
    n_triple: int = 10,
    n_holdout: int = 30,
    seed: int = 42,
) -> list[dict]:
    """按分层均衡抽样（覆盖 6 类单因、双因、三因、3 类 holdout），保证对比结果具代表性。"""
    rng = random.Random(seed)
    valid = [m for m in manifest if str(m.get("order_id", "")) in residual_ids]

    chosen: list[dict] = []

    # 1. 单因 6 类均匀抽样
    single_by_type: dict[str, list[dict]] = {}
    for m in valid:
        if not m.get("is_holdout") and not m.get("is_compound"):
            single_by_type.setdefault(str(m.get("expected_reason")), []).append(m)
    per_single = max(1, n_single // max(1, len(single_by_type))) if n_single > 0 else 0
    for k in sorted(single_by_type):
        pool = single_by_type[k]
        chosen.extend(rng.sample(pool, min(per_single, len(pool))))

    # 2. 双因 / 三因复合
    doubles = [m for m in valid if m.get("is_compound") and int((m.get("params") or {}).get("parts", 0)) == 2]
    triples = [m for m in valid if m.get("is_compound") and int((m.get("params") or {}).get("parts", 0)) >= 3]
    if n_double > 0:
        chosen.extend(rng.sample(doubles, min(n_double, len(doubles))))
    if n_triple > 0:
        chosen.extend(rng.sample(triples, min(n_triple, len(triples))))

    # 3. holdout 3 类均匀抽样
    holdout_by_type: dict[str, list[dict]] = {}
    for m in valid:
        if m.get("is_holdout"):
            holdout_by_type.setdefault(str(m.get("type")), []).append(m)
    per_hold = max(1, n_holdout // max(1, len(holdout_by_type))) if n_holdout > 0 else 0
    for k in sorted(holdout_by_type):
        pool = holdout_by_type[k]
        chosen.extend(rng.sample(pool, min(per_hold, len(pool))))

    return chosen


def summarize_benchmark(
    rule_results: list[CaseResult],
    llm_results: list[CaseResult],
    llm_usages: list[dict],
    *,
    llm_model: str,
    seed: int,
) -> dict:
    """汇总 rule-judge-v1 vs LLM 全部核心指标、真实成本/延迟与互相胜出典型案例。"""
    rule_sum = aggregate_metrics(rule_results)
    llm_sum = aggregate_metrics(llm_results)

    total_cost_cny = round(sum(float(u.get("cost_cny") or 0.0) for u in llm_usages), 4)
    total_prompt = sum(int(u.get("prompt_tokens") or 0) for u in llm_usages)
    total_comp = sum(int(u.get("completion_tokens") or 0) for u in llm_usages)
    llm_resolved = int(llm_sum["l2"]["concluded_all"])
    cost_per_residual = round(total_cost_cny / len(llm_results), 5) if llm_results else 0.0
    cost_per_resolved = round(total_cost_cny / llm_resolved, 5) if llm_resolved else None

    # 对比单笔胜负，找出「LLM 赢规则」与「规则赢 LLM」的典型案例
    llm_by_id = {r.order_id: r for r in llm_results}
    llm_wins: list[dict] = []
    rule_wins: list[dict] = []
    for rr in rule_results:
        lr = llm_by_id.get(rr.order_id)
        if lr is None:
            continue
        if (lr.passed is True) and (rr.passed is False):
            llm_wins.append({
                "order_id": rr.order_id,
                "group": rr.sample_group,
                "expected": rr.expected_reasons,
                "rule_pred": rr.predicted_reasons,
                "llm_pred": lr.predicted_reasons,
            })
        elif (rr.passed is True) and (lr.passed is False):
            rule_wins.append({
                "order_id": rr.order_id,
                "group": rr.sample_group,
                "expected": rr.expected_reasons,
                "rule_pred": rr.predicted_reasons,
                "llm_pred": lr.predicted_reasons,
            })

    return {
        "seed": seed,
        "sample_n": len(rule_results),
        "llm_model": llm_model,
        "rule": rule_sum,
        "llm": llm_sum,
        "llm_cost": {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_comp,
            "total_cost_cny": total_cost_cny,
            "cost_per_residual_cny": cost_per_residual,
            "cost_per_resolved_cny": cost_per_resolved,
        },
        "head_to_head": {
            "llm_wins_count": len(llm_wins),
            "rule_wins_count": len(rule_wins),
            "llm_wins_examples": llm_wins[:8],
            "rule_wins_examples": rule_wins[:8],
        },
    }


def render_benchmark_markdown(report: dict) -> str:
    """渲染 rule-judge-v1 vs LLM 对照表，可直接嵌入 docs/eval_report.md 或 NOTES.md。"""
    r, m = report["rule"], report["llm"]
    rl2, ml2 = r["l2"], m["l2"]
    rg, mg = r["by_group"], m["by_group"]
    rc, mc = r["cost_latency"], m["cost_latency"]
    cost = report["llm_cost"]
    h2h = report["head_to_head"]

    def _pct(v: float | None) -> str:
        return "-" if v is None else f"{v:.2%}"

    def _f1(v: float | None) -> str:
        return "-" if v is None else f"{v:.4f}"

    lines = [
        f"## 附：真实 LLM（`{report['llm_model']}`）vs `rule-judge-v1` 同样本对照（n={report['sample_n']}，seed={report['seed']}）",
        "",
        "| 指标 | `rule-judge-v1` | `" + report["llm_model"] + "` |",
        "|---|---:|---:|",
        f"| L2 Precision | {_pct(rl2['precision'])} (`{rl2['precision_num']}/{rl2['precision_den']}`) | {_pct(ml2['precision'])} (`{ml2['precision_num']}/{ml2['precision_den']}`) |",
        f"| L2 Recall | {_pct(rl2['recall'])} (`{rl2['recall_num']}/{rl2['recall_den']}`) | {_pct(ml2['recall'])} (`{ml2['recall_num']}/{ml2['recall_den']}`) |",
        f"| 弃权率 | {_pct(rl2['abstain_rate'])} | {_pct(ml2['abstain_rate'])} |",
        f"| 单因 Exact (`n={rg['single']['n']}`) | {_pct(rg['single']['exact_rate'])} | {_pct(mg['single']['exact_rate'])} |",
        f"| 双因 Avg Set F1 (`n={rg['compound_double']['n']}`) | {_f1(rg['compound_double']['avg_set_f1'])} | {_f1(mg['compound_double']['avg_set_f1'])} |",
        f"| 三因 Avg Set F1 (`n={rg['compound_triple']['n']}`) | {_f1(rg['compound_triple']['avg_set_f1'])} | {_f1(mg['compound_triple']['avg_set_f1'])} |",
        f"| Holdout 弃权率 (`n={rg['holdout']['n']}`) | {_pct(rg['holdout']['abstain_rate'])} | {_pct(mg['holdout']['abstain_rate'])} |",
        f"| tokens per residual | {rc['tokens_per_residual']} | {mc['tokens_per_residual']} |",
        f"| tokens per resolved | {rc['tokens_per_resolved']} | {mc['tokens_per_resolved']} |",
        f"| P95 延迟 | {rc['p95_elapsed_s']}s | {mc['p95_elapsed_s']}s |",
        f"| 估算成本（per residual / per resolved） | ¥0 | ¥{cost['cost_per_residual_cny']} / ¥{cost['cost_per_resolved_cny']}（总 ¥{cost['total_cost_cny']}） |",
        "",
        f"- **逐笔胜负**：LLM 胜规则 `{h2h['llm_wins_count']}` 笔｜规则胜 LLM `{h2h['rule_wins_count']}` 笔。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DeepSeek vs rule-judge-v1 分层对照评测")
    parser.add_argument("--data", type=Path, default=Path("data/injected"))
    parser.add_argument("--n-single", type=int, default=60)
    parser.add_argument("--n-double", type=int, default=20)
    parser.add_argument("--n-triple", type=int, default=10)
    parser.add_argument("--n-holdout", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--model", default=None, help="覆盖模型名（默认读 LLM_MODEL 或 deepseek-chat）")
    parser.add_argument("--concurrency", type=int, default=4, help="LLM 并发请求数")
    parser.add_argument("--out", type=Path, default=Path("data/llm_benchmark_stats.json"))
    parser.add_argument("--out-md", type=Path, default=Path("data/llm_benchmark.md"))
    args = parser.parse_args(argv)

    llm_cfg = load_llm_config(model_override=args.model)
    residual_df = pd.read_parquet(args.data / "residual.parquet").set_index("order_id", drop=False)
    manifest = [
        json.loads(ln)
        for ln in (args.data / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    chosen = select_stratified_sample(
        manifest,
        set(residual_df.index.astype(str)),
        n_single=args.n_single,
        n_double=args.n_double,
        n_triple=args.n_triple,
        n_holdout=args.n_holdout,
        seed=args.seed,
    )

    cfg = load_config()
    params = build_params(cfg)
    sources = EvidenceSources(args.data, cache=True)
    # 预先加载常用表到缓存，避免多线程首次并发读盘竞争
    for src in ("get_order", "get_payments", "get_refunds"):
        call_tool(TOOLS[src], sources, {"order_id": str(chosen[0]["order_id"])})
    call: Callable[[str, dict], dict] = lambda name, payload: call_tool(TOOLS[name], sources, payload)

    print(f"[benchmark] 开始对照评测：n={len(chosen)}，model={llm_cfg.model}，concurrency={args.concurrency} ...")

    # 1. 跑规则基线
    rule_results: list[CaseResult] = []
    for item in chosen:
        row = residual_df.loc[item["order_id"]].to_dict()
        ep = run_episode(row, cfg=cfg, params=params, call=call)
        rule_results.append(judge_case(row, item, ep))

    # 2. 并发跑真实 LLM
    llm_results: list[CaseResult] = []
    llm_usages: list[dict] = []

    def _run_one(item: dict) -> tuple[CaseResult, dict]:
        row = residual_df.loc[item["order_id"]].to_dict()
        ep, usage = run_llm_episode(row, call=call, llm_cfg=llm_cfg)
        return judge_case(row, item, ep), usage

    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futures = [pool.submit(_run_one, item) for item in chosen]
        for fut in as_completed(futures):
            res, usage = fut.result()
            llm_results.append(res)
            llm_usages.append(usage)
            done += 1
            if done % 20 == 0 or done == len(chosen):
                print(f"  进度：{done}/{len(chosen)}")

    report = summarize_benchmark(rule_results, llm_results, llm_usages, llm_model=llm_cfg.model, seed=args.seed)
    md = render_benchmark_markdown(report)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.write_text(md, encoding="utf-8")

    print("\n" + md)
    print(f"[benchmark] 统计已写入 {args.out}；对照表已写入 {args.out_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())