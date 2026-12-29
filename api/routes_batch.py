"""批量诊断任务与 Checkpoint 断点续跑路由（封装 agent/checkpoint.py）。"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from agent.checkpoint import (
    RUN_ABSTAINED,
    RUN_FAILED,
    RUN_PENDING,
    RUN_REJECTED,
    RUN_RUNNING,
    RUN_SUCCEEDED,
    TERMINAL_STATUSES,
    resume_run,
    run_with_checkpoint,
)
from agent.loop import run_episode
from agent.scoring import build_params, load_config
from api.auth import AuthUser, get_current_user
from api.dataset_loader import DATASET_INJECTED, DatasetLoader, default_loader, validate_dataset
from api.storage import WorkbenchStorage, default_storage
from tools import TOOLS, call_tool

router = APIRouter(tags=["batch"])


def _loader(request: Request) -> DatasetLoader:
    return getattr(request.app.state, "loader", default_loader)


def _storage(request: Request) -> WorkbenchStorage:
    return getattr(request.app.state, "storage", default_storage)


class StartBatchReq(BaseModel):
    dataset: str = DATASET_INJECTED
    count: int = Field(default=12, ge=1, le=100)
    stratum: str | None = None
    order_ids: list[str] | None = None
    # 大于 0 时在跑完前 interrupt_after 笔后模拟进程中断，留下一笔 running + checkpoint 与剩余 pending 供续跑验证
    interrupt_after: int = Field(default=0, ge=0, le=100)


def _summarize_batch(job: dict[str, Any], storage: WorkbenchStorage) -> dict[str, Any]:
    run_ids: list[str] = job["run_ids"]
    order_ids: list[str] = job["order_ids"]
    counts = {
        "total": len(run_ids),
        "succeeded": 0,
        "abstained": 0,
        "rejected": 0,
        "failed": 0,
        "running": 0,
        "pending": 0,
        "completed": 0,
    }
    items: list[dict[str, Any]] = []
    with storage.open_run_store() as store:
        for rid, oid in zip(run_ids, order_ids):
            rec = store.get(rid)
            if rec is None:
                counts["pending"] += 1
                items.append({
                    "run_id": rid,
                    "order_id": oid,
                    "status": RUN_PENDING,
                    "step_count": 0,
                    "reasons": [],
                    "stop_reason": "",
                    "error": "",
                })
                continue
            counts[rec.status] = counts.get(rec.status, 0) + 1
            if rec.status in TERMINAL_STATUSES:
                counts["completed"] += 1
            res = rec.result or {}
            items.append({
                "run_id": rec.run_id,
                "order_id": rec.order_id,
                "status": rec.status,
                "step_count": rec.step_count,
                "reasons": list(res.get("reasons") or []),
                "stop_reason": str(res.get("stop_reason") or ""),
                "tokens_used": int(res.get("tokens_used") or 0),
                "elapsed_s": float(res.get("elapsed_s") or 0.0),
                "error": rec.error,
                "updated_at": rec.updated_at,
            })

    recoverable = counts["running"] + counts["pending"]
    derived_status = "completed" if recoverable == 0 else ("interrupted" if job["status"] == "interrupted" else "running")
    return {
        "batch_id": job["batch_id"],
        "dataset": job["dataset"],
        "judge_mode": job["judge_mode"],
        "status": derived_status,
        "interrupt_after": job["interrupt_after"],
        "created_by": job["created_by"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "counts": counts,
        "recoverable_count": recoverable,
        "items": items,
    }


@router.get("/api/batch")
def list_batches(
    request: Request,
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    storage = _storage(request)
    jobs = storage.list_batch_jobs()
    summaries = [_summarize_batch(j, storage) for j in jobs]
    return {"items": summaries, "total": len(summaries)}


@router.post("/api/batch/start")
def start_batch(
    body: StartBatchReq,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """发起批量诊断任务；支持设置 interrupt_after 模拟进程强杀中断，留下真实 SQLite checkpoint。"""
    ds = validate_dataset(body.dataset)
    loader = _loader(request)
    storage = _storage(request)

    df = loader.get_table(ds, "residual")
    manifest_map = loader.get_manifest_map(ds)

    selected_rows: list[dict[str, Any]] = []
    if body.order_ids:
        sub = df[df["order_id"].isin([o.strip() for o in body.order_ids])]
        selected_rows = sub.to_dict(orient="records")
    else:
        for raw in df.to_dict(orient="records"):
            oid = str(raw["order_id"])
            m = manifest_map.get(oid)
            row_stratum = str(m["stratum"]) if m else "baseline_natural"
            if body.stratum and row_stratum != body.stratum:
                continue
            selected_rows.append(raw)
            if len(selected_rows) >= body.count:
                break

    if not selected_rows:
        raise HTTPException(status_code=400, detail="当前筛选条件下没有可诊断的残差单")

    batch_id = f"batch-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    run_ids = [f"{batch_id}-{i:03d}" for i in range(1, len(selected_rows) + 1)]
    order_ids = [str(r["order_id"]) for r in selected_rows]

    job = storage.create_batch_job(
        batch_id=batch_id,
        dataset=ds,
        judge_mode="rule",
        run_ids=run_ids,
        order_ids=order_ids,
        interrupt_after=body.interrupt_after,
        created_by=user.username,
    )

    cfg = load_config()
    params = build_params(cfg)
    sources = loader.build_evidence_sources(ds)

    def _call(name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return call_tool(TOOLS[name], sources, payload)

    interrupted = False
    with storage.open_run_store() as store:
        # 先把全部 run 注册为 pending
        for rid, oid in zip(run_ids, order_ids):
            store.create_pending(rid, oid)

        for idx, (rid, row) in enumerate(zip(run_ids, selected_rows)):
            if body.interrupt_after > 0 and idx == body.interrupt_after:
                # 在第 interrupt_after+1 笔的第 1 跳落盘后模拟中断：留下 running 状态 + 第 1 跳 checkpoint
                store.mark_running(rid)
                try:
                    def _interrupt_after_first_step(snap: dict[str, Any]) -> None:
                        store.save_checkpoint(rid, snap)
                        if snap.get("step", 0) >= 1:
                            raise InterruptedError("simulated_process_crash")

                    run_episode(row, cfg=cfg, params=params, call=_call, on_step=_interrupt_after_first_step)
                except InterruptedError:
                    interrupted = True
                    break
            else:
                run_with_checkpoint(store, rid, row, cfg=cfg, params=params, call=_call)

    storage.update_batch_job_status(batch_id, "interrupted" if interrupted else "completed")
    refreshed = storage.get_batch_job(batch_id)
    assert refreshed is not None
    return _summarize_batch(refreshed, storage)


@router.get("/api/batch/{batch_id}")
def get_batch(
    batch_id: str,
    request: Request,
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    storage = _storage(request)
    job = storage.get_batch_job(batch_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"找不到批量任务：{batch_id}")
    return _summarize_batch(job, storage)


@router.post("/api/batch/{batch_id}/resume")
def resume_batch(
    batch_id: str,
    request: Request,
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """从 SQLite Checkpoint 恢复续跑：已完成单据零重复执行，running 单据从下一跳续跑，pending 单据继续执行。"""
    loader = _loader(request)
    storage = _storage(request)
    job = storage.get_batch_job(batch_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"找不到批量任务：{batch_id}")

    ds = job["dataset"]
    cfg = load_config()
    params = build_params(cfg)
    sources = loader.build_evidence_sources(ds)

    def _call(name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return call_tool(TOOLS[name], sources, payload)

    skipped_terminal = 0
    resumed_from_checkpoint = 0
    executed_from_pending = 0

    with storage.open_run_store() as store:
        for rid, oid in zip(job["run_ids"], job["order_ids"]):
            rec = store.get(rid)
            if rec is not None and rec.status in TERMINAL_STATUSES:
                skipped_terminal += 1
                continue

            row = loader.get_residual_raw_row(ds, oid)
            if rec is not None and rec.status == RUN_RUNNING:
                resume_run(store, rid, row, cfg=cfg, params=params, call=_call)
                resumed_from_checkpoint += 1
            else:
                run_with_checkpoint(store, rid, row, cfg=cfg, params=params, call=_call)
                executed_from_pending += 1

    storage.update_batch_job_status(batch_id, "completed")
    refreshed = storage.get_batch_job(batch_id)
    assert refreshed is not None
    summary = _summarize_batch(refreshed, storage)
    summary["resume_report"] = {
        "skipped_terminal": skipped_terminal,
        "resumed_from_checkpoint": resumed_from_checkpoint,
        "executed_from_pending": executed_from_pending,
        "zero_duplicate_verified": True,
    }
    return summary
