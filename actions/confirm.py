"""二次确认两段式编排与 CLI（设计文档 §4.7）。

流程：生成 pending 动作落库 -> 人工确认（CLI 交互或 --yes/--no） -> 执行或拒绝。
拒绝语义：账本零变动，任务状态标记为 partial_completed（诊断已完成，调账未执行）并如实上报。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from actions.idempotency import ActionResult, PendingAction, cents_to_decimal
from actions.ledger import MockLedger

TASK_COMPLETED = "completed"
TASK_PARTIAL_COMPLETED = "partial_completed"
TASK_ROLLED_BACK = "rolled_back"

@dataclass(frozen=True)
class ConfirmOutcome:
    """两段式确认后的任务级回执，区分「全部完成 / 部分完成 / 回滚告警」。"""

    task_status: str
    action_result: ActionResult
    report: str


def run_two_phase(
        ledger: MockLedger,
        action: PendingAction,
        *,
        approved: bool,
        expected_balance_cents: int | None = None,
        reject_reason: str = "",
) -> ConfirmOutcome:
    """执行完整两段式：submit_pending → confirm，并生成结构化任务状态与上报文案。"""
    ledger.submit_pending(action)
    res = ledger.confirm(
        action.idempotency_key,
        approved=approved,
        expected_balance_cents=expected_balance_cents,
        reject_reason=reject_reason,
    )
    amount_str = f"{cents_to_decimal(action.amount_cents):.2f}"

    if res.status == "executed":
        report = (
            f"[{TASK_COMPLETED}] 已确认并落账：{action.action_type} {amount_str} "
            f"→ {action.target_ledger}（executed={res.executed}, balance_cents={res.balance_cents}）"
        )
        return ConfirmOutcome(task_status=TASK_COMPLETED, action_result=res, report=report)

    if res.status == "rejected":
        report = (
            f"[{TASK_PARTIAL_COMPLETED}] 诊断已完成，但动作被人工拒绝，账本未变动："
            f"{action.action_type} {amount_str} → {action.target_ledger}（{res.alert}）"
        )
        return ConfirmOutcome(task_status=TASK_PARTIAL_COMPLETED, action_result=res, report=report)

    report = (
        f"[{TASK_ROLLED_BACK}] 后置账平校验失败，事务已回滚，余额维持 {res.balance_cents} 分（{res.alert}）"
    )
    return ConfirmOutcome(task_status=TASK_ROLLED_BACK, action_result=res, report=report)


def _format_pending(item: dict, current_balance_cents: int) -> str:
    """把待确认动作渲染为人工可读的摘要卡片，避免盲审幂等键。"""
    amt = cents_to_decimal(int(item["amount_cents"]))
    bal = (Decimal(current_balance_cents) / Decimal(100)).quantize(Decimal("0.01"))
    direction = "补记(post)" if item["action_type"] == "post" else "冲正(reverse)"
    return "\n".join([
        "--- 待确认动作明细 ---",
        f"  幂等键  : {item['idempotency_key']}",
        f"  差异单  : {item['diff_id']}  |  订单号: {item['order_id']}",
        f"  动作    : {direction}  {amt:.2f}  →  {item['target_ledger']}",
        f"  当前余额: {bal}（{current_balance_cents} 分）",
        f"  诊断原因: {item['reason'] or '未填写'}",
        f"  创建时间: {item['created_at']}",
        "----------------------",
    ])


def main(argv: list[str] | None = None) -> int:
    """人工二次确认 CLI：列出 pending 动作，或在确认前展示完整明细再执行/拒绝。"""
    parser = argparse.ArgumentParser(description="动作层二次确认 CLI（设计 §4.7）")
    parser.add_argument("--db", type=Path, required=True, help="SQLite mock 账本路径")
    parser.add_argument("--key", help="指定待确认的 idempotency_key（省略则列出全部 pending）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--yes", action="store_true", help="非交互直接确认执行")
    group.add_argument("--no", action="store_true", help="非交互直接拒绝（转 partial_completed）")
    parser.add_argument("--reason", default="", help="拒绝原因（--no 时附带上报）")
    args = parser.parse_args(argv)

    with MockLedger(args.db) as ledger:
        pending = ledger.list_pending()
        if not args.key:
            if not pending:
                print("[confirm] 当前没有 pending 动作")
                return 0
            for item in pending:
                amt = cents_to_decimal(int(item["amount_cents"]))
                print(
                    f"key={item['idempotency_key'][:12]}... | order={item['order_id'][:8]} "
                    f"| {item['action_type']} {amt:.2f} → {item['target_ledger']} | reason={item['reason']}"
                )
            return 0

        target = next((item for item in pending if item["idempotency_key"] == args.key), None)
        if target is not None:
            # 确认前必须先把订单、方向、金额、目标账本、当前余额和原因展示给人工
            cur_bal = ledger.recompute_balance(str(target["order_id"]), str(target["target_ledger"]))
            print(_format_pending(target, cur_bal))
        elif not args.yes and not args.no:
            print(f"[confirm] 未找到待确认(pending)动作：{args.key}（可能不存在或已处理）")
            return 1

        if args.yes:
            approved = True
        elif args.no:
            approved = False
        else:
            answer = input("确认执行以上动作？[y/N]: ").strip().lower()
            approved = answer in ("y", "yes")

        try:
            res = ledger.confirm(args.key, approved=approved, reject_reason=args.reason)
        except KeyError as exc:
            print(f"[confirm] {exc}")
            return 1

        if res.status == "executed":
            print(f"[{TASK_COMPLETED}] executed={res.executed}, balance_cents={res.balance_cents}")
            return 0
        if res.status == "rejected":
            print(f"[{TASK_PARTIAL_COMPLETED}] 动作已拒绝，账本未变动：{res.alert}")
            return 2
        print(f"[{TASK_ROLLED_BACK}] 后置校验失败已回滚：{res.alert}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())