# Piano Architetturale: North-South API Gateway & East-West MCP / AgentCore Gateway

## 1. Contesto e Obiettivo

Disaccoppiare e completare i due confini di integrazione di **SpaziCRM AI** mantenendo i **3 prodotti indipendenti** (`agent-chat-workbench`, `real-estate-crm-agent-poc`, `apigw-catalog-mcp`):

```mermaid
flowchart LR
    Client["agent-chat-workbench / Client Esterni"] --> APIGW["AWS API Gateway REST Regional\n(North-South)\nCognito JWT · WAF · Throttling"]
    APIGW -->|"BUFFERED (REST)"| Agent["SpaziCRM Agent Runtime\n(FastAPI / AgentCore Runtime)"]
    APIGW -->|"STREAM (SSE /api/v1/ag-ui)"| Agent
    Agent -->|"HTTP JSON-RPC + HMAC / SigV4\n(East-West)"| MCPGW["AgentCore Gateway / CRM MCP Server\n(Streamable-HTTP :8002)"]
    MCPGW --> DB[("CRM DB Multi-Tenant")]
    Catalog["apigw-catalog-mcp\n(Governance & Discovery)"] -. "indicizza OpenAPI 3.0.3" .-> APIGW
```

## 2. Decisioni Architetturali Confermate

1. **Scope**: entrambi i layer (North-South API Gateway + East-West MCP / AgentCore Gateway).
2. **North-South Streaming SSE**: unico **AWS API Gateway REST (Regional)** con `responseTransferMode: STREAM` su `POST /api/v1/ag-ui` (fino a 15 min di stream, 5 min idle timeout) e `BUFFERED` su tutti gli endpoint REST/CRUD.
3. **East-West Runtime & IaC**: oltre ai manifest AWS (CloudFormation + `agentcore.yaml`), rendiamo il server MCP CRM eseguibile come **servizio HTTP Streamable-HTTP autonomo e autenticato** (porta `8002`) testato end-to-end via HTTP da `AgentCoreGatewayClient`, mantenendo intatto il workflow veloce in-process (`uv run spazicrm serve`) quando `AGENTCORE_GATEWAY_URL` è vuoto.
4. **OpenAPI nel Catalogo**: specifica **OpenAPI 3.0.3** (compatibile sia con AWS API Gateway `DefinitionBody` sia con `apigw-catalog-mcp`) salvata in `real-estate-crm-agent-poc/infra/openapi/` **e** registrata come dominio di esempio in `apigw-catalog-mcp/sample-repo/ai-agent/` (con `openapi.yaml` + `raw/openapi.yaml` allineati 1:1 per passare `governance_report` senza segnalazioni).

---

## 3. Piano di Implementazione

### Milestone 1 - North-South: OpenAPI 3.0.3 + CloudFormation API Gateway (`real-estate-crm-agent-poc`)

1. **`infra/openapi/spazicrm-api.yaml`** (OpenAPI 3.0.3 canonico con estensioni AWS API Gateway):
   - Sicurezza: `cognito` (`oauth2` / `x-amazon-apigateway-authorizer` `cognito_user_pools` + `x-roles` per ogni operazione), `security: []` solo su `GET /api/v1/health`.
   - Tutti gli endpoint esposti documentati con `operationId`, `summary`, `tags`, `x-roles`, request/response schema e `ProblemDetail` RFC 9457:
     - `GET /api/v1/health` (pubblico, `BUFFERED`)
     - `POST /api/v1/chat` (`consultant`, `manager`, `admin`, `client_readonly`, `Idempotency-Key`, `BUFFERED`)
     - `POST /api/v1/ag-ui` (`consultant`, `manager`, `admin`, `client_readonly`, `text/event-stream`, **`responseTransferMode: STREAM`**)
     - `GET /api/v1/crm/properties`, `GET /api/v1/crm/leads` (`BUFFERED`)
     - `GET /api/v1/memory`, `GET /api/v1/traces` (`BUFFERED`)
     - `GET /api/v1/approvals`, `POST /api/v1/approvals/{approval_id}/decision` (`manager`, `admin`, `BUFFERED`)
     - `GET /api/v1/billing/summary`, `GET /api/v1/billing/statement` (`manager`, `admin`, `BUFFERED`)
     - `GET /api/v1/evals/latest` (`manager`, `admin`, `BUFFERED`)
     - *(Esclusi intenzionalmente dal gateway di produzione gli endpoint dev-only `simulate-usage`, `evals/run`, `evals/compare`, che in `APP_MODE=aws` restituiscono `403`.)*
   - Integrazioni `x-amazon-apigateway-integration` (`type: http_proxy`, `connectionType: VPC_LINK`, `connectionId: ${stageVariables.vpcLinkId}`).
2. **`infra/cloudformation/apigw-north-south-stack.yaml`** (nuovo stack modulare dedicato al layer North-South):
   - `AWS::ApiGateway::RestApi` (`EndpointConfiguration: REGIONAL`) con `Body` / parametri `CognitoUserPoolArn`, `VpcLinkId`, `BackendBaseUrl`, `EnvironmentName`.
   - `AWS::ApiGateway::Deployment` + `AWS::ApiGateway::Stage` con throttling (`ThrottlingBurstLimit`, `ThrottlingRateLimit`), access logging JSON su CloudWatch LogGroup (senza PII), X-Ray tracing abilitato, e `StageVariables` (`vpcLinkId`, `backendBaseUrl`).
   - `AWS::ApiGateway::UsagePlan` (esempio rate limit per piano tenant).
   - Output: `RestApiId`, `InvokeBaseUrl`, `AguiStreamUrl`.
3. **Test contratto OpenAPI (`tests/test_gateway_contracts.py`)**:
   - Valida YAML/OpenAPI 3.0.3, verifica presenza di `responseTransferMode: STREAM` su `/api/v1/ag-ui`, verifica che tutti gli endpoint di produzione di `create_app()` siano coperti (nessuna shadow API) e che gli endpoint dev-only (`simulate-usage`) non siano esposti in produzione.

### Milestone 2 - East-West: MCP Server HTTP Autenticato + AgentCore Gateway (`real-estate-crm-agent-poc`)

1. **`src/spazicrm/crm/mcp_server.py`**:
   - Aggiungere `create_mcp_http_app(settings: Settings)` (ASGI wrapper attorno a `mcp.streamable_http_app()`):
     - Intercetta ogni richiesta HTTP in ingresso sul percorso `/mcp`.
     - Verifica obbligatoria (deny-by-default) di `X-AgentCore-Context-Sig` + `X-Tenant-Id` + `X-Project-Id` + `X-Actor-Id` + `X-Actor-Role` tramite `bound_gateway_context(headers, settings.gateway_signing_secret)`.
     - Se firma assente o invalida -> risponde subito `403 application/problem+json` (RFC 9457) prima di invocare qualsiasi tool MCP.
     - Se valida -> lega `_verified_context` per la durata esatta della richiesta ASGI e resetta il `ContextVar` in `finally`.
2. **`src/spazicrm/providers/gateway.py`**:
   - Abilitare il trasporto HTTP remoto di `AgentCoreGatewayClient` anche in `APP_MODE=simulated` quando `AGENTCORE_GATEWAY_URL` punta esplicitamente a `http://127.0.0.1:...` o `http://localhost:...` (mantenendo `https://` obbligatorio in `APP_MODE=aws`!).
   - Aggiornare `_invoke_remote_mcp_gateway` per eseguire l'handshake standard MCP Streamable-HTTP (`initialize` -> `Mcp-Session-Id` -> `notifications/initialized` -> `tools/call`), con parsing sia `application/json` sia `text/event-stream` e cache della sessione per `(url, tenant, project, actor, role)` + retry singolo su `404`.
3. **`src/spazicrm/cli.py`**:
   - Estendere il comando `spazicrm mcp` con opzioni `--transport stdio|streamable-http`, `--host 127.0.0.1`, `--port 8002` per avviare facilmente il server MCP CRM autonomo in locale.
4. **`infra/agentcore/agentcore.yaml` + `infra/agentcore/gateway-targets.yaml`**:
   - Allineare i 10 tool CRM (v1 + v2: `compare_properties`, `match_leads_for_property`, `request_deal_approval`) nel manifest target di AgentCore Gateway con scope `read`/`write`, propagazione header firmati e mapping RBAC.
5. **Test E2E HTTP reali (`tests/test_gateway_contracts.py`)**:
   - Avvio in-test dell'ASGI `create_mcp_http_app` (via `httpx.ASGITransport` o server uvicorn effimero locale):
     - Chiamata senza firma o con firma alterata -> `403` RFC 9457 (deny-by-default).
     - Chiamata firmata da `AgentCoreGatewayClient` via HTTP JSON-RPC (`initialize` + `tools/call`) -> `200 OK`, dati filtrati sul solo `(tenant_id, project_id)`, `gateway_mode` remoto verificato.
     - Spoofing `tenant_id` negli argomenti del tool -> ignorato, vince sempre l'header firmato.

### Milestone 3 - Registrazione Dominio `ai-agent` nel Catalogo (`apigw-catalog-mcp`)

1. Creare in `/Users/gennaro/Documents/project/apigw-catalog-mcp/sample-repo/ai-agent/`:
   - `openapi.yaml` (documentazione completa OpenAPI 3.0.3 degli endpoint `SpaziCRM AI`, allineata alle convenzioni `sample-repo/spaces/openapi.yaml`).
   - `raw/openapi.yaml` (spec raw AWS API Gateway con `x-amazon-apigateway-integration`, `VPC_LINK`, `responseTransferMode: STREAM` su `/api/v1/ag-ui`).
2. Verificare con la suite `pytest` di `apigw-catalog-mcp` e chiamando `list_domains`, `list_apis(domain="ai-agent")`, `get_api_authorization` e `governance_report(domain="ai-agent")` (0 shadow API, 0 operazioni senza integrazione o senza descrizione).

### Milestone 4 - Documentazione, PEV Verify e Commit Incrementali

1. Aggiornare `/Users/gennaro/Documents/project/real-estate-crm-agent-poc/README.md` (sezione North-South API Gateway + East-West MCP HTTP locale opzionale sulla porta `8002`).
2. Eseguire **PEV Verify** con `reviewer` + `security-reviewer` (focus: verifica HMAC middleware ASGI, protezione `https://` in `aws`, nessun bypass di `ContextVar`, conformità CloudFormation/OpenAPI).
3. Commit e push incrementali su `real-estate-crm-agent-poc` (e, su tua conferma, anche sul repo `apigw-catalog-mcp` se ha un remote Git configurato).

---

## 4. Assunzioni e Rischi

- **Assunzione**: non modifichiamo `agent-chat-workbench` (il frontend continua a funzionare invariato via `/api/v1/*`, e in `API Gateway Catalog MCP` vedrà automaticamente il nuovo dominio `ai-agent` dopo `reload_catalog`).
- **Rischio tecnico**: la chiamata sincrona `httpx.post` dentro `AgentCoreGatewayClient` verso `create_mcp_http_app` in-process richiede gestione pulita del lifecycle ASGI (`lifespan` del `MCPServer` v2 `session_manager.run()`). Lo verificheremo nei test E2E reali su socket locale o `TestClient` + lifespan.
- **Zero commenti nuovi**: codice Python/YAML pulito senza commenti superflui (regola `no-comments`).

---

## 5. Prossimo Passo

Se approvi questo piano (**Proceed**), parto subito con **Milestone 1** (OpenAPI 3.0.3 + CloudFormation API Gateway) e **Milestone 2** (MCP HTTP autenticato + test E2E).
