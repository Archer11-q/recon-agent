"""评测报告骨架渲染器（严格对齐设计文档 §7.7 九节模板）。

第 0 节自动写入 seed / 模型 / 温度 / git commit / 配置快照；
已具备实测数据的节直接填入本次统计与既有 prematch_stats.json，
待 W9 全量评测补齐的节（如 risk-coverage、全局每万笔口径）保留清晰占位。
"""

from __future__ import annotations

import subprocess
from datetime import datetime
from eval.audit import format_wilson_ci, render_audit_section


def get_git_commit() -> str:
    """获取当前仓库短 commit hash；非 git 环境返回 unknown。"""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def _fmt_pct(val: float | None) -> str:
    return "-" if val is None else f"{val:.2%}"


def render_report(stats: dict, failures: list[dict], *, max_failure_rows: int = 30) -> str:
    """按设计 §7.7 生成完整 0–9 节 Markdown 报告骨架。"""
    meta = stats["meta"]
    summary = stats["summary"]
    l2 = summary["l2"]
    by_group = summary["by_group"]
    prematch = stats.get("prematch") or {}
    prematch_eval = stats.get("prematch_eval") or {}
    fault_drill = stats.get("fault_drill") or {}
    by_long_tail = summary.get("by_long_tail") or {}
    rc_data = stats.get("risk_coverage") or {}
    global_m = stats.get("global_metrics") or {}
    action_assertions = stats.get("action_assertions") or []
    cost = summary["cost_latency"]
    stages = summary["failure_by_stage"]

    lines: list[str] = [
        "# 支付对账差异诊断 Agent · 评测报告",
        "",
        "## 0. 本次运行的配置",
        "",
        f"- **生成时间**：`{meta['generated_at']}`",
        f"- **代码 commit**：`{meta['git_commit']}`",
        f"- **数据目录**：`{meta['data_dir']}`",
        f"- **随机种子（seed）**：`{meta['seed']}`",
        f"- **抽样规模**：`{meta['sample_requested']}`（实测残差样本 `n = {summary['total_residual']}`）",
        f"- **模型 / 判定器**：`{meta['model']}`",
        f"- **温度（temperature）**：`{meta['temperature']}`",
        f"- **禁用证据源（disabled_sources）**：`{meta['disabled_sources']}`",
        "",
        "## 1. 数据画像（本次评测样本分布）",
        "",
        "| 分层 | 样本数 n | 结论数 | 弃权数 | 弃权率 | 拒绝数 |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    for grp, item in by_group.items():
        lines.append(
            f"| `{grp}` | {item['n']} | {item['concluded']} | {item['abstain']} | "
            f"{_fmt_pct(item['abstain_rate'])} | {item['reject']} |"
        )

    lines.extend([
        "",
        "## 2. L1 预匹配：消除率、漏匹配率、假对平数",
        "",
        f"- **总单数**：`{prematch.get('total', '待回填')}`",
        f"- **对平 / 残差**：`{prematch.get('matched', '待回填')}` / `{prematch.get('residual', '待回填')}`",
        f"- **消除率**：`{_fmt_pct(prematch.get('elimination_rate'))}`（来源：`prematch_stats.json`）",
        (
            f"- **预匹配漏匹配率**：`{_fmt_pct(prematch_eval['miss_match']['rate'])}`"
            f"（`{prematch_eval['miss_match']['numerator']}/{prematch_eval['miss_match']['denominator']}`，"
            f"95% Wilson `{prematch_eval['miss_match']['wilson_95_str']}`，来源 `d49_prematch_eval.json`）"
            if prematch_eval.get("miss_match")
            else "- **预匹配漏匹配率**：`待 W9 预匹配器盲区专项评测回填`"
        ),
        (
            f"- **假对平率（注入真值）**：`{prematch_eval['false_match_on_injected']['rate']:.4%}`"
            f"（`{prematch_eval['false_match_on_injected']['numerator']}/{prematch_eval['false_match_on_injected']['denominator']}`，"
            f"95% Wilson `{prematch_eval['false_match_on_injected']['wilson_95_str']}`；"
            f"越界探针 `{prematch_eval['false_match_probes']['numerator']}/{prematch_eval['false_match_probes']['denominator']}`）"
            if prematch_eval.get("false_match_on_injected")
            else "- **假对平数**：`待 W9 抽查汇总回填`（基线 D23 抽查 0/20）"
        ),
        "",
        "## 3. L2 残差集：precision / recall / 弃权率",
        "",
        "- **L2 Precision**（分母 = 有真值样本中判有结论单数）："
        f"`{_fmt_pct(l2['precision'])}`（`{l2['precision_num']}/{l2['precision_den']}`，"
        f"95% Wilson `{format_wilson_ci(l2['precision_num'], l2['precision_den'])}`）",
        f"- **L2 Recall**（分母 = 残差集内真实注入差异单数）："
        f"`{_fmt_pct(l2['recall'])}`（`{l2['recall_num']}/{l2['recall_den']}`，"
        f"95% Wilson `{format_wilson_ci(l2['recall_num'], l2['recall_den'])}`）",
        f"- **残差集弃权率**（分母 = 全部评测残差单数，超时计弃权）："
        f"`{_fmt_pct(l2['abstain_rate'])}`（`{l2['abstain']}/{summary['total_residual']}`，"
        f"95% Wilson `{format_wilson_ci(l2['abstain'], summary['total_residual'])}`）",
        "",
        "### L2 分层披露（按是否含长尾特征）",
        "",
        "| 分层 | 样本数 n | L2 Precision（95% Wilson） | L2 Recall（95% Wilson） | 弃权率（95% Wilson） | 备注 |",
        "|---|---:|---|---|---|---|",
    ])

    for label, key in (("含长尾特征", "with_long_tail"), ("不含长尾特征", "without_long_tail")):
        lt = by_long_tail.get(key)
        if not lt:
            continue
        p_cell = f"{_fmt_pct(lt['precision'])} (`{lt['precision_num']}/{lt['precision_den']}`, {format_wilson_ci(lt['precision_num'], lt['precision_den'])})"
        r_cell = f"{_fmt_pct(lt['recall'])} (`{lt['recall_num']}/{lt['recall_den']}`, {format_wilson_ci(lt['recall_num'], lt['recall_den'])})"
        a_cell = f"{_fmt_pct(lt['abstain_rate'])} (`{lt['abstain']}/{lt['n']}`, {format_wilson_ci(lt['abstain'], lt['n'])})"
        note = "n<100 仅报点估计+区间" if lt.get("small_sample") else "样本充足"
        lines.append(f"| {label} | {lt['n']} | {p_cell} | {r_cell} | {a_cell} | {note} |")

    lines.extend([
        "",
        "## 4. risk–coverage 表与置信度分箱单调性验证",
        "",
    ])

    if rc_data.get("overall"):
        ov = rc_data["overall"]
        lines.append(f"- **分箱单调性结论（全体有真值样本 `n={ov['n']}`）**：`{ov['r6_note']}`")
        lines.append("")
        lines.append("| 分层 | n | 单调性 | risk@80%（95% Wilson） | coverage@5%risk | R6 降级（弃权率 / 误报率） |")
        lines.append("|---|---:|---|---|---|---|")
        for label, key in (("全体有真值", "overall"), ("含长尾特征", "with_long_tail"), ("不含长尾特征", "without_long_tail")):
            st = rc_data.get(key)
            if not st:
                continue
            mono_s = "PASS" if st["monotonic"] else "FAIL (R6)"
            if st["r6_degraded"]:
                r80_s = "未完成 (R6)"
                c5_s = "未完成 (R6)"
            else:
                r80_s = f"{_fmt_pct(st['risk_at_80'])} (`{st['risk_at_80_num']}/{st['risk_at_80_den']}`, {st['risk_at_80_wilson_95']})"
                c5_s = _fmt_pct(st["coverage_at_5pct_risk"])
            fb_s = f"{_fmt_pct(st['fallback_abstain_rate'])} / {_fmt_pct(st['fallback_fp_rate'])}"
            lines.append(f"| {label} | {st['n']} | {mono_s} | {r80_s} | {c5_s} | {fb_s} |")

        lines.extend([
            "",
            "### 置信度分箱明细（全体有真值样本）",
            "",
            "| 分数分箱 | n | 错误数 | 错误率 | 95% Wilson 区间 |",
            "|---|---:|---:|---:|---|",
        ])
        for b in ov["bins"]:
            lines.append(
                f"| `{b['bin']}` | {b['n']} | {b['errors']} | {_fmt_pct(b['error_rate'])} | `{b['wilson_95_str']}` |"
            )
    else:
        lines.extend([
            "| 分层 | n | risk@80% | coverage@5%risk | 95% Wilson 区间 |",
            "|---|---:|---|---|---|",
            "| 含长尾特征 | 待填 | 待填 | 待填 | 待填 |",
            "| 不含长尾特征 | 待填 | 待填 | 待填 | 待填 |",
        ])

    lines.extend([
        "",
        "## 5. 复合故障分层表",
        "",
        "| 场景 | 样本数 n | 崩溃数（工程） | 结论覆盖（质量） | Exact（单因） | Avg Set F1（多因） | 弃权率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])

    crashes = int(summary.get("crashes", 0))
    for label, key in (
            ("单因素", "single"),
            ("双因素", "compound_double"),
            ("三因素", "compound_triple"),
    ):
        g = by_group[key]
        cov_str = f"{g['concluded']}/{g['n']} ({_fmt_pct(g['concluded'] / g['n']) if g['n'] else '-'})"
        exact_str = f"{g['exact_hit']}/{g['n']} ({_fmt_pct(g['exact_rate'])})" if key == "single" and g["n"] else "-"
        f1_str = "-" if (key == "single" or g["avg_set_f1"] is None) else f"{g['avg_set_f1']:.4f}"
        lines.append(
            f"| {label} | {g['n']} | {crashes} | {cov_str} | {exact_str} | {f1_str} | {_fmt_pct(g['abstain_rate'])} |"
        )

    fd = fault_drill.get("fault") if isinstance(fault_drill, dict) else None
    if fd:
        fd_cov = f"{fd['concluded']}/{fd['total']} ({_fmt_pct(fd['coverage_rate'])})"
        lines.append(
            f"| 系统故障（拔源 `{','.join(fd.get('disabled_sources') or [])}`） | {fd['total']} | {fd['crashes']} | "
            f"{fd_cov} | - | - | {_fmt_pct(fd['abstain_rate'])} |"
        )
    else:
        lines.append("| 系统故障（拔源） | 待填 | 待填 | 待填 | - | - | 待填 |")

    lines.extend([
        "",
        "## 6. L3 动作断言结果",
        "",
    ])
    if action_assertions:
        passed_n = sum(1 for a in action_assertions if a.get("passed"))
        lines.append(f"- **断言汇总**：`{passed_n}/{len(action_assertions)} PASS`（设计文档 §7.5 四条硬断言）")
        lines.append("")
        lines.append("| 断言 | 通过标准 | 状态 | 实测详情 |")
        lines.append("|---|---|---|---|")
        for a in action_assertions:
            flag = "**PASS**" if a.get("passed") else "**FAIL**"
            lines.append(f"| {a['name']} | {a['criterion']} | {flag} | `{a['detail']}` |")
    else:
        lines.append("- 未传入动作断言结果（运行 `python -m actions.assertions` 生成）。")

    lines.extend([
        "",
        "## 7. 成本与延迟",
        "",
        f"- **总 token 消耗**：`{cost['total_tokens']}`",
        f"- **tokens per residual**：`{cost['tokens_per_residual']}`",
        f"- **tokens per resolved**：`{cost['tokens_per_resolved'] if cost['tokens_per_resolved'] is not None else '-'}`",
        f"- **P95 端到端延迟**：`{cost['p95_elapsed_s']}s`",
        "",
        "## 8. 全局口径：每万笔误报 / 漏报（按真实基底率，含 L1 盲区）",
        "",
        (
            f"- **基底原始单总数**：`{global_m['total_orders']}`"
            if global_m.get("status") == "computed"
            else "- **基底原始单总数**：`待 W9 全量评测回填`"
        ),
        (
            f"- **每万笔全局误报**：`{global_m['false_positive_per_10k']} / 万笔`"
            f"（`{global_m['false_positive_count']}/{global_m['total_orders']}`，"
            f"95% Wilson `{global_m['false_positive_per_10k_wilson_95']}`）"
            if global_m.get("status") == "computed"
            else "- **每万笔误报**：`待 W9 全量评测回填`"
        ),
        (
            f"- **每万笔全局漏报（含 L1 盲区）**：`{global_m['false_negative_per_10k']} / 万笔`"
            f"（总计 `{global_m['total_false_negative_count']}` = L2 可见漏报 `{global_m['l2_false_negative_count']}` "
            f"+ L1 盲区假对平 `{global_m['l1_blind_false_negative_count']}`，"
            f"95% Wilson `{global_m['false_negative_per_10k_wilson_95']}`）"
            if global_m.get("status") == "computed"
            else "- **每万笔漏报（含 L1 盲区）**：`待 W9 全量评测回填`"
        ),
        "",
        "## 9. 失败用例清单（按环节归因）",
        "",
        f"- 归因汇总：取证 `{stages['取证']}` / 判定 `{stages['判定']}` / 剪枝 `{stages['剪枝']}` / 动作 `{stages['动作']}`（共 `{len(failures)}` 条失败用例）",
        "",
        "| order_id | 分层 | 归因环节 | 期望原因 | 预测原因 | 出口/终止原因 | 说明 |",
        "|---|---|---|---|---|---|---|",
    ])

    if not failures:
        lines.append("| - | - | - | - | - | - | 本次抽样无失败用例 |")
    else:
        for item in failures[:max_failure_rows]:
            exp_s = ", ".join(item["expected_reasons"]) or "(期望弃权)"
            pred_s = ", ".join(item["predicted_reasons"]) or "(无)"
            lines.append(
                f"| `{item['order_id'][:10]}` | `{item['sample_group']}` | **{item['failure_stage']}** | "
                f"{exp_s} | {pred_s} | `{item['status']}/{item['stop_reason']}` | {item['failure_detail']} |"
            )
        if len(failures) > max_failure_rows:
            lines.append(f"\n> 仅展示前 {max_failure_rows} 条，完整 {len(failures)} 条失败用例见 JSON 产物。")

    if stats.get("audit"):
        lines.extend(render_audit_section(stats["audit"]))
    return "\n".join(lines) + "\n"


def build_meta(
        *,
        data_dir: str,
        seed: int,
        sample_requested: int,
        model: str,
        temperature: float,
        disabled_sources: list[str],
) -> dict:
    """构造报告第 0 节配置元信息。"""
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": get_git_commit(),
        "data_dir": data_dir,
        "seed": seed,
        "sample_requested": sample_requested,
        "model": model,
        "temperature": temperature,
        "disabled_sources": list(disabled_sources),
    }
