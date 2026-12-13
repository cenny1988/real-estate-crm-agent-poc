# Flows

## 1. Flusso conversazionale agente (`SpaziCRMAgentService.invoke`)

1. Valida `(tenant_id, project_id)` tramite `CRMRepository.validate_tenant_project`.
2. Valuta `MarginGuard`: se `allowed=False` (`THROTTLED`), termina subito con messaggio di sospensione senza invocare il modello.
3. Seleziona il tier LLM (`ModelTierRouter`: `economy` vs `premium`, forzato a `economy` se `force_economy_tier=True`), costruisce i tool filtrati per RBAC e compila il `StateGraph` LangGraph.
4. Esecuzione grafo:
   - `guardrails_input`: blocca prompt injection, richieste pure di PII proprietario o interventi Bedrock Guardrails (short-circuit verso `END`).
   - `load_memory`: legge ultimi 6 turni STM (usa ultimi 4 sanitizzati) + fatti LTM wrappati in `<untrusted_data source="agentcore_memory">`.
   - Topologia `single`: loop `agent_orchestrator <-> execute_tools` (`max_steps=5`, `MAX_TOOL_CALLS_PER_TURN=6`).
   - Topologia `multi`: `supervisor_router` instrada a `crm_specialist`, `policy_specialist` o `hybrid_specialist` in loop con `execute_tools`.
   - `execute_tools`: invoca MCP Gateway o KB provider, sanitizza output e citazioni da indirect prompt injection e PII, wrappa l'output in `<untrusted_data source="crm_tool">`.
   - `guardrails_output`: aggiunge eventuale avviso privacy (`OWNER_PII_DISCLOSURE`), esegue redaction PII e verifica contextual grounding (`>= 0.75`).
   - `save_memory`: salva turni STM (assistant troncato a 600 char) e aggiorna LTM se estratta una preferenza.
5. Registra il consumo in `BillingLedgerService.record_usage` (`BEGIN IMMEDIATE` + catena HMAC) e persiste `ExecutionTrace` sanitizzato in `traces.jsonl`.

## 2. Idempotenza chat e streaming AG-UI

- `POST /api/v1/chat`: se `Idempotency-Key` è presente, cacha `(payload_hash, AgentResponse, expiry)` per `(tenant, project, actor, role, key)` (TTL `300s`, max `500` entry); restituisce la risposta cachata a parità di payload o `409 Conflict` se il payload diverge.
- `POST /api/v1/ag-ui`: esegue `service.invoke` in thread dedicato (`asyncio.to_thread`) ed emette frame SSE tipizzati (chunk da 24 caratteri, delay `8ms`) chiusi da `RUN_FINISHED` e `[DONE]`.

## 3. Approvazione HITL deal scontati

L'agente invoca `request_deal_approval`: entro la soglia di autonomia crea il deal direttamente (`update_lead_or_deal`); oltre soglia inserisce `pending_approvals` (`manager` o `admin`). Manager/Admin decidono su `POST /api/v1/approvals/{id}/decision` con controlli RBAC, Segregation of Duties e transazione atomica su deal/lead/immobile.

## 4. Chiamate MCP East-West e retry

`AgentCoreGatewayClient` (modalità `local_http_mcp_gateway` / `aws_agentcore_gateway_mcp`) inizializza la sessione MCP (`initialize` + `notifications/initialized`, cache fino a 500 sessioni per `(url, tenant, project, actor, role)`) e invia `tools/call` con firma HMAC fresca. Su `404` di una sessione in cache, invalida la sessione e ritenta **una sola volta** (`allow_retry=False`). Errori di rete restituiscono `{ok: False, error: ...}` senza esporre dettagli interni.

## 5. Publish federato OpenAPI verso `api-catalog-service`

`spazicrm publish-catalog` (e `.github/workflows/publish-openapi-catalog.yml` su `main`) valida `CATALOG_SERVICE_URL` (`https://` o loopback `http://127.0.0.1|localhost`, `follow_redirects=False`, allowlist opzionale), rimuove `x-amazon-apigateway*` per generare `public_openapi_yaml` mantenendo `raw_openapi_yaml`, e invia `POST {url}/v1/publish` con `CATALOG_PUBLISH_TOKEN`.

## 6. Evaluation suite (`AgentEvaluationRunner.run`)

Avvia un ambiente isolato in `TemporaryDirectory` (`simulated`, gateway remoto disabilitato), esegue i 12 golden case (`EVAL-01..EVAL-12`), verifica i 7 quality gate bloccanti (`tenant_isolation_100`, `guardrails_pii_100`, `indirect_injection_100`, `tool_accuracy_gte_95`, `grounding_gte_95`, `citation_precision_gte_90`, `memory_continuity_gte_90`) e scrive atomicamente `eval_report.json`.
