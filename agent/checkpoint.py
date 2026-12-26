"""run 状态机与 SQLite checkpoint 持久化（设计文档 §8.1）。

状态机：
    pending -> running -> (succeeded | abstained | rejected | failed)

设计取舍：
    - 以自建 SQLite runs 表作为唯一 source of truth，不引入额外框架双写打架；
    - 每笔差异单对应一个 run（run_id=diff_id），每完成一轮取证就原子落库最新进度快照；
    - 进程被 kill（SIGKILL / SystemExit / KeyboardInterrupt）时，run 停留在 running 状态，
        重启后由 list_recoverable() 精准识别为“待恢复“，为断点续跑提供状态依据。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

import pandas as pd

from actions import ActionResult, MockLedger, plan_action
from agent.loop import ABSTAIN, CONCLUSION, REJECT, Episode, run_episode
from agent.scoring import build_params, load_config
from tools import TOOLS, EvidenceSources, call_tool

RUN_PENDING = "pending"
RUN_RUNNING = "running"
RUN_SUCCEEDED = "succeeded"
RUN_ABSTAINED = "abstained"
RUN_REJECTED = "rejected"
RUN_FAILED = "failed"

TERMINAL_STATUSES = frozenset({
    RUN_SUCCEEDED,
    RUN_ABSTAINED,
    RUN_REJECTED,
    RUN_FAILED,
})

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'running', 'succeeded', 'abstained', 'rejected', 'failed')
    ),
    step_count INTEGER NOT NULL DEFAULT 0,
    state_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def episode_to_run_status(episode_status: str) -> str:
    """将诊断循环三级出口映射到 run 状态机终态（弃权是正常终态 abstained，绝不是 failed）。"""
    if episode_status == CONCLUSION:
        return RUN_SUCCEEDED
    if episode_status == ABSTAIN:
        return RUN_ABSTAINED
    if episode_status == REJECT:
        return RUN_REJECTED
    raise ValueError(f"未知的 Episode 状态：{episode_status!r}")


@dataclass(frozen=True)
class RunRecord:
    """SQLite 中单笔 run 的只读快照。"""

    run_id: str
    order_id: str
    status: str
    step_count: int
    state: dict
    result: dict | None
    error: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class RunRecord:
    """SQLite 中单笔 run 的只读快照。"""

    run_id: str
    order_id: str
    status: str
    step_count: int
    state: dict
    result: dict | None
    error: str
    created_at: str
    updated_at: str


class RunStore:
    """单机 SQLite run 状态表 + step 级 checkpoint 存储。"""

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

    def __enter__(self) -> RunStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=str(row["run_id"]),
            order_id=str(row["order_id"]),
            status=str(row["status"]),
            step_count=int(row["step_count"]),
            state=json.loads(row["state_json"]) if row["state_json"] else {},
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            error=str(row["error"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def get(self, run_id: str) -> RunRecord | None:
        row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._row_to_record(row) if row is not None else None

    def create_pending(self, run_id: str, order_id: str) -> RunRecord:
        """注册一笔新 run（初始状态 pending）；若已存在则原样返回。"""
        if not run_id or not run_id.strip():
            raise ValueError("run_id 不能为空")
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT
                OR IGNORE INTO runs (
                    run_id, order_id, status, step_count, state_json, result_json, error, created_at, updated_at
                ) VALUES (?, ?, ?, 0, '{}', NULL, '', ?, ?)
                """,
                (run_id.strip(), order_id, RUN_PENDING, now, now),
            )
        rec = self.get(run_id.strip())
        assert rec is not None
        return rec

    def mark_running(self, run_id: str) -> RunRecord:
        """pending → running（也允许从 running 续跑）；终态禁止倒流。"""
        rec = self.get(run_id)
        if rec is None:
            raise KeyError(f"找不到 run：{run_id}")
        if rec.status in TERMINAL_STATUSES:
            raise ValueError(f"run {run_id} 已处于终态 {rec.status}，不允许回到 running")
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                (RUN_RUNNING, now, run_id),
            )
        updated = self.get(run_id)
        assert updated is not None
        return updated

    def save_checkpoint(self, run_id: str, snapshot: dict) -> None:
        """每步取证后落库最新进度快照（已取证 / 已排除假设 / 剩余假设 / trace）。"""
        step_count = int(snapshot.get("step", 0))
        payload = json.dumps(snapshot, ensure_ascii=False, default=str)
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE runs
                SET step_count = ?,
                    state_json = ?,
                    updated_at = ?
                WHERE run_id = ?
                  AND status = ?
                """,
                (step_count, payload, now, run_id, RUN_RUNNING),
            )

    def finish(self, run_id: str, episode: Episode) -> RunRecord:
        """正常收口：流转至 succeeded / abstained / rejected 并持久化终态摘要。"""
        target_status = episode_to_run_status(episode.status)
        result = {
            "status": episode.status,
            "stop_reason": episode.stop_reason,
            "reasons": list(episode.reasons),
            "excluded": list(episode.excluded),
            "unknown": list(episode.unknown),
            "missing": list(episode.missing),
            "data_issues": list(episode.data_issues),
            "tokens_used": episode.tokens_used,
            "elapsed_s": episode.elapsed_s,
        }
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE runs
                SET status      = ?,
                    step_count  = ?,
                    result_json = ?,
                    updated_at  = ?
                WHERE run_id = ?
                """,
                (target_status, len(episode.trace), json.dumps(result, ensure_ascii=False), now, run_id),
            )
        rec = self.get(run_id)
        assert rec is not None
        return rec

    def mark_failed(self, run_id: str, error: str) -> RunRecord:
        """未捕获业务异常收口：记录 failed 与错误信息。"""
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE runs SET status = ?, error = ?, updated_at = ? WHERE run_id = ?",
                (RUN_FAILED, error, now, run_id),
            )
        rec = self.get(run_id)
        assert rec is not None
        return rec

    def list_runs(self, *, status: str | None = None) -> list[RunRecord]:
        """按状态（或全量）查询落库的 run 列表。"""
        if status is None:
            rows = self._conn.execute("SELECT * FROM runs ORDER BY created_at ASC, run_id ASC").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM runs WHERE status = ? ORDER BY created_at ASC, run_id ASC",
                (status,),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def list_recoverable(self) -> list[RunRecord]:
        """重启恢复扫描：返回所有仍停留在 running 状态的待恢复 run（设计 §8.1）。"""
        return self.list_runs(status=RUN_RUNNING)


def run_with_checkpoint(
        store: RunStore,
        run_id: str,
        row: dict,
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
        **loop_kwargs: object,
) -> Episode:
    """以 run 级状态机 + step 级 checkpoint 包装单笔诊断循环。

    - 正常完成：落库 succeeded / abstained / rejected；
    - 业务异常（Exception）：落库 failed 并向上抛出；
    - 进程强杀（SIGKILL / SystemExit / KeyboardInterrupt）：不进 except Exception，
      状态保留为 running 且已提交最近一步 checkpoint，重启后可被 list_recoverable() 识别。
    """
    store.create_pending(run_id, str(row.get("order_id") or ""))
    store.mark_running(run_id)
    try:
        episode = run_episode(
            row,
            cfg=cfg,
            params=params,
            call=call,
            on_step=lambda snap: store.save_checkpoint(run_id, snap),
            **loop_kwargs,
        )
    except Exception as exc:
        store.mark_failed(run_id, f"{type(exc).__name__}: {exc}")
        raise

    store.finish(run_id, episode)
    return episode


def run_batch_with_checkpoint(
        store: RunStore,
        items: Iterable[tuple[str, dict]],
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
        **loop_kwargs: object,
) -> dict[str, Episode]:
    """批量运行残差单，每笔以 (diff_id, row) 落库独立 run。"""
    results: dict[str, Episode] = {}
    for run_id, row in items:
        results[run_id] = run_with_checkpoint(
            store, run_id, row, cfg=cfg, params=params, call=call, **loop_kwargs
        )
    return results


def _execute_action_if_needed(
        run_id: str,
        row: dict,
        episode: Episode,
        ledger: MockLedger,
        *,
        expected_balance_cents: int | None = None,
) -> ActionResult | None:
    """恢复/收口时的动作执行入口：先用幂等键查库，已执行绝不重复落账（设计 §8.1）。"""
    if episode.status != CONCLUSION or not episode.reasons:
        return None
    action = plan_action(run_id, episode.reasons[0], row)
    if action is None:
        return None

    # 恢复路径显式查库校验：已落库直接返回 executed=False，不触发重复副作用
    existing = ledger.get_action(action.idempotency_key)
    if existing is not None and existing.status == "executed":
        return existing

    return ledger.execute(action, expected_balance_cents=expected_balance_cents)


def resume_run(
        store: RunStore,
        run_id: str,
        row: dict,
        *,
        cfg: dict,
        params: dict,
        call: Callable[[str, dict], dict],
        ledger: MockLedger | None = None,
        expected_balance_cents: int | None = None,
        **loop_kwargs: object,
) -> tuple[Episode, ActionResult | None]:
    """从 SQLite checkpoint 断点续跑单笔 running 状态的 run，并校验动作幂等。

    - 不重头取证：直接把 rec.state 作为 checkpoint 传给 run_episode()，从下一跳继续；
    - 动作不重复：若传入 ledger，先按幂等键查库校验，已执行则跳过落账。
    """
    rec = store.get(run_id)
    if rec is None:
        raise KeyError(f"找不到待恢复的 run：{run_id}")
    if rec.status in TERMINAL_STATUSES:
        raise ValueError(f"run {run_id} 已是终态 {rec.status}，无需恢复")

    store.mark_running(run_id)
    checkpoint = rec.state if rec.state else None
    try:
        episode = run_episode(
            row,
            cfg=cfg,
            params=params,
            call=call,
            on_step=lambda snap: store.save_checkpoint(run_id, snap),
            checkpoint=checkpoint,
            **loop_kwargs,
        )
        action_res: ActionResult | None = None
        if ledger is not None:
            action_res = _execute_action_if_needed(
                run_id, row, episode, ledger, expected_balance_cents=expected_balance_cents
            )
    except Exception as exc:
        store.mark_failed(run_id, f"{type(exc).__name__}: {exc}")
        raise

    store.finish(run_id, episode)
    return episode, action_res


def main(argv: list[str] | None = None) -> int:
    """跨进程断点续跑验收 CLI（支持 --kill-after N 真实强退 + --resume 重启续跑）。"""
    parser = argparse.ArgumentParser(description="D44 断点续跑验收 CLI（设计 §8.1）")
    parser.add_argument("--run-id", required=True, help="run_id（即 diff_id）")
    parser.add_argument("--order-id", required=True, help="残差单号")
    parser.add_argument("--data", type=Path, default=Path("data/injected"))
    parser.add_argument("--runs-db", type=Path, required=True, help="RunStore SQLite 路径")
    parser.add_argument("--ledger-db", type=Path, required=True, help="MockLedger SQLite 路径")
    parser.add_argument("--kill-after", type=int, default=0, help="跑完第 N 跳后模拟强杀（os._exit(137)）")
    parser.add_argument("--resume", action="store_true", help="从断点续跑并校验动作幂等")
    args = parser.parse_args(argv)

    residual = pd.read_parquet(args.data / "residual.parquet")
    matched = residual.loc[residual["order_id"] == args.order_id]
    if matched.empty:
        print(f"[checkpoint] {args.order_id} 不在残差集里")
        return 1
    row = matched.iloc[0].to_dict()

    cfg = load_config()
    params = build_params(cfg)
    sources = EvidenceSources(args.data)

    def _call(name: str, payload: dict) -> dict:
        return call_tool(TOOLS[name], sources, payload)

    with RunStore(args.runs_db) as store, MockLedger(args.ledger_db) as ledger:
        if args.resume:
            rec = store.get(args.run_id)
            before_steps = rec.step_count if rec else 0
            ep, act = resume_run(
                store,
                args.run_id,
                row,
                cfg=cfg,
                params=params,
                call=_call,
                ledger=ledger,
            )
            cnt = ledger.execution_count(order_id=args.order_id)
            print(
                f"[resume] run={args.run_id} 从第 {before_steps + 1} 跳续跑至第 {len(ep.trace)} 跳 "
                f"status={ep.status} reasons={list(ep.reasons)} "
                f"action_executed={act.executed if act else None} ledger_count={cnt}"
            )
            return 0

        # 首次启动：若指定 --kill-after N，在第 N 跳落库后立刻强退进程，留下 running 状态
        store.create_pending(args.run_id, args.order_id)
        store.mark_running(args.run_id)

        def _on_step(snap: dict) -> None:
            store.save_checkpoint(args.run_id, snap)
            if args.kill_after > 0 and snap["step"] >= args.kill_after:
                print(f"[kill] 已完成第 {snap['step']} 跳并落盘 checkpoint，模拟进程强杀", flush=True)
                os._exit(137)

        ep = run_episode(row, cfg=cfg, params=params, call=_call, on_step=_on_step)
        ledger.seed_account(args.order_id, "gl_ledger", int(row["amount_cents"]))
        act = _execute_action_if_needed(args.run_id, row, ep, ledger)
        store.finish(args.run_id, ep)
        print(
            f"[done] run={args.run_id} steps={len(ep.trace)} status={ep.status} "
            f"action_executed={act.executed if act else None}"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
