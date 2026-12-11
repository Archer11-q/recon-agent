"""pipeline 三项测试——Decimal 精确性 / 时间解析 / 空表与缺列。"""

from __future__ import annotations

import pandas as pd
import pytest

from pipeline.build import (
    DataQualityError,
    build_receivable,
    load_orders,
    to_cents,
    build_payment_lines,
    build_received,
    build_order_items,
)

ORDERS_HEADER = "order_id,customer_id,order_status,order_purchase_timestamp,order_approved_at"
ITEMS_HEADER = "order_id,order_item_id,product_id,seller_id,shipping_limit_date,price,freight_value"
PAYMENTS_HEADER = "order_id,payment_sequential,payment_type,payment_installments,payment_value"


def write_csv(path, header: str, rows: list[str]) -> None:
    """在临时目录里造一个最小的 CSV：表头 + 若干行。"""
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")


def test_decimal_precision(tmp_path) -> None:
    """已知输入精确比对：float 会失真的金额，按分算必需分毫不差。"""
    # 0.1 + 0.2 在 float 下等于 0.30000000000000004；按分算必须正好 30
    assert int(to_cents(pd.Series([0.1, 0.2])).sum()) == 30

    # 同一订单两件商品：price 0.10 + 1.15, freight 0.20 + 0.00
    # 应收 = 10 + 20 + 115 + 0 =145分
    write_csv(
        tmp_path / "olist_orders_dataset.csv",
        ORDERS_HEADER,
        ["o1,c1,delivered,2018-01-01 10:00:00,2018-01-01 10:05:00"],
    )
    write_csv(
        tmp_path / "olist_order_items_dataset.csv",
        ITEMS_HEADER,
        [
            "o1,1,p1,s1,2018-01-05,0.10,0.20",
            "o1,2,p2,s1,2018-01-05,1.15,0.00",
        ],
    )

    df = build_receivable(build_order_items(tmp_path), load_orders(tmp_path))

    assert df.loc[0, "receivable_cents"] == 145
    assert int(df.loc[0, "receivable_cents"]) == int(145)  # 兜底防御，避免类型不同，转型错误


def test_time_parsing(tmp_path) -> None:
    """时间列：正常解析、审批时间为空时回退下单时间、脏字符串变 NaT。"""
    write_csv(
        tmp_path / "olist_orders_dataset.csv",
        ORDERS_HEADER,
        [
            # o1：两个时间都有
            "o1,c1,delivered,2018-01-01 10:00:00,2018-01-02 11:00:00",
            # o2：审批时间为空 → 回退下单时间
            "o2,c2,delivered,2018-01-03 09:00:00,",
            # o3：下单时间不是合法日期 → NaT
            "o3,c3,delivered,not-a-date,",
        ]
    )

    df = load_orders(tmp_path).set_index("order_id")

    # o1：订单日取 purchase，支付日取 approved
    assert df.loc["o1", "order_date"] == pd.Timestamp("2018-01-01 10:00:00")
    assert df.loc["o1", "pay_date"] == pd.Timestamp("2018-01-02 11:00:00")
    assert df.loc["o1", "approved_fallback"] == False

    # o2：approved 为空 → pay_date 回落为 order_date，且被标记回退
    assert pd.isna(df.loc["o2", "order_date"]) is False
    assert df.loc["o2", "pay_date"] == pd.Timestamp("2018-01-03 09:00:00")
    assert df.loc["o2", "approved_fallback"] == True

    # o3：脏日期不抛异常，变成 NaT（上层据此标 gap）
    assert pd.isna(df.loc["o3", "order_date"])


def test_empty_and_missing_columns(tmp_path) -> None:
    """空表友好处理（不崩、标 gap）：缺列给出可读报错而不是 pandas 的 usecols 报错。"""
    # items只有表头没有竖行 -> 订单照常产出，但应收未 NA，has_items = False
    write_csv(
        tmp_path / "olist_orders_dataset.csv",
        ORDERS_HEADER,
        ["o1,c1,delivered,2018-01-01 10:00:00,2018-01-01 10:05:00"],
    )
    write_csv(tmp_path / "olist_order_items_dataset.csv", ITEMS_HEADER, [])

    df = build_receivable(build_order_items(tmp_path), load_orders(tmp_path))

    assert len(df) == 1  # 只命中 orders 订单
    assert df.loc[0, "has_items"] == False
    assert pd.isna(df.loc[0, "receivable_cents"])

    # items 缺了 price 列 -> 抛 DataQualityError，消息里点出缺哪一列
    write_csv(
        tmp_path / "olist_order_items_dataset.csv",
        "order_id,order_item_id,product_id,seller_id,shipping_limit_date,freight_value",
        ["o1,1,p1,s1,2018-01-05,0.20"],
    )

    with pytest.raises(DataQualityError) as e:
        build_receivable(build_order_items(tmp_path), load_orders(tmp_path))

    assert "price" in str(e)


def test_payment_lines_are_source_of_truth(tmp_path) -> None:
    """payment_lines 是支付账的唯一真源：汇总视图必须由它 groupby 派生。"""
    write_csv(tmp_path / "olist_orders_dataset.csv", ORDERS_HEADER,
              ["o1,c1,delivered,2018-01-01 10:00:00,2018-01-01 10:05:00"])
    write_csv(tmp_path / "olist_order_payments_dataset.csv", PAYMENTS_HEADER,
              ["o1,1,credit_card,1,20.00", "o1,2,voucher,1,18.71"])

    orders = load_orders(tmp_path)
    lines = build_payment_lines(tmp_path, orders)
    received = build_received(lines, orders)

    assert len(lines) == 2
    assert lines["value_cents"].tolist() == [2000, 1871]
    assert lines["pay_date"].nunique() == 1
    assert lines["pay_date"].iloc[0] == pd.Timestamp("2018-01-01 10:05:00")
    assert int(received.loc[0, "n_payments"]) == 2
    assert int(received.loc[0, "received_cents"]) == 3871
    # 不变式：行表合计 == 汇总视图实收额
    assert int(lines["value_cents"].sum()) == int(received["received_cents"].sum())


def test_order_items_group_into_receivable(tmp_path) -> None:
    """order_items 是应收额唯一真源：订单账必须由它聚合派生，不许再读一遍 CSV。"""
    write_csv(
        tmp_path / "olist_orders_dataset.csv",
        ORDERS_HEADER,
        ["o1,c1,delivered,2018-01-01 10:00:00,2018-01-01 10:05:00"],
    )
    write_csv(
        tmp_path / "olist_order_items_dataset.csv",
        ITEMS_HEADER,
        [
            "o1,1,p1,s1,2018-01-05,35.00,0.71",  # 3500 + 71
            "o1,2,p2,s1,2018-01-05,3.00,0.00",  # 300 + 0
        ],
    )

    items = build_order_items(tmp_path)
    receivable = build_receivable(items, load_orders(tmp_path))

    assert len(items) == 2
    assert int(items["price_cents"].sum()) == 3800
    assert int(items["freight_cents"].sum()) == 71
    assert int(receivable.loc[0, "n_items"]) == 2
    # 不变式：行表合计 == 订单账应收额
    assert int(items["price_cents"].sum() + items["freight_cents"].sum()) == \
           int(receivable.loc[0, "receivable_cents"])
