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

import pandas as pd

from agent.loop import run_episode
from agent.scoring import build_params, load_config
from eval.judge import CaseResult, aggregate_metrics, judge_case
from eval.audit import audit_eval_stats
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
        "global_metrics": {
            "status": "placeholder_w9",
            "false_positive_per_10k": None,
            "false_negative_per_10k": None,
        },
        "summary": summary,
        "failures_count": len(failures),
        "failures": failures,
    }
    stats["audit"] = audit_eval_stats(stats, results)
    return stats, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="评测框架入口（设计 §7 骨架）")
    parser.add_argument("--data", type=Path, default=Path("data/injected"), help="数据快照目录")
    parser.add_argument("--sample", type=int, default=100, help="抽样残差条数（0 表示全量）")
    parser.add_argument("--seed", type=int, default=42, help="随机抽样种子")
    parser.add_argument("--model", default="rule-judge-v1", help="记录在报告头的模型/判定器名称")
    parser.add_argument("--temperature", type=float, default=0.0, help="记录在报告头的采样温度")
    parser.add_argument("--out-report", type=Path, default=Path("data/eval_report.md"), help="Markdown 报告输出路径")
    parser.add_argument("--out-json", type=Path, default=Path("data/eval_stats.json"), help="JSON 统计与失败清单输出路径")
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
    print(f"[eval] 报告已写入 {args.out_report}；统计已写入 {args.out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())