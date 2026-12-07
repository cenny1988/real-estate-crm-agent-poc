from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    session_id: str = Field(default="web-session-1", min_length=1, max_length=128)
    topology: Literal["single", "multi"] | None = None


class AguiMessage(BaseModel):
    id: str = Field(default="", max_length=128)
    role: str = Field(..., min_length=1, max_length=32)
    content: str = Field(..., min_length=1, max_length=4000)


class AguiRunRequest(BaseModel):
    threadId: str = Field(default="agui-session-1", min_length=1, max_length=128)
    runId: str = Field(default="", max_length=128)
    messages: list[AguiMessage] = Field(..., min_length=1, max_length=50)
    state: dict[str, Any] = Field(default_factory=dict)


class EvalRunRequest(BaseModel):
    topology: Literal["single", "multi"] | None = None


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=300)


class SimulateUsageRequest(BaseModel):
    level: Literal["warning_80", "downgrade_economy", "throttle", "reset_month"]


class ProblemDetail(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    instance: str
    trace_id: str | None = None
