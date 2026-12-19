# Dependencies

## Servizi AWS (attivi in `APP_MODE=aws`)

- **Amazon Bedrock Runtime:** Converse API (`eu.anthropic.claude-3-7-sonnet-20250219-v1:0`, `eu.amazon.nova-lite-v1:0`) e `ApplyGuardrail`.
- **Amazon Bedrock Knowledge Bases:** `bedrock-agent-runtime:retrieve` su bucket S3 cifrato KMS.
- **Amazon Bedrock AgentCore:** Runtime (`BedrockAgentCoreApp`), Memory (`create_event`, `list_events`, `retrieve_memory_records`), Gateway MCP (`AGENTCORE_GATEWAY_URL`).
- **Infra AWS (CloudFormation):** API Gateway REST Regional, Cognito User Pools, VPC Link, CloudWatch Logs, X-Ray, WAFv2 opzionale, DynamoDB `UsageBillingLedgerTable` (provisioned ma non ancora collegata in `billing/ledger.py`).

## Altri servizi e storage locali

- **`api-catalog-service`:** target solo CI/CD (`POST /v1/publish`, dominio `ai-agent`); nessuna dipendenza runtime.
- **Storage locali:** SQLite (`data/spazicrm.db`, `data/agentcore_memory.db`), Markdown KB (`data/knowledge_base/*.md`), JSONL/JSON (`data/traces.jsonl`, `data/eval_report.json`).

## Librerie principali (`pyproject.toml`)

- **Runtime:** `langgraph>=0.4.0`, `langchain-aws>=0.2.20`, `langchain-core>=0.3.50`, `boto3>=1.38.0`, `fastapi>=0.115.0`, `uvicorn[standard]>=0.34.0`, `mcp>=1.6.0`, `httpx>=0.28.0`, `pydantic>=2.10.0`, `pydantic-settings>=2.7.0`, `pyjwt>=2.10.0`, `pyyaml>=6.0.0`, `typer>=0.15.0`, `rich>=13.9.0`.
- **Extra opzionale:** `bedrock-agentcore>=0.1.0` (`--extra aws-agentcore`).
- **Dev / Test:** `pytest>=8.3.0`, `pytest-asyncio>=0.25.0`.

## CI/CD (`.github/workflows/`)

- `doc-gate.yml`: job bloccante `doc-gate` su PR (`main`, `master`, `develop`, `release/*`), push (`main`, `master`, `release/*`, tag `v*`), `workflow_call` e `workflow_dispatch`. Applica struttura chiusa `/doc` e richiede aggiornamento canonico su change di codice/config (salvo label `skip-doc-check` o trailer `Docs-Impact: none - <motivo>`).
- `publish-openapi-catalog.yml`: trigger su PR/push `main` che toccano `infra/openapi/spazicrm-api.yaml`, `src/spazicrm/api/**` o `tests/test_gateway_contracts.py` (e `workflow_dispatch`):
  1. `validate`: `uv sync --frozen --python 3.12` + `uv run pytest tests/test_gateway_contracts.py -v`.
  2. `doc-gate`: richiama `./.github/workflows/doc-gate.yml`.
  3. `publish`: `needs: [validate, doc-gate]`, gira su `main` (`environment: catalog-publish`, `concurrency` serializzata) ed esegue `spazicrm publish-catalog --domain ai-agent` se `vars.CATALOG_SERVICE_URL` è valorizzata usando `secrets.CATALOG_PUBLISH_TOKEN`.
- `sync-notion.yml`: inoltra eventi PR e push verso `cenny1988/infra-dev-hub` (`sync-notion-tasks.yml`) tramite `secrets.DEV_HUB_DISPATCH_TOKEN`.
