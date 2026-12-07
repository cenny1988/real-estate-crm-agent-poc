from __future__ import annotations

import hashlib
import hmac
import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

from mcp.server.mcpserver import MCPServer

from spazicrm.config import Settings, get_settings
from spazicrm.crm.models import FinancialEstimate, TenantContext
from spazicrm.crm.repository import CRMRepository, TenantAuthorizationError

mcp = MCPServer("spazicrm-gateway-mcp")
_verified_context: ContextVar[TenantContext | None] = ContextVar("spazicrm_verified_context", default=None)
_active_db_path: ContextVar[Path | None] = ContextVar("spazicrm_mcp_db_path", default=None)


SIGNATURE_MAX_SKEW_SECONDS = 60
SECURITY_HEADERS = frozenset(
    {
        "x-tenant-id",
        "x-project-id",
        "x-actor-id",
        "x-actor-role",
        "x-agentcore-context-sig",
        "x-agentcore-timestamp",
    }
)


def sign_gateway_context(
    ctx: TenantContext,
    secret: str,
    *,
    timestamp: int | None = None,
) -> str:
    payload = f"{ctx.tenant_id}|{ctx.project_id}|{ctx.actor_id}|{ctx.role}"
    if timestamp is not None:
        payload = f"{payload}|{timestamp}"
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_gateway_headers(
    headers: dict[str, str],
    secret: str,
    *,
    require_timestamp: bool = False,
) -> TenantContext:
    norm = {k.lower(): v for k, v in headers.items()}
    sig = norm.get("x-agentcore-context-sig", "")
    ts_raw = norm.get("x-agentcore-timestamp", "").strip()
    ts_val: int | None = None
    if require_timestamp or ts_raw:
        try:
            ts_val = int(ts_raw)
        except ValueError as exc:
            raise TenantAuthorizationError("Timestamp contesto AgentCore Gateway mancante o non valido.") from exc
        if abs(int(time.time()) - ts_val) > SIGNATURE_MAX_SKEW_SECONDS:
            raise TenantAuthorizationError("Firma contesto AgentCore Gateway scaduta (anti-replay).")
    ctx = TenantContext(
        tenant_id=norm.get("x-tenant-id", ""),
        project_id=norm.get("x-project-id", ""),
        actor_id=norm.get("x-actor-id", ""),
        role=norm.get("x-actor-role", "client_readonly"),
    )
    expected = sign_gateway_context(ctx, secret, timestamp=ts_val)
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
    override_path = _active_db_path.get()
    if override_path is not None:
        return CRMRepository(override_path)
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


class GatewayAuthASGIMiddleware:
    def __init__(self, app: Any, *, secret: str, db_path: Path) -> None:
        self.app = app
        self.secret = secret
        self.db_path = db_path
        self.repo = CRMRepository(db_path)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope_type != "http":
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return

        raw_headers = scope.get("headers") or []
        headers: dict[str, str] = {}
        duplicate_security_header = False
        for raw_k, raw_v in raw_headers:
            k = raw_k.decode("latin-1").lower()
            v = raw_v.decode("latin-1")
            if k in SECURITY_HEADERS and k in headers:
                duplicate_security_header = True
                break
            headers[k] = v

        error_detail: str | None = None
        ctx: TenantContext | None = None
        if duplicate_security_header:
            error_detail = "Header di autenticazione MCP Gateway duplicati non consentiti."
        else:
            try:
                ctx = verify_gateway_headers(headers, self.secret, require_timestamp=True)
                self.repo.validate_tenant_project(ctx)
            except TenantAuthorizationError as exc:
                error_detail = str(exc)
            except Exception:
                error_detail = "Autorizzazione MCP Gateway negata: header o firma contesto non validi."

        if error_detail is not None or ctx is None:
            body = json.dumps(
                {
                    "type": "https://spazicrm.example/problems/mcp-gateway-unauthorized",
                    "title": "MCP Gateway Authorization Denied",
                    "status": 403,
                    "detail": error_detail or "Autorizzazione MCP Gateway negata.",
                    "instance": str(scope.get("path", "/mcp")),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/problem+json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"x-content-type-options", b"nosniff"),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        ctx_token = _verified_context.set(ctx)
        db_token = _active_db_path.set(self.db_path)
        try:
            await self.app(scope, receive, send)
        finally:
            _active_db_path.reset(db_token)
            _verified_context.reset(ctx_token)


def create_mcp_http_app(
    settings: Settings | None = None,
    *,
    host: str = "127.0.0.1",
) -> Any:
    cfg = settings or get_settings()
    db_path = cfg.resolve_path(cfg.crm_db_path)
    server = MCPServer("spazicrm-gateway-mcp")
    for tool_fn in (
        search_properties,
        get_property_details,
        search_leads,
        get_lead_profile,
        schedule_visit,
        update_lead_or_deal,
        calculate_financial_estimate,
        compare_properties,
        match_leads_for_property,
        request_deal_approval,
    ):
        server.tool()(tool_fn)
    starlette_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        host=host,
    )
    return GatewayAuthASGIMiddleware(
        starlette_app,
        secret=cfg.gateway_signing_secret,
        db_path=db_path,
    )


if __name__ == "__main__":
    mcp.run()
