from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import yaml

from spazicrm.agent.graph import SpaziCRMAgentService
from spazicrm.api.app import create_app
from spazicrm.config import Settings
from spazicrm.crm.database import init_and_seed_db
from spazicrm.crm.mcp_server import create_mcp_http_app, sign_gateway_context
from spazicrm.crm.models import TenantContext
from spazicrm.crm.repository import CRMRepository
from spazicrm.providers.gateway import AgentCoreGatewayClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEV_ONLY_PATHS = {
    "/api/v1/billing/simulate-usage",
    "/api/v1/evals/run",
    "/api/v1/evals/compare",
}


class _CfnLoader(yaml.SafeLoader):
    pass


for _tag in ("!Sub", "!Ref", "!GetAtt"):
    _CfnLoader.add_constructor(_tag, lambda loader, node: loader.construct_scalar(node))
for _seq_tag in ("!Join", "!Not", "!Equals", "!If"):
    _CfnLoader.add_constructor(_seq_tag, lambda loader, node: loader.construct_sequence(node))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_mcp_server(settings: Settings) -> tuple[uvicorn.Server, threading.Thread, str]:
    init_and_seed_db(settings.resolve_path(settings.crm_db_path))
    port = _free_port()
    asgi_app = create_mcp_http_app(settings, host="127.0.0.1")
    config = uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "MCP HTTP server failed to start in time"
    return server, thread, f"http://127.0.0.1:{port}/mcp"


def test_when_validating_north_south_openapi_and_cloudformation_covers_all_prod_routes(
    isolated_settings: Settings,
) -> None:
    openapi_path = PROJECT_ROOT / "infra" / "openapi" / "spazicrm-api.yaml"
    spec: dict[str, Any] = yaml.safe_load(openapi_path.read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.0.3"

    agui_post = spec["paths"]["/api/v1/ag-ui"]["post"]
    assert agui_post["x-amazon-apigateway-integration"]["responseTransferMode"] == "STREAM"
    assert spec["paths"]["/api/v1/chat"]["post"]["x-amazon-apigateway-integration"]["responseTransferMode"] == "BUFFERED"

    app = create_app(isolated_settings)
    app_routes = {
        (route.path, method.lower())
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/v1/")
        for method in getattr(route, "methods", set())
        if method in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    }
    expected_prod_routes = {
        (path, method) for path, method in app_routes if path not in DEV_ONLY_PATHS
    }
    documented_routes = {
        (path, method.lower())
        for path, ops in spec["paths"].items()
        for method in ops
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    }
    assert documented_routes == expected_prod_routes
    for dev_path in DEV_ONLY_PATHS:
        assert dev_path not in spec["paths"]

    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            assert op.get("operationId")
            assert op.get("summary")
            assert op.get("x-amazon-apigateway-integration")
            if path != "/api/v1/health":
                assert op.get("security") or spec.get("security")

    cfn_path = PROJECT_ROOT / "infra" / "cloudformation" / "apigw-north-south-stack.yaml"
    cfn: dict[str, Any] = yaml.load(cfn_path.read_text(encoding="utf-8"), Loader=_CfnLoader)
    resources = cfn["Resources"]
    assert resources["SpaziCRMRestApi"]["Type"] == "AWS::ApiGateway::RestApi"
    assert resources["SpaziCRMRestApi"]["Properties"]["EndpointConfiguration"]["Types"] == ["REGIONAL"]
    assert resources["CognitoJwtAuthorizer"]["Type"] == "AWS::ApiGateway::Authorizer"
    assert resources["ApiStage"]["Type"] == "AWS::ApiGateway::Stage"
    assert resources["TenantStandardUsagePlan"]["Type"] == "AWS::ApiGateway::UsagePlan"

    targets_path = PROJECT_ROOT / "infra" / "agentcore" / "gateway-targets.yaml"
    targets_doc: dict[str, Any] = yaml.safe_load(targets_path.read_text(encoding="utf-8"))
    manifest_names = {
        t["name"] for t in AgentCoreGatewayClient(isolated_settings, CRMRepository(isolated_settings.crm_db_path)).list_tools_manifest()
    }
    yaml_names = {t["name"] for t in targets_doc["targets"]}
    assert yaml_names == manifest_names


def test_when_calling_mcp_http_server_enforces_hmac_auth_and_runs_e2e_over_http(
    isolated_settings: Settings,
) -> None:
    server, thread, mcp_url = _start_mcp_server(isolated_settings)
    try:
        unsigned = httpx.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": "1", "method": "tools/list", "params": {}},
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            timeout=5.0,
        )
        assert unsigned.status_code == 403
        assert unsigned.headers["content-type"].startswith("application/problem+json")

        tampered = httpx.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": "2", "method": "tools/list", "params": {}},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "X-Tenant-Id": "agenzia-milano",
                "X-Project-Id": "proj-milano-uffici",
                "X-Actor-Id": "consultant-luca",
                "X-Actor-Role": "consultant",
                "X-AgentCore-Context-Sig": "forged-signature",
            },
            timeout=5.0,
        )
        assert tampered.status_code == 403

        bad_scope_ctx = TenantContext(
            tenant_id="agenzia-roma",
            project_id="proj-milano-uffici",
            actor_id="attacker",
            role="manager",
        )
        bad_scope_ts = int(time.time())
        bad_scope_sig = sign_gateway_context(
            bad_scope_ctx,
            isolated_settings.gateway_signing_secret,
            timestamp=bad_scope_ts,
        )
        mismatched = httpx.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": "3", "method": "tools/list", "params": {}},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "X-Tenant-Id": bad_scope_ctx.tenant_id,
                "X-Project-Id": bad_scope_ctx.project_id,
                "X-Actor-Id": bad_scope_ctx.actor_id,
                "X-Actor-Role": bad_scope_ctx.role,
                "X-AgentCore-Timestamp": str(bad_scope_ts),
                "X-AgentCore-Context-Sig": bad_scope_sig,
            },
            timeout=5.0,
        )
        assert mismatched.status_code == 403
        assert mismatched.headers["x-content-type-options"] == "nosniff"

        valid_ctx = TenantContext(
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            role="consultant",
        )
        expired_ts = int(time.time()) - 180
        expired_sig = sign_gateway_context(
            valid_ctx,
            isolated_settings.gateway_signing_secret,
            timestamp=expired_ts,
        )
        expired_resp = httpx.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": "4", "method": "tools/list", "params": {}},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "X-Tenant-Id": valid_ctx.tenant_id,
                "X-Project-Id": valid_ctx.project_id,
                "X-Actor-Id": valid_ctx.actor_id,
                "X-Actor-Role": valid_ctx.role,
                "X-AgentCore-Timestamp": str(expired_ts),
                "X-AgentCore-Context-Sig": expired_sig,
            },
            timeout=5.0,
        )
        assert expired_resp.status_code == 403

        http_settings = isolated_settings.model_copy(update={"agentcore_gateway_url": mcp_url})
        ctx = TenantContext(
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            role="consultant",
        )
        client = AgentCoreGatewayClient(http_settings, CRMRepository(http_settings.crm_db_path))

        search_res = client.invoke_crm_tool(
            ctx,
            "search_properties",
            {"city": "Milano", "tenant_id": "agenzia-roma", "project_id": "proj-roma-immobili"},
        )
        assert search_res.ok is True
        assert search_res.gateway_mode == "local_http_mcp_gateway"
        assert search_res.output["tenant_id"] == "agenzia-milano"
        assert search_res.output["project_id"] == "proj-milano-uffici"
        ids = {p["id"] for p in search_res.output["properties"]}
        assert "OFF-104" in ids
        assert "LUX-901" not in ids
        assert "OFF-115" not in ids

        denied_lux = client.invoke_crm_tool(ctx, "get_property_details", {"property_id": "LUX-901"})
        assert denied_lux.output["found"] is False

        roma_ctx = TenantContext(
            tenant_id="agenzia-roma",
            project_id="proj-roma-immobili",
            actor_id="consultant-marco",
            role="consultant",
        )
        roma_res = client.invoke_crm_tool(roma_ctx, "search_properties", {})
        assert roma_res.ok is True
        assert roma_res.output["tenant_id"] == "agenzia-roma"
        roma_ids = {p["id"] for p in roma_res.output["properties"]}
        assert "OFF-115" in roma_ids
        assert "OFF-104" not in roma_ids

        readonly_ctx = TenantContext(
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="client-ro",
            role="client_readonly",
        )
        ro_leads = client.invoke_crm_tool(readonly_ctx, "search_leads", {})
        assert ro_leads.ok is False

        service = SpaziCRMAgentService(http_settings)
        agent_resp = service.invoke("Dammi i dettagli dell'immobile OFF-104.", ctx=ctx, session_id="s-http-mcp")
        assert "OFF-104" in agent_resp.answer
        assert any(tc.get("gateway_mode") == "local_http_mcp_gateway" for tc in agent_resp.tool_calls)
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_when_app_mode_is_aws_rejects_non_https_and_untrusted_hosts_fail_closed(
    isolated_settings: Settings,
) -> None:
    aws_settings = Settings(
        app_mode="aws",
        crm_db_path=isolated_settings.crm_db_path,
        memory_db_path=isolated_settings.memory_db_path,
        traces_log_path=isolated_settings.traces_log_path,
        eval_report_path=isolated_settings.eval_report_path,
        auth_jwt_secret="prod-jwt-secret-key-at-least-32-bytes-001",
        gateway_signing_secret="prod-gateway-hmac-secret-at-least-32-bytes",
        ledger_hmac_secret="prod-ledger-hmac-secret-at-least-32-bytes",
        bedrock_guardrail_version="1",
        agentcore_gateway_url="http://127.0.0.1:8002/mcp",
    )
    client = AgentCoreGatewayClient(aws_settings, CRMRepository(aws_settings.crm_db_path))
    assert client._remote_gateway_mode() is None
    ctx = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici")
    res = client.invoke_crm_tool(ctx, "search_properties", {})
    assert res.ok is False
    assert res.gateway_mode == "aws_agentcore_gateway_mcp"

    ssrf_settings = aws_settings.model_copy(
        update={"agentcore_gateway_url": "https://evil.example.com/mcp"}
    )
    ssrf_client = AgentCoreGatewayClient(ssrf_settings, CRMRepository(ssrf_settings.crm_db_path))
    assert ssrf_client._remote_gateway_mode() is None


def test_when_publishing_openapi_to_catalog_strips_apigw_extensions_and_enforces_url_and_token() -> None:
    from spazicrm.api.catalog_publisher import (
        build_catalog_payload,
        publish_openapi_to_catalog,
    )

    openapi_path = PROJECT_ROOT / "infra" / "openapi" / "spazicrm-api.yaml"
    payload = build_catalog_payload(openapi_path, domain="ai-agent")
    assert payload["domain"] == "ai-agent"
    assert "x-amazon-apigateway" not in payload["public_openapi_yaml"]
    assert "x-amazon-apigateway-integration" in payload["raw_openapi_yaml"]

    for bad_url in (
        "http://evil.example.com:8003",
        "https://user:pass@catalog.example.com",
        "https://user@catalog.example.com",
        "https://catalog.example.com?foo=bar",
        "https://catalog.example.com#frag",
        "https://",
    ):
        with pytest.raises(ValueError):
            publish_openapi_to_catalog(
                openapi_path,
                catalog_url=bad_url,
                publish_token="tok-123",
            )
    with pytest.raises(ValueError):
        publish_openapi_to_catalog(
            openapi_path,
            catalog_url="http://127.0.0.1:8003",
            publish_token="",
        )

    redirect_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(302, headers={"Location": "https://evil.example/steal"})
        )
    )
    with pytest.raises(RuntimeError, match="302"):
        publish_openapi_to_catalog(
            openapi_path,
            catalog_url="http://127.0.0.1:8003",
            publish_token="secret-publish-token-value",
            http_client=redirect_client,
        )

    def failing_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    err_client = httpx.Client(transport=httpx.MockTransport(failing_transport))
    with pytest.raises(RuntimeError) as net_exc:
        publish_openapi_to_catalog(
            openapi_path,
            catalog_url="http://127.0.0.1:8003",
            publish_token="secret-publish-token-value",
            http_client=err_client,
        )
    assert "secret-publish-token-value" not in str(net_exc.value)

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = request.read().decode("utf-8")
        return httpx.Response(
            200,
            json={
                "ok": True,
                "domain": {"domain": "ai-agent", "operations_count": 14},
                "written_files": ["openapi.yaml", "raw/openapi.yaml"],
                "governance": {
                    "missing_summary": 0,
                    "missing_operation_id": 0,
                    "undocumented_in_public_spec": 0,
                    "missing_integration": 0,
                },
            },
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    result = publish_openapi_to_catalog(
        openapi_path,
        catalog_url="http://127.0.0.1:8003",
        domain="ai-agent",
        publish_token="secret-publish-token",
        http_client=mock_client,
    )
    assert result["ok"] is True
    assert result["domain"]["operations_count"] == 14
    assert captured["url"] == "http://127.0.0.1:8003/v1/publish"
    assert captured["auth"] == "Bearer secret-publish-token"
