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
    status TEXT NOT NULL CHECK (status IN ('pending', 'executed', 'rolled_back')),
    reason TEXT NOT NULL DEFAULT '',
    balance_after_cents INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""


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

    def execute(self, action: PendingAction) -> ActionResult:
        """在单事务内幂等执行补记/冲正。

        首次执行：写 actions 表（受 UNIQUE(idempotency_key) 约束）并更新账本余额，返回 executed=True；
        重复提交：捕获 IntegrityError 回滚当前事务，原样返回上次落库结果且 executed=False。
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