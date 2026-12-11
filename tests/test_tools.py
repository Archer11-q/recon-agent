"""证据源工具单侧：每个工具覆盖 正常 / 缺口 / 非法参数 三条路径。

单侧不碰真实数据：在 tmp 目录造 3 张最小 parquet
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from tools import TOOLS, EvidenceSources, call_tool

# 三个 32 位小写十六进制 order_id，正好分别覆盖 正常 / 无支付 / 无明细
OID = "e481f51cbdc54678b7cc49136f2d6af7"
OID_NO_PAY = "53cdb2fc8bc7dce0b6741e2150273451"
OID_NO_ITEMS = "0" * 32


def _orders() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_id": pd.Series([OID, OID_NO_PAY, OID_NO_ITEMS], dtype="string"),
            "order_status": pd.Series(["delivered"] * 3, dtype="string"),
            "order_date": pd.to_datetime(
                ["2017-10-02 10:56:33", "2018-07-24 20:41:37", "2018-01-01 00:00:00"]
            ),
            "customer_id": pd.Series(["c1", "c2", "c3"], dtype="string"),
            "n_items": pd.array([1, 2, None], dtype="Int64"),
            "has_items": [True, True, False],
            "receivable_cents": pd.array([3871, 14146, None], dtype="Int64"),
        }
    )


def _payments_view() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_id": pd.Series([OID, OID_NO_PAY], dtype="string"),
            "pay_date": pd.to_datetime(["2017-10-02 11:07:15", "2018-07-26 03:24:27"]),
            "n_payments": pd.array([2, None], dtype="Int64"),
            "has_payment": [True, False],
            "received_cents": pd.array([3871, None], dtype="Int64"),
        }
    )


def _payment_lines() -> pd.DataFrame:
    """一单两笔：2000 + 1871 = 3871，正好对上聚合视图。"""
    return pd.DataFrame(
        {
            "order_id": pd.Series([OID, OID], dtype="string"),
            "payment_sequential": pd.array([1, 2], dtype="Int64"),
            "payment_type": pd.Series(["credit_card", "voucher"], dtype="string"),
            "payment_installments": pd.array([1, 1], dtype="Int64"),
            "value_cents": pd.array([2000, 1871], dtype="Int64"),
        }
    )


def write_snapshot(
        out: Path, *, orders: bool = True, payments: bool = True, lines: bool = True
) -> None:
    """造一个数据快照；关掉某张表就等价于"拔掉一个数据文件"。"""
    if orders:
        _orders().to_parquet(out / "orders.parquet", index=False)
    if payments:
        _payments_view().to_parquet(out / "payments.parquet", index=False)
    if lines:
        _payment_lines().to_parquet(out / "payment_lines.parquet", index=False)


@pytest.fixture
def src(tmp_path: Path) -> EvidenceSources:
    write_snapshot(tmp_path)
    return EvidenceSources(tmp_path)


# ---------- get_order ----------


def test_get_order_ok(src: EvidenceSources) -> None:
    result = src.get_order(OID)
    assert result["status"] == "ok"
    data = result["data"]
    assert data["order_id"] == OID
    assert data["order_status"] == "delivered"
    assert data["order_date"] == "2017-10-02 10:56:33"
    assert data["receivable_cents"] == 3871
    assert data["has_items"] is True


def test_get_order_without_items_returns_null_not_gap(src: EvidenceSources) -> None:
    """订单查到了、只是没有 items 明细：这是证据本身，不许降级成 gap。"""
    result = src.get_order(OID_NO_ITEMS)
    assert result["status"] == "ok"
    assert result["data"]["has_items"] is False
    assert result["data"]["receivable_cents"] is None


def test_get_order_unknown_order_returns_gap(src: EvidenceSources) -> None:
    result = src.get_order("f" * 32)
    assert result == {
        "status": "gap",
        "reason": "row_missing",
        "what_is_missing": f"orders 中查不到订单 {'f' * 32}",
    }


def test_get_order_missing_table_returns_gap(tmp_path: Path) -> None:
    """拔掉 orders.parquet：返回 table_missing，不能抛异常（否则循环被打断）。"""
    result = EvidenceSources(tmp_path).get_order(OID)
    assert result["status"] == "gap"
    assert result["reason"] == "table_missing"
    assert "orders.parquet" in result["what_is_missing"]


# ---------- get_payments ----------


def test_get_payments_ok(src: EvidenceSources) -> None:
    result = src.get_payments(OID)
    assert result["status"] == "ok"
    data = result["data"]
    assert data["n_payments"] == 2
    assert data["received_cents"] == 3871
    assert data["pay_date"] == "2017-10-02 11:07:15"
    assert [line["sequential"] for line in data["lines"]] == [1, 2]
    assert [line["type"] for line in data["lines"]] == ["credit_card", "voucher"]
    assert sum(line["value_cents"] for line in data["lines"]) == data["received_cents"]


def test_get_payments_without_payment_returns_gap(src: EvidenceSources) -> None:
    result = src.get_payments(OID_NO_PAY)
    assert result["status"] == "gap"
    assert result["reason"] == "row_missing"
    assert "收款记录" in result["what_is_missing"]


def test_get_payments_missing_lines_table_returns_gap(tmp_path: Path) -> None:
    write_snapshot(tmp_path, lines=False)
    result = EvidenceSources(tmp_path).get_payments(OID)
    assert result["status"] == "gap"
    assert result["reason"] == "table_missing"
    assert "payment_lines.parquet" in result["what_is_missing"]


# ---------- 参数校验边界 ----------


@pytest.mark.parametrize(
    "bad_args",
    [
        {"order_id": "abc"},  # 太短，不是 32 位
        {"order_id": OID.upper()},  # 大写不匹配 pattern
        {"order_id": OID[:-1]},  # 31 位
        {"order_id": 12345},  # 类型不对
        {},  # 缺必填
        {"order_id": OID, "sql": "select * from orders"},  # 多塞字段（防模型自己加参数）
    ],
)
def test_call_tool_rejects_bad_arguments(src: EvidenceSources, bad_args: dict) -> None:
    result = call_tool(TOOLS["get_order"], src, bad_args)
    assert result["status"] == "error"
    assert result["reason"] == "invalid_arguments"
    assert result["detail"]  # 错因要能回给模型看


def test_call_tool_passes_valid_arguments(src: EvidenceSources) -> None:
    assert call_tool(TOOLS["get_payments"], src, {"order_id": OID})["status"] == "ok"


# ---------- 元数据 ----------


def test_tool_metadata_is_minimal_and_low_cost() -> None:
    """schema 收窄的可验证部分：只有 order_id、必填、不许加参数、成本等级为低。"""
    assert set(TOOLS) == {"get_order", "get_payments"}
    for tool in TOOLS.values():
        assert tool.cost_level == "low"
        assert tool.input_schema["required"] == ["order_id"]
        assert tool.input_schema["additionalProperties"] is False
        assert tool.input_schema["properties"]["order_id"]["pattern"] == "^[0-9a-f]{32}$"
