"""Web Workbench 专用持久化存储封装。

严格复用 v1.0 的 RunStore（agent/checkpoint.py）与 MockLedger（actions/ledger.py），
并在独立的 workbench_meta.db 中保存审批操作留痕与批量任务分组，不改动 v1.0 表结构。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from actions.ledger import MockLedger
from agent.checkpoint import RunStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_DIR = PROJECT_ROOT / "data" / ".workbench"

META_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS approval_audit (
    idempotency_key TEXT PRIMARY KEY,
    dataset TEXT NOT NULL DEFAULT 'injected',
    diff_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    submitted_by TEXT NOT NULL,
    submitted_role TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    decided_by TEXT DEFAULT '',
    decided_role TEXT DEFAULT '',
    decided_at TEXT DEFAULT '',
    decision TEXT DEFAULT 'pending',
    reject_reason TEXT DEFAULT '',
    expected_balance_cents INTEGER,
    post_check_alert TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS batch_jobs (
    batch_id TEXT PRIMARY KEY,
    dataset TEXT NOT NULL DEFAULT 'injected',
    judge_mode TEXT NOT NULL DEFAULT 'rule',
    run_ids_json TEXT NOT NULL,
    order_ids_json TEXT NOT NULL,
    total_count INTEGER NOT NULL,
    interrupt_after INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diagnosis_meta (
    run_id TEXT PRIMARY KEY,
    dataset TEXT NOT NULL DEFAULT 'injected',
    order_id TEXT NOT NULL,
    judge_mode TEXT NOT NULL DEFAULT 'rule',
    confidence REAL NOT NULL DEFAULT 0.0,
    cost_cny REAL NOT NULL DEFAULT 0.0,
    disabled_sources_json TEXT NOT NULL DEFAULT '[]',
    rationale TEXT NOT NULL DEFAULT '',
    operator TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkbenchStorage:
    """集中管理 runs.db / ledger.db / workbench_meta.db 路径与轻量元表读写。"""

    def __init__(self, state_dir: Path | str = DEFAULT_STATE_DIR) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.runs_db = self.state_dir / "runs.db"
        self.ledger_db = self.state_dir / "ledger.db"
        self.meta_db = self.state_dir / "workbench_meta.db"
        self._init_meta()

    def _connect_meta(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.meta_db))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_meta(self) -> None:
        with self._connect_meta() as conn:
            conn.executescript(META_SCHEMA_SQL)

    def open_run_store(self) -> RunStore:
        return RunStore(self.runs_db)

    def open_ledger(self) -> MockLedger:
        return MockLedger(self.ledger_db)

    # --- 诊断元数据（置信度 / 成本 / 判定模式） ---

    def save_diagnosis_meta(
        self,
        *,
        run_id: str,
        dataset: str,
        order_id: str,
        judge_mode: str,
        confidence: float,
        cost_cny: float,
        disabled_sources: list[str],
        rationale: str = "",
        operator: str = "",
    ) -> None:
        now = _now_iso()
        with self._connect_meta() as conn:
            conn.execute(
                """
                INSERT INTO diagnosis_meta (
                    run_id, dataset, order_id, judge_mode, confidence, cost_cny,
                    disabled_sources_json, rationale, operator, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    dataset = excluded.dataset,
                    judge_mode = excluded.judge_mode,
                    confidence = excluded.confidence,
                    cost_cny = excluded.cost_cny,
                    disabled_sources_json = excluded.disabled_sources_json,
                    rationale = excluded.rationale,
                    operator = excluded.operator,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    dataset,
                    order_id,
                    judge_mode,
                    float(confidence),
                    float(cost_cny),
                    json.dumps(list(disabled_sources), ensure_ascii=False),
                    rationale,
                    operator,
                    now,
                ),
            )

    def get_diagnosis_meta_map(self, dataset: str | None = None) -> dict[str, dict[str, Any]]:
        with self._connect_meta() as conn:
            if dataset:
                rows = conn.execute(
                    "SELECT * FROM diagnosis_meta WHERE dataset = ?",
                    (dataset,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM diagnosis_meta").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["disabled_sources"] = json.loads(d.pop("disabled_sources_json") or "[]")
            out[str(d["order_id"])] = d
            out[str(d["run_id"])] = d
        return out

    # --- 审批留痕 ---

    def record_approval_submit(
        self,
        *,
        idempotency_key: str,
        dataset: str,
        diff_id: str,
        order_id: str,
        submitted_by: str,
        submitted_role: str,
        expected_balance_cents: int | None,
    ) -> None:
        now = _now_iso()
        with self._connect_meta() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO approval_audit (
                    idempotency_key, dataset, diff_id, order_id,
                    submitted_by, submitted_role, submitted_at, expected_balance_cents
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    dataset,
                    diff_id,
                    order_id,
                    submitted_by,
                    submitted_role,
                    now,
                    expected_balance_cents,
                ),
            )

    def record_approval_decision(
        self,
        *,
        idempotency_key: str,
        decided_by: str,
        decided_role: str,
        decision: str,
        reject_reason: str = "",
        post_check_alert: str = "",
    ) -> None:
        now = _now_iso()
        with self._connect_meta() as conn:
            conn.execute(
                """
                UPDATE approval_audit
                SET decided_by = ?,
                    decided_role = ?,
                    decided_at = ?,
                    decision = ?,
                    reject_reason = ?,
                    post_check_alert = ?
                WHERE idempotency_key = ?
                """,
                (decided_by, decided_role, now, decision, reject_reason, post_check_alert, idempotency_key),
            )

    def list_approval_audits(self) -> dict[str, dict[str, Any]]:
        with self._connect_meta() as conn:
            rows = conn.execute("SELECT * FROM approval_audit").fetchall()
        return {str(r["idempotency_key"]): dict(r) for r in rows}

    # --- 批量任务分组 ---

    def create_batch_job(
        self,
        *,
        batch_id: str,
        dataset: str,
        judge_mode: str,
        run_ids: list[str],
        order_ids: list[str],
        interrupt_after: int,
        created_by: str,
    ) -> dict[str, Any]:
        now = _now_iso()
        with self._connect_meta() as conn:
            conn.execute(
                """
                INSERT INTO batch_jobs (
                    batch_id, dataset, judge_mode, run_ids_json, order_ids_json,
                    total_count, interrupt_after, status, created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)
                """,
                (
                    batch_id,
                    dataset,
                    judge_mode,
                    json.dumps(run_ids, ensure_ascii=False),
                    json.dumps(order_ids, ensure_ascii=False),
                    len(run_ids),
                    int(interrupt_after),
                    created_by,
                    now,
                    now,
                ),
            )
        return self.get_batch_job(batch_id)  # type: ignore[return-value]

    def update_batch_job_status(self, batch_id: str, status: str) -> None:
        with self._connect_meta() as conn:
            conn.execute(
                "UPDATE batch_jobs SET status = ?, updated_at = ? WHERE batch_id = ?",
                (status, _now_iso(), batch_id),
            )

    def get_batch_job(self, batch_id: str) -> dict[str, Any] | None:
        with self._connect_meta() as conn:
            row = conn.execute("SELECT * FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["run_ids"] = json.loads(d.pop("run_ids_json"))
        d["order_ids"] = json.loads(d.pop("order_ids_json"))
        return d

    def list_batch_jobs(self) -> list[dict[str, Any]]:
        with self._connect_meta() as conn:
            rows = conn.execute("SELECT * FROM batch_jobs ORDER BY created_at DESC").fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["run_ids"] = json.loads(d.pop("run_ids_json"))
            d["order_ids"] = json.loads(d.pop("order_ids_json"))
            result.append(d)
        return result


default_storage = WorkbenchStorage()
