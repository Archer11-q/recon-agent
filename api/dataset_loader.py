"""双数据集（injected / baseline）Parquet 与评测产物懒加载缓存。

金额精度约束：
  - 所有金额均保留原始整数分（*_cents）并通过 Decimal 格式化为精确两位小数字符串（*_str）；
  - 严禁使用 float 进行金额加减或比较。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import HTTPException

from tools import EvidenceSources

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = PROJECT_ROOT / "data"

DATASET_INJECTED = "injected"
DATASET_BASELINE = "baseline"
VALID_DATASETS = frozenset({DATASET_INJECTED, DATASET_BASELINE})

LEDGER_TABLES = ("orders", "payments", "gl_ledger", "refunds", "matched")
ALL_TABLES = (
    "orders",
    "order_items",
    "payments",
    "payment_lines",
    "gl_ledger",
    "refunds",
    "batch_meta",
    "matched",
    "residual",
)

# 各表用于日期和金额筛选的默认列
TABLE_DATE_COL = {
    "orders": "order_date",
    "payments": "pay_date",
    "gl_ledger": "entry_date",
    "refunds": "refund_date",
    "matched": "order_date",
    "residual": "order_date",
}
TABLE_AMOUNT_COL = {
    "orders": "receivable_cents",
    "payments": "received_cents",
    "gl_ledger": "amount_cents",
    "refunds": "refund_amount_cents",
    "matched": "receivable_cents",
    "residual": "receivable_cents",
}
TABLE_STATUS_COL = {
    "orders": "order_status",
    "matched": "order_status",
    "residual": "reason",
}

CENTS_COLUMNS = frozenset({
    "receivable_cents",
    "received_cents",
    "amount_cents",
    "fee_cents",
    "price_cents",
    "freight_cents",
    "value_cents",
    "refund_amount_cents",
    "total_amount_cents",
})


def format_cents(cents: int | None) -> str | None:
    """整数分 → 精确两位小数字符串（如 204 -> '2.04'），全程 Decimal 零浮点。"""
    if cents is None:
        return None
    val = (Decimal(int(cents)) / Decimal(100)).quantize(Decimal("0.01"))
    return f"{val:.2f}"


def safe_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return int(val)


def safe_str(val: Any) -> str | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(val, pd.Timestamp):
        return val.isoformat(sep=" ")
    return str(val)


def safe_bool(val: Any) -> bool | None:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return bool(val)


def serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    """将 DataFrame 行转为 JSON 友好字典，并为所有 *_cents 列附加精确 *_str 字段。"""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if k in CENTS_COLUMNS:
            c = safe_int(v)
            out[k] = c
            out[k.replace("_cents", "_str")] = format_cents(c)
        elif isinstance(v, pd.Timestamp):
            out[k] = v.isoformat(sep=" ")
        elif isinstance(v, (bool,)):
            out[k] = v
        elif k in ("has_items", "has_payment"):
            out[k] = safe_bool(v)
        elif k in ("n_items", "n_payments", "n_entries", "payment_sequential", "payment_installments", "order_item_id"):
            out[k] = safe_int(v)
        else:
            out[k] = safe_str(v)
    return out


def validate_dataset(dataset: str) -> str:
    ds = (dataset or DATASET_INJECTED).strip().lower()
    if ds not in VALID_DATASETS:
        raise HTTPException(status_code=400, detail=f"不支持的数据集：{dataset!r}（仅支持 injected / baseline）")
    return ds


def dataset_dir(dataset: str, data_root: Path = DATA_ROOT) -> Path:
    ds = validate_dataset(dataset)
    return (data_root / "injected") if ds == DATASET_INJECTED else data_root


def _classify_manifest_entry(entry: dict[str, Any]) -> str:
    if entry.get("is_holdout"):
        return "holdout"
    if entry.get("is_compound"):
        comps = (entry.get("params") or {}).get("components") or []
        if len(comps) >= 3 or entry.get("subtype") == "triple" or str(entry.get("type") or "").startswith("triple"):
            return "compound_triple"
        return "compound_double"
    return "single"


class DatasetLoader:
    """按需缓存两个数据集的 Parquet 表、Manifest 索引和统计 JSON。"""

    def __init__(self, data_root: Path = DATA_ROOT) -> None:
        self.data_root = Path(data_root)
        self._table_cache: dict[tuple[str, str], pd.DataFrame] = {}
        self._manifest_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._json_cache: dict[Path, Any] = {}

    def dir_for(self, dataset: str) -> Path:
        return dataset_dir(dataset, self.data_root)

    def get_table(self, dataset: str, table: str) -> pd.DataFrame:
        ds = validate_dataset(dataset)
        if table not in ALL_TABLES:
            raise HTTPException(status_code=404, detail=f"未知表名：{table}")
        key = (ds, table)
        if key not in self._table_cache:
            path = self.dir_for(ds) / f"{table}.parquet"
            if not path.exists():
                # 基线集没有 refunds.parquet，这是设计内合法缺口，返回空表
                if table == "refunds":
                    self._table_cache[key] = pd.DataFrame(
                        columns=["refund_id", "order_id", "refund_amount_cents", "refund_date"]
                    )
                else:
                    raise HTTPException(status_code=404, detail=f"数据文件不存在：{path.name}")
            else:
                self._table_cache[key] = pd.read_parquet(path)
        return self._table_cache[key]

    def get_manifest_map(self, dataset: str) -> dict[str, dict[str, Any]]:
        """返回 order_id -> manifest 元信息映射（baseline 为空字典）。"""
        ds = validate_dataset(dataset)
        if ds not in self._manifest_cache:
            path = self.dir_for(ds) / "manifest.jsonl"
            mapping: dict[str, dict[str, Any]] = {}
            if path.exists():
                with path.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        obj = json.loads(line)
                        oid = str(obj.get("order_id") or "")
                        if oid:
                            obj["stratum"] = _classify_manifest_entry(obj)
                            mapping[oid] = obj
            self._manifest_cache[ds] = mapping
        return self._manifest_cache[ds]

    def read_json(self, rel_path: str, *, dataset: str | None = None) -> Any:
        base = self.dir_for(dataset) if dataset is not None else self.data_root
        path = base / rel_path
        if not path.exists():
            return None
        if path not in self._json_cache:
            self._json_cache[path] = json.loads(path.read_text(encoding="utf-8"))
        return self._json_cache[path]

    def build_evidence_sources(
        self,
        dataset: str,
        *,
        disabled_sources: list[str] | tuple[str, ...] = (),
    ) -> EvidenceSources:
        """构造复用缓存的 EvidenceSources，支持配置拔源演练。"""
        sources = EvidenceSources(
            self.dir_for(dataset),
            cache=True,
            disabled_sources=tuple(disabled_sources),
        )
        # 复用 DatasetLoader 已加载的 DataFrame，避免每次诊断重复读磁盘 Parquet
        for name in ("orders", "order_items", "payments", "payment_lines", "gl_ledger", "refunds", "batch_meta"):
            key = (validate_dataset(dataset), name)
            if key in self._table_cache:
                df = self._table_cache[key]
                # baseline 的空 refunds 表仍按表缺失处理，保留原始 gap 语义
                if name == "refunds" and not (self.dir_for(dataset) / "refunds.parquet").exists():
                    continue
                sources._table_cache[name] = (df, None)
        return sources

    def query_ledger_page(
        self,
        dataset: str,
        table: str,
        *,
        page: int = 1,
        page_size: int = 20,
        order_id: str | None = None,
        status: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        min_cents: int | None = None,
        max_cents: int | None = None,
    ) -> dict[str, Any]:
        if table not in LEDGER_TABLES:
            raise HTTPException(status_code=404, detail=f"不支持的三账明细表：{table}")
        df = self.get_table(dataset, table)
        filtered = df

        if order_id and order_id.strip():
            q = order_id.strip()
            filtered = filtered[filtered["order_id"].astype(str).str.contains(q, case=False, na=False)]

        status_col = TABLE_STATUS_COL.get(table)
        if status and status.strip() and status_col and status_col in filtered.columns:
            filtered = filtered[filtered[status_col].astype(str) == status.strip()]

        date_col = TABLE_DATE_COL.get(table)
        if date_col and date_col in filtered.columns and (date_from or date_to):
            ts = pd.to_datetime(filtered[date_col], errors="coerce")
            if date_from:
                filtered = filtered[ts >= pd.Timestamp(date_from)]
                ts = pd.to_datetime(filtered[date_col], errors="coerce")
            if date_to:
                # 包含截止日期当天
                end_ts = pd.Timestamp(date_to) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
                filtered = filtered[ts <= end_ts]

        amt_col = TABLE_AMOUNT_COL.get(table)
        if amt_col and amt_col in filtered.columns and (min_cents is not None or max_cents is not None):
            if min_cents is not None:
                filtered = filtered[filtered[amt_col].notna() & (filtered[amt_col] >= int(min_cents))]
            if max_cents is not None:
                filtered = filtered[filtered[amt_col].notna() & (filtered[amt_col] <= int(max_cents))]

        total = int(len(filtered))
        start = max(0, (page - 1) * page_size)
        end = start + page_size
        page_df = filtered.iloc[start:end]

        items = [serialize_row(rec) for rec in page_df.to_dict(orient="records")]
        return {
            "dataset": validate_dataset(dataset),
            "table": table,
            "page": page,
            "page_size": page_size,
            "total": total,
            "items": items,
        }

    def get_reconcile_view(self, dataset: str, order_id: str) -> dict[str, Any]:
        """单订单四表联查（orders + order_items + payments + payment_lines + gl_ledger + refunds）及精确差额。"""
        ds = validate_dataset(dataset)
        oid = order_id.strip()

        orders_df = self.get_table(ds, "orders")
        order_rows = orders_df[orders_df["order_id"] == oid]
        if order_rows.empty:
            raise HTTPException(status_code=404, detail=f"订单不存在：{oid}")

        order_rec = serialize_row(order_rows.iloc[0].to_dict())

        items_df = self.get_table(ds, "order_items")
        items_recs = [serialize_row(r) for r in items_df[items_df["order_id"] == oid].to_dict(orient="records")]

        payments_df = self.get_table(ds, "payments")
        pay_rows = payments_df[payments_df["order_id"] == oid]
        payment_summary = serialize_row(pay_rows.iloc[0].to_dict()) if not pay_rows.empty else None

        pl_df = self.get_table(ds, "payment_lines")
        payment_lines = [serialize_row(r) for r in pl_df[pl_df["order_id"] == oid].to_dict(orient="records")]

        gl_df = self.get_table(ds, "gl_ledger")
        gl_rows = gl_df[gl_df["order_id"] == oid]
        gl_entries = [serialize_row(r) for r in gl_rows.to_dict(orient="records")]

        ref_df = self.get_table(ds, "refunds")
        refunds = [serialize_row(r) for r in ref_df[ref_df["order_id"] == oid].to_dict(orient="records")]

        residual_df = self.get_table(ds, "residual")
        res_rows = residual_df[residual_df["order_id"] == oid]
        is_residual = not res_rows.empty
        residual_rec = serialize_row(res_rows.iloc[0].to_dict()) if is_residual else None

        # 精确整数分三账差额计算
        receivable = order_rec.get("receivable_cents")
        received = payment_summary.get("received_cents") if payment_summary else None
        gl_amount = sum(int(e["amount_cents"]) for e in gl_entries if e.get("amount_cents") is not None) if gl_entries else None
        refund_total = sum(int(r["refund_amount_cents"]) for r in refunds if r.get("refund_amount_cents") is not None) if refunds else 0

        pay_minus_order = (received - receivable) if (received is not None and receivable is not None) else None
        gl_minus_pay = (gl_amount - received) if (gl_amount is not None and received is not None) else None
        gl_minus_order = (gl_amount - receivable) if (gl_amount is not None and receivable is not None) else None

        manifest = self.get_manifest_map(ds).get(oid)

        return {
            "dataset": ds,
            "order_id": oid,
            "is_residual": is_residual,
            "residual": residual_rec,
            "manifest": manifest,
            "order": order_rec,
            "order_items": items_recs,
            "payment_summary": payment_summary,
            "payment_lines": payment_lines,
            "gl_entries": gl_entries,
            "refunds": refunds,
            "summary": {
                "receivable_cents": receivable,
                "receivable_str": format_cents(receivable),
                "received_cents": received,
                "received_str": format_cents(received),
                "gl_amount_cents": gl_amount,
                "gl_amount_str": format_cents(gl_amount),
                "refund_total_cents": refund_total,
                "refund_total_str": format_cents(refund_total),
                "pay_minus_order_cents": pay_minus_order,
                "pay_minus_order_str": format_cents(pay_minus_order),
                "gl_minus_pay_cents": gl_minus_pay,
                "gl_minus_pay_str": format_cents(gl_minus_pay),
                "gl_minus_order_cents": gl_minus_order,
                "gl_minus_order_str": format_cents(gl_minus_order),
            },
        }

    def get_residual_raw_row(self, dataset: str, order_id: str) -> dict[str, Any]:
        """返回供 agent.loop.run_episode 直接消费的原始残差行字典。"""
        ds = validate_dataset(dataset)
        df = self.get_table(ds, "residual")
        matched = df[df["order_id"] == order_id.strip()]
        if matched.empty:
            raise HTTPException(status_code=404, detail=f"订单不在当前数据集残差表中：{order_id}")
        return matched.iloc[0].to_dict()


# 全局单例缓存
default_loader = DatasetLoader()
