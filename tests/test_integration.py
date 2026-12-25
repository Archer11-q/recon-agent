"""诊断循环端到端集成测试：真数据快照（data/injected）+ 真工具层 + 真循环。

覆盖 D36 判据：6 类主线假设各至少 1 条端到端用例全绿，外加 CLI 烟测。
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from agent.hypotheses import HYPOTHESIS_BY_KEY
from agent.loop import ABSTAIN, CONCLUSION, REJECT, STOP_CONCLUDED, main, run_episode
from agent.scoring import build_params, load_config
from tools import TOOLS, EvidenceSources, call_tool
from agent.eval_d38 import set_f1
from actions import MockLedger, TASK_COMPLETED, TASK_PARTIAL_COMPLETED, plan_action, run_two_phase

DATA_DIR = Path("data/injected")
MAIN_TYPES = (
    "cross_day",
    "combo_payment",
    "installment_fee",
    "refund_not_posted",
    "duplicate_charge",
    "order_void",
)
# 3 类 holdout 差异（设计 §5.5）：绝不进假设集，但底层证据源能查到真实数据
HOLDOUT_TYPES = (
    "precision_truncation",
    "fx_rounding",
    "partial_refund",
)


@pytest.fixture(scope="module")
def injected_env() -> dict:
    residual_path = DATA_DIR / "residual.parquet"
    manifest_path = DATA_DIR / "manifest.jsonl"
    if not residual_path.exists() or not manifest_path.exists():
        pytest.skip("缺少 data/injected/，先运行 python -m injector.generate --seed 42")

    residual = pd.read_parquet(residual_path)
    manifest = [
        json.loads(line)
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cfg = load_config()
    params = build_params(cfg)
    sources = EvidenceSources(DATA_DIR)
    return {
        "residual": residual,
        "manifest": manifest,
        "cfg": cfg,
        "params": params,
        "sources": sources,
    }


def _pick_order_id(env: dict, expected_reason: str) -> str:
    """从 manifest 取该类主线注入的第一条可诊断单号。

    installment_fee 注入器只改凭证手续费未改原支付期数，因此挑一条原始支付行本身带分期（installments > 1）的注入单。
    """
    candidates = [
        item["order_id"]
        for item in env["manifest"]
        if not item.get("is_compound")
           and not item.get("is_holdout")
           and item.get("expected_reason") == expected_reason
    ]
    assert candidates, f"manifest 中找不到主线类型 {expected_reason}"

    if expected_reason != "installment_fee":  # 分期需要额外判断期数 > 1
        return candidates[0]  # 剩余 5 类注入只需一轮判断·

    sources: EvidenceSources = env["sources"]
    for oid in candidates:
        pay = call_tool(TOOLS["get_payments"], sources, {"order_id": oid})
        if pay.get("status") == "ok" and any(line["installments"] > 1 for line in pay["data"]["lines"]):
            return oid
    raise AssertionError("installment_fee 注入样本中没有 installments > 1 的订单")


@pytest.mark.parametrize("expected_reason", MAIN_TYPES)
def test_six_main_hypotheses_end_to_end(injected_env: dict, expected_reason: str) -> None:
    """6 类主线假设端到端：真残差行 + 真工具层，均应在步数上限内收敛到对应原因。"""
    oid = _pick_order_id(injected_env, expected_reason)
    residual: pd.DataFrame = injected_env["residual"]
    matched = residual.loc[residual["order_id"] == oid]
    assert not matched.empty, f"{expected_reason} 样本 {oid} 未落入残差集"

    row = matched.iloc[0].to_dict()
    sources: EvidenceSources = injected_env["sources"]
    episode = run_episode(
        row,
        cfg=injected_env["cfg"],
        params=injected_env["params"],
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )

    assert episode.status == CONCLUSION
    assert episode.stop_reason == STOP_CONCLUDED
    assert expected_reason in episode.reasons
    assert len(episode.trace) <= int(injected_env["cfg"]["max_steps"])
    assert any(env.get("status") == "ok" for env in episode.evidence.values())


def test_cli_demo_prints_evolution(injected_env: dict, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI 烟测：单笔跨日切单打印完整演化（打分 / 剩余 / 已排除 / 结论）且返回码为 0。"""
    oid = _pick_order_id(injected_env, "cross_day")
    code = main(["--order-id", oid, "--data", str(DATA_DIR)])
    out = capsys.readouterr().out
    assert code == 0
    assert "打分：" in out
    assert "剩余" in out and "已排除" in out
    assert "结论：cross_day" in out


def test_holdout_types_not_in_hypotheses() -> None:
    """开放世界前提：3 类 holdout 不得出现在已知假设集里，防止泄露答案。"""
    for holdout_type in HOLDOUT_TYPES:
        assert holdout_type not in HYPOTHESIS_BY_KEY


@pytest.mark.parametrize("holdout_type", HOLDOUT_TYPES)
def test_holdout_samples_retrievable_and_safe(injected_env: dict, holdout_type: str) -> None:
    """holdout 预埋校验：证据源查得到真实数据，循环安全跑完且弃权时转人工上下文完整。"""
    candidates = [
        item["order_id"]
        for item in injected_env["manifest"]
        if item.get("is_holdout") and item.get("type") == holdout_type
    ]
    assert candidates, f"manifest 中找不到 holdout 类型 {holdout_type}"
    oid = candidates[0]

    sources: EvidenceSources = injected_env["sources"]
    # 证据源必须能查到真实订单与支付数据（partial_refund 还能查到退款记录）
    assert call_tool(TOOLS["get_order"], sources, {"order_id": oid})["status"] == "ok"
    assert call_tool(TOOLS["get_payments"], sources, {"order_id": oid})["status"] == "ok"
    if holdout_type == "partial_refund":
        assert call_tool(TOOLS["get_refunds"], sources, {"order_id": oid})["status"] == "ok"

    residual: pd.DataFrame = injected_env["residual"]
    row = residual.loc[residual["order_id"] == oid].iloc[0].to_dict()
    episode = run_episode(
        row,
        cfg=injected_env["cfg"],
        params=injected_env["params"],
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )

    assert episode.status in (ABSTAIN, CONCLUSION)
    assert episode.status != REJECT
    if episode.status == ABSTAIN:
        ctx = episode.handoff_context()
        assert ctx["excluded"]
        assert ctx["collected_evidence"]
        assert ctx["suggested_checks"]


def test_compound_double_cause_end_to_end(injected_env: dict) -> None:
    """双因复合单端到端：真数据快照上应同时输出 2 个正确原因，不是二选一。"""
    candidates = [
        item
        for item in injected_env["manifest"]
        if item.get("is_compound")
           and set((item.get("params") or {}).get("components") or ()) == {"cross_day", "order_void"}
    ]
    assert candidates, "manifest 中找不到 cross_day + order_void 双因复合样本"
    sample = candidates[0]

    residual: pd.DataFrame = injected_env["residual"]
    row = residual.loc[residual["order_id"] == sample["order_id"]].iloc[0].to_dict()
    sources: EvidenceSources = injected_env["sources"]
    episode = run_episode(
        row,
        cfg=injected_env["cfg"],
        params=injected_env["params"],
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )

    expected = set(sample["params"]["components"])
    assert episode.status == CONCLUSION
    assert episode.stop_reason == STOP_CONCLUDED
    assert len(episode.reasons) == 2
    assert set(episode.reasons) == expected
    assert set_f1(expected, set(episode.reasons)) == 1.0


def test_set_f1_metric_behavior() -> None:
    """多因 set F1 与单因 exact match 口径区分：2 命中 1 得 2/3 而非 0。"""
    assert set_f1({"cross_day", "order_void"}, {"cross_day", "order_void"}) == 1.0
    assert set_f1({"cross_day", "order_void"}, {"cross_day"}) == pytest.approx(2.0 / 3.0)
    assert set_f1({"cross_day", "order_void"}, {"combo_payment"}) == 0.0
    assert set_f1({"cross_day", "order_void"}, set()) == 0.0


def test_e2e_diagnosis_to_two_phase_action_approved(injected_env: dict, tmp_path: Path) -> None:
    """端到端回归①：真退款未回写单 → 诊断循环 → plan_action → 二次确认执行 → 账平且幂等。"""
    oid = _pick_order_id(injected_env, "refund_not_posted")
    residual: pd.DataFrame = injected_env["residual"]
    row = residual.loc[residual["order_id"] == oid].iloc[0].to_dict()
    sources: EvidenceSources = injected_env["sources"]

    ep = run_episode(
        row,
        cfg=injected_env["cfg"],
        params=injected_env["params"],
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )
    assert ep.status == CONCLUSION and "refund_not_posted" in ep.reasons

    action = plan_action(f"e2e-{oid[:8]}", "refund_not_posted", row)
    assert action is not None

    with MockLedger(tmp_path / "e2e_ok.db") as ledger:
        ledger.seed_account(oid, action.target_ledger, int(row["amount_cents"]))
        outcome = run_two_phase(
            ledger, action, approved=True, expected_balance_cents=int(row["received_cents"])
        )
        assert outcome.task_status == TASK_COMPLETED
        assert outcome.action_result.executed is True
        assert ledger.is_balanced(oid, action.target_ledger, int(row["received_cents"]))

        # 再次连提 4 次确认，入账次数恒为 1
        for _ in range(4):
            assert ledger.confirm(action.idempotency_key, approved=True).executed is False
        assert ledger.execution_count(idempotency_key=action.idempotency_key) == 1


def test_e2e_diagnosis_to_two_phase_action_rejected(injected_env: dict, tmp_path: Path) -> None:
    """端到端回归②：真分期手续费单 → 诊断循环 → plan_action → 人工拒绝 → 账本零变动且部分完成。"""
    oid = _pick_order_id(injected_env, "installment_fee")
    residual: pd.DataFrame = injected_env["residual"]
    row = residual.loc[residual["order_id"] == oid].iloc[0].to_dict()
    sources: EvidenceSources = injected_env["sources"]

    ep = run_episode(
        row,
        cfg=injected_env["cfg"],
        params=injected_env["params"],
        call=lambda name, payload: call_tool(TOOLS[name], sources, payload),
    )
    assert ep.status == CONCLUSION and "installment_fee" in ep.reasons

    action = plan_action(f"e2e-{oid[:8]}", "installment_fee", row)
    assert action is not None

    with MockLedger(tmp_path / "e2e_rej.db") as ledger:
        orig_gl = int(row["amount_cents"])
        ledger.seed_account(oid, action.target_ledger, orig_gl)
        outcome = run_two_phase(ledger, action, approved=False, reject_reason="暂缓补记手续费")

        assert outcome.task_status == TASK_PARTIAL_COMPLETED
        assert ledger.recompute_balance(oid, action.target_ledger) == orig_gl
        assert ledger.execution_count(order_id=oid) == 0
