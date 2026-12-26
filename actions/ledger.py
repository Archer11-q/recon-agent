"""SQLite mock 账本（设计文档 §4.7 / §6）：唯一索引幂等落库 + 整数分账平重算。

使用 SQLite 唯一索引，不使用 set 判重：
    1. 进程重启后内存会清空，唯一索引持久化在磁盘，重启重提同键依然不重复入账；
    2. 在单事务内 [插入唯一键] 作为原子闸门，并发/重入冲突由数据库直接抛 IntegrityError，
        避免先查后插的竟态窗口。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from actions.idempotency import POST, ActionResult, PendingAction

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ledger_accounts (
    order_id TEXT NOT NULL,
    target_ledger TEXT NOT NULL,
    initial_cents INTEGER NOT NULL,
    current_cents INTEGER NOT NULL,
    PRIMARY KEY (order_id, target_ledger)
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    diff_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    action_type TEXT NOT NULL CHECK (action_type IN ('post', 'reverse')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    target_ledger TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'executed', 'rolled_back', 'rejected')),
    reason TEXT NOT NULL DEFAULT '',
    balance_after_cents INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

class _PostCheckError(Exception):
    """后置校验不平：触发 with self._conn 事务自动回滚，不留脏入账。"""

    def __init__(self, actual: int, expected: int) -> None:
        self.actual = actual
        self.expected = expected
        super().__init__(f"post_check_failed: recomputed={actual} != expected={expected}")


class MockLedger:
    """单机 SQLite mock 账本：支持补记/冲正幂等执行与精确整数分账平重算。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> MockLedger:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def seed_account(self, order_id: str, target_ledger: str, initial_cents: int) -> None:
        """初始化某单在目标账本的期初余额（单位：整数分）。"""
        if isinstance(initial_cents, bool) or not isinstance(initial_cents, int):
            raise ValueError(f"initial_cents 必须是整数分，收到：{initial_cents!r}")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO ledger_accounts (order_id, target_ledger, initial_cents, current_cents)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(order_id, target_ledger) DO UPDATE SET
                    initial_cents = excluded.initial_cents,
                    current_cents = excluded.current_cents
                """,
                (order_id, target_ledger, initial_cents, initial_cents),
            )

    def execute(
            self,
            action: PendingAction,
            *,
            expected_balance_cents: int | None = None,
    ) -> ActionResult:
        """在单事务内幂等执行补记/冲正：传入 expected_balance_cents 时执行后置账平校验。

        - 首次执行且账平：提交事务，返回 executed=True, status='executed'；
        - 首次执行但后置校验不平：抛 _PostCheckError 触发事务回滚（余额与 actions 均还原），
          返回 executed=False, status='rolled_back' 并携带 alert 告警；
        - 重复提交命中唯一索引：捕获 IntegrityError 回滚，原样返回上次落库结果且 executed=False。
        """
        delta = action.amount_cents if action.action_type == POST else -action.amount_cents
        now = datetime.now(timezone.utc).isoformat()

        try:
            with self._conn:
                # 若未显式 seed，默认期初余额为 0 分，保证独立测试幂等时也能直接入账
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO ledger_accounts (order_id, target_ledger, initial_cents, current_cents)
                    VALUES (?, ?, 0, 0)
                    """,
                    (action.order_id, action.target_ledger),
                )
                acc = self._conn.execute(
                    """
                    SELECT current_cents FROM ledger_accounts
                    WHERE order_id = ? AND target_ledger = ?
                    """,
                    (action.order_id, action.target_ledger),
                ).fetchone()
                new_balance = int(acc["current_cents"]) + delta

                # 先插带唯一索引的 actions 记录：同键冲突会直接抛 IntegrityError，余额不会被改
                self._conn.execute(
                    """
                    INSERT INTO actions (
                        idempotency_key, diff_id, order_id, action_type,
                        amount_cents, target_ledger, status, reason,
                        balance_after_cents, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'executed', ?, ?, ?)
                    """,
                    (
                        action.idempotency_key,
                        action.diff_id,
                        action.order_id,
                        action.action_type,
                        action.amount_cents,
                        action.target_ledger,
                        action.reason,
                        new_balance,
                        now,
                    ),
                )
                self._conn.execute(
                    """
                    UPDATE ledger_accounts SET current_cents = ?
                    WHERE order_id = ? AND target_ledger = ?
                    """,
                    (new_balance, action.order_id, action.target_ledger),
                )

                # 后置校验（设计 §4.7 / §7.5）：同一事务内重算账平，不平立即抛异常触发回滚
                if expected_balance_cents is not None:
                    recomputed = self.recompute_balance(action.order_id, action.target_ledger)
                    if recomputed != int(expected_balance_cents):
                        raise _PostCheckError(recomputed, int(expected_balance_cents))

            return ActionResult(
                idempotency_key=action.idempotency_key,
                diff_id=action.diff_id,
                order_id=action.order_id,
                action_type=action.action_type,
                amount_cents=action.amount_cents,
                target_ledger=action.target_ledger,
                executed=True,
                status="executed",
                balance_cents=new_balance,
            )
        except _PostCheckError as err:
            # 事务已自动回滚，读回当前真实余额并附告警信息
            restored = self.recompute_balance(action.order_id, action.target_ledger)
            return ActionResult(
                idempotency_key=action.idempotency_key,
                diff_id=action.diff_id,
                order_id=action.order_id,
                action_type=action.action_type,
                amount_cents=action.amount_cents,
                target_ledger=action.target_ledger,
                executed=False,
                status="rolled_back",
                balance_cents=restored,
                alert=str(err),
            )
        except sqlite3.IntegrityError:
            # 唯一索引命中：不重复入账，直接返回上次执行结果且 executed=False
            existing = self._conn.execute(
                """
                SELECT idempotency_key, diff_id, order_id, action_type,
                       amount_cents, target_ledger, status, balance_after_cents
                FROM actions
                WHERE idempotency_key = ?
                """,
                (action.idempotency_key,),
            ).fetchone()
            if existing is None:
                raise
            return ActionResult(
                idempotency_key=str(existing["idempotency_key"]),
                diff_id=str(existing["diff_id"]),
                order_id=str(existing["order_id"]),
                action_type=str(existing["action_type"]),
                amount_cents=int(existing["amount_cents"]),
                target_ledger=str(existing["target_ledger"]),
                executed=False,
                status=str(existing["status"]),
                balance_cents=int(existing["balance_after_cents"]),
            )

    def recompute_balance(self, order_id: str, target_ledger: str) -> int:
        """账平重算：按「期初余额 + 所有已执行补记 - 所有已执行冲正」精确整数分求和。"""
        acc = self._conn.execute(
            """
            SELECT initial_cents FROM ledger_accounts
            WHERE order_id = ? AND target_ledger = ?
            """,
            (order_id, target_ledger),
        ).fetchone()
        initial = int(acc["initial_cents"]) if acc is not None else 0

        row = self._conn.execute(
            """
            SELECT COALESCE(SUM(
                CASE action_type WHEN 'post' THEN amount_cents ELSE -amount_cents END
            ), 0) AS net_cents
            FROM actions
            WHERE order_id = ? AND target_ledger = ? AND status = 'executed'
            """,
            (order_id, target_ledger),
        ).fetchone()
        return initial + int(row["net_cents"])

    def is_balanced(self, order_id: str, target_ledger: str, expected_cents: int) -> bool:
        """精确账平校验：相等就是相等，禁止 float 容差兜底。"""
        return self.recompute_balance(order_id, target_ledger) == int(expected_cents)

    def execution_count(
            self,
            *,
            idempotency_key: str | None = None,
            order_id: str | None = None,
    ) -> int:
        """查询已执行入账次数（用于幂等判据验证）。"""
        clauses = ["status = 'executed'"]
        params: list[object] = []
        if idempotency_key is not None:
            clauses.append("idempotency_key = ?")
            params.append(idempotency_key)
        if order_id is not None:
            clauses.append("order_id = ?")
            params.append(order_id)
        sql = f"SELECT COUNT(*) AS cnt FROM actions WHERE {' AND '.join(clauses)}"
        return int(self._conn.execute(sql, params).fetchone()["cnt"])


    def get_action(self, idempotency_key: str) -> ActionResult | None:
        """按幂等键只读查库（D44 断点恢复校验用：确认动作是否已落库执行）。"""
        row = self._conn.execute(
            """
            SELECT idempotency_key, diff_id, order_id, action_type,
                   amount_cents, target_ledger, status, balance_after_cents
            FROM actions
            WHERE idempotency_key = ?
            """,
            (idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        return ActionResult(
            idempotency_key=str(row["idempotency_key"]),
            diff_id=str(row["diff_id"]),
            order_id=str(row["order_id"]),
            action_type=str(row["action_type"]),
            amount_cents=int(row["amount_cents"]),
            target_ledger=str(row["target_ledger"]),
            executed=False,
            status=str(row["status"]),
            balance_cents=int(row["balance_after_cents"]),
        )


    def submit_pending(self, action: PendingAction) -> ActionResult:
        """两段式第一段：仅把动作落库为 pending，绝不改动账本余额，等待人工确认。"""
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._conn:
                # 确保帐户行存在，存在则静默跳过，不存在就插入
                self._conn.execute(
                    """
                    INSERT
                    OR IGNORE INTO ledger_accounts (order_id, target_ledger, initial_cents, current_cents)
                    VALUES (?, ?, 0, 0)
                    """,
                    (action.order_id, action.target_ledger),
                )
                acc = self._conn.execute(
                    """
                    SELECT current_cents
                    FROM ledger_accounts
                    WHERE order_id = ?
                      AND target_ledger = ?
                    """,
                    (action.order_id, action.target_ledger),
                ).fetchone()
                current_balance = int(acc["current_cents"])

                self._conn.execute(
                    """
                    INSERT INTO actions (idempotency_key, diff_id, order_id, action_type,
                                         amount_cents, target_ledger, status, reason,
                                         balance_after_cents, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (
                        action.idempotency_key,
                        action.diff_id,
                        action.order_id,
                        action.action_type,
                        action.amount_cents,
                        action.target_ledger,
                        action.reason,
                        current_balance,
                        now,
                    ),
                )
            return ActionResult(
                idempotency_key=action.idempotency_key,
                diff_id=action.diff_id,
                order_id=action.order_id,
                action_type=action.action_type,
                amount_cents=action.amount_cents,
                target_ledger=action.target_ledger,
                executed=False,
                status="pending",
                balance_cents=current_balance,
            )
        except sqlite3.IntegrityError:
            # 同幂等键已提交过：直接回传当前库内状态，不重复创建
            existing = self._conn.execute(
                """
                SELECT idempotency_key,
                       diff_id,
                       order_id,
                       action_type,
                       amount_cents,
                       target_ledger,
                       status,
                       balance_after_cents
                FROM actions
                WHERE idempotency_key = ?
                """,
                (action.idempotency_key,),
            ).fetchone()
            if existing is None:
                raise
            return ActionResult(
                idempotency_key=str(existing["idempotency_key"]),
                diff_id=str(existing["diff_id"]),
                order_id=str(existing["order_id"]),
                action_type=str(existing["action_type"]),
                amount_cents=int(existing["amount_cents"]),
                target_ledger=str(existing["target_ledger"]),
                executed=False,
                status=str(existing["status"]),
                balance_cents=int(existing["balance_after_cents"]),
            )

    def list_pending(self) -> list[dict]:
        """列出所有待人工确认的 pending 动作。"""
        rows = self._conn.execute(
            """
            SELECT idempotency_key,
                   diff_id,
                   order_id,
                   action_type,
                   amount_cents,
                   target_ledger,
                   reason,
                   created_at
            FROM actions
            WHERE status = 'pending'
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def confirm(
            self,
            idempotency_key: str,
            *,
            approved: bool,
            expected_balance_cents: int | None = None,
            reject_reason: str = "",
    ) -> ActionResult:
        """两段式第二段：人工确认或拒绝指定 pending 动作。

        - 已 executed / rejected：幂等返回上次结果且 executed=False；
        - pending + approved=False：流转为 rejected，账本零变动，带拒绝告警；
        - pending + approved=True：单事务流转为 executed + 更新账本 + 后置账平校验（不平则回滚回 pending）。
        """
        row = self._conn.execute(
            """
            SELECT idempotency_key,
                   diff_id,
                   order_id,
                   action_type,
                   amount_cents,
                   target_ledger,
                   status,
                   balance_after_cents
            FROM actions
            WHERE idempotency_key = ?
            """,
            (idempotency_key,),
        ).fetchone()
        if row is None:
            raise KeyError(f"找不到待确认动作：{idempotency_key}")

        status = str(row["status"])
        order_id = str(row["order_id"])
        target_ledger = str(row["target_ledger"])
        action_type = str(row["action_type"])
        amount_cents = int(row["amount_cents"])
        diff_id = str(row["diff_id"])

        # 幂等保护：已执行或已拒绝的动作不再重复变更账本
        if status != "pending":
            return ActionResult(
                idempotency_key=idempotency_key,
                diff_id=diff_id,
                order_id=order_id,
                action_type=action_type,
                amount_cents=amount_cents,
                target_ledger=target_ledger,
                executed=False,
                status=status,
                balance_cents=int(row["balance_after_cents"]),
                alert="already_rejected" if status == "rejected" else "",
            )

        if not approved:
            current_balance = self.recompute_balance(order_id, target_ledger)
            with self._conn:
                self._conn.execute(
                    "UPDATE actions SET status = 'rejected', balance_after_cents = ? WHERE idempotency_key = ?",
                    (current_balance, idempotency_key),
                )
            return ActionResult(
                idempotency_key=idempotency_key,
                diff_id=diff_id,
                order_id=order_id,
                action_type=action_type,
                amount_cents=amount_cents,
                target_ledger=target_ledger,
                executed=False,
                status="rejected",
                balance_cents=current_balance,
                alert=f"rejected_by_human: {reject_reason or '人工拒绝执行'}",
            )

        delta = amount_cents if action_type == POST else -amount_cents
        try:
            with self._conn:
                acc = self._conn.execute(
                    "SELECT current_cents FROM ledger_accounts WHERE order_id = ? AND target_ledger = ?",
                    (order_id, target_ledger),
                ).fetchone()
                new_balance = int(acc["current_cents"]) + delta
                self._conn.execute(
                    """
                    UPDATE actions
                    SET status              = 'executed',
                        balance_after_cents = ?
                    WHERE idempotency_key = ?
                      AND status = 'pending'
                    """,
                    (new_balance, idempotency_key),
                )
                self._conn.execute(
                    "UPDATE ledger_accounts SET current_cents = ? WHERE order_id = ? AND target_ledger = ?",
                    (new_balance, order_id, target_ledger),
                )
                if expected_balance_cents is not None:
                    recomputed = self.recompute_balance(order_id, target_ledger)
                    if recomputed != int(expected_balance_cents):
                        raise _PostCheckError(recomputed, int(expected_balance_cents))
            return ActionResult(
                idempotency_key=idempotency_key,
                diff_id=diff_id,
                order_id=order_id,
                action_type=action_type,
                amount_cents=amount_cents,
                target_ledger=target_ledger,
                executed=True,
                status="executed",
                balance_cents=new_balance,
            )
        except _PostCheckError as err:
            restored = self.recompute_balance(order_id, target_ledger)
            return ActionResult(
                idempotency_key=idempotency_key,
                diff_id=diff_id,
                order_id=order_id,
                action_type=action_type,
                amount_cents=amount_cents,
                target_ledger=target_ledger,
                executed=False,
                status="rolled_back",
                balance_cents=restored,
                alert=str(err),
            )