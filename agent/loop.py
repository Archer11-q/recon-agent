"""诊断循环主体：取证 -> 回灌 -> 判定 -> 剪枝，一次只调一个源。

目前先使用手写循环骨架：状态 4，动作 4，手写每一步都能单测，也可以控制每轮打印假设集状态；
待后续需要实现断电恢复再引用 LangGraph 依赖，把 step() 搬进 StateGraph 即可。

一次取证的复用：一次 get_payments 同时判 4 条假设（跨日订单 / 组合支付 / 分期手续费 / 重复扣款），
所以这里按 **源**循环、按“同源假设”批量判定，不是一条假设调用一次工具。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pandas as pd

from agent.hypotheses import HYPOTHESES, REFUTE, SUPPORT
from agent.scoring import build_params, load_config, next_source, rank, source_costs
from tools import TOOLS, EvidenceSources, call_tool

CONCLUSION = "conclusion"  # 结论
ABSTAIN = "abstain"  # 弃权


@dataclass(frozen=True)
class Episode:
    """一次诊断的结果。trace 每步都带当时的假设集状态，用于复盘与弃权上下文。"""

    status: str  # conclusion / abstain
    reasons: tuple[str, ...]  # 命中的假设 key；超过一条 = 多因
    excluded: tuple[str, ...]  # 被证伪剪掉的
    unknown: tuple[str, ...]  # 还在集合里、但证据没拿到的
    missing: tuple[str, ...]  # 缺哪份证据（gap 说明），转人工直接给它
    trace: tuple[dict, ...]
    evidence: dict[str, dict]  # source -> 证据信封，结论要引用证据行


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
) -> Episode:
    """跑一笔单的完整取证循环。

    `call(source, args)` 是唯一的外部依赖，测试里换成假函数即可，不需要真数据快照。
    """
    costs = source_costs()
    limit = int(max_steps if max_steps is not None else cfg["max_steps"])
    default_availability = float(cfg["default_availability"])

    remaining = list(HYPOTHESES)  # 未决假设
    tried: list[str] = []  # 调过的源（按顺序）
    availability: dict[str, float] = {}  # 源级可得性：gap 一次就打折
    evidence: dict[str, dict] = {}
    conclusions: list[str] = []
    excluded: list[str] = []
    missing: list[str] = []
    trace: list[dict] = []
    status = ABSTAIN

    while len(trace) < limit:
        ranked = rank(
            remaining,
            prior_gain=cfg["prior_gain"],
            costs=costs,
            availability=availability,
            boost=cfg["reason_boost"],
            reason=row.get("reason"),
            default_availability=default_availability,
        )
        source = next_source(ranked, tried=tuple(tried))
        if source is None:
            break  # 能用的源都试过了，剩下的假设没证据可判 → 弃权

        envelope = call(source, _args_for(source, row))
        tried.append(source)
        evidence[source] = envelope

        # 一次取证，喂给它服务的那几条假设（而不是只判排第一的那条）
        verdicts: dict[str, str] = {}  # key -> Verdict
        for hypothesis in list(remaining):
            if hypothesis.source != source:
                continue
            verdict = hypothesis.judge(envelope, {"row": row, "params": params})
            verdicts[hypothesis.key] = verdict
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
            "source": source,
            "verdicts": verdicts,
            "remaining": [h.key for h in remaining],
            "conclusions": list(conclusions),
            "excluded": list(excluded),
        })

        if not remaining:
            status = CONCLUSION if conclusions else ABSTAIN
            break
        # 有结论、且剩下的假设都只能靠已试过的源判 → 收口（否则会把源全跑一遍）
        if conclusions and all(h.source in tried for h in remaining):
            status = CONCLUSION
            break

    return Episode(
        status=status,
        reasons=tuple(conclusions),
        excluded=tuple(excluded),
        unknown=tuple(h.key for h in remaining),
        missing=tuple(missing),
        trace=tuple(trace),
        evidence=evidence,
    )


def render(episode: Episode) -> str:
    """把 trace 摊成人能读的多行文本：每轮一行选择 + 一行剩余假设集。"""
    lines: list[str] = []
    for step in episode.trace:
        verdicts = "，".join(f"{key}={value}" for key, value in step["verdicts"].items()) or "（无同源假设）"
        lines.append(f"第 {step['step']} 轮：{step['source']} → {verdicts}")
        lines.append(f"    剩余 {len(step['remaining'])}：{', '.join(step['remaining']) or '空'}")
        lines.append(f"    已排除：{', '.join(step['excluded']) or '无'}")

    if episode.status == CONCLUSION:
        lines.append(f"结论：{' + '.join(episode.reasons)}")
        lines.append(f"证据源：{', '.join(episode.evidence)}")
    else:
        lines.append(f"弃权：已排除 {', '.join(episode.excluded) or '无'}；已证实 {', '.join(episode.reasons) or '无'}")
        lines.append(f"缺证据：{'; '.join(episode.missing) or '无'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """对一笔残差单跑一遍循环，打印每轮状态（判断'能不能收敛'用它，不用写脚本）。"""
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
    return 0 if episode.status == CONCLUSION else 2


if __name__ == "__main__":
    raise SystemExit(main())
