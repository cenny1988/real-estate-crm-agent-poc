# Architecture

## Stack tecnico

Python `>=3.11,<3.14` (CI su 3.12 con `uv` + `hatchling`), FastAPI, Uvicorn, LangGraph (`>=0.4.0`), `langchain-aws` / `langchain-core`, `mcp` (`>=1.6.0`), Pydantic v2 + `pydantic-settings`, `boto3`, `httpx`, `PyJWT`, `PyYAML`, `Typer` + `Rich`, extra opzionale `bedrock-agentcore`.

## Layering e moduli (`src/spazicrm/`)

1. **Boundary / Transport:**
   - `api/app.py`, `api/schemas.py` - REST API North-South + AG-UI SSE.
   - `api/catalog_publisher.py` - publisher OpenAPI verso `api-catalog-service`.
   - `agentcore/runtime_app.py` - entrypoint `BedrockAgentCoreApp` (con fallback stub locale).
   - `crm/mcp_server.py` - server MCP East-West (`MCPServer` + `GatewayAuthASGIMiddleware`).
   - `cli.py` - CLI Typer `spazicrm`.
2. **Orchestrazione / Application:** `agent/graph.py` (`SpaziCRMAgentService`, `StateGraph` `single` e `multi`), `agent/state.py`, `agent/tools.py` (tool LangChain filtrati per RBAC).
3. **Domain & Persistence:** `crm/models.py`, `crm/repository.py`, `crm/database.py`, `billing/models.py`, `billing/ledger.py`.
4. **Providers dual-mode (`simulated | aws`):** `providers/llm.py` (`ModelTierRouter`, `SimulatedBedrockConverseModel`, `ChatBedrockConverse`), `providers/gateway.py` (`AgentCoreGatewayClient`), `providers/knowledge_base.py`, `providers/guardrails.py`, `providers/memory.py`, `providers/observability.py`.
5. **Quality / Evals:** `evals/dataset.py` (12 golden case), `evals/runner.py`.

## Persistenza e storage

- `data/spazicrm.db` (SQLite): tabelle `tenants`, `projects`, `properties`, `leads`, `visits`, `deals`, `pending_approvals`, `usage_ledger` (con indici su `(tenant_id, project_id)` e partial unique index su approval `pending`).
- `data/agentcore_memory.db` (SQLite in `simulated`): `session_turns` e `long_term_memories` (`UNIQUE(namespace, entity_key)`). In `aws` usa Amazon Bedrock AgentCore Memory API.
- `data/knowledge_base/*.md`: 5 documenti Markdown con frontmatter YAML (scoring locale in `simulated`; Bedrock Knowledge Bases `retrieve` con filtri `orAll/andAll` + post-check client in `aws`).
- `data/traces.jsonl` (append-only) e `data/eval_report.json` (scrittura atomica via temp file + `os.replace`).
- Stato in-memory in FastAPI: `idempotency_cache` (`OrderedDict`, max 500 entry, TTL 300s, `threading.Lock`) e `eval_run_lock`.
- CloudFormation (`bedrock-spazicrm-stack.yaml`) prevede una tabella DynamoDB `UsageBillingLedgerTable`, ma `billing/ledger.py` attualmente persiste su SQLite.

## Controlli di sicurezza

- **North-South:** `Authorization: Bearer <jwt>` verificato via PyJWT (`HS256`, claim obbligatori `exp, iss, aud, sub, tenant_id, project_id, role`). Obbligatorio in `APP_MODE=aws`; in `simulated` fallback su header `X-Tenant-Id`, `X-Project-Id`, `X-Actor-Id`, `X-Actor-Role`.
- **East-West MCP (`/mcp`):** `GatewayAuthASGIMiddleware` impone header firmati HMAC-SHA256 (`X-AgentCore-Timestamp`, `X-AgentCore-Context-Sig`, finestra anti-replay `60s`), rifiuta header duplicati, valida `(tenant_id, project_id)` su DB e lega `ContextVar` deny-by-default. In `aws` il client impone `https://`, allowlist (`*.amazonaws.com` o `AGENTCORE_GATEWAY_ALLOWED_HOSTS`) e `follow_redirects=False`.
- **Startup posture (`Settings.validate_security_posture`):** blocca CORS `*`; in `aws` blocca `BEDROCK_GUARDRAIL_VERSION=DRAFT` e segreti di default / `replace-with-*` / `< 32` char (`auth_jwt_secret`, `gateway_signing_secret`, `ledger_hmac_secret`).
- **Hardening HTTP & AI:** `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, errori RFC 9457 `application/problem+json`, sanitizzazione formula-injection CSV, normalizzazione NFKC, wrapping `<untrusted_data>` su output tool e LTM, Bedrock Guardrails (PII italiana + contextual grounding `>= 0.75`).

## Runtime e infrastruttura AWS (`infra/`)

- **Locale:** Uvicorn FastAPI (`127.0.0.1:8000`) e MCP Streamable-HTTP (`127.0.0.1:8002/mcp`).
- **AWS CloudFormation:** `apigw-north-south-stack.yaml` (API Gateway REST Regional da OpenAPI S3, Cognito authorizer, VPC Link, CloudWatch Access Logs, X-Ray, WAFv2 opzionale, UsagePlan, `STREAM` su `/api/v1/ag-ui`) e `bedrock-spazicrm-stack.yaml` (S3 KB KMS, DynamoDB ledger, Bedrock Guardrail, `AgentCoreWorkloadRole`).
- **AgentCore:** `infra/agentcore/agentcore.yaml` (microVM Python 3.12, OAuth2/IAM identity, Memory, MCP Gateway targets, OTel -> CloudWatch).
