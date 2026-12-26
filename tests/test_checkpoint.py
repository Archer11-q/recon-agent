"""run 状态机与 SQLite checkpoint 单测。

覆盖：
    1. pending + running -> 终态流转，终态禁止倒流；
    2. abstained / rejected 与 failed 严格区分；
    3. 批量跑残差单时每笔 run 状态与每步进度落库可查
    4. 模拟进程中途 kill，重启新建 RunStore 后能识别 running 为待恢复并保留已取证/已排除快照。
"""

import subprocess
import sys
from pathlib import Path

import pytest

from actions import MockLedger, plan_action
from agent.checkpoint import (
    RUN_ABSTAINED,
    RUN_FAILED,
    RUN_PENDING,
    RUN_REJECTED,
    RUN_RUNNING,
    RUN_SUCCEEDED,
    RunStore,
    resume_run,
    run_batch_with_checkpoint,
    run_with_checkpoint,
)
from agent.loop import CONCLUSION, run_episode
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


def test_resume_continues_from_next_hop_without_repeating_sources(tmp_path: Path) -> None:
    """D44 验收①：跑到第 2 跳后模拟 kill，重启后从第 3 跳续跑且绝不重复调用已取过的源。"""
    db_path = tmp_path / "resume_hops.db"
    base_call = make_call(get_payments=payments((1, 3871)), get_order=order(), get_refunds=refunds(0))

    first_calls: list[str] = []

    def call_and_kill_on_step3(source: str, args: dict) -> dict:
        if len(first_calls) == 2:
            # 第 1、2 跳已落盘 checkpoint，第 3 跳触发强杀
            raise SystemExit(137)
        first_calls.append(source)
        return base_call(source, args)

    with RunStore(db_path) as store:
        with pytest.raises(SystemExit):
            run_with_checkpoint(
                store,
                "diff-hop-01",
                CROSS_DAY_ROW,
                cfg=CFG,
                params=PARAMS,
                call=call_and_kill_on_step3,
            )

    resumed_calls: list[str] = []

    def call_after_restart(source: str, args: dict) -> dict:
        resumed_calls.append(source)
        return base_call(source, args)

    with RunStore(db_path) as restarted:
        rec = restarted.get("diff-hop-01")
        assert rec is not None and rec.status == RUN_RUNNING and rec.step_count == 2

        ep, _ = resume_run(
            restarted,
            "diff-hop-01",
            CROSS_DAY_ROW,
            cfg=CFG,
            params=PARAMS,
            call=call_after_restart,
        )
        done = restarted.get("diff-hop-01")

    assert first_calls == ["get_payments", "get_order"]
    assert resumed_calls == ["get_refunds"]  # 零重复取证，只跑断点后的下一跳
    assert ep.status == CONCLUSION and ep.reasons == ("cross_day",)
    assert [step["step"] for step in ep.trace] == [1, 2, 3]
    assert done is not None and done.status == RUN_SUCCEEDED


def test_resume_checks_idempotency_key_and_avoids_duplicate_ledger_write(tmp_path: Path) -> None:
    """D44 验收②：第 3 跳后已落账但进程在 finish 前被 kill，恢复时查幂等键跳过重复入账。"""
    runs_db = tmp_path / "runs.db"
    ledger_db = tmp_path / "ledger.db"
    refund_row = {
        **CROSS_DAY_ROW,
        "entry_date": "2017-10-03 11:07:15",
        "receivable_cents": 22980,
        "received_cents": 16086,
        "amount_cents": 22980,
        "reason": "amount_mismatch",
    }
    base_call = make_call(
        get_payments=payments((1, 22980), (2, -6894)),
        get_order=order(),
        get_refunds=refunds(6894),
    )

    with RunStore(runs_db) as store, MockLedger(ledger_db) as ledger:
        ledger.seed_account(refund_row["order_id"], "gl_ledger", 22980)
        store.create_pending("diff-idem-01", refund_row["order_id"])
        store.mark_running("diff-idem-01")

        # 模拟：3 跳全部完成并落盘 checkpoint，动作也已执行，但在 store.finish 前进程被 kill
        def _kill_after_step3(snap: dict) -> None:
            store.save_checkpoint("diff-idem-01", snap)
            if snap["step"] == 3:
                act = plan_action("diff-idem-01", "refund_not_posted", refund_row)
                assert act is not None
                assert ledger.execute(act, expected_balance_cents=16086).executed is True
                raise SystemExit(137)

        with pytest.raises(SystemExit):
            run_episode(
                refund_row,
                cfg=CFG,
                params=PARAMS,
                call=base_call,
                on_step=_kill_after_step3,
            )

    # 重启进程续跑：第 1~3 跳不再重跑，且恢复路径查幂等键发现已入账 → executed=False、入账次数恒为 1
    resumed_calls: list[str] = []
    with RunStore(runs_db) as restarted, MockLedger(ledger_db) as ledger:
        ep, act_res = resume_run(
            restarted,
            "diff-idem-01",
            refund_row,
            cfg=CFG,
            params=PARAMS,
            call=lambda src, args: resumed_calls.append(src) or base_call(src, args),
            ledger=ledger,
            expected_balance_cents=16086,
        )
        assert resumed_calls == []
        assert ep.status == CONCLUSION and ep.reasons == ("refund_not_posted",)
        assert act_res is not None and act_res.executed is False and act_res.status == "executed"
        assert ledger.execution_count(order_id=refund_row["order_id"]) == 1
        assert ledger.is_balanced(refund_row["order_id"], "gl_ledger", 16086)
        done = restarted.get("diff-idem-01")
        assert done is not None and done.status == RUN_SUCCEEDED


def test_real_subprocess_kill_and_resume_end_to_end(tmp_path: Path) -> None:
    """D44 验收③：真实双进程强杀（os._exit(137)）→ 重启续跑，验证跨进程 SQLite 恢复无重复入账。"""
    data_dir = Path("data/injected")
    if not (data_dir / "residual.parquet").exists():
        pytest.skip("缺少 data/injected/，跳过真实双进程验收")

    oid = "21fb27ca0d5674a275138792e721612a"  # refund_not_posted 真实注入单
    runs_db = tmp_path / "proc_runs.db"
    ledger_db = tmp_path / "proc_ledger.db"
    with MockLedger(ledger_db) as ledger:
        ledger.seed_account(oid, "gl_ledger", 22980)

    # 进程 1：跑到第 2 跳落盘后模拟强杀（退出码 137）
    p1 = subprocess.run(
        [
            sys.executable, "-m", "agent.checkpoint",
            "--run-id", "proc-refund-01",
            "--order-id", oid,
            "--data", str(data_dir),
            "--runs-db", str(runs_db),
            "--ledger-db", str(ledger_db),
            "--kill-after", "2",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 137

    # 进程 2：重启从第 3 跳续跑至完成并执行动作（入账 1 次）
    p2 = subprocess.run(
        [
            sys.executable, "-m", "agent.checkpoint",
            "--run-id", "proc-refund-01",
            "--order-id", oid,
            "--data", str(data_dir),
            "--runs-db", str(runs_db),
            "--ledger-db", str(ledger_db),
            "--resume",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 0
    assert "从第 3 跳续跑" in p2.stdout
    assert "ledger_count=1" in p2.stdout

    with MockLedger(ledger_db) as ledger:
        assert ledger.execution_count(order_id=oid) == 1
        assert ledger.is_balanced(oid, "gl_ledger", 16086)
