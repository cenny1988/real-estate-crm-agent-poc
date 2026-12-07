from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any, Literal

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from spazicrm.agent.graph import SpaziCRMAgentService
from spazicrm.agent.state import AgentResponse
from spazicrm.api.schemas import (
    AguiRunRequest,
    ApprovalDecisionRequest,
    ChatRequest,
    EvalRunRequest,
    ProblemDetail,
    SimulateUsageRequest,
)
from spazicrm.billing.models import BillingSummary
from spazicrm.config import Settings, get_settings
from spazicrm.crm.models import WRITE_ALLOWED_ROLES, TenantContext, UserRole
from spazicrm.crm.repository import TenantAuthorizationError
from spazicrm.evals.runner import AgentEvaluationRunner, EvalComparisonReport, EvalReport

IDEMPOTENCY_TTL_SECONDS = 300.0
IDEMPOTENCY_MAX_ENTRIES = 500
VALID_ROLES: frozenset[str] = frozenset({"consultant", "manager", "client_readonly", "admin"})


def _safe_filename_segment(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", value)[:64] or "tenant"


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    service = SpaziCRMAgentService(cfg)
    evaluator = AgentEvaluationRunner(cfg)
    idempotency_lock = threading.Lock()
    eval_run_lock = threading.Lock()
    idempotency_cache: OrderedDict[tuple[str, str, str, str, str], tuple[str, AgentResponse, float]] = OrderedDict()

    app = FastAPI(
        title="SpaziCRM AI — AWS Bedrock & AgentCore PoC API",
        version="0.1.0",
        description=(
            "API REST multi-tenant per agente conversazionale CRM immobiliare (LangGraph + Bedrock + AgentCore) "
            "con pannello trasparenza fonti/tool, FinOps Billing Ledger e Evaluation Suite."
        ),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Tenant-Id",
            "X-Project-Id",
            "X-Actor-Id",
            "X-Actor-Role",
        ],
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(TenantAuthorizationError)
    async def tenant_auth_handler(request: Request, exc: TenantAuthorizationError) -> JSONResponse:
        problem = ProblemDetail(
            type="https://spazicrm.example/problems/tenant-authorization-denied",
            title="Tenant or Project Access Denied",
            status=403,
            detail=str(exc),
            instance=str(request.url.path),
        )
        return JSONResponse(
            status_code=403,
            content=problem.model_dump(),
            media_type="application/problem+json",
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        problem = ProblemDetail(
            type="https://spazicrm.example/problems/validation-error",
            title="Request Validation Failed",
            status=422,
            detail="Parametri della richiesta non validi.",
            instance=str(request.url.path),
        )
        return JSONResponse(
            status_code=422,
            content=problem.model_dump(),
            media_type="application/problem+json",
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        problem = ProblemDetail(
            type="https://spazicrm.example/problems/http-error",
            title="Request Error",
            status=exc.status_code,
            detail=str(exc.detail),
            instance=str(request.url.path),
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=problem.model_dump(),
            media_type="application/problem+json",
        )

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        problem = ProblemDetail(
            type="https://spazicrm.example/problems/internal-error",
            title="Internal Server Error",
            status=500,
            detail="Errore interno durante l'elaborazione della richiesta.",
            instance=str(request.url.path),
        )
        return JSONResponse(
            status_code=500,
            content=problem.model_dump(),
            media_type="application/problem+json",
        )

    def resolve_tenant_context(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
        x_project_id: str | None = Header(default=None, alias="X-Project-Id"),
        x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
        x_actor_role: UserRole = Header(default="consultant", alias="X-Actor-Role"),
    ) -> TenantContext:
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization.split(" ", 1)[1].strip()
            try:
                claims = jwt.decode(
                    token,
                    cfg.auth_jwt_secret,
                    algorithms=["HS256"],
                    audience=cfg.auth_jwt_audience,
                    issuer=cfg.auth_jwt_issuer,
                    options={"require": ["exp", "iss", "aud", "sub", "tenant_id", "project_id", "role"]},
                )
            except jwt.PyJWTError as exc:
                raise HTTPException(status_code=401, detail="Token JWT non valido o scaduto.") from exc

            role_claim = str(claims.get("role", "client_readonly"))
            if role_claim not in VALID_ROLES:
                raise HTTPException(status_code=403, detail="Ruolo JWT non riconosciuto.")
            try:
                ctx = TenantContext(
                    tenant_id=str(claims["tenant_id"]),
                    project_id=str(claims["project_id"]),
                    actor_id=str(claims["sub"]),
                    role=role_claim,
                )
            except Exception as exc:
                raise HTTPException(status_code=401, detail="Claim JWT obbligatori mancanti o non validi.") from exc
            service.crm_repo.validate_tenant_project(ctx)
            return ctx

        if cfg.app_mode == "aws":
            raise HTTPException(
                status_code=401,
                detail="Header Authorization: Bearer <jwt> obbligatorio in modalità aws.",
            )

        try:
            ctx = TenantContext(
                tenant_id=x_tenant_id or "agenzia-milano",
                project_id=x_project_id or "proj-milano-uffici",
                actor_id=x_actor_id or "consultant-luca",
                role=x_actor_role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        service.crm_repo.validate_tenant_project(ctx)
        return ctx

    def require_roles(ctx: TenantContext, allowed: set[str]) -> None:
        if ctx.role not in allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Ruolo '{ctx.role}' non autorizzato per questa operazione.",
            )

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app_mode": cfg.app_mode,
            "agent_topology": cfg.agent_topology,
        }

    @app.get("/api/v1/admin/tenants")
    def list_tenants(ctx: TenantContext = Depends(resolve_tenant_context)) -> dict[str, Any]:
        require_roles(ctx, {"manager", "admin"})
        tenants = service.crm_repo.list_tenants_and_projects(tenant_id=ctx.tenant_id)
        if ctx.role != "admin":
            for t in tenants:
                t["projects"] = [p for p in t["projects"] if p["project_id"] == ctx.project_id]
        return {"items": tenants}

    @app.post("/api/v1/chat", response_model=AgentResponse)
    def chat(
        body: ChatRequest,
        ctx: TenantContext = Depends(resolve_tenant_context),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> AgentResponse:
        topology = body.topology if (cfg.app_mode == "simulated" or ctx.role == "admin") else None

        if idempotency_key:
            if len(idempotency_key) > 128:
                raise HTTPException(status_code=400, detail="Idempotency-Key troppo lunga (max 128 caratteri).")
            payload_hash = hashlib.sha256(
                json.dumps(body.model_dump(), sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            cache_key = (ctx.tenant_id, ctx.project_id, ctx.actor_id, ctx.role, idempotency_key)
            now = time.monotonic()

            with idempotency_lock:
                expired_keys = [k for k, (_, _, exp) in idempotency_cache.items() if exp <= now]
                for ek in expired_keys:
                    del idempotency_cache[ek]
                entry = idempotency_cache.get(cache_key)
                if entry is not None:
                    saved_hash, saved_resp, _ = entry
                    if saved_hash != payload_hash:
                        raise HTTPException(
                            status_code=409,
                            detail="Idempotency-Key già utilizzata con un payload diverso.",
                        )
                    return saved_resp

            response = service.invoke(
                prompt=body.prompt,
                ctx=ctx,
                session_id=body.session_id,
                topology_override=topology,
            )
            with idempotency_lock:
                if len(idempotency_cache) >= IDEMPOTENCY_MAX_ENTRIES:
                    idempotency_cache.popitem(last=False)
                idempotency_cache[cache_key] = (payload_hash, response, now + IDEMPOTENCY_TTL_SECONDS)
            return response

        return service.invoke(
            prompt=body.prompt,
            ctx=ctx,
            session_id=body.session_id,
            topology_override=topology,
        )

    @app.post("/api/v1/ag-ui")
    async def agui_stream(
        body: AguiRunRequest,
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> StreamingResponse:
        user_messages = [m for m in body.messages if m.role == "user" and m.content.strip()]
        if not user_messages:
            raise HTTPException(
                status_code=422,
                detail="Nessun messaggio con role='user' presente nella richiesta AG-UI.",
            )
        prompt = user_messages[-1].content.strip()
        raw_topo = body.state.get("topology")
        topology = (
            raw_topo
            if raw_topo in ("single", "multi") and (cfg.app_mode == "simulated" or ctx.role == "admin")
            else None
        )
        run_id = body.runId or f"run_{uuid.uuid4().hex[:10]}"
        message_id = f"msg_{uuid.uuid4().hex[:10]}"

        response = await asyncio.to_thread(
            service.invoke,
            prompt=prompt,
            ctx=ctx,
            session_id=body.threadId,
            topology_override=topology,
        )

        def _sse(payload: dict[str, Any]) -> str:
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        async def event_generator() -> AsyncIterator[str]:
            yield _sse({"type": "RUN_STARTED", "threadId": body.threadId, "runId": run_id})
            for step in response.graph_steps:
                yield _sse({"type": "STEP_STARTED", "stepName": step})
                yield _sse({"type": "STEP_FINISHED", "stepName": step})
            for idx, tc in enumerate(response.tool_calls):
                tc_id = f"tc_{idx + 1}"
                yield _sse({"type": "TOOL_CALL_START", "toolCallId": tc_id, "toolCallName": tc.get("tool_name", "tool")})
                yield _sse(
                    {
                        "type": "TOOL_CALL_ARGS",
                        "toolCallId": tc_id,
                        "delta": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                    }
                )
                yield _sse({"type": "TOOL_CALL_RESULT", "toolCallId": tc_id, "result": tc.get("output", {})})
                yield _sse({"type": "TOOL_CALL_END", "toolCallId": tc_id})
            yield _sse({"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"})
            text = response.answer
            chunk_size = 24
            for offset in range(0, len(text), chunk_size):
                yield _sse(
                    {
                        "type": "TEXT_MESSAGE_CONTENT",
                        "messageId": message_id,
                        "delta": text[offset : offset + chunk_size],
                    }
                )
                await asyncio.sleep(0.008)
            yield _sse({"type": "TEXT_MESSAGE_END", "messageId": message_id})
            yield _sse({"type": "RUN_FINISHED", "threadId": body.threadId, "runId": run_id})
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/crm/properties")
    def list_properties(
        ctx: TenantContext = Depends(resolve_tenant_context),
        city: str | None = Query(default=None),
        property_type: str | None = Query(default=None),
        contract_type: str | None = Query(default=None),
        status: str = Query(default="tutti"),
    ) -> dict[str, Any]:
        items = service.crm_repo.search_properties(
            ctx,
            city=city,
            property_type=property_type,
            contract_type=contract_type,
            status=status,
        )
        return {
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "count": len(items),
            "items": [i.model_dump() for i in items],
        }

    @app.get("/api/v1/crm/leads")
    def list_leads(
        ctx: TenantContext = Depends(resolve_tenant_context),
        query: str | None = Query(default=None),
    ) -> dict[str, Any]:
        require_roles(ctx, {"consultant", "manager", "admin"})
        items = service.crm_repo.search_leads(ctx, query=query)
        return {
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "count": len(items),
            "items": [i.model_dump() for i in items],
        }

    @app.get("/api/v1/memory")
    def get_memory(
        ctx: TenantContext = Depends(resolve_tenant_context),
        session_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        facts = service.memory.retrieve_long_term_facts(ctx)
        history = (
            service.memory.get_short_term_history(ctx, session_id)
            if session_id
            else []
        )
        return {
            "namespace": service.memory.namespace_for(ctx),
            "long_term_facts": [f.model_dump() for f in facts],
            "short_term_history": history,
        }

    @app.get("/api/v1/traces")
    def list_traces(
        ctx: TenantContext = Depends(resolve_tenant_context),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        require_roles(ctx, {"consultant", "manager", "admin"})
        traces = service.observability.list_traces(
            tenant_id=ctx.tenant_id,
            project_id=ctx.project_id,
            limit=limit,
        )
        if ctx.role not in {"manager", "admin"}:
            traces = [t for t in traces if t.actor_id == ctx.actor_id]
        return {"count": len(traces), "items": [t.model_dump() for t in traces]}

    @app.get("/api/v1/traces/{trace_id}")
    def get_trace(
        trace_id: str,
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> dict[str, Any]:
        require_roles(ctx, {"consultant", "manager", "admin"})
        trace = service.observability.get_trace(trace_id, tenant_id=ctx.tenant_id)
        if not trace or trace.project_id != ctx.project_id:
            raise HTTPException(
                status_code=404,
                detail=f"Trace '{trace_id}' non trovato nel progetto autorizzato.",
            )
        if ctx.role not in {"manager", "admin"} and trace.actor_id != ctx.actor_id:
            raise HTTPException(
                status_code=404,
                detail=f"Trace '{trace_id}' non trovato nel progetto autorizzato.",
            )
        return trace.model_dump()

    @app.get("/api/v1/billing/summary", response_model=BillingSummary)
    def billing_summary(
        ctx: TenantContext = Depends(resolve_tenant_context),
        scope_project_only: bool = Query(default=True),
    ) -> BillingSummary:
        require_roles(ctx, {"manager", "admin"})
        if not scope_project_only and ctx.role != "admin":
            raise HTTPException(
                status_code=403,
                detail="Vista tenant-wide consentita solo al ruolo 'admin'.",
            )
        return service.billing.get_summary(
            tenant_id=ctx.tenant_id,
            project_id=ctx.project_id if scope_project_only else None,
        )

    @app.get("/api/v1/billing/statement")
    def billing_statement(
        ctx: TenantContext = Depends(resolve_tenant_context),
        format: Literal["json", "csv"] = Query(default="json"),
        scope_project_only: bool = Query(default=True),
    ):
        require_roles(ctx, {"manager", "admin"})
        if not scope_project_only and ctx.role != "admin":
            raise HTTPException(
                status_code=403,
                detail="Estratto conto tenant-wide consentito solo al ruolo 'admin'.",
            )
        proj_filter = ctx.project_id if scope_project_only else None
        if format == "csv":
            csv_body = service.billing.export_statement_csv(ctx.tenant_id, project_id=proj_filter)
            safe_name = _safe_filename_segment(ctx.tenant_id)
            return PlainTextResponse(
                content=csv_body,
                media_type="text/csv",
                headers={
                    "Content-Disposition": f'attachment; filename="statement_{safe_name}.csv"'
                },
            )
        rows = service.billing.list_statement_rows(ctx.tenant_id, project_id=proj_filter)
        return {
            "tenant_id": ctx.tenant_id,
            "project_id": proj_filter,
            "chain_integrity_valid": service.billing.verify_chain_integrity(ctx.tenant_id),
            "count": len(rows),
            "items": [r.model_dump() for r in rows],
        }

    @app.get("/api/v1/approvals")
    def list_approvals(
        limit: int = Query(default=50, ge=1, le=100),
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> dict[str, Any]:
        require_roles(ctx, set(WRITE_ALLOWED_ROLES))
        items = service.crm_repo.list_pending_approvals(ctx, limit=limit)
        return {
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "count": len(items),
            "items": [i.model_dump() for i in items],
        }

    @app.post("/api/v1/approvals/{approval_id}/decision")
    def decide_approval(
        approval_id: str,
        body: ApprovalDecisionRequest,
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> dict[str, Any]:
        require_roles(ctx, {"manager", "admin"})
        result = service.crm_repo.decide_approval(
            ctx,
            approval_id=approval_id,
            decision=body.decision,
            comment=body.comment,
        )
        if not result.get("ok"):
            status_map = {
                "FORBIDDEN": 403,
                "NOT_FOUND": 404,
                "CONFLICT": 409,
                "VALIDATION_ERROR": 422,
            }
            status_code = status_map.get(str(result.get("error_code", "")), 400)
            raise HTTPException(
                status_code=status_code,
                detail=str(result.get("error", "Errore decisione approvazione.")),
            )
        return result

    @app.post("/api/v1/billing/simulate-usage", response_model=BillingSummary)
    def simulate_billing_usage(
        body: SimulateUsageRequest,
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> BillingSummary:
        if cfg.app_mode != "simulated":
            raise HTTPException(
                status_code=403,
                detail="Simulazione FinOps disabilitata fuori dalla modalità simulated.",
            )
        require_roles(ctx, {"admin"})
        return service.billing.simulate_margin_guard_level(
            tenant_id=ctx.tenant_id,
            project_id=ctx.project_id,
            actor_id=ctx.actor_id,
            level=body.level,
            allow_simulation=True,
        )

    @app.post("/api/v1/evals/run", response_model=EvalReport)
    def run_evals(
        body: EvalRunRequest | None = None,
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> EvalReport:
        if cfg.app_mode != "simulated":
            raise HTTPException(
                status_code=403,
                detail="Esecuzione suite evaluation online disabilitata fuori dalla modalità simulated.",
            )
        require_roles(ctx, {"manager", "admin"})
        if not eval_run_lock.acquire(blocking=False):
            raise HTTPException(
                status_code=409,
                detail="Una suite di evaluation è già in esecuzione. Riprova tra qualche secondo.",
            )
        try:
            topo = body.topology if body else None
            return evaluator.run(topology_override=topo)
        finally:
            eval_run_lock.release()

    @app.post("/api/v1/evals/compare", response_model=EvalComparisonReport)
    def compare_evals(
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> EvalComparisonReport:
        if cfg.app_mode != "simulated":
            raise HTTPException(
                status_code=403,
                detail="Confronto A/B evaluation disabilitato fuori dalla modalità simulated.",
            )
        require_roles(ctx, {"manager", "admin"})
        if not eval_run_lock.acquire(blocking=False):
            raise HTTPException(
                status_code=409,
                detail="Una suite di evaluation è già in esecuzione. Riprova tra qualche secondo.",
            )
        try:
            return evaluator.compare_topologies()
        finally:
            eval_run_lock.release()

    @app.get("/api/v1/evals/latest", response_model=EvalReport)
    def latest_evals(
        ctx: TenantContext = Depends(resolve_tenant_context),
    ) -> EvalReport:
        require_roles(ctx, {"manager", "admin"})
        report = evaluator.load_latest_report()
        if not report:
            raise HTTPException(
                status_code=404,
                detail="Nessun report di evaluation disponibile. Esegui prima POST /api/v1/evals/run.",
            )
        return report

    return app
