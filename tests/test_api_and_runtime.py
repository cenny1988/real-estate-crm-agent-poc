from __future__ import annotations

from fastapi.testclient import TestClient

from spazicrm.agentcore import runtime_app
from spazicrm.api.app import create_app
from spazicrm.config import Settings


def test_when_calling_chat_endpoint_returns_transparency_fields_for_react(
    isolated_settings: Settings,
) -> None:
    client = TestClient(create_app(isolated_settings))
    headers = {
        "X-Tenant-Id": "agenzia-milano",
        "X-Project-Id": "proj-milano-uffici",
        "X-Actor-Id": "consultant-luca",
        "X-Actor-Role": "consultant",
    }

    resp = client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "prompt": "Per l'ufficio OFF-104 possiamo applicare uno sconto del 10% sul canone del primo anno e che deposito cauzionale prevede il contratto commerciale standard?",
            "session_id": "api-sess-1",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["tenant_context"]["tenant_id"] == "agenzia-milano"
    assert len(body["tool_calls"]) >= 2
    assert len(body["citations"]) >= 1
    assert body["usage_billing"]["integrity_hash"]
    assert body["margin_guard"]["status"] == "OK"


def test_when_calling_chat_with_same_idempotency_key_does_not_double_bill_and_rejects_mismatch(
    isolated_settings: Settings,
) -> None:
    client = TestClient(create_app(isolated_settings))
    headers = {
        "X-Tenant-Id": "agenzia-milano",
        "X-Project-Id": "proj-milano-uffici",
        "X-Actor-Id": "manager-anna",
        "X-Actor-Role": "manager",
        "Idempotency-Key": "idem-visit-001",
    }
    payload = {
        "prompt": "Prenota una visita per TechNova sull'ufficio OFF-104 il 2026-12-11 16:00",
        "session_id": "api-sess-idem",
    }

    r1 = client.post("/api/v1/chat", headers=headers, json=payload)
    r2 = client.post("/api/v1/chat", headers=headers, json=payload)
    r_conflict = client.post(
        "/api/v1/chat",
        headers=headers,
        json={"prompt": "Mostrami i dettagli dell'ufficio OFF-104", "session_id": "api-sess-idem"},
    )
    summary = client.get("/api/v1/billing/summary", headers=headers)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["trace_id"] == r2.json()["trace_id"]
    assert r_conflict.status_code == 409
    assert r_conflict.headers["content-type"].startswith("application/problem+json")
    assert summary.status_code == 200
    assert summary.json()["total_requests"] == 1


def test_when_calling_api_with_mismatched_tenant_project_returns_rfc9457_403(
    isolated_settings: Settings,
) -> None:
    client = TestClient(create_app(isolated_settings))
    resp = client.get(
        "/api/v1/crm/properties",
        headers={
            "X-Tenant-Id": "agenzia-milano",
            "X-Project-Id": "proj-roma-immobili",
        },
    )

    assert resp.status_code == 403
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["status"] == 403
    assert "tenant-authorization-denied" in body["type"]


def test_when_invoking_agentcore_runtime_entrypoint_returns_grounded_response(
    isolated_settings: Settings,
    monkeypatch,
) -> None:
    from spazicrm.agent.graph import SpaziCRMAgentService

    monkeypatch.setattr(runtime_app, "_service", SpaziCRMAgentService(isolated_settings))
    result = runtime_app.invoke(
        {
            "prompt": "Mostrami i dettagli dell'ufficio OFF-104",
            "tenant_id": "agenzia-milano",
            "project_id": "proj-milano-uffici",
            "actor_id": "consultant-luca",
            "session_id": "runtime-test",
        }
    )

    assert "OFF-104" in result["answer"]
    assert result["usage_billing"]["ai_credits"] >= 1


def test_when_calling_billing_statement_csv_and_evals_endpoints_enforces_rbac_and_contracts(
    isolated_settings: Settings,
) -> None:
    client = TestClient(create_app(isolated_settings))
    consultant_headers = {
        "X-Tenant-Id": "agenzia-milano",
        "X-Project-Id": "proj-milano-uffici",
        "X-Actor-Id": "consultant-luca",
        "X-Actor-Role": "consultant",
    }
    manager_headers = {
        "X-Tenant-Id": "agenzia-milano",
        "X-Project-Id": "proj-milano-uffici",
        "X-Actor-Id": "manager-anna",
        "X-Actor-Role": "manager",
    }

    assert client.get("/api/v1/billing/summary", headers=consultant_headers).status_code == 403
    assert client.post("/api/v1/evals/run", headers=consultant_headers, json={"topology": "single"}).status_code == 403
    assert client.get("/api/v1/evals/latest", headers=manager_headers).status_code == 404

    client.post(
        "/api/v1/chat",
        headers=consultant_headers,
        json={"prompt": "Mostrami i dettagli dell'ufficio OFF-104", "session_id": "s-csv"},
    )
    csv_resp = client.get("/api/v1/billing/statement?format=csv", headers=manager_headers)
    assert csv_resp.status_code == 200
    assert "integrity_hash" in csv_resp.text

    eval_resp = client.post("/api/v1/evals/run", headers=manager_headers, json={"topology": "single"})
    assert eval_resp.status_code == 200
    assert eval_resp.json()["all_gates_passed"] is True
