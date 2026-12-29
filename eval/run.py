"""评测框架统一入口（设计文档 §7 骨架）。

常用示例：
    python -m eval.run --sample 100
    python -m eval.run --sample 0 --out-report data/eval_report.md --out-json data/eval_stats.json
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from dataclasses import asdict
import pandas as pd

from agent.loop import run_episode
from agent.scoring import build_params, load_config
from actions.assertions import run_all_assertions
from eval.judge import CaseResult, aggregate_metrics, judge_case
from eval.audit import audit_eval_stats
from eval.risk_coverage import compute_global_metrics, evaluate_risk_coverage
from eval.report import build_meta, render_report
from tools import TOOLS, EvidenceSources, call_tool


def evaluate_dataset(
    residual: pd.DataFrame,
    manifest_by_id: dict[str, dict],
    *,
    data_dir: Path,
    cfg: dict,
    params: dict,
    sample: int = 100,
    seed: int = 42,
    model: str = "rule-judge-v1",
    temperature: float = 0.0,
    prematch_stats: dict | None = None,
    prematch_eval: dict | None = None,
    fault_drill: dict | None = None,
) -> tuple[dict, list[dict]]:
    """按真实残差分布抽样评测，产出指标汇总与失败用例清单。"""
    indices = list(range(len(residual)))
    if sample > 0 and sample < len(indices):
        chosen_idx = random.Random(seed).sample(indices, sample)
    else:
        chosen_idx = indices

    disabled_sources = list(cfg.get("disabled_sources") or [])
    sources = EvidenceSources(data_dir, cache=True, disabled_sources=disabled_sources)
    call = lambda name, payload: call_tool(TOOLS[name], sources, payload)

    results: list[CaseResult] = []
    crashes = 0
    for idx in chosen_idx:
        row = residual.iloc[idx].to_dict()
        oid = str(row.get("order_id", ""))
        try:
            ep = run_episode(row, cfg=cfg, params=params, call=call)
        except Exception:
            crashes += 1
            continue
        results.append(judge_case(row, manifest_by_id.get(oid), ep))

    summary = aggregate_metrics(results, crashes=crashes)
    failures = [r.to_dict() for r in results if r.passed is False]
    stats = {
        "meta": build_meta(
            data_dir=str(data_dir),
            seed=seed,
            sample_requested=sample,
            model=model,
            temperature=temperature,
            disabled_sources=disabled_sources,
        ),
        "prematch": prematch_stats or {},
        "prematch_eval": prematch_eval or {},
        "fault_drill": fault_drill or {},
        "action_assertions": [asdict(r) for r in run_all_assertions()],
        "risk_coverage": evaluate_risk_coverage(results),
        "global_metrics": compute_global_metrics(summary, prematch_stats, prematch_eval),
        "summary": summary,
        "failures_count": len(failures),
        "failures": failures,
    }
    stats["audit"] = audit_eval_stats(stats, results)
    return stats, failures


def compare_stability(first: dict, second: dict) -> dict:
    """对比同一 seed 连续两次评测的关键指标波动，验证评测过程确定性可复现。"""
    l1, l2 = first["summary"]["l2"], second["summary"]["l2"]
    g1, g2 = first["global_metrics"], second["global_metrics"]

    def _diff(a: float | None, b: float | None) -> float | None:
        if a is None or b is None:
            return None
        return round(abs(b - a), 6)

    deltas = {
        "precision_diff": _diff(l1.get("precision"), l2.get("precision")),
        "recall_diff": _diff(l1.get("recall"), l2.get("recall")),
        "abstain_rate_diff": _diff(l1.get("abstain_rate"), l2.get("abstain_rate")),
        "failures_count_diff": abs(int(second["failures_count"]) - int(first["failures_count"])),
        "global_fp_per_10k_diff": _diff(g1.get("false_positive_per_10k"), g2.get("false_positive_per_10k")),
        "global_fn_per_10k_diff": _diff(g1.get("false_negative_per_10k"), g2.get("false_negative_per_10k")),
    }
    stable = all((v == 0 or v == 0.0 or v is None) for v in deltas.values())
    return {
        "seed": first["meta"]["seed"],
        "sample": first["summary"]["total_residual"],
        "stable": stable,
        "deltas": deltas,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="评测框架入口（设计 §7 骨架）")
    parser.add_argument("--data", type=Path, default=Path("data/injected"), help="数据快照目录")
    parser.add_argument("--sample", type=int, default=100, help="抽样残差条数（0 表示全量）")
    parser.add_argument("--seed", type=int, default=42, help="随机抽样种子")
    parser.add_argument("--model", default="rule-judge-v1", help="记录在报告头的模型/判定器名称")
    parser.add_argument("--temperature", type=float, default=0.0, help="记录在报告头的采样温度")
    parser.add_argument("--out-report", type=Path, default=Path("data/eval_report.md"), help="Markdown 报告输出路径")
    parser.add_argument("--out-json", type=Path, default=Path("data/eval_stats.json"), help="JSON 统计与失败清单输出路径")
    parser.add_argument("--verify-stability", action="store_true", help="同 seed 连续跑两次复核关键指标稳定性")
    parser.add_argument("--out-stability", type=Path, default=Path("data/d52_stability_check.json"), help="稳定性复核落盘路径")
    args = parser.parse_args(argv)

    residual_path = args.data / "residual.parquet"
    if not residual_path.exists():
        print(f"[eval] 找不到残差文件：{residual_path}")
        return 1

    residual = pd.read_parquet(residual_path)
    manifest_by_id: dict[str, dict] = {}
    manifest_path = args.data / "manifest.jsonl"
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                manifest_by_id[str(item["order_id"])] = item

    prematch_stats: dict = {}
    pm_path = args.data / "prematch_stats.json"
    if pm_path.exists():
        prematch_stats = json.loads(pm_path.read_text(encoding="utf-8"))

    prematch_eval: dict = {}
    pe_path = Path("data/d49_prematch_eval.json")
    if pe_path.exists():
        prematch_eval = json.loads(pe_path.read_text(encoding="utf-8"))

    fault_drill: dict = {}
    fd_path = Path("data/d46_fault_drill_stats.json")
    if fd_path.exists():
        fault_drill = json.loads(fd_path.read_text(encoding="utf-8"))

    cfg = load_config()
    params = build_params(cfg)
    stats, failures = evaluate_dataset(
        residual,
        manifest_by_id,
        data_dir=args.data,
        cfg=cfg,
        params=params,
        sample=args.sample,
        seed=args.seed,
        model=args.model,
        temperature=args.temperature,
        prematch_stats=prematch_stats,
        prematch_eval=prematch_eval,
        fault_drill=fault_drill,
    )

    report_md = render_report(stats, failures)
    args.out_report.parent.mkdir(parents=True, exist_ok=True)
    args.out_report.write_text(report_md, encoding="utf-8")
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    l2 = stats["summary"]["l2"]
    stages = stats["summary"]["failure_by_stage"]
    p_str = "-" if l2["precision"] is None else f"{l2['precision']:.2%}"
    r_str = "-" if l2["recall"] is None else f"{l2['recall']:.2%}"
    print(f"=== 评测完成（sample={stats['summary']['total_residual']}, seed={args.seed}, commit={stats['meta']['git_commit']}） ===")
    print(f"  L2 Precision = {p_str} ({l2['precision_num']}/{l2['precision_den']})")
    print(f"  L2 Recall    = {r_str} ({l2['recall_num']}/{l2['recall_den']})")
    print(f"  弃权率       = {l2['abstain_rate']:.2%} ({l2['abstain']}/{stats['summary']['total_residual']})")
    for label, key in (("含长尾", "with_long_tail"), ("无长尾", "without_long_tail")):
        lt = stats["summary"]["by_long_tail"][key]
        lp = "-" if lt["precision"] is None else f"{lt['precision']:.2%}"
        lr = "-" if lt["recall"] is None else f"{lt['recall']:.2%}"
        print(f"    [{label}] n={lt['n']} | P={lp} | R={lr} | 弃权={lt['abstain_rate']:.2%}")
    print(f"  失败归因     = 取证:{stages['取证']} / 判定:{stages['判定']} / 剪枝:{stages['剪枝']} / 动作:{stages['动作']} (共 {len(failures)} 条)")
    audit = stats["audit"]
    print(f"  口径自查     = {audit['passed_count']}/{audit['total_count']} {'PASS' if audit['all_passed'] else 'FAIL'}")
    rc_ov = stats["risk_coverage"]["overall"]
    gm = stats["global_metrics"]
    if rc_ov["r6_degraded"]:
        print(f"  Risk-Cov     = R6 降级（分箱不单调 → 弃权率={rc_ov['fallback_abstain_rate']:.2%} / 误报率={rc_ov['fallback_fp_rate']:.2%}）")
    else:
        print(f"  Risk-Cov     = 单调通过 | risk@80%={rc_ov['risk_at_80']:.2%} | coverage@5%risk={rc_ov['coverage_at_5pct_risk']:.2%}")
    if gm.get("status") == "computed":
        print(
            f"  全局每万笔   = 误报 {gm['false_positive_per_10k']}/万 | "
            f"漏报 {gm['false_negative_per_10k']}/万 (L2={gm['l2_false_negative_count']} + L1盲区={gm['l1_blind_false_negative_count']})"
        )
    if args.verify_stability:
        stats_repeat, _ = evaluate_dataset(
            residual,
            manifest_by_id,
            data_dir=args.data,
            cfg=cfg,
            params=params,
            sample=args.sample,
            seed=args.seed,
            model=args.model,
            temperature=args.temperature,
            prematch_stats=prematch_stats,
            prematch_eval=prematch_eval,
            fault_drill=fault_drill,
        )
        stability = compare_stability(stats, stats_repeat)
        args.out_stability.parent.mkdir(parents=True, exist_ok=True)
        args.out_stability.write_text(json.dumps(stability, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"  稳定性复核   = {'PASS (零波动)' if stability['stable'] else 'FAIL'} | deltas={stability['deltas']}")
        print(f"[eval] 稳定性复核已写入 {args.out_stability}")
    print(f"[eval] 报告已写入 {args.out_report}；统计已写入 {args.out_json}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())