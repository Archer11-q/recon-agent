"""recon-agent v2.0 Web Workbench FastAPI 端到端单测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.dataset_loader import default_loader
from api.storage import WorkbenchStorage


def _parse_sse(raw_text: str) -> list[tuple[str, object]]:
    events: list[tuple[str, object]] = []
    cur_event = "message"
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                cur_event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            events.append((cur_event, json.loads("\n".join(data_lines))))
    return events


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    storage = WorkbenchStorage(state_dir=tmp_path / "workbench_state")
    app = create_app(loader=default_loader, storage=storage)
    return TestClient(app)


def _login(client: TestClient, username: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": "demo1234"})
    assert resp.status_code == 200
    token = resp.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_auth_and_health(client: TestClient) -> None:
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/dashboard/summary").status_code == 401
    assert client.post("/api/auth/login", json={"username": "finance_ops", "password": "wrong"}).status_code == 401

    ops_headers = _login(client, "finance_ops")
    me = client.get("/api/auth/me", headers=ops_headers)
    assert me.status_code == 200
    assert me.json()["user"]["role"] == "finance_ops"
    assert me.json()["user"]["can_approve"] is False

    lead_headers = _login(client, "finance_lead")
    me_lead = client.get("/api/auth/me", headers=lead_headers)
    assert me_lead.json()["user"]["can_approve"] is True


def test_dashboard_dual_dataset_and_eval_reports(client: TestClient) -> None:
    headers = _login(client, "finance_ops")

    inj = client.get("/api/dashboard/summary?dataset=injected", headers=headers)
    assert inj.status_code == 200
    inj_kpis = inj.json()["kpis"]
    assert inj_kpis["total_orders"] == 99441
    assert inj_kpis["matched_orders"] == 96357
    assert inj_kpis["residual_orders"] == 3084

    base = client.get("/api/dashboard/summary?dataset=baseline", headers=headers)
    assert base.status_code == 200
    base_kpis = base.json()["kpis"]
    assert base_kpis["matched_orders"] == 97166
    assert base_kpis["residual_orders"] == 2275

    eval_resp = client.get("/api/eval/reports", headers=headers)
    assert eval_resp.status_code == 200
    body = eval_resp.json()
    for key in (
        "eval_stats_full",
        "prematch_eval",
        "action_assertions",
        "fault_drill",
        "v1_v2_compare",
        "llm_benchmark",
    ):
        assert body[key] is not None


def test_ledgers_pagination_and_reconcile_view(client: TestClient) -> None:
    headers = _login(client, "finance_ops")

    for table in ("orders", "payments", "gl_ledger", "refunds", "matched"):
        r = client.get(f"/api/ledgers/{table}?dataset=injected&page=1&page_size=5", headers=headers)
        assert r.status_code == 200
        assert len(r.json()["items"]) <= 5

    # baseline 没有 refunds.parquet，应安全返回空列表
    base_ref = client.get("/api/ledgers/refunds?dataset=baseline&page=1&page_size=5", headers=headers)
    assert base_ref.status_code == 200
    assert base_ref.json()["total"] == 0

    first_order = client.get("/api/ledgers/orders?dataset=injected&page=1&page_size=1", headers=headers).json()["items"][0]["order_id"]
    view = client.get(f"/api/orders/{first_order}/reconcile-view?dataset=injected", headers=headers)
    assert view.status_code == 200
    summary = view.json()["summary"]
    assert "receivable_cents" in summary
    assert "receivable_str" in summary


def test_diagnose_sse_fault_drill_approval_and_evidence_pack(client: TestClient) -> None:
    ops_headers = _login(client, "finance_ops")
    lead_headers = _login(client, "finance_lead")

    # 找一条单因且可调账的残差单（如 installment_fee）
    res_list = client.get("/api/residuals?dataset=injected&stratum=single&page=1&page_size=50", headers=ops_headers)
    assert res_list.status_code == 200
    items = res_list.json()["items"]
    target = next(it for it in items if it.get("expected_reason") == "installment_fee")
    order_id = target["order_id"]
    diff_id = target["diff_id"]

    # 财务专员不能使用拔源演练
    denied = client.post(
        "/api/diagnose/stream",
        headers=ops_headers,
        json={"order_id": order_id, "dataset": "injected", "judge_mode": "rule", "disabled_sources": ["get_payments"]},
    )
    assert denied.status_code == 403

    # 正常 SSE 诊断
    sse_resp = client.post(
        "/api/diagnose/stream",
        headers=ops_headers,
        json={"order_id": order_id, "dataset": "injected", "judge_mode": "rule", "disabled_sources": []},
    )
    assert sse_resp.status_code == 200
    events = _parse_sse(sse_resp.text)
    event_names = [name for name, _ in events]
    assert "validate" in event_names
    assert "step" in event_names
    assert "verdict" in event_names
    assert "action_plan" in event_names
    assert event_names[-1] == "done"

    verdict = dict(events)["verdict"]
    assert verdict["status"] in ("concluded", "abstained")

    # 财务主管拔源演练（拔除 get_payments），验证不崩溃
    drill_resp = client.post(
        "/api/diagnose/stream",
        headers=lead_headers,
        json={"order_id": order_id, "dataset": "injected", "judge_mode": "rule", "disabled_sources": ["get_payments"]},
    )
    assert drill_resp.status_code == 200
    drill_events = dict(_parse_sse(drill_resp.text))
    assert drill_events["verdict"]["status"] == "abstained"

    # 提交调账审批
    sub = client.post(
        "/api/approvals/submit",
        headers=ops_headers,
        json={"order_id": order_id, "diff_id": diff_id, "reason": "installment_fee", "dataset": "injected"},
    )
    assert sub.status_code == 200
    sub_body = sub.json()
    assert sub_body["noop"] is False
    idem_key = sub_body["idempotency_key"]

    # 财务专员不可审批
    ops_decide = client.post(
        f"/api/approvals/{idem_key}/decide",
        headers=ops_headers,
        json={"approved": True},
    )
    assert ops_decide.status_code == 403

    # 财务主管先演练后置校验失败自动回滚
    rb = client.post(
        f"/api/approvals/{idem_key}/decide",
        headers=lead_headers,
        json={"approved": True, "simulate_mismatch": True},
    )
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
    assert rb.json()["execution_count"] == 0

    # 财务主管正式批准执行
    ok = client.post(
        f"/api/approvals/{idem_key}/decide",
        headers=lead_headers,
        json={"approved": True},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "executed"
    assert ok.json()["execution_count"] == 1

    # 重复提交幂等验证：入账次数恒为 1
    idem = client.post(f"/api/approvals/{idem_key}/verify-idempotency", headers=lead_headers)
    assert idem.status_code == 200
    assert idem.json()["passed"] is True
    assert idem.json()["execution_count"] == 1

    # 导出 JSON 与 Markdown 证据包
    pack_json = client.get(f"/api/orders/{order_id}/evidence-pack?dataset=injected&format=json", headers=ops_headers)
    assert pack_json.status_code == 200
    assert pack_json.json()["order_id"] == order_id
    assert len(pack_json.json()["actions"]) == 1

    pack_md = client.get(f"/api/orders/{order_id}/evidence-pack?dataset=injected&format=md", headers=ops_headers)
    assert pack_md.status_code == 200
    assert f"# 审计证据包 · 订单 `{order_id}`" in pack_md.text


def test_batch_interrupt_and_checkpoint_resume(client: TestClient) -> None:
    headers = _login(client, "finance_ops")

    # 发起 6 笔批量诊断，并在第 2 笔完成后模拟进程中断（第 3 笔停在 running，其余 pending）
    start = client.post(
        "/api/batch/start",
        headers=headers,
        json={"dataset": "injected", "count": 6, "stratum": "single", "interrupt_after": 2},
    )
    assert start.status_code == 200
    b = start.json()
    batch_id = b["batch_id"]
    assert b["status"] == "interrupted"
    assert b["counts"]["completed"] == 2
    assert b["counts"]["running"] == 1
    assert b["counts"]["pending"] == 3

    # 从 Checkpoint 恢复续跑
    resumed = client.post(f"/api/batch/{batch_id}/resume", headers=headers)
    assert resumed.status_code == 200
    rb = resumed.json()
    assert rb["status"] == "completed"
    assert rb["counts"]["completed"] == 6
    assert rb["resume_report"]["skipped_terminal"] == 2
    assert rb["resume_report"]["resumed_from_checkpoint"] == 1
    assert rb["resume_report"]["executed_from_pending"] == 3
    assert rb["resume_report"]["zero_duplicate_verified"] is True
