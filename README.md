# SpaziCRM AI — Real Estate CRM Conversational Agent PoC

PoC enterprise-ready di agente conversazionale aziendale per un **CRM multi-tenant di vendita e affitto di spazi** (uffici, appartamenti, locali commerciali, coworking) costruito con **LangGraph**, **Amazon Bedrock** e **Amazon Bedrock AgentCore**.

Decisioni architetturali (ADR): [`doc/decisions.md`](doc/decisions.md) (ADR estesi su Notion Dev Hub `Wiki & Docs`).

## Caratteristiche principali

- **Dual-Mode (`APP_MODE=simulated | aws`)**: funziona al 100% in locale senza account AWS attivo e passa ai servizi AWS reali (Bedrock Converse, Knowledge Bases, Guardrails, AgentCore Runtime/Gateway/Memory) configurando `.env`.
- **LangGraph Single Agent predisposto per Multi-Agente (`AGENT_TOPOLOGY=single | multi`)**: toolset e nodi separati per dominio (`crm_specialist` e `policy_specialist` sotto `supervisor_router`).
- **Isolamento Multi-Tenant & Multi-Progetto (Defense-in-Depth)**: `TenantContext` (`tenant_id`, `project_id`, `actor_id`, `role`) validato lato server su CRM DB, MCP Gateway, filtri metadati Knowledge Base e namespace AgentCore Memory.
- **FinOps Billing Ledger & Margin Guard**: metering granulare per servizio AWS, **Cost-Weighted AI Credits** (`1 credit = 0,01 €` costo AWS), Model Tier Routing (`economy` vs `premium`) + Prompt Caching, Budget Cap automatico, estratto conto JSON/CSV e catena crittografica **SHA-256**.
- **Agent Evaluation Framework**: golden suite da 8 scenari con quality gate bloccanti (100% Tenant Isolation, 100% Guardrails/PII, ≥95% Tool Accuracy e Grounding).
- **API REST pronta per React**: endpoint `/api/v1/chat`, `/api/v1/crm/*`, `/api/v1/memory`, `/api/v1/traces`, `/api/v1/billing/*`, `/api/v1/evals/*` con errori RFC 9457 e `Idempotency-Key`.

## Avvio rapido (Locale — zero account AWS)

```bash
uv sync --python 3.12

# 1. Esegui tutti i 7 scenari demo (CRM, Policy RAG, Write, Memory, Guardrails, Isolamento)
uv run spazicrm demo

# 2. Testa anche la topologia multi-agente (Supervisor -> CRM / Policy Specialist)
uv run spazicrm demo --topology multi

# 3. Ispeziona Billing, Margine lordo, Margin Guard e integrità SHA-256
uv run spazicrm billing --tenant agenzia-milano

# 4. Esegui la suite di Evaluation & Quality Gates
uv run spazicrm evaluate

# 5. Chat interattiva da CLI
uv run spazicrm chat --tenant agenzia-milano --project proj-milano-uffici

# 6. Avvia API REST FastAPI (OpenAPI su http://127.0.0.1:8000/docs)
uv run spazicrm serve
```

## Server MCP Standalone (East-West)

Puoi avviare il server MCP CRM come microservizio HTTP autenticato HMAC-SHA256 (`X-AgentCore-Context-Sig`) oppure in `stdio`:

```bash
# Avvia MCP Server CRM su Streamable-HTTP (porta 8002, deny-by-default senza firma)
uv run spazicrm mcp --transport streamable-http --port 8002

# In un altro terminale, punta l'agente verso il MCP Server locale via HTTP reale
AGENTCORE_GATEWAY_URL=http://127.0.0.1:8002/mcp uv run spazicrm serve
```

## Gateway North-South & East-West (AWS)

- **North-South (AWS API Gateway REST Regional)**: specifica OpenAPI 3.0.3 in [`infra/openapi/spazicrm-api.yaml`](infra/openapi/spazicrm-api.yaml) (con `responseTransferMode: STREAM` su `POST /api/v1/ag-ui` e `BUFFERED` sugli endpoint REST) + stack CloudFormation in [`infra/cloudformation/apigw-north-south-stack.yaml`](infra/cloudformation/apigw-north-south-stack.yaml).
- **Pubblicazione federata verso `api-catalog-service`**: la OpenAPI resta Source of Truth in questo repo e viene pubblicata su `api-catalog-service` (`POST /v1/publish`, con stripping automatico delle estensioni `x-amazon-apigateway-*` per la spec pubblica) via CLI o GitHub Action (`.github/workflows/publish-openapi-catalog.yml`):
  ```bash
  CATALOG_PUBLISH_TOKEN=dev-catalog-publish-token-change-in-prod-32b uv run spazicrm publish-catalog --url http://127.0.0.1:8003 --domain ai-agent
  ```
- **East-West (AgentCore / MCP Gateway)**: manifest in [`infra/agentcore/agentcore.yaml`](infra/agentcore/agentcore.yaml) e catalogo target 10 tool CRM in [`infra/agentcore/gateway-targets.yaml`](infra/agentcore/gateway-targets.yaml).

## Test automatici

```bash
uv run pytest -v
```

## Passaggio su AWS Bedrock & AgentCore (`APP_MODE=aws`)

1. Distribuisci lo stack base in `infra/cloudformation/bedrock-spazicrm-stack.yaml` (S3 KB, Guardrail, DynamoDB Ledger, IAM Role) e carica `data/knowledge_base/*.md` nella Bedrock Knowledge Base.
2. Carica `infra/openapi/spazicrm-api.yaml` su S3 e distribuisci lo stack North-South `infra/cloudformation/apigw-north-south-stack.yaml` (AWS API Gateway Regional + Cognito Authorizer + VPC Link + UsagePlan).
3. Copia `.env.example` in `.env`, imposta `APP_MODE=aws` e inserisci gli ID delle risorse AWS (`BEDROCK_KB_ID`, `BEDROCK_GUARDRAIL_ID`, `AGENTCORE_MEMORY_ID`, `AGENTCORE_GATEWAY_URL`).
4. Installa il runtime opzionale `uv sync --extra aws-agentcore` e deploya con AgentCore CLI usando il manifest `infra/agentcore/agentcore.yaml`.
