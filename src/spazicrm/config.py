"""Configurazione centralizzata dell'applicazione (dual-mode simulated / aws)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Modalità e topologia agente
    app_mode: Literal["simulated", "aws"] = Field(
        default="simulated",
        description="simulated = stack locale completo senza account AWS; aws = servizi Amazon Bedrock e AgentCore reali.",
    )
    agent_topology: Literal["single", "multi"] = Field(
        default="single",
        description="single = Single Agent avanzato; multi = Supervisor + CRM Specialist + Policy Specialist.",
    )

    # Percorsi locali
    crm_db_path: Path = Field(default=PROJECT_ROOT / "data" / "spazicrm.db")
    memory_db_path: Path = Field(default=PROJECT_ROOT / "data" / "agentcore_memory.db")
    kb_docs_dir: Path = Field(default=PROJECT_ROOT / "data" / "knowledge_base")
    traces_log_path: Path = Field(default=PROJECT_ROOT / "data" / "traces.jsonl")

    # Configurazione AWS Bedrock
    aws_region: str = Field(default="eu-central-1")
    bedrock_model_id: str = Field(default="eu.anthropic.claude-3-7-sonnet-20250219-v1:0")
    bedrock_kb_id: str = Field(default="KB_SIMULATED_SPAZICRM")
    bedrock_guardrail_id: str = Field(default="GR_SIMULATED_SPAZICRM")
    bedrock_guardrail_version: str = Field(default="1")

    # Configurazione Amazon Bedrock AgentCore
    agentcore_memory_id: str = Field(default="MEM_SIMULATED_SPAZICRM")
    agentcore_gateway_url: str = Field(
        default="https://gateway.bedrock-agentcore.eu-central-1.amazonaws.com/mcp"
    )
    agentcore_identity_workload_name: str = Field(default="spazicrm-agent-workload")

    # API server
    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=8000)
    cors_origins: str = Field(default="http://localhost:5173,http://localhost:3000")

    def resolve_path(self, path: Path) -> Path:
        if path.is_absolute():
            return path
        return PROJECT_ROOT / path

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
