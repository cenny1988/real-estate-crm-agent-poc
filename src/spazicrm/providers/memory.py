from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3
from pydantic import BaseModel, Field

from spazicrm.config import Settings
from spazicrm.crm.models import TenantContext

MEMORY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS session_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_session_turns_scope
    ON session_turns(tenant_id, project_id, actor_id, session_id);

CREATE TABLE IF NOT EXISTS long_term_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    namespace TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    fact_text TEXT NOT NULL,
    structured_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    UNIQUE(namespace, entity_key)
);

CREATE INDEX IF NOT EXISTS idx_ltm_scope
    ON long_term_memories(tenant_id, project_id, actor_id);
"""


class MemoryFact(BaseModel):
    namespace: str
    tenant_id: str
    project_id: str
    actor_id: str
    entity_key: str
    fact_text: str
    structured: dict[str, Any] = Field(default_factory=dict)
    updated_at: str


class MemoryEvent(BaseModel):
    operation: str
    scope: str
    namespace: str
    summary: str


class AgentCoreMemoryProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_path: Path = settings.resolve_path(settings.memory_db_path)
        self._init_db()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(MEMORY_SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def namespace_for(ctx: TenantContext) -> str:
        return f"/{ctx.tenant_id}/{ctx.project_id}/{ctx.actor_id}"

    @staticmethod
    def _aws_actor_id(ctx: TenantContext) -> str:
        return f"{ctx.tenant_id}:{ctx.project_id}:{ctx.actor_id}"

    def _aws_client(self):
        return boto3.client("bedrock-agentcore", region_name=self.settings.aws_region)

    def append_short_term_turn(
        self,
        ctx: TenantContext,
        session_id: str,
        role: str,
        content: str,
    ) -> MemoryEvent:
        ns = self.namespace_for(ctx)
        now = datetime.now(timezone.utc).isoformat()
        if self.settings.app_mode == "aws":
            self._aws_client().create_event(
                memoryId=self.settings.agentcore_memory_id,
                actorId=self._aws_actor_id(ctx),
                sessionId=session_id,
                eventTimestamp=datetime.now(timezone.utc),
                payload=[
                    {
                        "conversational": {
                            "content": {"text": content},
                            "role": "USER" if role == "user" else "ASSISTANT",
                        }
                    }
                ],
            )
            return MemoryEvent(
                operation="aws_agentcore_write_short_term",
                scope=f"session:{session_id}",
                namespace=ns,
                summary=f"Evento {role} inviato ad AgentCore Memory ({self.settings.agentcore_memory_id}).",
            )

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO session_turns (
                    namespace, tenant_id, project_id, actor_id, session_id, role, content, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ns, ctx.tenant_id, ctx.project_id, ctx.actor_id, session_id, role, content, now),
            )
            conn.commit()
        return MemoryEvent(
            operation="write_short_term",
            scope=f"session:{session_id}",
            namespace=ns,
            summary=f"Salvato turno {role} nella sessione {session_id}",
        )

    def get_short_term_history(
        self,
        ctx: TenantContext,
        session_id: str,
        max_turns: int = 6,
    ) -> list[dict[str, str]]:
        if self.settings.app_mode == "aws":
            resp = self._aws_client().list_events(
                memoryId=self.settings.agentcore_memory_id,
                actorId=self._aws_actor_id(ctx),
                sessionId=session_id,
                maxResults=max_turns,
            )
            turns: list[dict[str, str]] = []
            for ev in resp.get("events", []):
                for item in ev.get("payload", []):
                    conv = item.get("conversational")
                    if conv:
                        turns.append(
                            {
                                "role": "user" if conv.get("role") == "USER" else "assistant",
                                "content": str(conv.get("content", {}).get("text", "")),
                                "created_at": str(ev.get("eventTimestamp", "")),
                            }
                        )
            return turns[-max_turns:]

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT role, content, created_at FROM session_turns
                WHERE tenant_id = ? AND project_id = ? AND actor_id = ? AND session_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (ctx.tenant_id, ctx.project_id, ctx.actor_id, session_id, max_turns),
            ).fetchall()
        return [
            {"role": r["role"], "content": r["content"], "created_at": r["created_at"]}
            for r in reversed(rows)
        ]

    def upsert_long_term_fact(
        self,
        ctx: TenantContext,
        entity_key: str,
        fact_text: str,
        structured: dict[str, Any] | None = None,
    ) -> MemoryEvent:
        ns = self.namespace_for(ctx)
        now = datetime.now(timezone.utc).isoformat()
        if self.settings.app_mode == "aws":
            self._aws_client().create_event(
                memoryId=self.settings.agentcore_memory_id,
                actorId=self._aws_actor_id(ctx),
                sessionId=f"ltm-{entity_key.lower()}",
                eventTimestamp=datetime.now(timezone.utc),
                payload=[{"blob": json.dumps({"entity_key": entity_key, "fact": fact_text, "structured": structured or {}}, ensure_ascii=False)}],
            )
            return MemoryEvent(
                operation="aws_agentcore_write_long_term",
                scope=f"entity:{entity_key.lower()}",
                namespace=ns,
                summary=f"Memoria long-term sincronizzata su AgentCore Memory per '{entity_key}'.",
            )

        payload = json.dumps(structured or {}, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO long_term_memories (
                    namespace, tenant_id, project_id, actor_id, entity_key, fact_text, structured_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(namespace, entity_key) DO UPDATE SET
                    fact_text = excluded.fact_text,
                    structured_json = excluded.structured_json,
                    updated_at = excluded.updated_at
                """,
                (ns, ctx.tenant_id, ctx.project_id, ctx.actor_id, entity_key.lower(), fact_text, payload, now),
            )
            conn.commit()
        return MemoryEvent(
            operation="write_long_term",
            scope=f"entity:{entity_key.lower()}",
            namespace=ns,
            summary=f"Aggiornata memoria long-term per '{entity_key}': {fact_text}",
        )

    def retrieve_long_term_facts(
        self,
        ctx: TenantContext,
        query: str | None = None,
    ) -> list[MemoryFact]:
        ns = self.namespace_for(ctx)
        if self.settings.app_mode == "aws":
            resp = self._aws_client().retrieve_memory_records(
                memoryId=self.settings.agentcore_memory_id,
                namespace=ns,
                searchCriteria={"searchQuery": query or "preferenze cliente", "topK": 5},
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            return [
                MemoryFact(
                    namespace=ns,
                    tenant_id=ctx.tenant_id,
                    project_id=ctx.project_id,
                    actor_id=ctx.actor_id,
                    entity_key=str(rec.get("memoryRecordId", "ltm")),
                    fact_text=str(rec.get("content", {}).get("text", "")),
                    structured={},
                    updated_at=str(rec.get("createdAt", now_iso)),
                )
                for rec in resp.get("memoryRecordSummaries", [])
            ]

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM long_term_memories
                WHERE namespace = ? AND tenant_id = ? AND project_id = ? AND actor_id = ?
                ORDER BY updated_at DESC
                """,
                (ns, ctx.tenant_id, ctx.project_id, ctx.actor_id),
            ).fetchall()
        facts = [
            MemoryFact(
                namespace=r["namespace"],
                tenant_id=r["tenant_id"],
                project_id=r["project_id"],
                actor_id=r["actor_id"],
                entity_key=r["entity_key"],
                fact_text=r["fact_text"],
                structured=json.loads(r["structured_json"]),
                updated_at=r["updated_at"],
            )
            for r in rows
        ]
        if not query:
            return facts
        q_lower = query.lower()
        matched = [
            f
            for f in facts
            if f.entity_key in q_lower
            or any(token in q_lower for token in f.entity_key.split())
            or any(token in f.fact_text.lower() for token in q_lower.split() if len(token) >= 4)
        ]
        return matched or facts[:3]

    def clear_all(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        self._init_db()
