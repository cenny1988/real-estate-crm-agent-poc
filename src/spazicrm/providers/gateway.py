from __future__ import annotations

import json
import time
from typing import Any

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


class AgentCoreGatewayClient:
    def __init__(self, settings: Settings, crm_repo: CRMRepository) -> None:
        self.settings = settings
        self.crm_repo = crm_repo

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

        if self.settings.app_mode == "aws" and self.settings.agentcore_gateway_url.startswith("https://"):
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
                    gateway_mode="aws_agentcore_gateway_mcp",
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
                    gateway_mode="aws_agentcore_gateway_mcp",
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

    def _invoke_remote_mcp_gateway(
        self,
        ctx: TenantContext,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": f"call-{tool_name}",
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
            },
        }
        sig = sign_gateway_context(ctx, self.settings.gateway_signing_secret)
        headers = {
            "Content-Type": "application/json",
            "X-Tenant-Id": ctx.tenant_id,
            "X-Project-Id": ctx.project_id,
            "X-Actor-Id": ctx.actor_id,
            "X-Actor-Role": ctx.role,
            "X-AgentCore-Context-Sig": sig,
            "X-AgentCore-Workload": self.settings.agentcore_identity_workload_name,
        }
        response = httpx.post(
            self.settings.agentcore_gateway_url,
            json=payload,
            headers=headers,
            timeout=15.0,
        )
        response.raise_for_status()
        data = response.json()
        result = data.get("result", data)
        if isinstance(result, dict) and isinstance(result.get("content"), list) and result["content"]:
            first = result["content"][0]
            if isinstance(first, dict) and "text" in first:
                return json.loads(first["text"])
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
