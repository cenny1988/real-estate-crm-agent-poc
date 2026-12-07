from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ModelTier = Literal["economy", "premium"]
MarginGuardStatus = Literal[
    "OK",
    "WARNING_80",
    "DOWNGRADED_ECONOMY",
    "OVERAGE_ACTIVE",
    "THROTTLED",
]


class MarginGuardDecision(BaseModel):
    status: MarginGuardStatus
    allowed: bool = True
    force_economy_tier: bool = False
    budget_utilization_pct: float = 0.0
    monthly_aws_spent_eur: float = 0.0
    monthly_aws_budget_eur: float = 0.0
    projected_gross_margin_pct: float = 100.0
    message: str = ""


class MeteringInput(BaseModel):
    trace_id: str
    tenant_id: str
    project_id: str
    actor_id: str
    session_id: str
    model_id: str
    model_tier: ModelTier
    input_tokens: int
    cached_input_tokens: int = 0
    output_tokens: int
    tool_calls_count: int = 0
    kb_queries: int = 0
    guardrail_text_units: int = 0
    guardrail_grounding_checks: int = 0
    memory_ops: int = 0
    runtime_ms: float = 0.0
    margin_guard_status: MarginGuardStatus = "OK"
    action_summary: str = ""


class UsageLedgerRecord(BaseModel):
    id: int
    timestamp: str
    trace_id: str
    tenant_id: str
    project_id: str
    actor_id: str
    session_id: str
    model_id: str
    model_tier: ModelTier
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    tool_calls_count: int
    kb_queries: int
    guardrail_text_units: int
    memory_ops: int
    runtime_ms: float
    llm_cost_eur: float
    kb_cost_eur: float
    guardrail_cost_eur: float
    runtime_cost_eur: float
    gateway_cost_eur: float
    memory_cost_eur: float
    total_aws_cost_eur: float
    routing_and_cache_savings_eur: float
    ai_credits: int
    billable_eur: float
    margin_guard_status: MarginGuardStatus
    action_summary: str
    prev_hash: str
    integrity_hash: str


class BillingSummary(BaseModel):
    tenant_id: str
    tenant_name: str
    project_id: str | None = None
    billing_plan: str
    monthly_fee_eur: float
    included_credits: int
    credit_overage_eur: float
    cost_plus_margin_pct: float
    total_requests: int
    total_input_tokens: int
    total_cached_input_tokens: int
    total_output_tokens: int
    total_tool_calls: int
    total_kb_queries: int
    total_ai_credits_used: int
    overage_credits: int
    aws_cost_breakdown_eur: dict[str, float] = Field(default_factory=dict)
    total_aws_cost_eur: float
    routing_and_cache_savings_eur: float
    variable_billable_eur: float
    total_invoice_preview_eur: float
    gross_margin_eur: float
    gross_margin_pct: float
    margin_guard: MarginGuardDecision
    by_project: list[dict[str, object]] = Field(default_factory=list)
    by_actor: list[dict[str, object]] = Field(default_factory=list)
    chain_integrity_valid: bool = True
