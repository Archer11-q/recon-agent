"""run 状态机与 SQLite checkpoint 单测。

覆盖：
    1. pending + running -> 终态流转，终态禁止倒流；
    2. abstained / rejected 与 failed 严格区分；
    3. 批量跑残差单时每笔 run 状态与每步进度落库可查
    4. 模拟进程中途 kill，重启新建 RunStore 后能识别 running 为待恢复并保留已取证/已排除快照。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.checkpoint import (
    RUN_ABSTAINED,
    RUN_FAILED,
    RUN_PENDING,
    RUN_REJECTED,
    RUN_RUNNING,
    RUN_SUCCEEDED,
    RunStore,
    run_batch_with_checkpoint,
    run_with_checkpoint,
)
from agent.scoring import build_params, load_config
from tests.test_loop import CLEAN_ROW, CROSS_DAY_ROW, make_call, order, payments, refunds

CFG = load_config()
PARAMS = build_params(CFG)


def test_state_machine_transitions_and_terminal_guard(tmp_path: Path) -> None:
    """状态机合法流转：pending → running → succeeded，终态不允许再回到 running。"""
    with RunStore(tmp_path / "runs.db") as store:
        rec = store.create_pending("diff-001", CROSS_DAY_ROW["order_id"])
        assert rec.status == RUN_PENDING

        rec = store.mark_running("diff-001")
        assert rec.status == RUN_RUNNING

        run_with_checkpoint(
            store,
            "diff-001",
            CROSS_DAY_ROW,
            cfg=CFG,
            params=PARAMS,
            call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
        )
        done = store.get("diff-001")
        assert done is not None and done.status == RUN_SUCCEEDED
        with pytest.raises(ValueError):
            store.mark_running("diff-001")


def test_abstained_and_rejected_are_not_failed(tmp_path: Path) -> None:
    """弃权落 abstained、非法输入落 rejected，均不得判为 failed。"""
    bad_row = {**CROSS_DAY_ROW, "order_id": None}
    with RunStore(tmp_path / "status.db") as store:
        run_with_checkpoint(
            store,
            "diff-abstain",
            CLEAN_ROW,
            cfg=CFG,
            params=PARAMS,
            call=make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0)),
        )
        run_with_checkpoint(
            store,
            "diff-reject",
            bad_row,
            cfg=CFG,
            params=PARAMS,
            call=make_call(),
        )
        r_abs = store.get("diff-abstain")
        r_rej = store.get("diff-reject")
        assert r_abs is not None and r_abs.status == RUN_ABSTAINED and r_abs.status != RUN_FAILED
        assert r_rej is not None and r_rej.status == RUN_REJECTED and r_rej.status != RUN_FAILED


def test_batch_runs_persist_status_and_progress_in_sqlite(tmp_path: Path) -> None:
    """D43 判据①：批量跑残差单时每笔 run（run_id=diff_id）状态与进度落 SQLite 可查。"""
    db_path = tmp_path / "batch.db"
    items = [
        ("cross_day-0001", CROSS_DAY_ROW),
        ("clean-0002", CLEAN_ROW),
        ("bad-0003", {**CROSS_DAY_ROW, "received_cents": -1}),
    ]
    call = make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0))

    with RunStore(db_path) as store:
        run_batch_with_checkpoint(store, items, cfg=CFG, params=PARAMS, call=call)

    # 关库重开，确认状态与进度真正持久化在 SQLite 而非内存
    with RunStore(db_path) as reopened:
        by_id = {r.run_id: r for r in reopened.list_runs()}
        assert set(by_id) == {"cross_day-0001", "clean-0002", "bad-0003"}
        assert by_id["cross_day-0001"].status == RUN_SUCCEEDED
        assert by_id["cross_day-0001"].step_count == 3
        assert by_id["cross_day-0001"].result["reasons"] == ["cross_day"]
        assert by_id["clean-0002"].status == RUN_ABSTAINED
        assert len(by_id["clean-0002"].state["excluded"]) == 6
        assert by_id["bad-0003"].status == RUN_REJECTED
        assert reopened.list_recoverable() == []


def test_kill_mid_run_leaves_running_and_recoverable_after_restart(tmp_path: Path) -> None:
    """D43 判据②：第 2 轮取证时模拟进程被 kill，重启后能识别 running 为待恢复且保留前 1 轮进度。"""
    db_path = tmp_path / "killed.db"
    base_call = make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0))
    calls = 0

    def kill_on_second_step(source: str, args: dict) -> dict:
        nonlocal calls
        calls += 1
        if calls == 2:
            # 模拟进程在第 2 轮被强制 kill（SystemExit 不走 except Exception）
            raise SystemExit(137)
        return base_call(source, args)

    with RunStore(db_path) as store:
        with pytest.raises(SystemExit):
            run_with_checkpoint(
                store,
                "cross_day-kill-01",
                CROSS_DAY_ROW,
                cfg=CFG,
                params=PARAMS,
                call=kill_on_second_step,
            )

    # 重启进程新建 RunStore：应把被 kill 的 run 识别为待恢复，且保留第 1 轮已取证与已排除假设
    with RunStore(db_path) as restarted:
        recoverable = restarted.list_recoverable()
        assert len(recoverable) == 1
        rec = recoverable[0]
        assert rec.run_id == "cross_day-kill-01"
        assert rec.status == RUN_RUNNING
        assert rec.step_count == 1
        assert rec.state["tried"] == ["get_payments"]
        assert "get_payments" in rec.state["evidence"]
        assert "cross_day" in rec.state["conclusions"]
        assert "combo_payment" in rec.state["excluded"]


def test_unhandled_exception_marks_run_failed(tmp_path: Path) -> None:
    """代码抛未捕获业务异常时落 failed 并记录 error，不误留为 running。"""

    def broken_call(_source: str, _args: dict) -> dict:
        raise RuntimeError("disk io error")

    with RunStore(tmp_path / "fail.db") as store:
        with pytest.raises(RuntimeError):
            run_with_checkpoint(
                store, "diff-err-01", CROSS_DAY_ROW, cfg=CFG, params=PARAMS, call=broken_call
            )
        rec = store.get("diff-err-01")
        assert rec is not None
        assert rec.status == RUN_FAILED
        assert "RuntimeError: disk io error" in rec.error
        assert store.list_recoverable() == []
