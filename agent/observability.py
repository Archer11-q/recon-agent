"""可观测导出层（设计文档 §8.2）：Langfuse 优先上报 + 未配置时平滑降级本地 JSONL。

调用树映射（与 Langfuse 三层结构一一对应）：
    run (root span / trace)
      └── step-{i} (span)
            ├── tool_call:{source} (span)
            └── llm_call:step-{i}  (generation，带输入输出与 usage token)

安全与测试铁律（AGENTS.md）：
  - API key 只从环境变量或本地 .env（已 gitignore）读取，绝不硬编码；
  - 导出末尾显式调用 client.flush()，防止短生命周期 CLI 退出丢 trace；
  - 支持外部注入假 client，单测全程离线、零真实 key。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.loop import Episode
from agent.trace import episode_to_spans, mask_customer_id, write_trace


@dataclass(frozen=True)
class ExportResult:
    """导出回执：明确告知调用方走了 langfuse 还是降级到 jsonl。"""

    backend: str  # "langfuse" / "jsonl"
    run_id: str
    detail: str


def load_dotenv_file(path: Path = Path(".env")) -> None:
    """轻量读取项目根目录 .env 到 os.environ（不覆盖已有环境变量，无需额外依赖）。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and val and key not in os.environ:
            os.environ[key] = val


def build_langfuse_client() -> Any | None:
    """按环境变量构造真实 Langfuse client；未装包或未填 key 时返回 None 触发降级。"""
    load_dotenv_file()
    pub = os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
    sec = os.environ.get("LANGFUSE_SECRET_KEY", "").strip()
    host = (
            os.environ.get("LANGFUSE_HOST", "").strip()
            or os.environ.get("LANGFUSE_BASE_URL", "").strip()
            or "https://cloud.langfuse.com"
    )
    if not pub or not sec:
        return None
    try:
        from langfuse import Langfuse
    except ImportError:
        return None
    return Langfuse(public_key=pub, secret_key=sec, host=host)


class LangfuseExporter:
    """把 Episode 展开为 run > step > (tool_call + llm_call) 调用树并上报 Langfuse。"""

    def __init__(self, client: Any) -> None:
        self._client = client

    def export(self, run_id: str, row: dict, episode: Episode) -> ExportResult:
        spans = episode_to_spans(run_id, row, episode)
        run_span = next(s for s in spans if s["span_type"] == "run")
        steps = [s for s in spans if s["span_type"] == "step"]
        tools_by_step = {s["step"]: s for s in spans if s["span_type"] == "tool_call"}
        llms_by_step = {s["step"]: s for s in spans if s["span_type"] == "llm_call"}

        # 兼容 Langfuse SDK v5（start_as_current_observation）、v3/v4 与 v2
        if hasattr(self._client, "start_as_current_observation"):
            self._export_v5(run_id, row, run_span, steps, tools_by_step, llms_by_step)
        elif hasattr(self._client, "start_as_current_span"):
            self._export_v3(run_id, row, run_span, steps, tools_by_step, llms_by_step)
        else:
            self._export_v2(run_id, row, run_span, steps, tools_by_step, llms_by_step)

        # CLI 是短生命周期进程，必须显式 flush 防止后台队列还没发完就退出
        if hasattr(self._client, "flush"):
            self._client.flush()
        return ExportResult(
            backend="langfuse",
            run_id=run_id,
            detail=f"steps={len(steps)}, tokens={run_span['tokens_used']}, tags={run_span['tags']}",
        )

    def _export_v5(
            self,
            run_id: str,
            row: dict,
            run_span: dict,
            steps: list[dict],
            tools_by_step: dict[int, dict],
            llms_by_step: dict[int, dict],
    ) -> None:
        """Langfuse SDK v5 上报：使用 start_as_current_observation + propagate_attributes。"""
        from contextlib import nullcontext

        try:
            from langfuse import propagate_attributes
            attr_ctx = propagate_attributes(
                user_id=mask_customer_id(row.get("customer_id")),
                tags=run_span["tags"],
                trace_name=f"recon-run:{run_id}",
            )
        except Exception:
            attr_ctx = nullcontext()

        customer_hash = mask_customer_id(row.get("customer_id"))
        with attr_ctx:
            with self._client.start_as_current_observation(
                name=f"recon-run:{run_id}",
                as_type="agent",
                input={"order_id": run_span["order_id"], "prematch_reason": run_span["prematch_reason"]},
                metadata={"run_id": run_id, "customer_hash": customer_hash, "tags": run_span["tags"]},
            ) as root:
                for st in steps:
                    step_no = st["step"]
                    tool = tools_by_step.get(step_no, {})
                    llm = llms_by_step.get(step_no, {})
                    with self._client.start_as_current_observation(
                        name=f"step-{step_no}",
                        as_type="span",
                        input={"scores": st["scores"]},
                        metadata={"tags": st["tags"], "elapsed_s": st["elapsed_s"]},
                    ) as step_obs:
                        with self._client.start_as_current_observation(
                            name=f"tool_call:{tool.get('tool', st['source'])}",
                            as_type="tool",
                            input=tool.get("args", {}),
                            output={"tool_status": tool.get("tool_status")},
                            metadata={"tool_status": tool.get("tool_status"), "tags": tool.get("tags", [])},
                        ):
                            pass

                        step_tokens = int(llm.get("step_tokens", 0))
                        with self._client.start_as_current_observation(
                            name=f"llm_call:step-{step_no}",
                            as_type="generation",
                            model=llm.get("model", "rule-judge-v1"),
                            input=llm.get("input", {}),
                            output=llm.get("output", {}),
                            metadata={"tags": llm.get("tags", [])},
                            usage_details={
                                "input": step_tokens,
                                "output": 0,
                                "total": step_tokens,
                            },
                        ):
                            pass

                        step_obs.update(
                            output={"verdicts": st["verdicts"], "remaining": st["remaining"], "excluded": st["excluded"]}
                        )
                root_output: dict[str, Any] = {
                    "status": run_span["status"],
                    "stop_reason": run_span["stop_reason"],
                    "reasons": run_span["reasons"],
                    "tokens_used": run_span["tokens_used"],
                }
                if "handoff_context" in run_span:
                    root_output["handoff_context"] = run_span["handoff_context"]
                root.update(output=root_output)

    def _export_v3(
            self,
            run_id: str,
            row: dict,
            run_span: dict,
            steps: list[dict],
            tools_by_step: dict[int, dict],
            llms_by_step: dict[int, dict],
    ) -> None:
        customer_hash = mask_customer_id(row.get("customer_id"))
        with self._client.start_as_current_span(
                name=f"recon-run:{run_id}",
                input={"order_id": run_span["order_id"], "prematch_reason": run_span["prematch_reason"]},
                metadata={"run_id": run_id, "customer_hash": customer_hash, "tags": run_span["tags"]},
        ) as root:
            if hasattr(root, "update_trace"):
                root.update_trace(
                    name=f"recon-run:{run_id}",
                    user_id=customer_hash,
                    tags=run_span["tags"],
                    metadata={"order_id": run_span["order_id"], "stop_reason": run_span["stop_reason"]},
                )
            for st in steps:
                step_no = st["step"]
                tool = tools_by_step.get(step_no, {})
                llm = llms_by_step.get(step_no, {})
                with self._client.start_as_current_span(
                        name=f"step-{step_no}",
                        input={"scores": st["scores"]},
                        metadata={"tags": st["tags"], "elapsed_s": st["elapsed_s"]},
                ) as step_obs:
                    with self._client.start_as_current_span(
                            name=f"tool_call:{tool.get('tool', st['source'])}",
                            input=tool.get("args", {}),
                            metadata={"tool_status": tool.get("tool_status"), "tags": tool.get("tags", [])},
                    ) as tool_obs:
                        tool_obs.update(output={"tool_status": tool.get("tool_status")})

                    step_tokens = int(llm.get("step_tokens", 0))
                    with self._client.start_as_current_generation(
                            name=f"llm_call:step-{step_no}",
                            model=llm.get("model", "rule-judge-v1"),
                            input=llm.get("input", {}),
                            metadata={"tags": llm.get("tags", [])},
                    ) as gen_obs:
                        gen_obs.update(
                            output=llm.get("output", {}),
                            usage_details={
                                "input": step_tokens,
                                "output": 0,
                                "total": step_tokens,
                            },
                        )
                    step_obs.update(
                        output={"verdicts": st["verdicts"], "remaining": st["remaining"], "excluded": st["excluded"]}
                    )
            root_output: dict[str, Any] = {
                "status": run_span["status"],
                "stop_reason": run_span["stop_reason"],
                "reasons": run_span["reasons"],
                "tokens_used": run_span["tokens_used"],
            }
            if "handoff_context" in run_span:
                root_output["handoff_context"] = run_span["handoff_context"]
            root.update(output=root_output)

    def _export_v2(
            self,
            run_id: str,
            row: dict,
            run_span: dict,
            steps: list[dict],
            tools_by_step: dict[int, dict],
            llms_by_step: dict[int, dict],
    ) -> None:
        customer_hash = mask_customer_id(row.get("customer_id"))
        root_output: dict[str, Any] = {
            "status": run_span["status"],
            "reasons": run_span["reasons"],
            "stop_reason": run_span["stop_reason"],
        }
        if "handoff_context" in run_span:
            root_output["handoff_context"] = run_span["handoff_context"]
        trace = self._client.trace(
            id=run_id,
            name=f"recon-run:{run_id}",
            user_id=customer_hash,
            tags=run_span["tags"],
            input={"order_id": run_span["order_id"], "prematch_reason": run_span["prematch_reason"]},
            output=root_output,
            metadata={"tokens_used": run_span["tokens_used"]},
        )
        for st in steps:
            step_no = st["step"]
            tool = tools_by_step.get(step_no, {})
            llm = llms_by_step.get(step_no, {})
            step_span = trace.span(
                name=f"step-{step_no}",
                input={"scores": st["scores"]},
                output={"verdicts": st["verdicts"], "remaining": st["remaining"]},
                metadata={"tags": st["tags"]},
            )
            step_span.span(
                name=f"tool_call:{tool.get('tool', st['source'])}",
                input=tool.get("args", {}),
                output={"tool_status": tool.get("tool_status")},
                metadata={"tags": tool.get("tags", [])},
            )
            step_tokens = int(llm.get("step_tokens", 0))
            step_span.generation(
                name=f"llm_call:step-{step_no}",
                model=llm.get("model", "rule-judge-v1"),
                input=llm.get("input", {}),
                output=llm.get("output", {}),
                metadata={"tags": llm.get("tags", [])},
                usage={"input": step_tokens, "output": 0, "total": step_tokens},
            )


def episode_to_tree_dict(run_id: str, row: dict, episode: Episode) -> dict:
    """把 Episode 组装成层级嵌套 dict（run > steps > tool_call / llm_call），便于 .json 缩进阅读。"""
    spans = episode_to_spans(run_id, row, episode)
    run_span = dict(next(s for s in spans if s["span_type"] == "run"))
    tools_by_step = {s["step"]: s for s in spans if s["span_type"] == "tool_call"}
    llms_by_step = {s["step"]: s for s in spans if s["span_type"] == "llm_call"}

    step_nodes: list[dict] = []
    for st in (s for s in spans if s["span_type"] == "step"):
        step_no = st["step"]
        step_nodes.append({
            "step": step_no,
            "source": st.get("source", ""),
            "scores": st.get("scores", {}),
            "tool_call": tools_by_step.get(step_no, {}),
            "llm_call": llms_by_step.get(step_no, {}),
            "verdicts": st.get("verdicts", {}),
            "basis": st.get("basis", {}),
            "remaining": st.get("remaining", []),
            "excluded": st.get("excluded", []),
            "step_tokens": st.get("step_tokens", 0),
            "tokens_used": st.get("tokens_used", 0),
            "elapsed_s": st.get("elapsed_s", 0.0),
            "tags": st.get("tags", []),
        })
    run_span["steps_detail"] = step_nodes
    return run_span


def _write_pretty_json_dict(path: Path, run_id: str, tree: dict) -> None:
    """以缩进 JSON dict 格式持久化（{run_id: 层级树}），避免 .jsonl 横向单行难读。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, dict] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = {}
    data[run_id] = tree
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def export_episode(
        run_id: str,
        row: dict,
        episode: Episode,
        *,
        use_langfuse: bool = True,
        client: Any | None = None,
        fallback_jsonl: Path = Path("data/langfuse_fallback.json"),
) -> ExportResult:
    """统一导出入口：优先 Langfuse；未安装或未配环境变量时自动降级本地文件（设计 §8.2）。

    - 路径后缀为 .json：写缩进嵌套 dict（{run_id: run>steps>tool_call/llm_call}），方便直接阅读；
    - 路径后缀为 .jsonl：写标准单行 JSONL，兼容 load_trace() 与 --replay。
    """
    if use_langfuse:
        active_client = client if client is not None else build_langfuse_client()
        if active_client is not None:
            return LangfuseExporter(active_client).export(run_id, row, episode)

    if fallback_jsonl.suffix.lower() == ".json":
        tree = episode_to_tree_dict(run_id, row, episode)
        _write_pretty_json_dict(fallback_jsonl, run_id, tree)
        return ExportResult(
            backend="json",
            run_id=run_id,
            detail=f"未检测到 Langfuse 配置，已平滑降级写入缩进 dict：{fallback_jsonl}",
        )

    spans = episode_to_spans(run_id, row, episode)
    write_trace(fallback_jsonl, spans, append=True)
    return ExportResult(
        backend="jsonl",
        run_id=run_id,
        detail=f"未检测到 Langfuse 配置，已平滑降级写入 {fallback_jsonl}",
    )
