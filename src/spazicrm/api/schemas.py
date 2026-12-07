from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    session_id: str = Field(default="web-session-1", min_length=1, max_length=128)
    topology: Literal["single", "multi"] | None = None


class EvalRunRequest(BaseModel):
    topology: Literal["single", "multi"] | None = None


class ProblemDetail(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    instance: str
    trace_id: str | None = None
