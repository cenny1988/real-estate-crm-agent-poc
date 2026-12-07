from __future__ import annotations

import json
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from spazicrm.config import Settings
from spazicrm.crm.mcp_server import sign_gateway_context
from spazicrm.crm.models import FinancialEstimate, TenantContext
from spazicrm.crm.repository import CRMRepository


class ToolInvocationResult(BaseModel):
    tool_name: str
    domain: str
    arguments: dict[str, Any]
    output: dict[str, Any]
    duration_ms: float
    ok: bool = True
    gateway_mode: str = "simulated_mcp"


MAX_MCP_SESSIONS = 500


class AgentCoreGatewayClient:
    def __init__(self, settings: Settings, crm_repo: CRMRepository) -> None:
        self.settings = settings
        self.crm_repo = crm_repo
        self._mcp_sessions: OrderedDict[tuple[str, str, str, str, str], str] = OrderedDict()
        self._session_lock = threading.Lock()

    def _remote_gateway_mode(self) -> str | None:
        url = self.settings.agentcore_gateway_url.strip()
        if not url:
            return None
        parsed = urlparse(url)
        if parsed.username or parsed.password:
            return None
        hostname = (parsed.hostname or "").lower()
        if self.settings.app_mode == "aws":
            if parsed.scheme != "https" or not hostname:
                return None
            allowed_hosts = self.settings.gateway_allowed_host_list
            if allowed_hosts:
                if hostname not in allowed_hosts:
                    return None
            elif not hostname.endswith(".amazonaws.com"):
                return None
            return "aws_agentcore_gateway_mcp"
        if parsed.scheme == "http" and hostname in {"127.0.0.1", "localhost"}:
            return "local_http_mcp_gateway"
        return None

    def list_tools_manifest(self) -> list[dict[str, str]]:
        return [
            {"name": "search_properties", "domain": "crm", "access": "read"},
            {"name": "get_property_details", "domain": "crm", "access": "read"},
            {"name": "search_leads", "domain": "crm", "access": "read"},
            {"name": "get_lead_profile", "domain": "crm", "access": "read"},
            {"name": "schedule_visit", "domain": "crm", "access": "write"},
            {"name": "update_lead_or_deal", "domain": "crm", "access": "write"},
            {"name": "calculate_financial_estimate", "domain": "crm", "access": "read"},
            {"name": "compare_properties", "domain": "crm", "access": "read"},
            {"name": "match_leads_for_property", "domain": "crm", "access": "read"},
            {"name": "request_deal_approval", "domain": "crm", "access": "write"},
        ]

    def invoke_crm_tool(
        self,
        ctx: TenantContext,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolInvocationResult:
        sanitized_args = {
            k: v
            for k, v in arguments.items()
            if k not in {"tenant_id", "project_id", "actor_id", "role"}
        }
        start = time.perf_counter()

        if self.settings.app_mode == "aws":
            remote_mode = self._remote_gateway_mode()
            if remote_mode is None:
                elapsed = round((time.perf_counter() - start) * 1000, 2)
                return ToolInvocationResult(
                    tool_name=tool_name,
                    domain="crm",
                    arguments=sanitized_args,
                    output={"ok": False, "error": "AGENTCORE_GATEWAY_URL non valida o host non autorizzato in modalità aws."},
                    duration_ms=elapsed,
                    ok=False,
                    gateway_mode="aws_agentcore_gateway_mcp",
                )
        else:
            remote_mode = self._remote_gateway_mode()
        if remote_mode is not None:
            try:
                output = self._invoke_remote_mcp_gateway(ctx, tool_name, sanitized_args)
                elapsed = round((time.perf_counter() - start) * 1000, 2)
                return ToolInvocationResult(
                    tool_name=tool_name,
                    domain="crm",
                    arguments=sanitized_args,
                    output=output,
                    duration_ms=elapsed,
                    ok=bool(output.get("ok", True)),
                    gateway_mode=remote_mode,
                )
            except Exception:
                elapsed = round((time.perf_counter() - start) * 1000, 2)
                return ToolInvocationResult(
                    tool_name=tool_name,
                    domain="crm",
                    arguments=sanitized_args,
                    output={"ok": False, "error": "Errore di comunicazione con AgentCore Gateway MCP."},
                    duration_ms=elapsed,
                    ok=False,
                    gateway_mode=remote_mode,
                )

        output = self._dispatch_local_crm_tool(ctx, tool_name, sanitized_args)
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ToolInvocationResult(
            tool_name=tool_name,
            domain="crm",
            arguments=sanitized_args,
            output=output,
            duration_ms=elapsed,
            ok=bool(output.get("ok", True)),
            gateway_mode="simulated_mcp",
        )

    @staticmethod
    def _parse_mcp_http_payload(response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            data_lines = [
                line.strip()[5:].strip()
                for line in response.text.splitlines()
                if line.strip().startswith("data:") and line.strip()[5:].strip() not in {"", "[DONE]"}
            ]
            if not data_lines:
                raise ValueError("Stream SSE MCP vuoto.")
            return json.loads(data_lines[-1])
        return response.json()

    def _build_signed_headers(
        self,
        ctx: TenantContext,
        session_id: str | None = None,
    ) -> dict[str, str]:
        ts = int(time.time())
        sig = sign_gateway_context(ctx, self.settings.gateway_signing_secret, timestamp=ts)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "X-Tenant-Id": ctx.tenant_id,
            "X-Project-Id": ctx.project_id,
            "X-Actor-Id": ctx.actor_id,
            "X-Actor-Role": ctx.role,
            "X-AgentCore-Timestamp": str(ts),
            "X-AgentCore-Context-Sig": sig,
            "X-AgentCore-Workload": self.settings.agentcore_identity_workload_name,
        }
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        return headers

    def _ensure_mcp_session(self, ctx: TenantContext) -> str | None:
        url = self.settings.agentcore_gateway_url.strip()
        cache_key = (url, ctx.tenant_id, ctx.project_id, ctx.actor_id, ctx.role)
        with self._session_lock:
            existing = self._mcp_sessions.get(cache_key)
        if existing:
            return existing

        init_payload = {
            "jsonrpc": "2.0",
            "id": f"init-{uuid.uuid4().hex[:8]}",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "spazicrm-agent-gateway-client", "version": "2.0.0"},
            },
        }
        init_resp = httpx.post(
            url,
            json=init_payload,
            headers=self._build_signed_headers(ctx),
            timeout=15.0,
            follow_redirects=False,
        )
        init_resp.raise_for_status()
        session_id = init_resp.headers.get("mcp-session-id")
        if session_id and len(session_id) <= 128:
            notif_resp = httpx.post(
                url,
                json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                headers=self._build_signed_headers(ctx, session_id=session_id),
                timeout=15.0,
                follow_redirects=False,
            )
            notif_resp.raise_for_status()
            with self._session_lock:
                if len(self._mcp_sessions) >= MAX_MCP_SESSIONS:
                    self._mcp_sessions.popitem(last=False)
                self._mcp_sessions[cache_key] = session_id
            return session_id
        return None

    def _invoke_remote_mcp_gateway(
        self,
        ctx: TenantContext,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        allow_retry: bool = True,
    ) -> dict[str, Any]:
        url = self.settings.agentcore_gateway_url.strip()
        session_id = self._ensure_mcp_session(ctx)
        payload = {
            "jsonrpc": "2.0",
            "id": f"call-{tool_name}-{uuid.uuid4().hex[:8]}",
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
            },
        }
        response = httpx.post(
            url,
            json=payload,
            headers=self._build_signed_headers(ctx, session_id=session_id),
            timeout=15.0,
            follow_redirects=False,
        )
        if response.status_code == 404 and session_id and allow_retry:
            cache_key = (url, ctx.tenant_id, ctx.project_id, ctx.actor_id, ctx.role)
            with self._session_lock:
                self._mcp_sessions.pop(cache_key, None)
            return self._invoke_remote_mcp_gateway(ctx, tool_name, arguments, allow_retry=False)

        response.raise_for_status()
        data = self._parse_mcp_http_payload(response)
        if "error" in data and data["error"]:
            return {"ok": False, "error": str(data["error"].get("message", "Errore MCP JSON-RPC."))}
        result = data.get("result", data)
        if isinstance(result, dict) and isinstance(result.get("content"), list) and result["content"]:
            first = result["content"][0]
            if isinstance(first, dict) and "text" in first:
                try:
                    return json.loads(first["text"])
                except Exception:
                    return {"ok": not bool(result.get("isError")), "text": first["text"]}
        return result if isinstance(result, dict) else {"ok": True, "data": result}

    def _dispatch_local_crm_tool(
        self,
        ctx: TenantContext,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        if tool_name == "search_properties":
            items = self.crm_repo.search_properties(ctx, **args)
            return {
                "ok": True,
                "count": len(items),
                "tenant_id": ctx.tenant_id,
                "project_id": ctx.project_id,
                "properties": [item.model_dump() for item in items],
            }
        if tool_name == "get_property_details":
            bundle = self.crm_repo.get_property_details(ctx, args["property_id"])
            if not bundle:
                return {
                    "ok": False,
                    "found": False,
                    "error": f"Immobile '{args['property_id']}' non trovato nel progetto autorizzato ({ctx.project_id}).",
                }
            return {"ok": True, "found": True, **bundle.model_dump()}
        if tool_name == "search_leads":
            items = self.crm_repo.search_leads(ctx, **args)
            return {
                "ok": True,
                "count": len(items),
                "leads": [item.model_dump() for item in items],
            }
        if tool_name == "get_lead_profile":
            profile = self.crm_repo.get_lead_profile(ctx, args["lead_identifier"])
            if not profile:
                return {
                    "ok": False,
                    "found": False,
                    "error": f"Lead '{args['lead_identifier']}' non trovato nel progetto autorizzato ({ctx.project_id}).",
                }
            return {"ok": True, "found": True, **profile}
        if tool_name == "schedule_visit":
            return self.crm_repo.schedule_visit(ctx, **args)
        if tool_name == "update_lead_or_deal":
            return self.crm_repo.update_lead_or_deal(ctx, **args)
        if tool_name == "calculate_financial_estimate":
            result = self.crm_repo.calculate_financial_estimate(ctx, **args)
            if isinstance(result, FinancialEstimate):
                return {"ok": True, **result.model_dump()}
            return result
        if tool_name == "compare_properties":
            return self.crm_repo.compare_properties(ctx, **args)
        if tool_name == "match_leads_for_property":
            return self.crm_repo.match_leads_for_property(ctx, **args)
        if tool_name == "request_deal_approval":
            return self.crm_repo.request_deal_approval(ctx, **args)
        return {"ok": False, "error": f"Tool sconosciuto: {tool_name}"}
