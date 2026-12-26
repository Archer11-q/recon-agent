"""本地 JSONL trace 雏形（设计文档 §8.2：W8 接 Langfuse 前的本地方案）。

span 粒度：run > step > tool_call
必填标签：retry / degraded / gap / abstain（支持按标签快速过滤并事后重放完整决策过程）
脱敏口径（$8.3）：customer_id 只记录 SHA-256 前 8 位，不写原文。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agent.loop import (
    ABSTAIN,
    CONCLUSION,
    REJECT,
    STOP_MAX_STEPS,
    STOP_NO_PROGRESS,
    STOP_TOKEN_BUDGET,
    STOP_WALL_TIMEOUT,
    Episode,
)

# 触发四道刹车提前中断均视为降级（degraded）
DEGRADED_REASONS = {
    STOP_MAX_STEPS,
    STOP_TOKEN_BUDGET,
    STOP_WALL_TIMEOUT,
    STOP_NO_PROGRESS,
}


def mask_customer_id(customer_id: object) -> str | None:
    """客户 ID 脱敏：只保留 hash 前 8 位（设计 §8.3）。"""
    if customer_id is None:
        return None
    text = str(customer_id).strip()
    if not text or text.lower() in {"nan", "none", "<na>"}:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def episode_to_spans(run_id: str, row: dict, episode: Episode) -> list[dict]:
    """把一次 Episode 展开为 run / step / tool_call 三层 JSONL 记录。"""
    order_id = str(row.get("order_id", ""))
    spans: list[dict] = []  # 最终写进 JSONL 的所有记录
    run_tags: set[str] = set()  # 整笔单的标签集合
    seen_sources: set[str] = set()  # 已经调用过的源名

    prev_tokens = 0
    for step in episode.trace:
        source = step["source"]
        tool_status = step.get("tool_status") or episode.evidence.get(source, {}).get("status", "unknown")
        cum_tokens = int(step.get("tokens_used", prev_tokens))
        step_tokens = max(0, cum_tokens - prev_tokens)
        prev_tokens = cum_tokens

        step_tags: list[str] = []
        if tool_status == "gap":
            step_tags.append("gap")
        if source in seen_sources:
            step_tags.append("retry")
        seen_sources.add(source)
        run_tags.update(step_tags)

        # 子 span：工具调用
        spans.append({
            "span_type": "tool_call",
            "run_id": run_id,
            "order_id": order_id,
            "step": step["step"],
            "tool": source,
            "args": step.get("args", {}),
            "tool_status": tool_status,
            "tags": step_tags,
        })

        # 子 span ②：单步决策 / LLM 调用（输入打分+证据源，输出判定依据与本步 token 消耗）
        spans.append({
            "span_type": "llm_call",
            "run_id": run_id,
            "order_id": order_id,
            "step": step["step"],
            "model": "rule-judge-v1",
            "input": {"scores": step.get("scores", {}), "source": source, "tool_status": tool_status},
            "output": {"verdicts": step.get("verdicts", {}), "basis": step.get("basis", {})},
            "step_tokens": step_tokens,
            "tokens_used": cum_tokens,
            "tags": step_tags,
        })

        # 中层 span：单轮假设演化 + 判定依据
        spans.append({
            "span_type": "step",
            "run_id": run_id,
            "order_id": order_id,
            "step": step["step"],
            "scores": step.get("scores", {}),
            "source": source,
            "verdicts": step.get("verdicts", {}),
            "basis": step.get("basis", {}),
            "remaining": step.get("remaining", []),
            "conclusions": step.get("conclusions", []),
            "excluded": step.get("excluded", []),
            "step_tokens": step_tokens,
            "tokens_used": cum_tokens,
            "elapsed_s": step.get("elapsed_s", 0.0),
            "tags": step_tags,
        })

    if episode.missing:
        run_tags.add("gap")
    if episode.status == ABSTAIN:
        run_tags.add("abstain")
    if episode.stop_reason in DEGRADED_REASONS:
        run_tags.add("degraded")

    # 顶层 span：整笔诊断汇总
    run_span: dict = {
        "span_type": "run",
        "run_id": run_id,
        "order_id": order_id,
        "customer_hash": mask_customer_id(row.get("customer_id")),
        "prematch_reason": row.get("reason"),
        "status": episode.status,
        "stop_reason": episode.stop_reason,
        "reasons": list(episode.reasons),
        "excluded": list(episode.excluded),
        "unknown": list(episode.unknown),
        "missing": list(episode.missing),
        "data_issues": list(episode.data_issues),
        "steps": len(episode.trace),
        "tokens_used": episode.tokens_used,
        "elapsed_s": episode.elapsed_s,
        "tags": sorted(run_tags),
    }
    if episode.status == ABSTAIN:
        run_span["handoff_context"] = episode.handoff_context()
    spans.append(run_span)
    return spans


def write_trace(path: Path, spans: list[dict], *, append: bool = True) -> None:
    """按 JSONL 写入 trace，父目录自动创建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as fh:
        for record in spans:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def load_trace(path: Path) -> list[dict]:
    """读取 trace 文件：同时兼容标准 .jsonl 与 Langfuse 降级生成的缩进 dict .json。"""
    if not path.exists():
        raise FileNotFoundError(f"找不到 trace 文件：{path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []

    if path.suffix.lower() == ".json":
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            records: list[dict] = []
            for run_id, node in parsed.items():
                if not isinstance(node, dict):
                    continue
                run_rec = {k: v for k, v in node.items() if k != "steps_detail"}
                run_rec.setdefault("span_type", "run")
                run_rec.setdefault("run_id", run_id)
                for st in node.get("steps_detail") or []:
                    tool = st.get("tool_call") or {}
                    llm = st.get("llm_call") or {}
                    if tool:
                        records.append(tool)
                    if llm:
                        records.append(llm)
                    records.append({
                        "span_type": "step",
                        "run_id": run_rec["run_id"],
                        "order_id": run_rec.get("order_id", ""),
                        "step": st["step"],
                        "scores": st.get("scores", {}),
                        "source": st.get("source") or tool.get("tool", ""),
                        "verdicts": st.get("verdicts", {}),
                        "basis": st.get("basis") or (llm.get("output") or {}).get("basis", {}),
                        "remaining": st.get("remaining", []),
                        "excluded": st.get("excluded", []),
                        "step_tokens": st.get("step_tokens", 0),
                        "tokens_used": st.get("tokens_used", 0),
                        "elapsed_s": st.get("elapsed_s", 0.0),
                        "tags": st.get("tags", []),
                    })
                records.append(run_rec)
            return records

    return [json.loads(line) for line in text.splitlines() if line.strip()]

def filter_runs_by_tag(records: list[dict], tag: str) -> list[str]:
    """按标签筛选命中的 run_id（如 tag='abstain' / 'gap' / 'degraded'）。"""
    return [
        rec["run_id"]
        for rec in records
        if rec.get("span_type") == "run" and tag in (rec.get("tags") or [])
    ]


def replay_run(records: list[dict], run_id: str) -> str:
    """事后重放单笔 run 的完整决策过程（不依赖原始数据快照，只读 JSONL）。"""
    group = [rec for rec in records if rec.get("run_id") == run_id]
    if not group:
        return f"[replay] 找不到 run_id={run_id}"

    run_span = next((rec for rec in group if rec.get("span_type") == "run"), None)
    tool_by_step = {
        rec["step"]: rec for rec in group if rec.get("span_type") == "tool_call"
    }
    steps = sorted(
        (rec for rec in group if rec.get("span_type") == "step"),
        key=lambda rec: rec["step"],
    )

    lines: list[str] = []
    if run_span:
        lines.append(
            f"=== 回放 run={run_id} | order={run_span['order_id']} "
            f"| customer={run_span.get('customer_hash') or '-'} "
            f"| tags={run_span.get('tags', [])} ==="
        )

    for step in steps:
        tool = tool_by_step.get(step["step"], {})
        scores = "，".join(f"{k}={v}" for k, v in step.get("scores", {}).items())
        step_tags = step.get("tags") or []
        tag_str = f" | tags={step_tags}" if step_tags else ""
        lines.append(
            f"第 {step['step']} 轮：调用 {step['source']}({tool.get('args', {})}) "
            f"→ status={tool.get('tool_status', 'unknown')} "
            f"| tokens=+{step.get('step_tokens', 0)} | {step.get('elapsed_s', 0.0):.3f}s{tag_str}"
        )
        if scores:
            lines.append(f"    打分：{scores}")
        for key, info in step.get("basis", {}).items():
            lines.append(
                f"    判定 {key}={info['verdict']} | 依据：{info['rule']} | 字段：{', '.join(info['fields'])}"
            )
        lines.append(
            f"    剩余：{', '.join(step.get('remaining', [])) or '空'} | "
            f"已排除：{', '.join(step.get('excluded', [])) or '无'}"
        )

    if run_span:
        status = run_span["status"]
        if status == CONCLUSION:
            lines.append(f"出口：结论（{' + '.join(run_span['reasons'])}）")
        elif status == REJECT:
            lines.append(f"出口：拒绝诊断（{run_span['stop_reason']}）| {'; '.join(run_span['data_issues'])}")
        else:
            ctx = run_span.get("handoff_context") or {}
            lines.append(
                f"出口：弃权（{run_span['stop_reason']}）| 已排除 {', '.join(run_span['excluded']) or '无'}"
            )
            lines.append(f"    缺证据：{'; '.join(run_span['missing']) or '无'}")
            lines.append(f"    建议查：{'；'.join(ctx.get('suggested_checks', [])) or '人工复核'}")

    return "\n".join(lines)
