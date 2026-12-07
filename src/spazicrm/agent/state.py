from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from spazicrm.billing.models import MarginGuardDecision, UsageLedgerRecord
from spazicrm.crm.models import TenantContext


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    user_prompt: str
    tenant_context: dict[str, Any]
    session_id: str
    trace_id: str
    topology: str
    model_tier: str
    model_id: str
    margin_guard: dict[str, Any]
    memory_facts: list[dict[str, Any]]
    short_term_history: list[dict[str, Any]]
    memory_events: list[dict[str, Any]]
    retrieved_sources: list[dict[str, Any]]
    tool_traces: list[dict[str, Any]]
    guardrail_input: dict[str, Any]
    guardrail_output: dict[str, Any]
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    kb_queries: int
    step_count: int
    max_steps: int
    active_specialist: str
    next_agent: str
    graph_steps: list[str]
    final_answer: str
    blocked: bool


class AgentResponse(BaseModel):
    trace_id: str
    session_id: str
    tenant_context: TenantContext
    app_mode: str
    topology: str
    model_id: str
    model_tier: str
    answer: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    memory_events: list[dict[str, Any]] = Field(default_factory=list)
    guardrails: dict[str, Any] = Field(default_factory=dict)
    pending_approval: dict[str, Any] | None = None
    margin_guard: MarginGuardDecision | None = None
    usage_billing: UsageLedgerRecord | None = None
    graph_steps: list[str] = Field(default_factory=list)
    runtime_ms: float = 0.0
