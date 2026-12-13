# Contracts

## Endpoint HTTP North-South (`src/spazicrm/api/app.py` e `infra/openapi/spazicrm-api.yaml` v2.0.0)

### 14 Route di produzione (parità 1:1 con OpenAPI 3.0.3, errori RFC 9457 `ProblemDetail`)

| Metodo | Path | `operationId` | Ruoli / Scope | Note |
|---|---|---|---|---|
| `GET` | `/api/v1/health` | `getAgentHealth` | Pubblico (`security: []`) | `{status, app_mode, agent_topology}` |
| `POST` | `/api/v1/chat` | `invokeAgentChat` | Tutti / `spazicrm/agent.chat` | Opzionale `Idempotency-Key` (`<= 128` char) -> `AgentResponse` |
| `POST` | `/api/v1/ag-ui` | `streamAgentAgui` | Tutti / `spazicrm/agent.chat` | `text/event-stream` SSE (`responseTransferMode: STREAM`) |
| `GET` | `/api/v1/crm/properties` | `listAuthorizedProperties` | Tutti / `spazicrm/crm.read` | Query: `city`, `property_type`, `contract_type`, `status=tutti` |
| `GET` | `/api/v1/crm/leads` | `listAuthorizedLeads` | `consultant, manager, admin` / `spazicrm/crm.leads.read` | Query: `query` |
| `GET` | `/api/v1/memory` | `getAgentMemory` | Tutti / `spazicrm/agent.chat` | Query: `session_id` |
| `GET` | `/api/v1/traces` | `listExecutionTraces` | `consultant, manager, admin` / `spazicrm/observability.read` | Query: `limit` (`1..100`, default `20`) |
| `GET` | `/api/v1/traces/{trace_id}` | `getExecutionTraceById` | `consultant, manager, admin` / `spazicrm/observability.read` | `ExecutionTrace` |
| `GET` | `/api/v1/admin/tenants` | `listTenantConfiguration` | `manager, admin` / `spazicrm/admin.read` | `{items}` |
| `GET` | `/api/v1/approvals` | `listPendingApprovals` | `consultant, manager, admin` / `spazicrm/approvals.read` | Query: `limit` (`1..100`, default `50`) |
| `POST` | `/api/v1/approvals/{approval_id}/decision` | `decidePendingApproval` | `manager, admin` / `spazicrm/approvals.decide` | `{decision: approve\|reject, comment}` -> `{ok, approval}` |
| `GET` | `/api/v1/billing/summary` | `getBillingSummary` | `manager, admin` / `spazicrm/billing.read` | Query: `scope_project_only=true` |
| `GET` | `/api/v1/billing/statement` | `exportBillingStatement` | `manager, admin` / `spazicrm/billing.read` | Query: `format=json\|csv`, `scope_project_only=true` |
| `GET` | `/api/v1/evals/latest` | `getLatestEvaluationReport` | `manager, admin` / `spazicrm/evals.read` | `EvalReport` |

### 3 Route dev-only (`403` fuori da `APP_MODE=simulated`, escluse da OpenAPI)

- `POST /api/v1/billing/simulate-usage` (`admin`): `warning_80 | downgrade_economy | throttle | reset_month`.
- `POST /api/v1/evals/run` (`manager, admin`): esegue suite eval (`409` su run concorrente).
- `POST /api/v1/evals/compare` (`manager, admin`): confronto A/B `single` vs `multi` (`409` su run concorrente).

## Header di autenticazione e Gateway

- **North-South:** `Authorization: Bearer <jwt>`, opzionale `Idempotency-Key`; in `simulated` anche `X-Tenant-Id`, `X-Project-Id`, `X-Actor-Id`, `X-Actor-Role`.
- **East-West MCP (`/mcp`, JSON-RPC 2.0 Streamable-HTTP):** `X-Tenant-Id`, `X-Project-Id`, `X-Actor-Id`, `X-Actor-Role`, `X-AgentCore-Timestamp`, `X-AgentCore-Context-Sig` (HMAC-SHA256 su `tenant|project|actor|role|ts`), `X-AgentCore-Workload`, opzionale `Mcp-Session-Id`.

## Tool MCP CRM (10) e RAG (1)

Definiti in `src/spazicrm/crm/mcp_server.py` e `infra/agentcore/gateway-targets.yaml`:

- **CRM Read (tutti i ruoli, `spazicrm.crm.read`):** `search_properties`, `get_property_details`, `calculate_financial_estimate`, `compare_properties`.
- **CRM Leads Read (`consultant, manager, admin`, `spazicrm.crm.leads.read`):** `search_leads`, `get_lead_profile`, `match_leads_for_property`.
- **CRM Write (`consultant, manager, admin`, `spazicrm.crm.write`):** `schedule_visit`, `update_lead_or_deal`, `request_deal_approval`.
- **Policy / KB RAG (`agent/tools.py`, tutti i ruoli):** `search_company_knowledge_base(query, top_k=3)`.

## Eventi asincroni

Nessun evento pubblicato o consumato su message broker (SNS/SQS/Kafka). Solo streaming HTTP SSE su `POST /api/v1/ag-ui` (`RUN_STARTED`, `STEP_STARTED/FINISHED`, `TOOL_CALL_START/ARGS/RESULT/END`, `TEXT_MESSAGE_START/CONTENT/END`, `RUN_FINISHED`, `[DONE]`).

## CLI (`spazicrm`) e AgentCore Runtime

- **CLI:** `spazicrm chat`, `spazicrm demo`, `spazicrm billing`, `spazicrm evaluate`, `spazicrm serve`, `spazicrm mcp`, `spazicrm publish-catalog`, `spazicrm reset`.
- **AgentCore Runtime (`src/spazicrm/agentcore/runtime_app.py`):** `invoke(payload, context)` con `prompt`, opzionali `session_id`/`topology` e `context.identity_claims` (obbligatorio in `aws`).
