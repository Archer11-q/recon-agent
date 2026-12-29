"""真实 LLM（DeepSeek / OpenAI 兼容）诊断客户端，用于与 rule-judge-v1 做同样本对照评测。

设计约束：
  - 温度固定 0.0 + 强制 JSON 输出 + 最多重试 2 次（对齐设计文档 §10 R7）；
  - 证据统一经 tools/ 唯一边界获取，保留 gap 失败语义；
  - 支持外部注入假 post_fn，单测全程离线、零真实 API 调用。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from agent.hypotheses import HYPOTHESES, HYPOTHESIS_BY_KEY
from agent.loop import (
    ABSTAIN,
    CONCLUSION,
    REJECT,
    STOP_ALL_REFUTED,
    STOP_CONCLUDED,
    STOP_INVALID_INPUT,
    STOP_SOURCES_EXHAUSTED,
    Episode,
    validate_row,
)
from agent.observability import load_dotenv_file

# 供对照评测参考的 DeepSeek-V3 官方公开参考单价（元/百万 tokens，仅作成本估算展示）
DEEPSEEK_INPUT_CNY_PER_1M = 2.0
DEEPSEEK_OUTPUT_CNY_PER_1M = 8.0

VALID_KEYS = tuple(HYPOTHESIS_BY_KEY.keys())
DEFAULT_SOURCES = ("get_payments", "get_order", "get_refunds")

SYSTEM_PROMPT = """你是支付对账差异诊断专家。请严格基于输入的「残差单」与「工具查回的证据」判断差异原因。
允许的 6 类差异 key（只能从这 6 个 key 中选择，多因可多选）：
1. cross_day：入账日(entry_date) - 支付日(pay_date) != 1 天
2. combo_payment：正向支付明细 > 1 行，正向合计约等于订单应收(容差1分)，且凭证金额(amount_cents)小于正向合计并对应漏记了某笔正向支付行
3. installment_fee：存在 installments > 1 的支付行，且 (实收 - 凭证)/实收 落在 [0.5%, 6%] 之间
4. refund_not_posted：get_refunds 查到退款记录(>0)，且凭证金额未同步冲减（如 amount == received + refunded 或仍高于实收）
5. duplicate_charge：存在两笔同额支付行，且实收 > 订单应收
6. order_void：订单状态为 canceled 或 unavailable，但仍存在支付记录

重要原则：
- 证据返回 status="gap" 表示数据缺失，不能把缺口当成否定，更不能凭空猜测。
- 如果不属于以上 6 类（例如微小截断/汇兑尾差/部分退款已冲减一部分等未知开放世界差异），必须输出 status="abstain" 且 reasons=[]，绝不强行套用 6 类之一。
- 严格输出单个 JSON 对象，不要输出任何额外解释：
  {"status": "conclusion" 或 "abstain", "reasons": ["key1", ...], "rationale": "一句简短依据"}
"""

@dataclass(frozen=True)
class LLMConfig:
    api_key: str
    base_url: str
    model: str
    temperature: float = 0.0
    timeout_s: float = 30.0
    max_retries: int = 2


def load_llm_config(*, model_override: str | None = None) -> LLMConfig:
    """从环境变量或 .env 读取 LLM 配置（兼容 LLM_* 与 DEEPSEEK_* 前缀）。"""
    load_dotenv_file()
    api_key = (
        os.environ.get("LLM_API_KEY", "").strip()
        or os.environ.get("DEEPSEEK_API_KEY", "").strip()
    )
    base_url = (
        os.environ.get("LLM_BASE_URL", "").strip()
        or os.environ.get("DEEPSEEK_BASE_URL", "").strip()
        or "https://api.deepseek.com"
    )
    model = (
        (model_override or "").strip()
        or os.environ.get("LLM_MODEL", "").strip()
        or "deepseek-chat"
    )
    if not api_key:
        raise RuntimeError("未检测到 LLM_API_KEY（或 DEEPSEEK_API_KEY），请先在 .env 或环境变量中配置")
    return LLMConfig(api_key=api_key, base_url=base_url, model=model)


def _chat_endpoint(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


def _extract_json_object(text: str) -> dict:
    """容错解析模型返回的 JSON（兼容偶发 markdown ```json 包裹）。"""
    s = text.strip()
    if s.startswith("```"):
        lines = [ln for ln in s.splitlines() if not ln.strip().startswith("```")]
        s = "\n".join(lines).strip()
    start, end = s.find("{"), s.rfind("}")
    if start != -1 and end != -1 and end > start:
        s = s[start : end + 1]
    parsed = json.loads(s)
    if not isinstance(parsed, dict):
        raise ValueError("LLM 返回内容不是 JSON 对象")
    return parsed


def _default_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()


def _sanitize_row(row: dict) -> dict:
    """只向模型传递诊断所需的脱敏业务字段（不传 customer_id 原文）。"""
    keep = (
        "order_id", "order_status", "order_date", "receivable_cents",
        "pay_date", "n_payments", "has_payment", "received_cents",
        "entry_date", "amount_cents", "reason", "has_items",
    )
    out = {}
    for k in keep:
        if k in row:
            v = row[k]
            out[k] = None if (v is None or str(v) in ("NaT", "nan", "<NA>")) else (v if isinstance(v, (int, float, bool, str)) else str(v))
    return out


def estimate_cost_cny(prompt_tokens: int, completion_tokens: int) -> float:
    """按 DeepSeek 参考单价估算人民币成本（元）。"""
    cost = (
        prompt_tokens * DEEPSEEK_INPUT_CNY_PER_1M
        + completion_tokens * DEEPSEEK_OUTPUT_CNY_PER_1M
    ) / 1_000_000.0
    return round(cost, 6)


def run_llm_episode(
    row: dict,
    *,
    call: Callable[[str, dict], dict],
    llm_cfg: LLMConfig,
    post_fn: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] = _default_post,
) -> tuple[Episode, dict]:
    """用真实 LLM（DeepSeek）对单笔残差单执行诊断，返回 (Episode, usage_meta)。"""
    started = time.perf_counter()

    # 前置校验与规则版完全一致：非法输入直接拒绝，不调工具也不调 LLM
    issues = validate_row(row)
    if issues:
        ep = Episode(
            status=REJECT,
            stop_reason=STOP_INVALID_INPUT,
            reasons=(),
            excluded=(),
            unknown=tuple(VALID_KEYS),
            missing=(),
            trace=(),
            evidence={},
            data_issues=tuple(issues),
            tokens_used=0,
            elapsed_s=round(time.perf_counter() - started, 4),
        )
        return ep, {"prompt_tokens": 0, "completion_tokens": 0, "cost_cny": 0.0, "retries": 0}

    # 通过唯一工具边界采集 3 个核心证据源（保留 gap 语义）
    order_id = str(row["order_id"])
    evidence: dict[str, dict] = {}
    missing: list[str] = []
    for src in DEFAULT_SOURCES:
        env = call(src, {"order_id": order_id})
        evidence[src] = env
        if env.get("status") == "gap":
            missing.append(f"{src}: {env.get('what_is_missing', env.get('reason', 'gap'))}")

    # 脱敏证据中的 customer_id（设计 §8.3）
    safe_evidence = json.loads(json.dumps(evidence, ensure_ascii=False, default=str))
    if isinstance(safe_evidence.get("get_order"), dict) and isinstance(safe_evidence["get_order"].get("data"), dict):
        safe_evidence["get_order"]["data"].pop("customer_id", None)

    user_prompt = json.dumps(
        {"residual_row": _sanitize_row(row), "evidence": safe_evidence},
        ensure_ascii=False,
    )
    payload = {
        "model": llm_cfg.model,
        "temperature": llm_cfg.temperature,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {llm_cfg.api_key}",
        "Content-Type": "application/json",
    }
    url = _chat_endpoint(llm_cfg.base_url)

    prompt_tokens = completion_tokens = 0
    retries = 0
    parsed: dict | None = None
    last_err = ""

    for attempt in range(llm_cfg.max_retries + 1):
        try:
            raw = post_fn(url, headers, payload, llm_cfg.timeout_s)
            usage = raw.get("usage") or {}
            prompt_tokens += int(usage.get("prompt_tokens") or 0)
            completion_tokens += int(usage.get("completion_tokens") or 0)
            content = str(((raw.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
            parsed = _extract_json_object(content)
            break
        except Exception as exc:
            last_err = str(exc)
            retries += 1

    elapsed_s = round(time.perf_counter() - started, 4)
    total_tokens = prompt_tokens + completion_tokens
    usage_meta = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_cny": estimate_cost_cny(prompt_tokens, completion_tokens),
        "retries": retries,
    }

    if parsed is None:
        ep = Episode(
            status=ABSTAIN,
            stop_reason=STOP_SOURCES_EXHAUSTED,
            reasons=(),
            excluded=(),
            unknown=tuple(VALID_KEYS),
            missing=tuple(missing + [f"llm_error: {last_err}"]),
            trace=({"step": 1, "source": "llm_judge", "error": last_err},),
            evidence=evidence,
            tokens_used=total_tokens,
            elapsed_s=elapsed_s,
        )
        return ep, usage_meta

    raw_status = str(parsed.get("status") or ABSTAIN).strip().lower()
    raw_reasons = parsed.get("reasons") or []
    reasons = tuple(dict.fromkeys(r for r in raw_reasons if r in HYPOTHESIS_BY_KEY))
    rationale = str(parsed.get("rationale") or "")

    if raw_status == CONCLUSION and reasons:
        status = CONCLUSION
        stop_reason = STOP_CONCLUDED
        excluded = tuple(k for k in VALID_KEYS if k not in reasons)
        unknown: tuple[str, ...] = ()
    else:
        status = ABSTAIN
        stop_reason = STOP_SOURCES_EXHAUSTED if missing else STOP_ALL_REFUTED
        reasons = ()
        excluded = tuple(VALID_KEYS) if not missing else ()
        unknown = () if not missing else tuple(VALID_KEYS)

    ep = Episode(
        status=status,
        stop_reason=stop_reason,
        reasons=reasons,
        excluded=excluded,
        unknown=unknown,
        missing=tuple(missing),
        trace=({"step": 1, "source": llm_cfg.model, "rationale": rationale, "reasons": list(reasons)},),
        evidence=evidence,
        tokens_used=total_tokens,
        elapsed_s=elapsed_s,
    )
    return ep, usage_meta
