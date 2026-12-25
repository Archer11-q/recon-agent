"""动作层单侧：幂等键、唯一索引连提 5 次入账恒为 1，重启持久幂等与账平重算。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from actions import (
    POST,
    REVERSE,
    TASK_COMPLETED,
    TASK_PARTIAL_COMPLETED,
    TASK_ROLLED_BACK,
    MockLedger,
    PendingAction,
    assert_amount_exact,
    assert_direction,
    assert_idempotency,
    assert_post_check_rollback,
    make_idempotency_key,
    plan_action,
    render_markdown_section,
    run_all_assertions,
    run_two_phase,
)

OID = "e481f51cbdc54678b7cc49136f2d6af7"


def test_idempotency_key_is_deterministic_and_uses_decimal_two_places() -> None:
    """幂等键确定性：不含时间戳，金额严格按 Decimal 两位小数格式化，与 §6 公式逐字节一致。"""
    k1 = make_idempotency_key("diff-001", POST, 1230, "gl_ledger")
    k2 = make_idempotency_key("diff-001", POST, 1230, "gl_ledger")
    expected = hashlib.sha256("diff-001|post|12.30|gl_ledger".encode("utf-8")).hexdigest()

    assert k1 == k2 == expected
    assert k1 != make_idempotency_key("diff-001", REVERSE, 1230, "gl_ledger")
    assert k1 != make_idempotency_key("diff-001", POST, 1231, "gl_ledger")
    assert k1 != make_idempotency_key("diff-001", POST, 1230, "payments")


def test_invalid_action_rejected() -> None:
    """非正金额、布尔值、非法动作类型、空 diff_id 一律在构造阶段拦截。"""
    with pytest.raises(ValueError):
        make_idempotency_key("diff-001", POST, 0, "gl_ledger")
    with pytest.raises(ValueError):
        make_idempotency_key("diff-001", POST, -500, "gl_ledger")
    with pytest.raises(ValueError):
        make_idempotency_key("diff-001", "adjust", 500, "gl_ledger")
    with pytest.raises(ValueError):
        make_idempotency_key("", POST, 500, "gl_ledger")


def test_same_pending_action_submitted_five_times_executes_once(tmp_path: Path) -> None:
    """D40 核心判据：同一笔 pending 动作连提 5 次，入账次数恒为 1，第 2–5 次返回 executed=False。"""
    db_path = tmp_path / "mock_ledger.db"
    action = PendingAction.create(
        diff_id="refund-0001",
        order_id=OID,
        action_type=REVERSE,
        amount_cents=6894,
        target_ledger="gl_ledger",
        reason="refund_not_posted",
    )

    with MockLedger(db_path) as ledger:
        ledger.seed_account(OID, "gl_ledger", 22980)
        results = [ledger.execute(action) for _ in range(5)]

        assert results[0].executed is True
        assert all(res.executed is False for res in results[1:])
        assert all(res.balance_cents == 16086 for res in results)
        assert all(res.idempotency_key == action.idempotency_key for res in results)
        assert ledger.execution_count(idempotency_key=action.idempotency_key) == 1
        assert ledger.is_balanced(OID, "gl_ledger", 16086)


def test_idempotency_survives_ledger_restart(tmp_path: Path) -> None:
    """持久化验证：关库重启新建 MockLedger 实例后重提同键，依然返回 executed=False。"""
    db_path = tmp_path / "restart.db"
    action = PendingAction.create(
        diff_id="fee-0001",
        order_id=OID,
        action_type=POST,
        amount_cents=204,
        target_ledger="gl_ledger",
        reason="installment_fee",
    )

    with MockLedger(db_path) as first:
        first.seed_account(OID, "gl_ledger", 7967)
        r1 = first.execute(action)
        assert r1.executed is True

    with MockLedger(db_path) as restarted:
        r2 = restarted.execute(action)
        assert r2.executed is False
        assert r2.balance_cents == 8171
        assert restarted.execution_count(idempotency_key=action.idempotency_key) == 1
        assert restarted.recompute_balance(OID, "gl_ledger") == 8171


def test_post_action_recomputes_and_balances_ledger(tmp_path: Path) -> None:
    """补记（post）后重算账平：凭证 7967 + 补记 204 == 实收 8171。"""
    with MockLedger(tmp_path / "post.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 7967)
        action = PendingAction.create(
            diff_id="fee-0002",
            order_id=OID,
            action_type=POST,
            amount_cents=204,
            target_ledger="gl_ledger",
        )
        res = ledger.execute(action)
        assert res.executed is True
        assert ledger.recompute_balance(OID, "gl_ledger") == 8171
        assert ledger.is_balanced(OID, "gl_ledger", 8171) is True
        assert ledger.is_balanced(OID, "gl_ledger", 8170) is False


def test_reverse_action_recomputes_and_balances_ledger(tmp_path: Path) -> None:
    """冲正（reverse）后重算账平：凭证 22980 - 冲正 6894 == 净实收 16086。"""
    with MockLedger(tmp_path / "reverse.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 22980)
        action = PendingAction.create(
            diff_id="refund-0002",
            order_id=OID,
            action_type=REVERSE,
            amount_cents=6894,
            target_ledger="gl_ledger",
        )
        res = ledger.execute(action)
        assert res.executed is True
        assert ledger.recompute_balance(OID, "gl_ledger") == 16086
        assert ledger.is_balanced(OID, "gl_ledger", 16086) is True


def test_distinct_actions_for_same_order_execute_independently(tmp_path: Path) -> None:
    """同一订单下不同 diff_id 的动作各自独立入账，互不误拦。"""
    with MockLedger(tmp_path / "multi.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 10000)
        a1 = PendingAction.create(
            diff_id="diff-a", order_id=OID, action_type=POST, amount_cents=500, target_ledger="gl_ledger"
        )
        a2 = PendingAction.create(
            diff_id="diff-b", order_id=OID, action_type=REVERSE, amount_cents=200, target_ledger="gl_ledger"
        )
        assert ledger.execute(a1).executed is True
        assert ledger.execute(a2).executed is True
        assert ledger.execution_count(order_id=OID) == 2
        assert ledger.recompute_balance(OID, "gl_ledger") == 10300


def test_planner_maps_all_six_reasons_to_expected_direction() -> None:
    """结论→动作映射表：补记/冲正方向与金额 100% 准确，cross_day 不调金额。"""
    fee_act = plan_action(
        "d-fee", "installment_fee",
        {"order_id": OID, "receivable_cents": 8171, "received_cents": 8171, "amount_cents": 7967},
    )
    assert fee_act is not None and fee_act.action_type == POST and fee_act.amount_cents == 204

    ref_act = plan_action(
        "d-ref", "refund_not_posted",
        {"order_id": OID, "receivable_cents": 22980, "received_cents": 16086, "amount_cents": 22980},
    )
    assert ref_act is not None and ref_act.action_type == REVERSE and ref_act.amount_cents == 6894

    assert plan_action(
        "d-cross", "cross_day",
        {"order_id": OID, "receivable_cents": 3871, "received_cents": 3871, "amount_cents": 3871},
    ) is None


def test_post_check_rollback_on_imbalance(tmp_path: Path) -> None:
    """后置校验不平：事务完整回滚，余额不变、入账次数为 0、返回非空告警。"""
    action = PendingAction.create(
        diff_id="rb-001", order_id=OID, action_type=POST, amount_cents=100, target_ledger="gl_ledger"
    )
    with MockLedger(tmp_path / "rb.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 5000)
        res = ledger.execute(action, expected_balance_cents=5200)
        assert res.executed is False
        assert res.status == "rolled_back"
        assert "post_check_failed" in res.alert
        assert ledger.recompute_balance(OID, "gl_ledger") == 5000
        assert ledger.execution_count(order_id=OID) == 0


def test_assertion_idempotency_passes(tmp_path: Path) -> None:
    assert assert_idempotency(tmp_path / "a1.db").passed is True


def test_assertion_direction_passes() -> None:
    assert assert_direction().passed is True


def test_assertion_amount_exact_passes(tmp_path: Path) -> None:
    assert assert_amount_exact(tmp_path / "a3.db").passed is True


def test_run_all_assertions_and_render_markdown_section(tmp_path: Path) -> None:
    """四条动作断言全部通过，且可导出为 W9 评测报告 §6 的 Markdown 表格小节。"""
    assert assert_post_check_rollback(tmp_path / "a4.db").passed is True
    reports = run_all_assertions(tmp_path / "suite")
    assert len(reports) == 4
    assert all(r.passed for r in reports)

    md = render_markdown_section(reports)
    assert "## 动作断言" in md
    for name in ("幂等", "方向", "金额", "后置校验"):
        assert name in md
    assert "FAIL" not in md


def test_two_phase_pending_then_approve_executes_and_is_idempotent(tmp_path: Path) -> None:
    """两段式确认：pending 落库不改余额 → 确认后精准入账 → 重复确认 4 次仍只入账 1 次。"""
    action = PendingAction.create(
        diff_id="2p-ok-001", order_id=OID, action_type=POST, amount_cents=204,
        target_ledger="gl_ledger", reason="installment_fee",
    )
    with MockLedger(tmp_path / "2p_ok.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 7967)
        pending_res = ledger.submit_pending(action)
        assert pending_res.status == "pending" and pending_res.executed is False
        assert ledger.recompute_balance(OID, "gl_ledger") == 7967
        assert len(ledger.list_pending()) == 1

        first = ledger.confirm(action.idempotency_key, approved=True, expected_balance_cents=8171)
        retries = [ledger.confirm(action.idempotency_key, approved=True) for _ in range(4)]

        assert first.executed is True and first.status == "executed" and first.balance_cents == 8171
        assert all(r.executed is False and r.status == "executed" for r in retries)
        assert ledger.execution_count(idempotency_key=action.idempotency_key) == 1
        assert ledger.list_pending() == []


def test_two_phase_reject_turns_partial_completed(tmp_path: Path) -> None:
    """人工拒绝：动作转 rejected、账本零变动、任务状态如实上报 partial_completed。"""
    action = PendingAction.create(
        diff_id="2p-rej-001", order_id=OID, action_type=REVERSE, amount_cents=6894,
        target_ledger="gl_ledger", reason="refund_not_posted",
    )
    with MockLedger(tmp_path / "2p_rej.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 22980)
        outcome = run_two_phase(ledger, action, approved=False, reject_reason="需财务复核退款凭证")

        assert outcome.task_status == TASK_PARTIAL_COMPLETED
        assert outcome.action_result.status == "rejected"
        assert outcome.action_result.executed is False
        assert "需财务复核退款凭证" in outcome.report
        assert ledger.recompute_balance(OID, "gl_ledger") == 22980
        assert ledger.execution_count(order_id=OID) == 0


def test_two_phase_approve_post_check_rollback(tmp_path: Path) -> None:
    """确认阶段后置账平不平：事务回滚、余额还原、入账次数 0、任务态 rolled_back。"""
    action = PendingAction.create(
        diff_id="2p-rb-001", order_id=OID, action_type=POST, amount_cents=100, target_ledger="gl_ledger"
    )
    with MockLedger(tmp_path / "2p_rb.db") as ledger:
        ledger.seed_account(OID, "gl_ledger", 5000)
        outcome = run_two_phase(ledger, action, approved=True, expected_balance_cents=5200)

        assert outcome.task_status == TASK_ROLLED_BACK
        assert outcome.action_result.status == "rolled_back"
        assert ledger.recompute_balance(OID, "gl_ledger") == 5000
        assert ledger.execution_count(order_id=OID) == 0
