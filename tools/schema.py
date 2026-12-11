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

# 批次查询的入参不是订单号，而是日期：YYYY-MM-DD。
BATCH_DATE_PATTERN = "^\\d{4}-\\d{2}-\\d{2}$"

BATCH_DATE_PROPERTY = {
    "type": "string",
    "pattern": BATCH_DATE_PATTERN,
    "description": "入账日期，格式 YYYY-MM-DD（对应 batch_id = GL-YYYYMMDD）",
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

GET_ITEMS_TOTAL_INPUT = {
    "type": "object",
    "properties": {"order_id": ORDER_ID_PROPERTY},
    "required": ["order_id"],
    "additionalProperties": False,
}

GET_ITEMS_TOTAL_OUTPUT = {
    "oneOf": [
        {
            "type": "object",
            "required": ["status", "data"],
            "properties": {
                "status": {"const": "ok"},
                "data": {
                    "type": "object",
                    "required": ["order_id", "n_items", "items_price_cents",
                                 "items_freight_cents", "total_cents"],
                    "properties": {
                        "order_id": {"type": "string"},
                        "n_items": {"type": "integer", "description": "该单商品件数（明细行数）"},
                        "items_price_cents": {"type": "integer", "description": "Σ price，整数分"},
                        "items_freight_cents": {"type": "integer", "description": "Σ freight，整数分"},
                        "total_cents": {"type": "integer", "description": "Σ(price + freight)"},
                    },
                },
            },
        },
        GAP_SCHEMA,  # 无明细 → row_missing：这笔单到底买了什么，拿不到
    ],
}

GET_REFUNDS_INPUT = {
    "type": "object",
    "properties": {"order_id": ORDER_ID_PROPERTY},
    "required": ["order_id"],
    "additionalProperties": False,
}

GET_REFUNDS_OUTPUT = {
    "oneOf": [
        {
            "type": "object",
            "required": ["status", "data"],
            "properties": {
                "status": {"const": "ok"},
                "data": {
                    "type": "object",
                    "required": ["order_id", "total_refund_cents", "refunds"],
                    "properties": {
                        "order_id": {"type": "string"},
                        "total_refund_cents": {"type": "integer"},
                        "refunds": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["refund_id", "amount_cents", "refund_date"],
                                "properties": {
                                    "refund_id": {"type": "string"},
                                    "amount_cents": {"type": "integer"},
                                    "refund_date": {"type": ["string", "null"]},
                                },
                            },
                        },
                    },
                },
            },
        },
        GAP_SCHEMA,  # 基线没有退款表 / 该单没退款，都是合法缺口
    ],
}

# 格式写死进 schema，模型填 "2017/10/03" 或 "03-10-2017" 会在边界层就被挡成 error。
GET_BATCH_META_INPUT = {
    "type": "object",
    "properties": {"date": BATCH_DATE_PROPERTY},
    "required": ["date"],
    "additionalProperties": False,
}

GET_BATCH_META_OUTPUT = {
    "oneOf": [
        {
            "type": "object",
            "required": ["status", "data"],
            "properties": {
                "status": {"const": "ok"},
                "data": {
                    "type": "object",
                    "required": ["batch_id", "entry_date", "n_entries", "total_amount_cents"],
                    "properties": {
                        "batch_id": {"type": "string", "description": "GL-YYYYMMDD"},
                        "entry_date": {"type": ["string", "null"]},
                        "n_entries": {"type": "integer", "description": "当日入账笔数"},
                        "total_amount_cents": {"type": "integer", "description": "当日入账额合计"},
                    },
                },
            },
        },
        GAP_SCHEMA,  # 该日无批次 → row_missing
    ],
}