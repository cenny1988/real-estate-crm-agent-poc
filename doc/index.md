# real-estate-crm-agent-poc (SpaziCRM AI)

Backend conversazionale multi-tenant per CRM immobiliare commerciale/residenziale (`SpaziCRM AI`), costruito con FastAPI, LangGraph, Amazon Bedrock e Amazon Bedrock AgentCore. Funziona in modalità dual-mode (`APP_MODE=simulated|aws`) con CRM SQLite, server MCP East-West, RAG su Knowledge Base, guardrails anti-PII/prompt-injection, approvazioni HITL, ledger FinOps e suite di evaluation automatica.

## Ruolo in piattaforma

- **Bounded Context:** Real Estate CRM & Conversational AI Operations (`SpaziCRM AI`).
- **Superfici esposte:**
  - API North-South REST + AG-UI SSE (`/api/v1/*`) consumate da `agent-chat-workbench` o frontend CopilotKit/React.
  - Server MCP East-West (`/mcp` Streamable-HTTP o `stdio`) con 10 tool CRM.
  - Runtime entrypoint `BedrockAgentCoreApp` (`src/spazicrm/agentcore/runtime_app.py`).
- **Ownership contratto API:** possiede `infra/openapi/spazicrm-api.yaml` come Single Source of Truth e lo pubblica in CI/CD (`publish-openapi-catalog.yml`) o CLI (`spazicrm publish-catalog`) verso `api-catalog-service` (dominio `ai-agent`) con zero accoppiamento runtime.
- **Entità owned:** `tenants`, `projects`, `properties`, `leads`, `visits`, `deals`, `pending_approvals`, `usage_ledger`, memoria STM/LTM (`session_turns`, `long_term_memories`), `traces.jsonl`, `eval_report.json` e documenti KB in `data/knowledge_base/*.md`.
- **Struttura del repo:**
  - `src/spazicrm/` (`config.py`, `cli.py`, `api/`, `agent/`, `agentcore/`, `crm/`, `billing/`, `providers/`, `evals/`).
  - `infra/` (`openapi/spazicrm-api.yaml`, `agentcore/`, `cloudformation/`).
  - `data/` (`knowledge_base/*.md` + file runtime SQLite/JSONL/JSON in `.gitignore`).
  - `docs/adr/` (ADR-0001, ADR-0002) e `tests/` (7 moduli pytest).
  - `.github/workflows/` (`doc-gate.yml`, `publish-openapi-catalog.yml`).

| File | Contenuto |
|---|---|
| [domain.md](domain.md) | Bounded context, ubiquitous language, entità CRM/FinOps e invarianti di business |
| [architecture.md](architecture.md) | Stack Python/LangGraph/Bedrock, layering, persistenza, sicurezza e infra AWS |
| [contracts.md](contracts.md) | 14 endpoint OpenAPI + 3 dev-only, 10 tool MCP + 1 KB RAG, header auth, CLI |
| [flows.md](flows.md) | Flusso agente single/multi-agent, HITL, AG-UI SSE, MCP Gateway, publish OpenAPI ed eval |
| [dependencies.md](dependencies.md) | Servizi AWS, storage locali, librerie Python e pipeline CI/CD |
| [decisions.md](decisions.md) | ADR-0001, ADR-0002, debito pre-deploy AWS (D2-D4) e regole MUST |
| [known-pitfalls.md](known-pitfalls.md) | Trappole operative note e limiti della modalità single-process / simulated |
