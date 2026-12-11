"""工具注册表：名字 / 成本等级 / schema / executor，外加唯一的调用边界。

唯一边界：schema 校验必须在工具真正执行之前做，而且“数据缺失”和“参数填错”必须返回两种不同东西：
    gap     ->  数据没有，进置信度，模型不该重试
    error   ->  调用方填错，模型该换参数或工具，不进置信度
两者混成一个码，后面统计“这单为什么弃权”时就会把模型的输入错误算成数据缺口

成本等级：low / mid / high
诊断循环按 [信息增益 × 证据可得性 / 查询成本] 排序，贵的不许第一步调用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from tools.schema import (
    GET_BATCH_META_INPUT,
    GET_BATCH_META_OUTPUT,
    GET_ITEMS_TOTAL_INPUT,
    GET_ITEMS_TOTAL_OUTPUT,
    GET_ORDER_INPUT,
    GET_ORDER_OUTPUT,
    GET_PAYMENTS_INPUT,
    GET_PAYMENTS_OUTPUT,
    GET_REFUNDS_INPUT,
    GET_REFUNDS_OUTPUT,
)
from tools.sources import EvidenceSources

COST_LEVELS = ("low", "mid", "high")
# 排序用的数值权重：D34 按「信息增益 × 证据可得性 / 查询成本」排序时直接查这张表，
# 免得每个调用点自己写 if cost_level == "high"。
COST_RANK = {"low": 1, "mid": 2, "high": 3}

_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
}


@dataclass(frozen=True)
class Tool:
    name: str
    cost_level: str  # low / mid / high
    description: str
    input_schema: dict
    output_schema: dict
    handler: Callable[[EvidenceSources, dict[str, Any]], dict]


def validate_args(schema: dict, args: Any) -> str | None:
    """极简 JSON Schema 校验，只支持本层实际用到的关键字。

    不引 jsonschema 依赖：两个工具的参数形状固定（一个 order_id），容易覆盖测试
    返回 None 表示通过，否则返回人类可读的错因（会原样回给模型）。
    """
    if not isinstance(args, dict):
        return "参数必须是 JSON object"

    props: dict = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            return f"缺少必填参数 {key}"

    if schema.get("additionalProperties") is False:
        extra = sorted(k for k in args if k not in props)
        if extra:
            return f"不允许多余参数 {extra}"

    for key, value in args.items():
        spec = props.get(key, {})
        expected = spec.get("type")
        if expected and not _TYPE_CHECKS.get(expected, lambda _: True)(value):
            return f"参数 {key} 应为 {expected}"
        if "pattern" in spec and isinstance(value, str) and not re.search(spec["pattern"], value):
            return f"参数 {key} 不匹配 {spec['pattern']}"
        if "enum" in spec and value not in spec["enum"]:
            return f"参数 {key} 只能是 {spec['enum']}"
        if "maxLength" in spec and isinstance(value, str) and len(value) > spec["maxLength"]:
            return f"参数 {key} 超过 {spec['maxLength']} 字符"
    return None


def call_tool(tool: Tool, sources: EvidenceSources, args: Any) -> dict:
    """工具的唯一入口：先校验，后执行。校验不过不抛异常，返回 error 信封。"""
    problem = validate_args(tool.input_schema, args)
    if problem:
        return {
            "status": "error",
            "reason": "invalid_arguments",
            "detail": problem,
            "tool": tool.name,
        }
    return tool.handler(sources, args)


TOOLS: dict[str, Tool] = {
    "get_order": Tool(
        name="get_order",
        cost_level="low",
        description="查订单状态、应收额与下单时间；订单不存在返回 gap",
        input_schema=GET_ORDER_INPUT,
        output_schema=GET_ORDER_OUTPUT,
        handler=lambda sources, args: sources.get_order(args["order_id"]),
    ),
    "get_payments": Tool(
        name="get_payments",
        cost_level="low",
        description="查该单全部支付行（含 sequential / 支付方式 / 期数）；无收款返回 gap",
        input_schema=GET_PAYMENTS_INPUT,
        output_schema=GET_PAYMENTS_OUTPUT,
        handler=lambda sources, args: sources.get_payments(args["order_id"]),
    ),
    "get_items_total": Tool(
        name="get_items_total",
        cost_level="mid",
        description="查该单商品明细合计（Σ price + Σ freight）；无明细返回 gap",
        input_schema=GET_ITEMS_TOTAL_INPUT,
        output_schema=GET_ITEMS_TOTAL_OUTPUT,
        handler=lambda sources, args: sources.get_items_total(args["order_id"]),
    ),
    "get_refunds": Tool(
        name="get_refunds",
        cost_level="mid",
        description="查该单退款记录；基线无退款表、该单无退款都返回 gap",
        input_schema=GET_REFUNDS_INPUT,
        output_schema=GET_REFUNDS_OUTPUT,
        handler=lambda sources, args: sources.get_refunds(args["order_id"]),
    ),
    "get_batch_meta": Tool(
        name="get_batch_meta",
        cost_level="high",
        description="按日期查当日入账批次号与汇总；该日无批次返回 gap",
        input_schema=GET_BATCH_META_INPUT,
        output_schema=GET_BATCH_META_OUTPUT,
        handler=lambda sources, args: sources.get_batch_meta(args["date"]),
    ),
}
