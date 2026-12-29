"""总览 KPI、对账批次概览与评测报告聚合路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from api.auth import AuthUser, get_current_user
from api.dataset_loader import (
    DATASET_INJECTED,
    DatasetLoader,
    default_loader,
    serialize_row,
    validate_dataset,
)
from api.storage import WorkbenchStorage, default_storage

router = APIRouter(tags=["dashboard"])


def _loader(request: Request) -> DatasetLoader:
    return getattr(request.app.state, "loader", default_loader)


def _storage(request: Request) -> WorkbenchStorage:
    return getattr(request.app.state, "storage", default_storage)


@router.get("/api/dashboard/summary")
def dashboard_summary(
    request: Request,
    dataset: str = Query(default=DATASET_INJECTED),
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    ds = validate_dataset(dataset)
    loader = _loader(request)
    storage = _storage(request)

    prematch = loader.read_json("prematch_stats.json", dataset=ds) or {}
    eval_full = loader.read_json("eval_stats_full.json") or {}
    l2_metrics = (eval_full.get("summary") or {}).get("l2") or {}

    residual_df = loader.get_table(ds, "residual")
    manifest_map = loader.get_manifest_map(ds)

    # 统计残差分层分布：single / compound_double / compound_triple / holdout / baseline_natural
    strata_counts: dict[str, int] = {
        "single": 0,
        "compound_double": 0,
        "compound_triple": 0,
        "holdout": 0,
        "baseline_natural": 0,
    }
    for oid in residual_df["order_id"].astype(str):
        entry = manifest_map.get(oid)
        if entry is None:
            strata_counts["baseline_natural"] += 1
        else:
            s = str(entry.get("stratum") or "single")
            strata_counts[s] = strata_counts.get(s, 0) + 1

    # 读取最新 30 条对账批次概览（按 entry_date 倒序）
    batch_df = loader.get_table(ds, "batch_meta").copy()
    if "entry_date" in batch_df.columns:
        batch_df = batch_df.sort_values("entry_date", ascending=False)
    batches = [serialize_row(r) for r in batch_df.head(30).to_dict(orient="records")]

    # 当前待审批数量与已诊断数量
    with storage.open_ledger() as ledger:
        pending_approvals = len(ledger.list_pending())
    with storage.open_run_store() as store:
        diagnosed_runs = len(store.list_runs())

    total = int(prematch.get("total", 0))
    matched = int(prematch.get("matched", 0))
    residual = int(prematch.get("residual", len(residual_df)))
    elimination_rate = float(prematch.get("elimination_rate", 0.0))

    return {
        "dataset": ds,
        "kpis": {
            "total_orders": total,
            "matched_orders": matched,
            "residual_orders": residual,
            "elimination_rate": elimination_rate,
            "l2_precision": float(l2_metrics.get("precision", 0.0)),
            "l2_recall": float(l2_metrics.get("recall", 0.0)),
            "l2_abstain_rate": float(l2_metrics.get("abstain_rate", 0.0)),
            "pending_approvals": pending_approvals,
            "diagnosed_runs": diagnosed_runs,
        },
        "prematch_by_reason": prematch.get("by_reason") or {},
        "prematch_config": prematch.get("config") or {},
        "strata_distribution": [
            {"stratum": "single", "label": "单因注入", "count": strata_counts["single"]},
            {"stratum": "compound_double", "label": "双因复合", "count": strata_counts["compound_double"]},
            {"stratum": "compound_triple", "label": "三因复合", "count": strata_counts["compound_triple"]},
            {"stratum": "holdout", "label": "Holdout 未知", "count": strata_counts["holdout"]},
            {"stratum": "baseline_natural", "label": "自然残差", "count": strata_counts["baseline_natural"]},
        ],
        "match_pie": [
            {"name": "L1 预匹配已对平", "value": matched},
            {"name": "残差待诊断", "value": residual},
        ],
        "batch_total_count": int(len(batch_df)),
        "recent_batches": batches,
    }


@router.get("/api/eval/reports")
def eval_reports(
    request: Request,
    _user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """聚合返回仓内真实评测 JSON，供评测与模型对照中心 4 个 Tab 渲染。"""
    loader = _loader(request)
    return {
        "eval_stats_full": loader.read_json("eval_stats_full.json"),
        "prematch_eval": loader.read_json("d49_prematch_eval.json"),
        "action_assertions": loader.read_json("d41_action_assertions.json"),
        "fault_drill": loader.read_json("d46_fault_drill_stats.json"),
        "v1_v2_compare": loader.read_json("d53_compare.json"),
        "llm_benchmark": loader.read_json("llm_benchmark_stats.json"),
    }
