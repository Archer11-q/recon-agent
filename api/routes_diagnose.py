"""残差队列查询、SSE 流式诊断（Rule / LLM + 拔源演练）与审计证据包导出路由。"""

from __future__ import annotations

import json
import time
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from actions.planner import plan_action
from agent.hypotheses import HYPOTHESIS_BY_KEY, REFUTE, SUPPORT
from agent.llm_judge import load_llm_config, run_llm_episode
from agent.loop import ABSTAIN, CONCLUSION, REJECT, Episode, run_episode, validate_row
from agent.scoring import build_params, load_config
from api.auth import ROLE_LEAD, AuthUser, get_current_user
from api.dataset_loader import (
    DATASET_INJECTED,
    DatasetLoader,
    default_loader,
    format_cents,
    safe_int,
    serialize_row,
    validate_dataset,
)
from api.storage import WorkbenchStorage, default_storage
from eval.judge import compute_confidence_score
from tools import TOOLS, call_tool

router = APIRouter(tags=["diagnose"])

AVAILABLE_SOURCES = tuple(TOOLS.keys())

REASON_LABELS: dict[str, str] = {
    "cross_day": "跨日入账错位",
    "combo_payment": "组合支付凭证漏记",
    "installment_fee": "分期手续费未入账",
    "refund_not_posted": "退款未同步冲减",
    "duplicate_charge": "渠道重复扣款",
    "order_void": "作废订单仍收款",
}


def _loader(request: Request) -> DatasetLoader:
    return getattr(request.app.state, "loader", default_loader)


def _storage(request: Request) -> WorkbenchStorage:
    return getattr(request.app.state, "storage", default_storage)


def _sse_event(event: str, data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


def _norm_diag_status(ep_status: str | None) -> str:
    if ep_status in (CONCLUSION, "succeeded", "concluded"):
        return "concluded"
    if ep_status in (ABSTAIN, "abstained"):
        return "abstained"
    if ep_status in (REJECT, "rejected"):
        return "rejected"
    return "undiagnosed"


def _summarize_envelope(source: str, env: dict[str, Any]) -> str:
    status = env.get("status", "unknown")
    if status != "ok":
        return f"[{status}] {env.get('what_is_missing') or env.get('reason') or '证据不可用'}"
    data = env.get("data") or {}
    if source == "get_payments":
        lines = data.get("lines") or []
        pay_date = data.get("pay_date") or "-"
        return f"支付日={pay_date}，实收={format_cents(safe_int(data.get('received_cents')))}，明细={len(lines)} 行"
    if source == "get_order":
        order_date = data.get("order_date") or "-"
        return f"下单日={order_date}，状态={data.get('order_status')}，应收={format_cents(safe_int(data.get('receivable_cents')))}，明细数={data.get('n_items')}"
    if source == "get_refunds":
        refs = data.get("refunds") or []
        return f"查回退款记录 {len(refs)} 笔，退款合计={format_cents(safe_int(data.get('total_refund_cents')))}"
    if source == "get_items_total":
        return f"明细行合计={format_cents(safe_int(data.get('items_total_cents')))}，行项数={data.get('n_items')}"
    if source == "get_batch_meta":
        return f"批次 {data.get('batch_id')}，笔数={data.get('n_entries')}，总额={format_cents(safe_int(data.get('total_amount_cents')))}"
    return "已取证"


def _row_snapshot(row: dict[str, Any]) -> dict[str, Any]:
    """提取三账核心日期与金额快照，便于抽屉一眼判别跨日切单 vs 付款延迟 vs 金额差。"""
    import pandas as pd

    ser = serialize_row(row)
    pay_delay_days: int | None = None
    ledger_offset_days: int | None = None
    try:
        od = pd.Timestamp(row.get("order_date")) if not pd.isna(row.get("order_date")) else None
        pd_ts = pd.Timestamp(row.get("pay_date")) if not pd.isna(row.get("pay_date")) else None
        ed = pd.Timestamp(row.get("entry_date")) if not pd.isna(row.get("entry_date")) else None
        if od is not None and pd_ts is not None:
            pay_delay_days = int((pd_ts.normalize() - od.normalize()).days)
        if pd_ts is not None and ed is not None:
            ledger_offset_days = int((ed.normalize() - pd_ts.normalize()).days)
    except Exception:
        pass

    return {
        "order_date": ser.get("order_date"),
        "pay_date": ser.get("pay_date"),
        "entry_date": ser.get("entry_date"),
        "pay_delay_days": pay_delay_days,
        "ledger_offset_days": ledger_offset_days,
        "receivable_str": ser.get("receivable_str"),
        "received_str": ser.get("received_str"),
        "amount_str": ser.get("amount_str"),
        "prematch_reason": ser.get("reason"),
    }


def _map_outcome(verdict: str) -> str:
    if verdict == SUPPORT:
        return "supported"
    if verdict == REFUTE:
        return "falsified"
    return "inconclusive"


def _build_step_event(trace_step: dict[str, Any], evidence: dict[str, dict[str, Any]]) -> dict[str, Any]:
    source = str(trace_step.get("source") or "")
    verdicts = trace_step.get("verdicts") or {}
    basis = trace_step.get("basis") or {}
    hypotheses = []
    for h_key, v in verdicts.items():
        h_obj = HYPOTHESIS_BY_KEY.get(h_key)
        hypotheses.append({
            "hypothesis_id": h_key,
            "hypothesis_name": h_obj.name if h_obj else REASON_LABELS.get(h_key, h_key),
            "outcome": _map_outcome(str(v)),
            "raw_verdict": str(v),
            "rule": (basis.get(h_key) or {}).get("rule") or "",
        })
    env = evidence.get(source) or {}
    return {
        "step": int(trace_step.get("step", 0)),
        "source_tool": source,
        "tool_status": str(trace_step.get("tool_status") or env.get("status") or "unknown"),
        "evidence_summary": _summarize_envelope(source, env),
        "hypotheses": hypotheses,
        "remaining": list(trace_step.get("remaining") or []),
        "conclusions": list(trace_step.get("conclusions") or []),
        "excluded": list(trace_step.get("excluded") or []),
        "tokens_used": int(trace_step.get("tokens_used", 0)),
        "elapsed_s": float(trace_step.get("elapsed_s", 0.0)),
    }


def _build_action_plan_payload(diff_id: str, ep: Episode, row: dict[str, Any]) -> dict[str, Any] | None:
    if ep.status != CONCLUSION or not ep.reasons:
        return None
    primary = ep.reasons[0]
    try:
        action = plan_action(diff_id, primary, row)
    except ValueError as exc:
        return {
            "noop": True,
            "reason": primary,
            "message": str(exc),
        }
    if action is None:
        return {
            "noop": True,
            "reason": primary,
            "message": f"{REASON_LABELS.get(primary, primary)} 仅涉及账期错位，金额已平，无需金额调账",
        }
    return {
        "noop": False,
        "idempotency_key": action.idempotency_key,
        "diff_id": action.diff_id,
        "order_id": action.order_id,
        "action_type": action.action_type,
        "action_label": "补记 (post)" if action.action_type == "post" else "冲正 (reverse)",
        "amount_cents": action.amount_cents,
        "amount_str": format_cents(action.amount_cents),
        "target_ledger": action.target_ledger,
        "reason": action.reason,
        "reason_label": REASON_LABELS.get(action.reason, action.reason),
    }


@router.get("/api/residuals")
def list_residuals(
    request: Request,
    dataset: str = Query(default=DATASET_INJECTED),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    stratum: str | None = Query(default=None),
    diag_status: str | None = Query(default=None),
    prematch_reason: str | None = Query(default=None),
    order_id: str | None = Query(default=None),
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """返回残差单分页列表，关联分层标签与最新诊断状态。"""
    ds = validate_dataset(dataset)
    loader = _loader(request)
    storage = _storage(request)

    df = loader.get_table(ds, "residual")
    manifest_map = loader.get_manifest_map(ds)
    diag_meta_map = storage.get_diagnosis_meta_map(ds)

    # 读取 RunStore 中按 order_id 的最新 run
    latest_run_by_order: dict[str, dict[str, Any]] = {}
    with storage.open_run_store() as store:
        for rec in store.list_runs():
            latest_run_by_order[rec.order_id] = {
                "run_id": rec.run_id,
                "status": rec.status,
                "result": rec.result,
                "updated_at": rec.updated_at,
            }

    records: list[dict[str, Any]] = []
    q_oid = order_id.strip().lower() if order_id else ""

    for raw in df.to_dict(orient="records"):
        oid = str(raw.get("order_id") or "")
        if q_oid and q_oid not in oid.lower():
            continue
        if prematch_reason and str(raw.get("reason") or "") != prematch_reason:
            continue

        manifest = manifest_map.get(oid)
        row_stratum = str(manifest["stratum"]) if manifest else "baseline_natural"
        if stratum and row_stratum != stratum:
            continue

        run_info = latest_run_by_order.get(oid)
        meta = diag_meta_map.get(oid)
        cur_diag_status = _norm_diag_status(run_info["status"] if run_info else None)
        if diag_status and cur_diag_status != diag_status:
            continue

        item = serialize_row(raw)
        rec_c = item.get("receivable_cents")
        rcv_c = item.get("received_cents")
        amt_c = item.get("amount_cents")
        pay_diff = (rcv_c - rec_c) if (rcv_c is not None and rec_c is not None) else None
        gl_diff = (amt_c - rcv_c) if (amt_c is not None and rcv_c is not None) else None

        res_payload = (run_info or {}).get("result") or {}
        reasons = list(res_payload.get("reasons") or [])

        item.update({
            "diff_id": str(manifest["diff_id"]) if manifest else f"{ds}-{oid[:12]}",
            "stratum": row_stratum,
            "expected_reason": manifest.get("expected_reason") if manifest else None,
            "pay_minus_order_cents": pay_diff,
            "pay_minus_order_str": format_cents(pay_diff),
            "gl_minus_pay_cents": gl_diff,
            "gl_minus_pay_str": format_cents(gl_diff),
            "diag_status": cur_diag_status,
            "diag_reasons": reasons,
            "diag_reason_labels": [REASON_LABELS.get(r, r) for r in reasons],
            "confidence": float(meta["confidence"]) if meta else None,
            "judge_mode": str(meta["judge_mode"]) if meta else None,
            "last_run_id": run_info["run_id"] if run_info else None,
        })
        records.append(item)

    total = len(records)
    start = max(0, (page - 1) * page_size)
    page_items = records[start : start + page_size]

    return {
        "dataset": ds,
        "page": page,
        "page_size": page_size,
        "total": total,
        "available_sources": list(AVAILABLE_SOURCES),
        "items": page_items,
    }


class DiagnoseStreamReq(BaseModel):
    order_id: str
    dataset: str = DATASET_INJECTED
    judge_mode: str = "rule"  # rule | llm
    disabled_sources: list[str] = Field(default_factory=list)


@router.post("/api/diagnose/stream")
def diagnose_stream(
    body: DiagnoseStreamReq,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> StreamingResponse:
    """单笔残差 SSE 流式诊断，支持 Rule / LLM 切换与拔源演练。"""
    ds = validate_dataset(body.dataset)
    mode = (body.judge_mode or "rule").strip().lower()
    if mode not in ("rule", "llm"):
        raise HTTPException(status_code=400, detail=f"不支持的判定模式：{body.judge_mode}")

    disabled = [s for s in body.disabled_sources if s in TOOLS]
    if disabled and user.role != ROLE_LEAD:
        raise HTTPException(status_code=403, detail="拔源故障演练开关仅限财务主管（finance_lead）使用")

    loader = _loader(request)
    storage = _storage(request)
    row = loader.get_residual_raw_row(ds, body.order_id)
    manifest = loader.get_manifest_map(ds).get(body.order_id.strip())
    diff_id = str(manifest["diff_id"]) if manifest else f"{ds}-{body.order_id.strip()[:12]}"
    run_id = f"diag-{ds}-{body.order_id.strip()[:12]}-{int(time.time() * 1000)}"

    def _event_gen() -> Iterator[str]:
        started = time.perf_counter()
        issues = validate_row(row)
        yield _sse_event("validate", {
            "order_id": body.order_id.strip(),
            "diff_id": diff_id,
            "passed": len(issues) == 0,
            "issues": issues,
            "judge_mode": mode,
            "disabled_sources": disabled,
            "snapshot": _row_snapshot(row),
        })

        sources = loader.build_evidence_sources(ds, disabled_sources=disabled)

        def _call(name: str, payload: dict[str, Any]) -> dict[str, Any]:
            return call_tool(TOOLS[name], sources, payload)

        cost_cny = 0.0
        rationale = ""

        if mode == "rule":
            cfg = load_config()
            params = build_params(cfg)
            collected_steps: list[dict[str, Any]] = []

            def _on_step(snap: dict[str, Any]) -> None:
                if snap.get("trace"):
                    collected_steps.append(
                        _build_step_event(snap["trace"][-1], snap.get("evidence") or {})
                    )

            ep = run_episode(row, cfg=cfg, params=params, call=_call, on_step=_on_step)
            for st in collected_steps:
                yield _sse_event("step", st)
        else:
            try:
                llm_cfg = load_llm_config()
            except RuntimeError as exc:
                yield _sse_event("error", {"message": str(exc)})
                yield _sse_event("done", {"run_id": run_id, "order_id": body.order_id.strip(), "ok": False})
                return

            ep, usage_meta = run_llm_episode(row, call=_call, llm_cfg=llm_cfg)
            cost_cny = float(usage_meta.get("cost_cny", 0.0))
            for idx, (src_name, env) in enumerate(ep.evidence.items(), start=1):
                yield _sse_event("step", {
                    "step": idx,
                    "source_tool": src_name,
                    "tool_status": str(env.get("status") or "unknown"),
                    "evidence_summary": _summarize_envelope(src_name, env),
                    "hypotheses": [],
                    "remaining": [],
                    "conclusions": list(ep.reasons),
                    "excluded": list(ep.excluded),
                    "tokens_used": ep.tokens_used,
                    "elapsed_s": ep.elapsed_s,
                })
            if ep.trace and isinstance(ep.trace[0], dict):
                rationale = str(ep.trace[0].get("rationale") or "")
            yield _sse_event("step", {
                "step": len(ep.evidence) + 1,
                "source_tool": f"llm_judge ({llm_cfg.model})",
                "tool_status": "ok" if not (ep.trace and ep.trace[0].get("error")) else "error",
                "evidence_summary": rationale or "已完成三账与证据综合研判",
                "hypotheses": [],
                "remaining": [],
                "conclusions": list(ep.reasons),
                "excluded": list(ep.excluded),
                "tokens_used": ep.tokens_used,
                "elapsed_s": ep.elapsed_s,
            })

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        confidence = round(float(compute_confidence_score(ep)), 4)

        # 持久化到 RunStore 与 diagnosis_meta
        with storage.open_run_store() as store:
            store.create_pending(run_id, body.order_id.strip())
            store.mark_running(run_id)
            store.save_checkpoint(run_id, {
                "step": len(ep.trace),
                "trace": list(ep.trace),
                "evidence": ep.evidence,
                "conclusions": list(ep.reasons),
                "excluded": list(ep.excluded),
                "missing": list(ep.missing),
                "tokens_used": ep.tokens_used,
            })
            store.finish(run_id, ep)

        storage.save_diagnosis_meta(
            run_id=run_id,
            dataset=ds,
            order_id=body.order_id.strip(),
            judge_mode=mode,
            confidence=confidence,
            cost_cny=cost_cny,
            disabled_sources=disabled,
            rationale=rationale,
            operator=user.username,
        )

        verdict_payload = {
            "run_id": run_id,
            "diff_id": diff_id,
            "order_id": body.order_id.strip(),
            "status": _norm_diag_status(ep.status),
            "raw_status": ep.status,
            "stop_reason": ep.stop_reason,
            "reasons": list(ep.reasons),
            "reason_labels": [REASON_LABELS.get(r, r) for r in ep.reasons],
            "excluded": list(ep.excluded),
            "unknown": list(ep.unknown),
            "missing": list(ep.missing),
            "data_issues": list(ep.data_issues),
            "confidence": confidence,
            "tokens": ep.tokens_used,
            "cost_cny": cost_cny,
            "latency_ms": latency_ms,
            "rationale": rationale,
            "handoff_context": ep.handoff_context() if ep.status == ABSTAIN else None,
        }
        yield _sse_event("verdict", verdict_payload)

        action_plan = _build_action_plan_payload(diff_id, ep, row)
        yield _sse_event("action_plan", action_plan)
        yield _sse_event("done", {"run_id": run_id, "order_id": body.order_id.strip(), "dataset": ds, "ok": True})

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/orders/{order_id}/evidence-pack")
def export_evidence_pack(
    order_id: str,
    request: Request,
    dataset: str = Query(default=DATASET_INJECTED),
    fmt: str = Query(default="json", alias="format"),
    user: AuthUser = Depends(get_current_user),
) -> Any:
    """导出审计证据包（三账快照 + 诊断轨迹 + 裁决 + 调账审批流水），支持 JSON / Markdown。"""
    ds = validate_dataset(dataset)
    loader = _loader(request)
    storage = _storage(request)

    reconcile_view = loader.get_reconcile_view(ds, order_id)
    oid = order_id.strip()

    with storage.open_run_store() as store:
        runs = [r for r in store.list_runs() if r.order_id == oid]
    latest_run = runs[-1] if runs else None
    diag_meta = storage.get_diagnosis_meta_map(ds).get(oid)

    audits = storage.list_approval_audits()
    with storage.open_ledger() as ledger:
        action_rows = ledger._conn.execute(
            "SELECT * FROM actions WHERE order_id = ? ORDER BY id ASC",
            (oid,),
        ).fetchall()
        actions = []
        for r in action_rows:
            rd = dict(r)
            rd["amount_str"] = format_cents(int(rd["amount_cents"]))
            rd["balance_after_str"] = format_cents(int(rd["balance_after_cents"]))
            rd["audit"] = audits.get(str(rd["idempotency_key"])) or {}
            actions.append(rd)

    pack = {
        "exported_by": user.username,
        "exported_role": user.role,
        "dataset": ds,
        "order_id": oid,
        "reconcile_view": reconcile_view,
        "latest_diagnosis": (
            {
                "run_id": latest_run.run_id,
                "status": latest_run.status,
                "step_count": latest_run.step_count,
                "result": latest_run.result,
                "trace": (latest_run.state or {}).get("trace") or [],
                "meta": diag_meta,
                "updated_at": latest_run.updated_at,
            }
            if latest_run
            else None
        ),
        "actions": actions,
    }

    if fmt.lower() in ("md", "markdown"):
        s = reconcile_view["summary"]
        lines = [
            f"# 审计证据包 · 订单 `{oid}`",
            "",
            f"- **数据集**：`{ds}`",
            f"- **导出操作员**：`{user.username}`（{user.display_name}）",
            "",
            "## 1. 三账金额快照（精确到分）",
            "| 账目 | 金额 (BRL) | 整数分 (cents) |",
            "| --- | ---: | ---: |",
            f"| 订单应收 (receivable) | {s['receivable_str'] or '-'} | {s['receivable_cents']} |",
            f"| 支付实收 (received) | {s['received_str'] or '-'} | {s['received_cents']} |",
            f"| 凭证入账 (gl_ledger) | {s['gl_amount_str'] or '-'} | {s['gl_amount_cents']} |",
            f"| 支付 - 订单差额 | {s['pay_minus_order_str'] or '-'} | {s['pay_minus_order_cents']} |",
            f"| 凭证 - 支付差额 | {s['gl_minus_pay_str'] or '-'} | {s['gl_minus_pay_cents']} |",
            "",
            "## 2. AI 诊断结论与推理轨迹",
        ]
        if pack["latest_diagnosis"]:
            d = pack["latest_diagnosis"]
            res = d["result"] or {}
            lines.extend([
                f"- **Run ID**：`{d['run_id']}`",
                f"- **状态**：`{d['status']}`（终止原因：`{res.get('stop_reason')}`）",
                f"- **命中原因**：`{res.get('reasons')}`",
                f"- **置信度**：`{(d['meta'] or {}).get('confidence')}`",
                f"- **取证步数**：`{d['step_count']}`",
            ])
        else:
            lines.append("- 暂无诊断记录")

        lines.extend(["", "## 3. L3 调账审批与账本流水"])
        if actions:
            for a in actions:
                au = a["audit"]
                lines.append(
                    f"- `{a['idempotency_key'][:12]}...` | {a['action_type']} **{a['amount_str']}** → `{a['target_ledger']}` "
                    f"| 状态：`{a['status']}` | 提交人：`{au.get('submitted_by', '-')}` | 审批人：`{au.get('decided_by', '-')}`"
                )
        else:
            lines.append("- 暂无调账执行记录")

        return PlainTextResponse(
            content="\n".join(lines),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="evidence_{oid[:12]}.md"'},
        )

    return pack
