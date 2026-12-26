"""诊断循环主体：取证 -> 回灌 -> 判定 -> 剪枝，一次只调一个源。

三级出口（设计 §4.5）：
  - conclusion：假设证实且证据完整 → 交 L3 动作层
  - abstain：假设全否 / 证据不足 / 触发四道刹车（步数 / token / 墙钟 / 无进展）→ 转人工并带上下文
  - reject：入参字段非法（单号 null / 负金额 / 空时间）→ 交数据质量队列，不调任何证据源
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pandas as pd

from agent.hypotheses import HYPOTHESES, HYPOTHESIS_BY_KEY, REFUTE, SUPPORT, Hypothesis
from agent.scoring import build_params, load_config, next_source, score_all, source_costs
from tools import TOOLS, EvidenceSources, call_tool

# 三级出口
CONCLUSION = "conclusion"  # 结论 → L3
ABSTAIN = "abstain"  # 弃权 → 人工
REJECT = "reject"  # 拒绝诊断 → 数据质量队列

# 终止原因（把正常弃权、超限弃权、无进展弃权、拒绝诊断在 trace/结果里显式区分开）
STOP_CONCLUDED = "concluded"
STOP_ALL_REFUTED = "all_refuted"
STOP_SOURCES_EXHAUSTED = "sources_exhausted"
STOP_MAX_STEPS = "max_steps"
STOP_TOKEN_BUDGET = "token_budget"
STOP_WALL_TIMEOUT = "wall_timeout"
STOP_NO_PROGRESS = "no_progress"
STOP_INVALID_INPUT = "invalid_input"


@dataclass(frozen=True)
class Episode:
    """一次诊断的结果。trace 每步带打分与假设集演化，供复盘与转人工上下文。"""

    status: str  # conclusion / abstain / reject
    stop_reason: str  # 明确区分正常弃权与超限/无进展弃权
    reasons: tuple[str, ...]  # 命中的假设 key；超过一条 = 多因
    excluded: tuple[str, ...]  # 被证伪剪掉的
    unknown: tuple[str, ...]  # 还在集合里、但证据没拿到的
    missing: tuple[str, ...]  # 缺哪份证据（gap 说明），转人工直接给它
    trace: tuple[dict, ...]
    evidence: dict[str, dict]  # source -> 证据信封，结论要引用证据行
    data_issues: tuple[str, ...] = ()  # 拒绝诊断时的数据质量问题清单
    tokens_used: int = 0
    elapsed_s: float = 0.0

    def handoff_context(self) -> dict:
        """组装转人工上下文（设计 §4.5）：已排除假设 + 已取证据 + 缺哪份证据 + 建议查什么。

        让人工接手时不用从头查三账；弃权是正常业务出口，不是错误。
        """
        suggested: list[str] = []
        if self.missing:
            suggested.append(f"补齐缺失证据源：{'; '.join(self.missing)}")

        # 若因步数/token/墙钟提前刹车，把未决假设对应的未查源直接指给人工
        untried_sources = sorted({
            HYPOTHESIS_BY_KEY[key].source
            for key in self.unknown
            if key in HYPOTHESIS_BY_KEY and HYPOTHESIS_BY_KEY[key].source not in self.evidence
        })
        if untried_sources:
            suggested.append(f"继续核查未调用证据源：{', '.join(untried_sources)}")

        if self.stop_reason == STOP_ALL_REFUTED:
            suggested.append("6 类已知假设已全部排除，建议排查长尾/未建模差异（如精度截断、汇兑尾差、部分退款）")
        elif self.stop_reason == STOP_NO_PROGRESS:
            suggested.append("循环连续无进展，建议人工复核重复调用的证据源与原始账目")

        return {
            "status": self.status,
            "stop_reason": self.stop_reason,
            "excluded": [
                {"key": key, "name": HYPOTHESIS_BY_KEY[key].name}
                for key in self.excluded
                if key in HYPOTHESIS_BY_KEY
            ],
            "confirmed_so_far": list(self.reasons),
            "unknown": list(self.unknown),
            "collected_evidence": {
                source: {"status": env.get("status"), "data": env.get("data")}
                for source, env in self.evidence.items()
            },
            "missing_evidence": list(self.missing),
            "suggested_checks": suggested,
        }


def _is_missing(value: object) -> bool:
    """value 是否缺失"""
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _is_valid_timestamp(value: object) -> bool:
    """合法日期 / 时间判断"""
    if _is_missing(value) or (isinstance(value, str) and not value.strip()):
        return False
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return False
    return not pd.isna(ts)


def validate_row(row: dict) -> list[str]:
    """入参字段合法性校验（设计 §4.5）：单号 null / 负金额 / 空时间 → 拒绝诊断。

    允许合法的数据缺口（如 gap_no_items 缺 receivable_cents、gap_no_payment 缺 pay_date），
    避免把本该进诊断/弃权的残差单误拒。
    """
    issues: list[str] = []

    oid = row.get("order_id")
    if _is_missing(oid) or not isinstance(oid, str) or not oid.strip():
        issues.append("order_id 缺失或为空")

    if not _is_valid_timestamp(row.get("order_date")):
        issues.append("order_date 为空或时间格式非法")

    if bool(row.get("has_payment", False)) and not _is_valid_timestamp(row.get("pay_date")):
        issues.append("has_payment=True 但 pay_date 为空或时间格式非法")

    for time_col in ("pay_date", "entry_date"):
        val = row.get(time_col)
        if not _is_missing(val) and not _is_valid_timestamp(val):
            issues.append(f"{time_col} 时间格式非法: {val!r}")

    for amount_col in ("receivable_cents", "received_cents", "amount_cents"):
        val = row.get(amount_col)
        if _is_missing(val):
            continue
        if isinstance(val, bool):
            issues.append(f"{amount_col} 非法布尔值: {val!r}")
            continue
        try:
            cents = int(val)
        except (TypeError, ValueError):
            issues.append(f"{amount_col} 非整数: {val!r}")
            continue
        if cents < 0:
            issues.append(f"{amount_col} 为负金额: {cents}")

    return issues


def _estimate_tokens(envelope: dict) -> int:
    """估算单轮证据消耗的 token；若信封已带真实 usage.total_tokens 则优先采用。"""
    usage = envelope.get("usage")
    if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
        return max(0, usage["total_tokens"])
    raw = json.dumps(envelope, ensure_ascii=False, default=str)
    return max(1, len(raw) // 4)


def _args_for(source: str, row: dict) -> dict:
    """证据源入参：四个按单查，批次按日查（拿这笔单自己的入账日）。"""
    if source == "get_batch_meta":
        return {"date": str(pd.Timestamp(row["entry_date"]).date())}
    return {"order_id": row["order_id"]}


def run_episode(
        row: dict,
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
        max_steps: int | None = None,
        max_tokens: int | None = None,
        max_wall_seconds: float | None = None,
        no_progress_rounds: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        token_counter: Callable[[dict], int] = _estimate_tokens,
        source_selector: Callable[[list[Hypothesis], tuple[str, ...]], str | None] | None = None,
        on_step: Callable[[dict], None] | None = None,
        checkpoint: dict | None = None,
) -> Episode:
    """跑一笔单的完整取证循环。

    外部依赖全部可注入（call / clock / token_counter / source_selector），
    单测无需 sleep、无需真实数据或 LLM 即可精确覆盖四道刹车与无进展分支。
    """
    issues = validate_row(row)
    if issues:
        return Episode(
            status=REJECT,
            stop_reason=STOP_INVALID_INPUT,
            reasons=(),
            excluded=(),
            unknown=tuple(h.key for h in HYPOTHESES),
            missing=(),
            trace=(),
            evidence={},
            data_issues=tuple(issues),
        )

    costs = source_costs()
    step_limit = int(max_steps if max_steps is not None else cfg["max_steps"])
    token_limit = int(max_tokens if max_tokens is not None else cfg["max_tokens"])
    wall_limit = float(max_wall_seconds if max_wall_seconds is not None else cfg["max_wall_seconds"])
    no_progress_limit = int(
        no_progress_rounds if no_progress_rounds is not None else cfg["no_progress_rounds"]
    )
    default_availability = float(cfg["default_availability"])
    selector = source_selector or (lambda ranked, tried: next_source(ranked, tried=tried))

    if checkpoint:
        # 从断点快照还原进度：跳过已调过的证据源，直接从第 len(trace)+1 跳继续
        remaining = [HYPOTHESIS_BY_KEY[k] for k in checkpoint.get("remaining", []) if k in HYPOTHESIS_BY_KEY]
        tried = list(checkpoint.get("tried", []))
        availability = {str(k): float(v) for k, v in (checkpoint.get("availability") or {}).items()}
        evidence = dict(checkpoint.get("evidence") or {})
        conclusions = list(checkpoint.get("conclusions", []))
        excluded = list(checkpoint.get("excluded", []))
        missing = list(checkpoint.get("missing", []))
        trace = list(checkpoint.get("trace", []))
        tokens_used = int(checkpoint.get("tokens_used", 0))
    else:
        remaining = list(HYPOTHESES)  # 未决假设
        tried = []  # 调过的源（按顺序）
        availability = {}  # 源级可得性：gap 一次就打折
        evidence = {}
        conclusions = []
        excluded = []
        missing = []
        trace = []
        tokens_used = 0

    status = ABSTAIN
    stop_reason = ""
    started_at = clock()
    last_progress: tuple[str, tuple[str, ...]] | None = None
    same_progress_streak = 0

    # 若中断发生在最后一跳刚写完 checkpoint 之后，直接收口不再多调任何工具
    already_done = False
    # 已有结论或全被证伪
    if checkpoint and not remaining:
        status = CONCLUSION if conclusions else ABSTAIN
        stop_reason = STOP_CONCLUDED if conclusions else STOP_ALL_REFUTED
        already_done = True
    # 剩余假设全部只能靠已经试过的源来判
    elif checkpoint and conclusions and all(h.source in tried for h in remaining):
        status = CONCLUSION
        stop_reason = STOP_CONCLUDED
        already_done = True

    while not already_done and len(trace) < step_limit:
        if clock() - started_at > wall_limit:
            status = ABSTAIN
            stop_reason = STOP_WALL_TIMEOUT
            break

        scored = score_all(
            remaining,
            prior_gain=cfg["prior_gain"],
            costs=costs,
            availability=availability,
            boost=cfg["reason_boost"],
            reason=row.get("reason"),
            default_availability=default_availability,
        )
        ranked = [hypothesis for hypothesis, _ in scored]
        source = selector(ranked, tuple(tried))
        if source is None:
            if conclusions:
                status = CONCLUSION
                stop_reason = STOP_CONCLUDED
            else:  # 能用的源都试过了，剩下的假设没证据可判 → 弃权
                status = ABSTAIN
                stop_reason = STOP_SOURCES_EXHAUSTED
            break

        call_args = _args_for(source, row)
        envelope = call(source, call_args)
        tokens_used += int(token_counter(envelope))
        elapsed_s = max(0.0, clock() - started_at)

        tried.append(source)
        evidence[source] = envelope

        # 一次取证，喂给它服务的那几条假设（而不是只判排第一的那条）
        verdicts: dict[str, str] = {}  # key -> Verdict
        basis: dict[str, dict] = {}  # key -> 判定依据（字段 + 规则），供 JSONL trace 事后重放
        for hypothesis in list(remaining):
            if hypothesis.source != source:
                continue
            verdict = hypothesis.judge(envelope, {"row": row, "params": params})
            verdicts[hypothesis.key] = verdict
            basis[hypothesis.key] = {
                "verdict": verdict,
                "fields": list(hypothesis.fields),
                "rule": hypothesis.describe,
            }
            if verdict == SUPPORT:
                conclusions.append(hypothesis.key)
                remaining.remove(hypothesis)
            elif verdict == REFUTE:
                excluded.append(hypothesis.key)
                remaining.remove(hypothesis)
            # unknown：留在集合里；源已试过，下一轮自然换源

        # gap 证据缺口 / error 参数不合法情况
        if envelope.get("status") != "ok":
            availability[source] = float(params["availability_after_gap"])
            missing.append(f"{source}: {envelope.get('what_is_missing', '证据不可用')}")

        trace.append({
            "step": len(trace) + 1,
            "scores": {h.key: round(val, 3) for h, val in scored},
            "source": source,
            "args": call_args,
            "tool_status": envelope.get("status", "unknown"),
            "verdicts": verdicts,
            "basis": basis,
            "remaining": [h.key for h in remaining],
            "conclusions": list(conclusions),
            "excluded": list(excluded),
            "tokens_used": tokens_used,
            "elapsed_s": round(elapsed_s, 4),
        })

        if on_step is not None:
            # 每轮取证与剪枝后立即吐出可序列化进度快照，供 SQLite checkpoint 落盘
            on_step({
                "step": len(trace),
                "remaining": [h.key for h in remaining],
                "tried": list(tried),
                "availability": dict(availability),
                "evidence": dict(evidence),
                "conclusions": list(conclusions),
                "excluded": list(excluded),
                "missing": list(missing),
                "trace": list(trace),
                "tokens_used": tokens_used,
            })

        # 无进展判定（设计 §4.4）：连续 N 轮调用同一证据源且结论不变 → 强制弃权
        progress_sig = (source, tuple(conclusions))
        if progress_sig == last_progress:
            same_progress_streak += 1
        else:
            last_progress = progress_sig
            same_progress_streak = 1
        if same_progress_streak >= no_progress_limit:
            status = ABSTAIN
            stop_reason = STOP_NO_PROGRESS
            break

        # token 预算与墙钟刹车
        if tokens_used > token_limit:
            status = ABSTAIN
            stop_reason = STOP_TOKEN_BUDGET
            break
        if elapsed_s > wall_limit:
            status = ABSTAIN
            stop_reason = STOP_WALL_TIMEOUT
            break

        # 正常收口
        if not remaining:
            if conclusions:
                status = CONCLUSION
                stop_reason = STOP_CONCLUDED
            else:
                status = ABSTAIN
                stop_reason = STOP_ALL_REFUTED
            break
        # 有结论、且剩下的假设都只能靠已试过的源判 → 收口（否则会把源全跑一遍）
        if conclusions and all(h.source in tried for h in remaining):
            status = CONCLUSION
            stop_reason = STOP_CONCLUDED
            break

    if not stop_reason:
        status = ABSTAIN
        stop_reason = STOP_MAX_STEPS

    return Episode(
        status=status,
        stop_reason=stop_reason,
        reasons=tuple(conclusions),
        excluded=tuple(excluded),
        unknown=tuple(h.key for h in remaining),
        missing=tuple(missing),
        trace=tuple(trace),
        evidence=evidence,
        tokens_used=tokens_used,
        elapsed_s=round(max(0.0, clock() - started_at), 4),
    )


def render(episode: Episode) -> str:
    """把 trace 摊成人能读的多行文本：每轮展示 打分 → 取证 → 判定 → 剪枝 → 出口。"""
    lines: list[str] = []
    for step in episode.trace:
        scores = "，".join(f"{k}={v}" for k, v in step.get("scores", {}).items())
        verdicts = "，".join(f"{key}={value}" for key, value in step["verdicts"].items()) or "（无同源假设）"
        lines.append(f"第 {step['step']} 轮：{step['source']} → {verdicts}")
        if scores:
            lines.append(f"    打分：{scores}")
        lines.append(f"    剩余 {len(step['remaining'])}：{', '.join(step['remaining']) or '空'}")
        lines.append(f"    已排除：{', '.join(step['excluded']) or '无'}")

    if episode.status == CONCLUSION:
        lines.append(f"结论：{' + '.join(episode.reasons)}（→ L3）")
        lines.append(f"证据源：{', '.join(episode.evidence)}")
    elif episode.status == REJECT:
        lines.append(f"拒绝诊断（→ 数据质量队列，原因：{episode.stop_reason}）：{'; '.join(episode.data_issues)}")
    else:
        ctx = episode.handoff_context()
        collected = ", ".join(
            f"{src}({info['status']})" for src, info in ctx["collected_evidence"].items()
        ) or "无"
        lines.append(
            f"弃权（→ 人工，原因：{episode.stop_reason}）："
            f"已排除 {', '.join(episode.excluded) or '无'}；已证实 {', '.join(episode.reasons) or '无'}"
        )
        lines.append(f"已取证据：{collected}")
        lines.append(f"缺证据：{'; '.join(episode.missing) or '无'}")
        lines.append(f"建议查：{'；'.join(ctx['suggested_checks']) or '人工复核三账原始记录'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """对一笔残差单跑一遍循环，打印每轮假设集演化（demo 与手工排障入口）。"""
    parser = argparse.ArgumentParser(description="诊断循环：单笔残差单跑一遍")
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--data", type=Path, default=Path("data/injected"))
    args = parser.parse_args(argv)

    residual_path = args.data / "residual.parquet"
    if not residual_path.exists():
        print(f"[loop] 找不到 {residual_path}，先跑 python -m pipeline.prematch --data {args.data}")
        return 1

    residual = pd.read_parquet(residual_path)
    matched = residual.loc[residual["order_id"] == args.order_id]
    if matched.empty:
        print(f"[loop] {args.order_id} 不在残差集里（只有残差单才进诊断）")
        return 1
    row = matched.iloc[0].to_dict()

    cfg = load_config()
    params = build_params(cfg)
    sources = EvidenceSources(args.data)

    episode = run_episode(
        row,
        cfg=cfg,
        params=params,
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )
    print(render(episode))
    if episode.status == CONCLUSION:
        return 0
    if episode.status == REJECT:
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
