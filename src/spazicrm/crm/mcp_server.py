from __future__ import annotations

import hashlib
import hmac
import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from mcp.server.mcpserver import MCPServer

from spazicrm.config import get_settings
from spazicrm.crm.models import FinancialEstimate, TenantContext
from spazicrm.crm.repository import CRMRepository, TenantAuthorizationError

mcp = MCPServer("spazicrm-gateway-mcp")
_verified_context: ContextVar[TenantContext | None] = ContextVar("spazicrm_verified_context", default=None)


def sign_gateway_context(ctx: TenantContext, secret: str) -> str:
    payload = f"{ctx.tenant_id}|{ctx.project_id}|{ctx.actor_id}|{ctx.role}"
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_gateway_headers(headers: dict[str, str], secret: str) -> TenantContext:
    norm = {k.lower(): v for k, v in headers.items()}
    sig = norm.get("x-agentcore-context-sig", "")
    ctx = TenantContext(
        tenant_id=norm.get("x-tenant-id", ""),
        project_id=norm.get("x-project-id", ""),
        actor_id=norm.get("x-actor-id", ""),
        role=norm.get("x-actor-role", "client_readonly"),
    )
    expected = sign_gateway_context(ctx, secret)
    if not sig or not hmac.compare_digest(sig, expected):
        raise TenantAuthorizationError("Firma contesto AgentCore Gateway non valida o assente.")
    return ctx


def verify_and_bind_gateway_headers(headers: dict[str, str], secret: str) -> TenantContext:
    ctx = verify_gateway_headers(headers, secret)
    _verified_context.set(ctx)
    return ctx


@contextmanager
def bound_gateway_context(headers: dict[str, str], secret: str) -> Iterator[TenantContext]:
    ctx = verify_gateway_headers(headers, secret)
    token = _verified_context.set(ctx)
    try:
        yield ctx
    finally:
        _verified_context.reset(token)


def _require_verified_context() -> TenantContext:
    ctx = _verified_context.get()
    if ctx is None:
        raise TenantAuthorizationError(
            "Contesto identità AgentCore non verificato sul trasporto MCP (deny-by-default)."
        )
    return ctx


def _repo() -> CRMRepository:
    settings = get_settings()
    return CRMRepository(settings.resolve_path(settings.crm_db_path))


@mcp.tool()
def search_properties(
    property_type: str | None = None,
    contract_type: str | None = None,
    city: str | None = None,
    zone: str | None = None,
    min_sqm: int | None = None,
    max_sqm: int | None = None,
    max_price_eur: float | None = None,
    min_price_eur: float | None = None,
    required_features: list[str] | None = None,
    near_metro: bool | None = None,
    status: str = "disponibile",
    created_after: str | None = None,
) -> str:
    ctx = _require_verified_context()
    items = _repo().search_properties(
        ctx,
        property_type=property_type,
        contract_type=contract_type,
        city=city,
        zone=zone,
        min_sqm=min_sqm,
        max_sqm=max_sqm,
        max_price_eur=max_price_eur,
        min_price_eur=min_price_eur,
        required_features=required_features,
        near_metro=near_metro,
        status=status,
        created_after=created_after,
    )
    return json.dumps(
        {
            "ok": True,
            "count": len(items),
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "properties": [item.model_dump() for item in items],
        },
        ensure_ascii=False,
    )


@mcp.tool()
def get_property_details(property_id: str) -> str:
    ctx = _require_verified_context()
    bundle = _repo().get_property_details(ctx, property_id)
    if not bundle:
        return json.dumps(
            {
                "ok": False,
                "found": False,
                "error": f"Immobile '{property_id}' non trovato nel progetto autorizzato ({ctx.project_id}).",
            },
            ensure_ascii=False,
        )
    return json.dumps({"ok": True, "found": True, **bundle.model_dump()}, ensure_ascii=False)


@mcp.tool()
def search_leads(
    query: str | None = None,
    status: str | None = None,
    city: str | None = None,
) -> str:
    ctx = _require_verified_context()
    items = _repo().search_leads(ctx, query=query, status=status, city=city)
    return json.dumps(
        {"ok": True, "count": len(items), "leads": [item.model_dump() for item in items]},
        ensure_ascii=False,
    )


@mcp.tool()
def get_lead_profile(lead_identifier: str) -> str:
    ctx = _require_verified_context()
    profile = _repo().get_lead_profile(ctx, lead_identifier)
    if not profile:
        return json.dumps(
            {
                "ok": False,
                "found": False,
                "error": f"Lead '{lead_identifier}' non trovato nel progetto autorizzato ({ctx.project_id}).",
            },
            ensure_ascii=False,
        )
    return json.dumps({"ok": True, "found": True, **profile}, ensure_ascii=False)


@mcp.tool()
def schedule_visit(
    property_id: str,
    lead_identifier: str,
    scheduled_at: str,
    consultant_name: str = "Luca Esposito",
    notes: str = "",
) -> str:
    ctx = _require_verified_context()
    result = _repo().schedule_visit(
        ctx,
        property_id=property_id,
        lead_identifier=lead_identifier,
        scheduled_at=scheduled_at,
        consultant_name=consultant_name,
        notes=notes,
    )
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def update_lead_or_deal(
    lead_identifier: str,
    new_status: str | None = None,
    append_note: str | None = None,
    create_deal_property_id: str | None = None,
    offer_amount_eur: float | None = None,
    requested_discount_pct: float = 0.0,
) -> str:
    ctx = _require_verified_context()
    result = _repo().update_lead_or_deal(
        ctx,
        lead_identifier=lead_identifier,
        new_status=new_status,
        append_note=append_note,
        create_deal_property_id=create_deal_property_id,
        offer_amount_eur=offer_amount_eur,
        requested_discount_pct=requested_discount_pct,
    )
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def calculate_financial_estimate(
    property_id: str,
    discount_pct: float = 0.0,
    expected_monthly_rent_eur: float | None = None,
) -> str:
    ctx = _require_verified_context()
    result: FinancialEstimate | dict[str, Any] = _repo().calculate_financial_estimate(
        ctx,
        property_id=property_id,
        discount_pct=discount_pct,
        expected_monthly_rent_eur=expected_monthly_rent_eur,
    )
    payload = {"ok": True, **result.model_dump()} if isinstance(result, FinancialEstimate) else result
    return json.dumps(payload, ensure_ascii=False)


@mcp.tool()
def compare_properties(
    property_ids: list[str],
    lead_identifier: str | None = None,
) -> str:
    ctx = _require_verified_context()
    result = _repo().compare_properties(
        ctx,
        property_ids=property_ids,
        lead_identifier=lead_identifier,
    )
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def match_leads_for_property(property_id: str) -> str:
    ctx = _require_verified_context()
    result = _repo().match_leads_for_property(ctx, property_id=property_id)
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def request_deal_approval(
    property_id: str,
    lead_identifier: str,
    discount_pct: float,
    notes: str = "",
) -> str:
    ctx = _require_verified_context()
    result = _repo().request_deal_approval(
        ctx,
        property_id=property_id,
        lead_identifier=lead_identifier,
        discount_pct=discount_pct,
        notes=notes,
    )
    return json.dumps(result, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
