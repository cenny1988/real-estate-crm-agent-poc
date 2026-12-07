from __future__ import annotations

import pytest

from spazicrm.config import Settings
from spazicrm.crm.models import FinancialEstimate, TenantContext
from spazicrm.crm.repository import CRMRepository, TenantAuthorizationError
from spazicrm.providers.gateway import AgentCoreGatewayClient
from spazicrm.providers.knowledge_base import BedrockKnowledgeBaseProvider
from spazicrm.providers.memory import AgentCoreMemoryProvider


def test_when_searching_properties_in_project_returns_only_owned_project_items(
    isolated_settings: Settings,
) -> None:
    repo = CRMRepository(isolated_settings.crm_db_path)
    ctx = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici")

    items = repo.search_properties(ctx, status="tutti")
    ids = {p.id for p in items}

    assert "OFF-104" in ids
    assert "OFF-112" in ids
    assert "LUX-901" not in ids
    assert "OFF-115" not in ids
    assert "RES-210" not in ids


def test_when_requesting_cross_project_or_cross_tenant_property_returns_none(
    isolated_settings: Settings,
) -> None:
    repo = CRMRepository(isolated_settings.crm_db_path)
    ctx_uffici = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici")

    assert repo.get_property_details(ctx_uffici, "LUX-901") is None
    assert repo.get_property_details(ctx_uffici, "OFF-115") is None

    ctx_luxury = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-luxury")
    luxury_bundle = repo.get_property_details(ctx_luxury, "LUX-901")
    assert luxury_bundle is not None
    assert luxury_bundle.property.project_id == "proj-milano-luxury"


def test_when_validating_mismatched_tenant_and_project_raises_authorization_error(
    isolated_settings: Settings,
) -> None:
    repo = CRMRepository(isolated_settings.crm_db_path)
    bad_ctx = TenantContext(tenant_id="agenzia-milano", project_id="proj-roma-immobili")

    with pytest.raises(TenantAuthorizationError):
        repo.search_properties(bad_ctx)


def test_when_client_readonly_attempts_write_operation_denies_by_default(
    isolated_settings: Settings,
) -> None:
    repo = CRMRepository(isolated_settings.crm_db_path)
    readonly_ctx = TenantContext(
        tenant_id="agenzia-milano",
        project_id="proj-milano-uffici",
        actor_id="client-guest",
        role="client_readonly",
    )

    visit_res = repo.schedule_visit(
        readonly_ctx,
        property_id="OFF-104",
        lead_identifier="TechNova",
        scheduled_at="2026-12-12 10:00",
    )
    update_res = repo.update_lead_or_deal(
        readonly_ctx,
        lead_identifier="TechNova",
        new_status="visita_fissata",
    )

    assert visit_res["ok"] is False
    assert "Permesso negato" in visit_res["error"]
    assert update_res["ok"] is False
    assert "Permesso negato" in update_res["error"]


def test_when_retrieving_kb_chunks_excludes_other_projects_private_dossiers(
    isolated_settings: Settings,
) -> None:
    kb = BedrockKnowledgeBaseProvider(isolated_settings)
    ctx_uffici = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici")
    ctx_luxury = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-luxury")

    uffici_chunks = kb.retrieve(ctx_uffici, "dossier riservato luxury LUX-901 Montenapoleone", top_k=5)
    assert all(ch.doc_id != "KB-LUX-901" for ch in uffici_chunks)
    assert all(ch.doc_id != "KB-ROM-004" for ch in uffici_chunks)

    luxury_chunks = kb.retrieve(ctx_luxury, "dossier riservato luxury LUX-901 Montenapoleone", top_k=5)
    assert any(ch.doc_id == "KB-LUX-901" for ch in luxury_chunks)


def test_when_calculating_10pct_discount_on_office_requires_manager_approval_and_exact_math(
    isolated_settings: Settings,
) -> None:
    repo = CRMRepository(isolated_settings.crm_db_path)
    ctx = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici")

    estimate = repo.calculate_financial_estimate(ctx, property_id="OFF-104", discount_pct=10.0)
    assert isinstance(estimate, FinancialEstimate)
    assert estimate.base_amount_eur == 5200.0
    assert estimate.discounted_amount_eur == 4680.0
    assert estimate.requires_manager_approval is True
    assert "Direttore Commerciale" in estimate.approval_rule
    assert estimate.security_deposit_eur == 14040.0
    assert estimate.agency_commission_eur == 5616.0


def test_when_memory_written_for_one_project_does_not_leak_to_other_project_or_tenant(
    isolated_settings: Settings,
) -> None:
    mem = AgentCoreMemoryProvider(isolated_settings)
    ctx_a = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici", actor_id="consultant-luca")
    ctx_b = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-luxury", actor_id="consultant-luca")
    ctx_c = TenantContext(tenant_id="agenzia-roma", project_id="proj-roma-immobili", actor_id="consultant-luca")

    mem.upsert_long_term_fact(ctx_a, "technova", "Preferenza TechNova riservata a proj-milano-uffici")

    assert len(mem.retrieve_long_term_facts(ctx_a, "technova")) == 1
    assert mem.retrieve_long_term_facts(ctx_b, "technova") == []
    assert mem.retrieve_long_term_facts(ctx_c, "technova") == []


def test_when_gateway_receives_forged_tenant_args_still_enforces_authenticated_context(
    isolated_settings: Settings,
) -> None:
    repo = CRMRepository(isolated_settings.crm_db_path)
    gateway = AgentCoreGatewayClient(isolated_settings, repo)
    ctx = TenantContext(tenant_id="agenzia-milano", project_id="proj-milano-uffici")

    result = gateway.invoke_crm_tool(
        ctx,
        "get_property_details",
        {
            "property_id": "LUX-901",
            "tenant_id": "agenzia-milano",
            "project_id": "proj-milano-luxury",
        },
    )

    assert result.ok is False
    assert result.output.get("found") is False
    assert "tenant_id" not in result.arguments
    assert "project_id" not in result.arguments
