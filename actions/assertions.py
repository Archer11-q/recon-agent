"""动作断言集（设计文档 §7.5）：证明 L3 动作副作用真实可控，并可导出为 W9 评测报告 §6 小节。

四条断言：
    1. 幂等：同一 pending 提交 5 次，入账次数恒为 1，第 2-5 次 executed=False
    2. 方向：补记类和冲正类映射 100% 正确（错一条即视为 bug）
    3. 金额：Decimal 精确比对，误差严格 == Decimal（“0.00”）（非 < 0.01）
    4. 后置校验：执行后重算账平，不平必须回滚并触发告警
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from actions.idempotency import POST, REVERSE, PendingAction, cents_to_decimal
from actions.ledger import MockLedger
from actions.planner import plan_action

OID = "e481f51cbdc54678b7cc49136f2d6af7"


@dataclass(frozen=True)
class AssertionReport:
    """单条动作断言的结构化结果，可直接序列化 JSON 或渲染 Markdown 表格。"""

    name: str
    passed: bool
    criterion: str
    detail: str


def assert_idempotency(db_path: Path | str = ":memory:") -> AssertionReport:
    """断言① 幂等：同一 pending 连提 5 次，入账次数恒为 1。"""
    action = PendingAction.create(
        diff_id="assert-idem-001",
        order_id=OID,
        action_type=REVERSE,
        amount_cents=6894,
        target_ledger="gl_ledger",
        reason="refund_not_posted",
    )
    with MockLedger(db_path) as ledger:
        ledger.seed_account(OID, "gl_ledger", 22980)
        results = [ledger.execute(action, expected_balance_cents=16086) for _ in range(5)]
        cnt = ledger.execution_count(idempotency_key=action.idempotency_key)

    ok = (
            cnt == 1
            and results[0].executed is True
            and all(r.executed is False for r in results[1:])
            and all(r.balance_cents == 16086 for r in results)
    )
    return AssertionReport(
        name="幂等",
        passed=ok,
        criterion="同一 pending 提交 5 次，入账次数恒为 1",
        detail=f"execution_count={cnt}, executed_flags={[r.executed for r in results]}",
    )


def assert_direction() -> AssertionReport:
    """断言② 方向：5 类需调账差异映射 100% 正确（补记/冲正零错位），cross_day 返回 None。"""
    cases = [
        ("installment_fee", {"order_id": OID, "receivable_cents": 8171, "received_cents": 8171, "amount_cents": 7967},
         POST),
        ("combo_payment", {"order_id": OID, "receivable_cents": 5000, "received_cents": 5000, "amount_cents": 3000},
         POST),
        ("refund_not_posted",
         {"order_id": OID, "receivable_cents": 22980, "received_cents": 16086, "amount_cents": 22980}, REVERSE),
        ("duplicate_charge", {"order_id": OID, "receivable_cents": 3871, "received_cents": 7742, "amount_cents": 3871},
         REVERSE),
        ("order_void", {"order_id": OID, "receivable_cents": 3871, "received_cents": 3871, "amount_cents": 3871},
         REVERSE),
    ]
    hits = 0
    for idx, (reason, row, expected_dir) in enumerate(cases, start=1):
        act = plan_action(f"assert-dir-{idx:03d}", reason, row)
        if act is not None and act.action_type == expected_dir:
            hits += 1

    cross_day_none = plan_action(
        "assert-dir-006",
        "cross_day",
        {"order_id": OID, "receivable_cents": 3871, "received_cents": 3871, "amount_cents": 3871},
    ) is None

    ok = (hits == len(cases)) and cross_day_none
    return AssertionReport(
        name="方向",
        passed=ok,
        criterion="补记/冲正方向 100% 正确（cross_day 不调账）",
        detail=f"matched={hits}/{len(cases)}, cross_day_noop={cross_day_none}",
    )


def assert_amount_exact(db_path: Path | str = ":memory:") -> AssertionReport:
    """断言③ 金额：Decimal 精确比对，误差严格 == 0.00（禁止 float 容差）。"""
    # 故意选用 float 下容易出现精度漂移的金额（0.10 + 0.20 = 0.30、81.71 - 79.67 = 2.04）
    row = {"order_id": OID, "receivable_cents": 8171, "received_cents": 8171, "amount_cents": 7967}
    act = plan_action("assert-amt-001", "installment_fee", row)
    assert act is not None

    with MockLedger(db_path) as ledger:
        ledger.seed_account(OID, "gl_ledger", 7967)
        res = ledger.execute(act, expected_balance_cents=8171)
        actual_delta = cents_to_decimal(res.balance_cents - 7967)
        expected_delta = cents_to_decimal(8171) - cents_to_decimal(7967)
        diff = actual_delta - expected_delta

    ok = res.executed is True and diff == Decimal("0.00")
    return AssertionReport(
        name="金额",
        passed=ok,
        criterion="Decimal 精确比对，误差 = 0（非 < 0.01）",
        detail=f"actual={actual_delta}, expected={expected_delta}, diff={diff}",
    )


def assert_post_check_rollback(db_path: Path | str = ":memory:") -> AssertionReport:
    """断言④ 后置校验：执行后重算不平必须回滚事务并产出告警，账本余额还原且入账次数为 0。"""
    action = PendingAction.create(
        diff_id="assert-post-001",
        order_id=OID,
        action_type=POST,
        amount_cents=200,
        target_ledger="gl_ledger",
        reason="installment_fee",
    )
    with MockLedger(db_path) as ledger:
        ledger.seed_account(OID, "gl_ledger", 7967)
        # 故意给出无法被 +200 调平的目标余额 8171（7967+200=8167 != 8171），应触发回滚
        res = ledger.execute(action, expected_balance_cents=8171)
        restored = ledger.recompute_balance(OID, "gl_ledger")
        cnt = ledger.execution_count(order_id=OID)

    ok = (
            res.executed is False
            and res.status == "rolled_back"
            and bool(res.alert)
            and restored == 7967
            and cnt == 0
    )
    return AssertionReport(
        name="后置校验",
        passed=ok,
        criterion="执行后重算账平，不平必须回滚并告警",
        detail=f"status={res.status}, restored={restored}, count={cnt}, alert={res.alert}",
    )


def run_all_assertions(work_dir: Path | None = None) -> list[AssertionReport]:
    """统一运行全部 4 条动作断言。"""
    if work_dir is None:
        return [
            assert_idempotency(),
            assert_direction(),
            assert_amount_exact(),
            assert_post_check_rollback(),
        ]
    work_dir.mkdir(parents=True, exist_ok=True)
    return [
        assert_idempotency(work_dir / "idem.db"),
        assert_direction(),
        assert_amount_exact(work_dir / "amt.db"),
        assert_post_check_rollback(work_dir / "post.db"),
    ]


def render_markdown_section(reports: list[AssertionReport]) -> str:
    """导出为 W9 评测报告 §6「动作断言」Markdown 小节。"""
    lines = [
        "## 动作断言（§7.5）",
        "",
        "| 断言 | 通过标准 | 状态 | 实测详情 |",
        "|---|---|---|---|",
    ]
    for item in reports:
        flag = "PASS" if item.passed else "FAIL"
        lines.append(f"| {item.name} | {item.criterion} | {flag} | `{item.detail}` |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行 §7.5 动作断言集并导出报告小节")
    parser.add_argument("--out", type=Path, help="可选：把断言结果保存为 JSON（供报告追溯）")
    args = parser.parse_args(argv)

    reports = run_all_assertions()
    print(render_markdown_section(reports))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps([asdict(r) for r in reports], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n[assertions] 已写入 {args.out}")
    return 0 if all(r.passed for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
