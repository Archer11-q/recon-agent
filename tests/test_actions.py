"""动作层单侧：幂等键、唯一索引连提 5 次入账恒为 1，重启持久幂等与账平重算。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from actions import POST, REVERSE, MockLedger, PendingAction, make_idempotency_key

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
