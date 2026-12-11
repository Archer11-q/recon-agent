"""证据源工具的入参 / 出参 JSON Schema。

schema的设计意图：模型乱填参数比查不到数据更贵——将schema写窄，order_id 直接锁死成
Olist 的 32 位小写十六进制，且禁止多余字段。

出参两种形态：见 GAP_SCHEMA：正常与缺口
缺口不属于异常，是“这单缺哪份证据”的结论，会被 §4.3 的置信度直接消费。
"""

from __future__ import annotations

# Olist order_id：32 位小写十六进制（md5 形态）。写死比"任意字符串"安全得多。
ORDER_ID_PATTERN = "^[0-9a-f]{32}$"

ORDER_ID_PROPERTY = {
    "type": "string",
    "pattern": ORDER_ID_PATTERN,
    "description": "订单号：Olist 的 32 位小写十六进制 order_id",
}

# 缺口统一形状（设计文档 §6「失败语义」原文示例，逐字不改）
GAP_SCHEMA = {
    "type": "object",
    "required": ["status", "reason", "what_is_missing"],
    "properties": {
        "status": {"const": "gap"},
        "reason": {
            "enum": ["row_missing", "table_missing", "field_missing"],
            "description": "row_missing=表在但没这条；table_missing=表文件不在或读不了；field_missing=表在、行在，但必需列缺失",
        },
        "what_is_missing": {"type": "string"},
    },
    "additionalProperties": False,  # 防止模型插入无关参数，保证返回结构固定
}

# 调用方填错参数时不返回 gap，也不抛异常，而是 status=error。
# 理由写在 registry.call_tool：缺口影响"要不要弃权"，参数错误影响"要不要重试"。
ERROR_SCHEMA = {
    "type": "object",
    "required": ["status", "reason", "detail"],
    "properties": {
        "status": {"const": "error"},
        "reason": {"const": "invalid_arguments"},
        "detail": {"type": "string"},
        "tool": {"type": "string"},
    },
}

GET_ORDER_INPUT = {
    "type": "object",
    "properties": {"order_id": ORDER_ID_PROPERTY},
    "required": ["order_id"],
    "additionalProperties": False,
}

GET_ORDER_OUTPUT = {
    "oneOf": [  # status=ok + data
        {
            "type": "object",
            "required": ["status", "data"],
            "properties": {
                "status": {"const": "ok"},
                "data": {
                    "type": "object",
                    "required": [
                        "order_id", "order_status", "order_date",
                        "customer_id", "n_items", "has_items", "receivable_cents",
                    ],
                    "properties": {
                        "order_id": {"type": "string"},
                        "order_status": {"type": "string"},
                        "order_date": {"type": ["string", "null"], "description": "下单时间，ISO 文本"},
                        "customer_id": {"type": ["string", "null"]},
                        "n_items": {"type": ["integer", "null"]},
                        "has_items": {"type": "boolean"},
                        # 无 items 明细的订单这块是 null —— 这是真实数据自带的缺口，
                        # 但订单本身查到了，所以返回 ok 而不是 gap（见 get_order 注释）。
                        "receivable_cents": {"type": ["integer", "null"], "description": "应收额，整数分"},
                    },
                },
            },
        },
        GAP_SCHEMA,  # status=gap + what_is_missing
    ],
}

GET_PAYMENTS_INPUT = {
    "type": "object",
    "properties": {"order_id": ORDER_ID_PROPERTY},
    "required": ["order_id"],
    "additionalProperties": False,
}

GET_PAYMENTS_OUTPUT = {
    "oneOf": [
        {
            "type": "object",
            "required": ["status", "data"],
            "properties": {
                "status": {"const": "ok"},
                "data": {
                    "type": "object",
                    "required": ["order_id", "pay_date", "n_payments", "received_cents", "lines"],
                    "properties": {
                        "order_id": {"type": "string"},
                        "pay_date": {"type": ["string", "null"]},
                        "n_payments": {"type": "integer"},
                        "received_cents": {"type": "integer", "description": "全部支付行合计，整数分"},
                        "lines": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["sequential", "type", "installments", "value_cents"],
                                "properties": {
                                    "sequential": {"type": "integer"},
                                    "type": {"type": "string",
                                             "description": "payment_type 原值，如 credit_card / boleto"},
                                    "installments": {"type": "integer"},
                                    "value_cents": {"type": "integer"},
                                },
                            },
                        },
                    },
                },
            },
        },
        GAP_SCHEMA,
    ],
}
