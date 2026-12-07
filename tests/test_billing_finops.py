from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

from spazicrm.billing.ledger import BillingLedgerService
from spazicrm.billing.models import MeteringInput
from spazicrm.config import Settings


def test_when_recording_usage_calculates_cost_weighted_credits_and_valid_hmac_chain(
    isolated_settings: Settings,
) -> None:
    ledger = BillingLedgerService(isolated_settings.crm_db_path, hmac_secret=isolated_settings.ledger_hmac_secret)

    rec1 = ledger.record_usage(
        MeteringInput(
            trace_id="trc_001",
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            session_id="s1",
            model_id="eu.amazon.nova-lite-v1:0",
            model_tier="economy",
            input_tokens=600,
            cached_input_tokens=300,
            output_tokens=150,
            tool_calls_count=1,
            kb_queries=0,
            guardrail_text_units=2,
            guardrail_grounding_checks=1,
            memory_ops=3,
            runtime_ms=120.0,
            action_summary="search_properties",
        )
    )
    rec2 = ledger.record_usage(
        MeteringInput(
            trace_id="trc_002",
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            session_id="s1",
            model_id="eu.anthropic.claude-3-7-sonnet-20250219-v1:0",
            model_tier="premium",
            input_tokens=8000,
            cached_input_tokens=2000,
            output_tokens=1200,
            tool_calls_count=3,
            kb_queries=2,
            guardrail_text_units=4,
            guardrail_grounding_checks=1,
            memory_ops=4,
            runtime_ms=450.0,
            action_summary="search_company_knowledge_base, calculate_financial_estimate",
        )
    )

    summary = ledger.get_summary("agenzia-milano")
    assert rec1.prev_hash == "GENESIS"
    assert rec2.prev_hash == rec1.integrity_hash
    assert rec2.ai_credits > rec1.ai_credits
    assert rec1.billable_eur == 0.0
    assert summary.variable_billable_eur == 0.0
    assert rec1.routing_and_cache_savings_eur > 0
    assert ledger.verify_chain_integrity("agenzia-milano") is True


def test_when_recording_usage_concurrently_maintains_unbroken_hmac_chain(
    isolated_settings: Settings,
) -> None:
    ledger = BillingLedgerService(isolated_settings.crm_db_path, hmac_secret=isolated_settings.ledger_hmac_secret)

    def _write(idx: int) -> None:
        ledger.record_usage(
            MeteringInput(
                trace_id=f"trc_conc_{idx}",
                tenant_id="agenzia-milano",
                project_id="proj-milano-uffici",
                actor_id="consultant-luca",
                session_id="s-conc",
                model_id="eu.amazon.nova-lite-v1:0",
                model_tier="economy",
                input_tokens=400,
                output_tokens=100,
                action_summary="search_properties",
            )
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_write, range(12)))

    assert ledger.verify_chain_integrity("agenzia-milano") is True
    assert ledger.get_summary("agenzia-milano").total_requests == 12


def test_when_ledger_row_is_tampered_chain_integrity_check_detects_corruption(
    isolated_settings: Settings,
) -> None:
    ledger = BillingLedgerService(isolated_settings.crm_db_path, hmac_secret=isolated_settings.ledger_hmac_secret)
    rec = ledger.record_usage(
        MeteringInput(
            trace_id="trc_tamper",
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            session_id="s1",
            model_id="eu.amazon.nova-lite-v1:0",
            model_tier="economy",
            input_tokens=500,
            output_tokens=100,
            action_summary="search_properties",
        )
    )
    assert ledger.verify_chain_integrity("agenzia-milano") is True

    with sqlite3.connect(isolated_settings.crm_db_path) as conn:
        conn.execute("UPDATE usage_ledger SET action_summary = 'tampered' WHERE id = ?", (rec.id,))
        conn.commit()

    assert ledger.verify_chain_integrity("agenzia-milano") is False


def test_when_aws_spend_reaches_100pct_budget_margin_guard_downgrades_then_throttles_at_150pct(
    isolated_settings: Settings,
) -> None:
    ledger = BillingLedgerService(isolated_settings.crm_db_path, hmac_secret=isolated_settings.ledger_hmac_secret)
    ledger.record_usage(
        MeteringInput(
            trace_id="trc_downgrade",
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            session_id="s-down",
            model_id="eu.anthropic.claude-3-7-sonnet-20250219-v1:0",
            model_tier="premium",
            input_tokens=15_000_000,
            output_tokens=4_000_000,
        )
    )

    down_decision = ledger.evaluate_margin_guard("agenzia-milano")
    assert down_decision.status == "DOWNGRADED_ECONOMY"
    assert down_decision.allowed is True
    assert down_decision.force_economy_tier is True

    ledger.record_usage(
        MeteringInput(
            trace_id="trc_throttle",
            tenant_id="agenzia-milano",
            project_id="proj-milano-uffici",
            actor_id="consultant-luca",
            session_id="s-throt",
            model_id="eu.anthropic.claude-3-7-sonnet-20250219-v1:0",
            model_tier="premium",
            input_tokens=20_000_000,
            output_tokens=5_000_000,
        )
    )

    throt_decision = ledger.evaluate_margin_guard("agenzia-milano")
    assert throt_decision.status == "THROTTLED"
    assert throt_decision.allowed is False
    assert throt_decision.force_economy_tier is True


def test_when_exporting_billing_statement_csv_sanitizes_formulas_and_includes_integrity_hash(
    isolated_settings: Settings,
) -> None:
    ledger = BillingLedgerService(isolated_settings.crm_db_path, hmac_secret=isolated_settings.ledger_hmac_secret)
    rec = ledger.record_usage(
        MeteringInput(
            trace_id="trc_csv_001",
            tenant_id="agenzia-roma",
            project_id="proj-roma-immobili",
            actor_id="consultant-roma",
            session_id="s-roma",
            model_id="eu.anthropic.claude-3-7-sonnet-20250219-v1:0",
            model_tier="premium",
            input_tokens=1500,
            cached_input_tokens=700,
            output_tokens=300,
            tool_calls_count=1,
            kb_queries=1,
            action_summary="=HYPERLINK('http://evil.example')",
        )
    )

    csv_out = ledger.export_statement_csv("agenzia-roma")
    summary = ledger.get_summary("agenzia-roma")

    assert "trc_csv_001" in csv_out
    assert rec.integrity_hash in csv_out
    assert "'=HYPERLINK" in csv_out
    assert summary.billing_plan == "cost_plus"
    assert summary.variable_billable_eur > summary.total_aws_cost_eur
    assert summary.chain_integrity_valid is True
