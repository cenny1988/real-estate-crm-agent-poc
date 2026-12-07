from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_mode: Literal["simulated", "aws"] = Field(default="simulated")
    agent_topology: Literal["single", "multi"] = Field(default="single")

    crm_db_path: Path = Field(default=PROJECT_ROOT / "data" / "spazicrm.db")
    memory_db_path: Path = Field(default=PROJECT_ROOT / "data" / "agentcore_memory.db")
    kb_docs_dir: Path = Field(default=PROJECT_ROOT / "data" / "knowledge_base")
    traces_log_path: Path = Field(default=PROJECT_ROOT / "data" / "traces.jsonl")
    eval_report_path: Path = Field(default=PROJECT_ROOT / "data" / "eval_report.json")

    aws_region: str = Field(default="eu-central-1")
    bedrock_model_id: str = Field(default="eu.anthropic.claude-3-7-sonnet-20250219-v1:0")
    economy_model_id: str = Field(default="eu.amazon.nova-lite-v1:0")
    bedrock_kb_id: str = Field(default="KB_SIMULATED_SPAZICRM")
    bedrock_guardrail_id: str = Field(default="GR_SIMULATED_SPAZICRM")
    bedrock_guardrail_version: str = Field(default="1")

    agentcore_memory_id: str = Field(default="MEM_SIMULATED_SPAZICRM")
    agentcore_gateway_url: str = Field(
        default="https://gateway.bedrock-agentcore.eu-central-1.amazonaws.com/mcp"
    )
    agentcore_identity_workload_name: str = Field(default="spazicrm-agent-workload")

    auth_jwt_secret: str = Field(default="spazicrm-dev-jwt-secret-change-in-prod-32b")
    auth_jwt_issuer: str = Field(default="https://auth.spazicrm.example")
    auth_jwt_audience: str = Field(default="spazicrm-api")
    gateway_signing_secret: str = Field(default="spazicrm-dev-gateway-hmac-secret-32b")
    ledger_hmac_secret: str = Field(default="spazicrm-dev-ledger-hmac-secret-32b")

    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=8000)
    agentcore_gateway_allowed_hosts: str = Field(default="")
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"
    )

    @model_validator(mode="after")
    def validate_security_posture(self) -> "Settings":
        origins = self.cors_origin_list
        if "*" in origins:
            raise ValueError("CORS_ORIGINS non può contenere wildcard '*' con allow_credentials=True.")
        if self.app_mode == "aws":
            if self.bedrock_guardrail_version.strip().upper() == "DRAFT":
                raise ValueError("BEDROCK_GUARDRAIL_VERSION non può essere 'DRAFT' in modalità aws.")
            dev_defaults = {
                "spazicrm-dev-jwt-secret-change-in-prod-32b",
                "spazicrm-dev-gateway-hmac-secret-32b",
                "spazicrm-dev-ledger-hmac-secret-32b",
            }
            for field_name in ("auth_jwt_secret", "gateway_signing_secret", "ledger_hmac_secret"):
                secret_val = getattr(self, field_name)
                if secret_val in dev_defaults or secret_val.startswith("replace-with-") or len(secret_val) < 32:
                    raise ValueError(
                        f"Segreto '{field_name}' non sicuro o di default dev: obbligatorio un valore >= 32 caratteri in modalità aws."
                    )
        return self

    def resolve_path(self, path: Path) -> Path:
        if path.is_absolute():
            return path
        return PROJECT_ROOT / path

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def gateway_allowed_host_list(self) -> list[str]:
        return [
            host.strip().lower()
            for host in self.agentcore_gateway_allowed_hosts.split(",")
            if host.strip()
        ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
