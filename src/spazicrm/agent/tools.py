from __future__ import annotations

import json
import time
from typing import Any

from langchain_core.tools import BaseTool, tool

from spazicrm.crm.models import WRITE_ALLOWED_ROLES, TenantContext
from spazicrm.providers.gateway import AgentCoreGatewayClient
from spazicrm.providers.knowledge_base import BedrockKnowledgeBaseProvider


def build_crm_tools(
    ctx: TenantContext,
    gateway: AgentCoreGatewayClient,
    trace_sink: list[dict[str, Any]],
) -> list[BaseTool]:
    def _run_crm(tool_name: str, args: dict[str, Any]) -> str:
        cleaned = {k: v for k, v in args.items() if v is not None}
        res = gateway.invoke_crm_tool(ctx, tool_name, cleaned)
        trace_sink.append(res.model_dump())
        return json.dumps(res.output, ensure_ascii=False)

    @tool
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
        """Cerca spazi/immobili nel progetto CRM autorizzato con filtri strutturati."""
        return _run_crm(
            "search_properties",
            {
                "property_type": property_type,
                "contract_type": contract_type,
                "city": city,
                "zone": zone,
                "min_sqm": min_sqm,
                "max_sqm": max_sqm,
                "max_price_eur": max_price_eur,
                "min_price_eur": min_price_eur,
                "required_features": required_features,
                "near_metro": near_metro,
                "status": status,
                "created_after": created_after,
            },
        )

    @tool
    def get_property_details(property_id: str) -> str:
        """Restituisce scheda immobile, storico visite e trattative nel progetto autorizzato."""
        return _run_crm("get_property_details", {"property_id": property_id})

    @tool
    def search_leads(
        query: str | None = None,
        status: str | None = None,
        city: str | None = None,
    ) -> str:
        """Cerca lead/clienti nel progetto CRM autorizzato."""
        return _run_crm("search_leads", {"query": query, "status": status, "city": city})

    @tool
    def get_lead_profile(lead_identifier: str) -> str:
        """Recupera profilo cliente, requisiti e visite del progetto autorizzato."""
        return _run_crm("get_lead_profile", {"lead_identifier": lead_identifier})

    @tool
    def calculate_financial_estimate(
        property_id: str,
        discount_pct: float = 0.0,
        expected_monthly_rent_eur: float | None = None,
    ) -> str:
        """Calcola in modo deterministico sconto, soglia approvazione, provvigioni e deposito cauzionale."""
        return _run_crm(
            "calculate_financial_estimate",
            {
                "property_id": property_id,
                "discount_pct": discount_pct,
                "expected_monthly_rent_eur": expected_monthly_rent_eur,
            },
        )

    @tool
    def compare_properties(
        property_ids: list[str],
        lead_identifier: str | None = None,
    ) -> str:
        """Confronta più immobili del progetto autorizzato su costi annui, mq, posti auto, metro e visite."""
        return _run_crm(
            "compare_properties",
            {"property_ids": property_ids, "lead_identifier": lead_identifier},
        )

    @tool
    def match_leads_for_property(property_id: str) -> str:
        """Individua i lead del progetto autorizzato più compatibili con uno specifico immobile (reverse matching)."""
        return _run_crm("match_leads_for_property", {"property_id": property_id})

    tools: list[BaseTool] = [
        search_properties,
        get_property_details,
        calculate_financial_estimate,
        compare_properties,
    ]

    if ctx.role in WRITE_ALLOWED_ROLES:
        @tool
        def schedule_visit(
            property_id: str,
            lead_identifier: str,
            scheduled_at: str,
            consultant_name: str = "Luca Esposito",
            notes: str = "",
        ) -> str:
            """Prenota una visita per un lead su un immobile del progetto autorizzato."""
            return _run_crm(
                "schedule_visit",
                {
                    "property_id": property_id,
                    "lead_identifier": lead_identifier,
                    "scheduled_at": scheduled_at,
                    "consultant_name": consultant_name,
                    "notes": notes,
                },
            )

        @tool
        def update_lead_or_deal(
            lead_identifier: str,
            new_status: str | None = None,
            append_note: str | None = None,
            create_deal_property_id: str | None = None,
            offer_amount_eur: float | None = None,
            requested_discount_pct: float = 0.0,
        ) -> str:
            """Aggiorna stato o note di un lead e registra opzionalmente una bozza offerta."""
            return _run_crm(
                "update_lead_or_deal",
                {
                    "lead_identifier": lead_identifier,
                    "new_status": new_status,
                    "append_note": append_note,
                    "create_deal_property_id": create_deal_property_id,
                    "offer_amount_eur": offer_amount_eur,
                    "requested_discount_pct": requested_discount_pct,
                },
            )

        @tool
        def request_deal_approval(
            property_id: str,
            lead_identifier: str,
            discount_pct: float,
            notes: str = "",
        ) -> str:
            """Prepara una proposta di offerta e crea una richiesta HITL in approvazione manager se supera la soglia sconto."""
            return _run_crm(
                "request_deal_approval",
                {
                    "property_id": property_id,
                    "lead_identifier": lead_identifier,
                    "discount_pct": discount_pct,
                    "notes": notes,
                },
            )

        tools.extend(
            [
                search_leads,
                get_lead_profile,
                match_leads_for_property,
                schedule_visit,
                update_lead_or_deal,
                request_deal_approval,
            ]
        )

    return tools


def build_policy_kb_tools(
    ctx: TenantContext,
    kb_provider: BedrockKnowledgeBaseProvider,
    trace_sink: list[dict[str, Any]],
    citation_sink: list[dict[str, Any]],
) -> list[BaseTool]:
    @tool
    def search_company_knowledge_base(query: str, top_k: int = 3) -> str:
        """Cerca nei documenti aziendali (policy sconti, contratti locazione, regolamenti) filtrati per tenant e progetto."""
        bounded_k = max(1, min(top_k, 10))
        start = time.perf_counter()
        chunks = kb_provider.retrieve(ctx, query=query, top_k=bounded_k)
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        chunk_dicts = [c.model_dump() for c in chunks]
        for ch in chunk_dicts:
            if not any(
                existing["doc_id"] == ch["doc_id"] and existing["section"] == ch["section"]
                for existing in citation_sink
            ):
                citation_sink.append(ch)
        output = {
            "ok": True,
            "count": len(chunk_dicts),
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "chunks": chunk_dicts,
        }
        trace_sink.append(
            {
                "tool_name": "search_company_knowledge_base",
                "domain": "policy_kb",
                "arguments": {"query": query, "top_k": bounded_k},
                "output": {"count": len(chunk_dicts), "doc_ids": [c["doc_id"] for c in chunk_dicts]},
                "duration_ms": elapsed,
                "ok": True,
                "gateway_mode": "bedrock_kb_retrieve",
            }
        )
        return json.dumps(output, ensure_ascii=False)

    return [search_company_knowledge_base]
