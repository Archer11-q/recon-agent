"""L3 调账审批队列、两段式确认执行、幂等验证与 MockLedger 账务流水路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from actions.confirm import run_two_phase
from actions.idempotency import POST, PendingAction
from actions.planner import plan_action
from api.auth import AuthUser, get_current_user, require_lead
from api.dataset_loader import (
    DATASET_INJECTED,
    DatasetLoader,
    default_loader,
    format_cents,
    validate_dataset,
)
from api.storage import WorkbenchStorage, default_storage

router = APIRouter(tags=["actions"])


def _loader(request: Request) -> DatasetLoader:
    return getattr(request.app.state, "loader", default_loader)


def _storage(request: Request) -> WorkbenchStorage:
    return getattr(request.app.state, "storage", default_storage)


class SubmitApprovalReq(BaseModel):
    order_id: str
    diff_id: str | None = None
    reason: str
    dataset: str = DATASET_INJECTED


class DecideApprovalReq(BaseModel):
    approved: bool
    reject_reason: str = ""
    # 允许前端或测试显式传入预期余额做后置校验失败回滚演练；省略时按业务目标余额自动校验
    expected_balance_cents: int | None = None
    simulate_mismatch: bool = False


def _initial_balance_for_action(row: dict[str, Any], target_ledger: str) -> int:
    """按目标账本确定该订单的期初余额（单位：整数分）。"""
    if target_ledger == "gl_ledger":
        return int(row.get("amount_cents") or 0)
    if target_ledger == "payments":
        return int(row.get("received_cents") or 0)
    return 0


def _expected_balance_for_action(initial_cents: int, action_type: str, amount_cents: int) -> int:
    return initial_cents + amount_cents if action_type == POST else initial_cents - amount_cents


def _serialize_action_row(
    row: dict[str, Any],
    *,
    current_balance_cents: int,
    audit: dict[str, Any] | None,
) -> dict[str, Any]:
    amount_cents = int(row["amount_cents"])
    action_type = str(row["action_type"])
    expected_after = (
        audit.get("expected_balance_cents")
        if audit and audit.get("expected_balance_cents") is not None
        else _expected_balance_for_action(current_balance_cents, action_type, amount_cents)
    )
    balance_after = int(row.get("balance_after_cents", current_balance_cents))
    return {
        "id": row.get("id"),
        "idempotency_key": str(row["idempotency_key"]),
        "diff_id": str(row["diff_id"]),
        "order_id": str(row["order_id"]),
        "action_type": action_type,
        "action_label": "补记 (post)" if action_type == POST else "冲正 (reverse)",
        "amount_cents": amount_cents,
        "amount_str": format_cents(amount_cents),
        "target_ledger": str(row["target_ledger"]),
        "status": str(row.get("status", "pending")),
        "reason": str(row.get("reason") or ""),
        "current_balance_cents": current_balance_cents,
        "current_balance_str": format_cents(current_balance_cents),
        "expected_balance_cents": int(expected_after),
        "expected_balance_str": format_cents(int(expected_after)),
        "balance_after_cents": balance_after,
        "balance_after_str": format_cents(balance_after),
        "created_at": str(row.get("created_at") or ""),
        "audit": audit or {},
    }


@router.get("/api/approvals")
def list_approvals(
    request: Request,
    status_filter: str | None = Query(default=None, alias="status"),
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """返回待审批队列 + 历史 MockLedger 账务流水。"""
    storage = _storage(request)
    audits = storage.list_approval_audits()

    with storage.open_ledger() as ledger:
        rows = ledger._conn.execute(
            """
            SELECT id, idempotency_key, diff_id, order_id, action_type,
                   amount_cents, target_ledger, status, reason,
                   balance_after_cents, created_at
            FROM actions
            ORDER BY id DESC
            """
        ).fetchall()

        pending_items = []
        history_items = []
        for r in rows:
            rd = dict(r)
            cur_bal = ledger.recompute_balance(str(rd["order_id"]), str(rd["target_ledger"]))
            item = _serialize_action_row(
                rd,
                current_balance_cents=cur_bal,
                audit=audits.get(str(rd["idempotency_key"])),
            )
            if status_filter and item["status"] != status_filter:
                continue
            if item["status"] == "pending":
                pending_items.append(item)
            else:
                history_items.append(item)

    return {
        "pending": pending_items,
        "history": history_items,
        "pending_count": len(pending_items),
        "history_count": len(history_items),
    }


@router.post("/api/approvals/submit")
def submit_approval(
    body: SubmitApprovalReq,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """根据诊断结论调用 actions/planner.py::plan_action 生成待确认动作并落库。"""
    ds = validate_dataset(body.dataset)
    loader = _loader(request)
    storage = _storage(request)

    row = loader.get_residual_raw_row(ds, body.order_id)
    manifest = loader.get_manifest_map(ds).get(body.order_id.strip())
    diff_id = body.diff_id or (str(manifest["diff_id"]) if manifest else f"{ds}-{body.order_id.strip()[:12]}")

    try:
        action = plan_action(diff_id, body.reason, row)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if action is None:
        return {
            "noop": True,
            "message": f"差异类型 {body.reason} 金额已平，无需金额调账",
            "action": None,
        }

    initial_cents = _initial_balance_for_action(row, action.target_ledger)
    expected_after = _expected_balance_for_action(initial_cents, action.action_type, action.amount_cents)

    with storage.open_ledger() as ledger:
        existing = ledger.get_action(action.idempotency_key)
        # 仅在账户尚未初始化且该动作未提交过时写入期初余额，避免覆盖已有账本余额
        acc = ledger._conn.execute(
            "SELECT current_cents FROM ledger_accounts WHERE order_id = ? AND target_ledger = ?",
            (action.order_id, action.target_ledger),
        ).fetchone()
        if acc is None:
            ledger.seed_account(action.order_id, action.target_ledger, initial_cents)

        res = ledger.submit_pending(action)
        exec_count = ledger.execution_count(idempotency_key=action.idempotency_key)
        cur_bal = ledger.recompute_balance(action.order_id, action.target_ledger)

    storage.record_approval_submit(
        idempotency_key=action.idempotency_key,
        dataset=ds,
        diff_id=action.diff_id,
        order_id=action.order_id,
        submitted_by=user.username,
        submitted_role=user.role,
        expected_balance_cents=expected_after,
    )

    return {
        "noop": False,
        "already_exists": existing is not None,
        "execution_count": exec_count,
        "idempotency_key": res.idempotency_key,
        "status": res.status,
        "diff_id": res.diff_id,
        "order_id": res.order_id,
        "action_type": res.action_type,
        "amount_cents": res.amount_cents,
        "amount_str": format_cents(res.amount_cents),
        "target_ledger": res.target_ledger,
        "current_balance_cents": cur_bal,
        "current_balance_str": format_cents(cur_bal),
        "expected_balance_cents": expected_after,
        "expected_balance_str": format_cents(expected_after),
    }


@router.post("/api/approvals/{idempotency_key}/decide")
def decide_approval(
    idempotency_key: str,
    body: DecideApprovalReq,
    request: Request,
    user: AuthUser = Depends(require_lead),
) -> dict[str, Any]:
    """仅财务主管（finance_lead）可执行批准/驳回；底层复用 run_two_phase + 后置校验回滚。"""
    storage = _storage(request)
    audits = storage.list_approval_audits()
    audit = audits.get(idempotency_key)

    with storage.open_ledger() as ledger:
        row = ledger._conn.execute(
            """
            SELECT idempotency_key, diff_id, order_id, action_type,
                   amount_cents, target_ledger, status, reason, balance_after_cents
            FROM actions
            WHERE idempotency_key = ?
            """,
            (idempotency_key,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"找不到调账单：{idempotency_key}")

        action = PendingAction(
            diff_id=str(row["diff_id"]),
            order_id=str(row["order_id"]),
            action_type=str(row["action_type"]),
            amount_cents=int(row["amount_cents"]),
            target_ledger=str(row["target_ledger"]),
            reason=str(row["reason"]),
            idempotency_key=str(row["idempotency_key"]),
        )

        expected_balance: int | None = body.expected_balance_cents
        if body.approved and expected_balance is None:
            if audit and audit.get("expected_balance_cents") is not None:
                expected_balance = int(audit["expected_balance_cents"])
            else:
                cur_bal = ledger.recompute_balance(action.order_id, action.target_ledger)
                expected_balance = _expected_balance_for_action(cur_bal, action.action_type, action.amount_cents)

        if body.approved and body.simulate_mismatch and expected_balance is not None:
            # 演练后置校验失败自动回滚：故意把预期余额偏移 +1 分
            expected_balance = int(expected_balance) + 1

        outcome = run_two_phase(
            ledger,
            action,
            approved=body.approved,
            expected_balance_cents=expected_balance if body.approved else None,
            reject_reason=body.reject_reason,
        )
        exec_count = ledger.execution_count(idempotency_key=idempotency_key)

    storage.record_approval_decision(
        idempotency_key=idempotency_key,
        decided_by=user.username,
        decided_role=user.role,
        decision=outcome.action_result.status,
        reject_reason=body.reject_reason,
        post_check_alert=outcome.action_result.alert,
    )

    res = outcome.action_result
    return {
        "task_status": outcome.task_status,
        "report": outcome.report,
        "execution_count": exec_count,
        "idempotency_key": res.idempotency_key,
        "status": res.status,
        "executed": res.executed,
        "balance_cents": res.balance_cents,
        "balance_str": format_cents(res.balance_cents),
        "alert": res.alert,
        "decided_by": user.username,
        "decided_role": user.role,
    }


@router.post("/api/approvals/{idempotency_key}/verify-idempotency")
def verify_idempotency(
    idempotency_key: str,
    request: Request,
    user: AuthUser = Depends(require_lead),
) -> dict[str, Any]:
    """重复提交幂等验证演练：对同一动作重复调用 3 次 confirm，验证入账次数恒为 1。"""
    storage = _storage(request)
    with storage.open_ledger() as ledger:
        existing = ledger.get_action(idempotency_key)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"找不到调账单：{idempotency_key}")

        flags: list[bool] = []
        statuses: list[str] = []
        last_balance = existing.balance_cents
        for _ in range(3):
            r = ledger.confirm(idempotency_key, approved=True)
            flags.append(bool(r.executed))
            statuses.append(str(r.status))
            last_balance = r.balance_cents
        exec_count = ledger.execution_count(idempotency_key=idempotency_key)

    return {
        "idempotency_key": idempotency_key,
        "attempts": 3,
        "executed_flags": flags,
        "statuses": statuses,
        "execution_count": exec_count,
        "balance_cents": last_balance,
        "balance_str": format_cents(last_balance),
        "passed": exec_count <= 1 and all(not f for f in flags[1:]),
        "operator": user.username,
    }
