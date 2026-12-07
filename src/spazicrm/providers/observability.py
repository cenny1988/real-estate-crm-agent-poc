from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from spazicrm.config import Settings


class ExecutionTrace(BaseModel):
    trace_id: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    tenant_id: str
    project_id: str
    actor_id: str
    session_id: str
    app_mode: str
    topology: str
    model_id: str
    model_tier: str
    prompt: str
    answer: str
    graph_steps: list[str] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    memory_events: list[dict[str, Any]] = Field(default_factory=list)
    guardrails: dict[str, Any] = Field(default_factory=dict)
    usage_billing: dict[str, Any] = Field(default_factory=dict)
    runtime_ms: float = 0.0


class ObservabilityTracker:
    def __init__(self, settings: Settings) -> None:
        self.log_path: Path = settings.resolve_path(settings.traces_log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def record_trace(self, trace: ExecutionTrace) -> None:
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(trace.model_dump_json() + "\n")

    def get_trace(self, trace_id: str, tenant_id: str | None = None) -> ExecutionTrace | None:
        if not self.log_path.exists():
            return None
        with self.log_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                if data.get("trace_id") == trace_id:
                    if tenant_id and data.get("tenant_id") != tenant_id:
                        return None
                    return ExecutionTrace(**data)
        return None

    def list_traces(
        self,
        tenant_id: str | None = None,
        project_id: str | None = None,
        limit: int = 20,
    ) -> list[ExecutionTrace]:
        if not self.log_path.exists():
            return []
        traces: list[ExecutionTrace] = []
        with self.log_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                if tenant_id and data.get("tenant_id") != tenant_id:
                    continue
                if project_id and data.get("project_id") != project_id:
                    continue
                traces.append(ExecutionTrace(**data))
        return list(reversed(traces))[:limit]
