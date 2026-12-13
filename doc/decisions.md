# Decisions

## ADR-0001: Ownership federata OpenAPI e readiness AWS API Gateway

Riferimento: [ADR - Separazione API Catalog Service da MCP Server e Ownership Federata OpenAPI](https://app.notion.com/p/4341247bcc57819bb88ff55365a5455e) su Notion Dev Hub (`Wiki & Docs`, Stato: `Implemented` con debiti D2-D4 aperti per deploy AWS, 2026-12-07).

- **Decisione:** `infra/openapi/spazicrm-api.yaml` rimane Single Source of Truth in questo repo; la pubblicazione verso `api-catalog-service` avviene automaticamente in CI (`publish-openapi-catalog.yml`) o via CLI (`spazicrm publish-catalog`) senza dipendenza runtime dal catalogo.
- **Debiti bloccanti prima del deploy AWS:**
  - **D2:** aggiungere verifica JWT Cognito `RS256`/JWKS (`PyJWKClient`) e mapping claim `custom:tenant_id` / Pre-Token Generation V2 in `src/spazicrm/api/app.py` (attualmente solo `HS256`).
  - **D3:** aggiungere firma AWS `SigV4Auth` (`botocore.auth`) sulle richieste MCP East-West in `src/spazicrm/providers/gateway.py` in `APP_MODE=aws`.
  - **D4:** sostituire `PLACEHOLDER` su `CognitoUserPoolArn` prima dell'upload S3 con check CI bloccante.

## ADR-0002: OpenAPI pubblico e overlay AWS Gateway privato

Riferimento: [ADR - Isolamento Spec raw AWS e Policy Repo Pubblici (Opzione A)](https://app.notion.com/p/4341247bcc5781cf85f5f8d3120f0b24) su Notion Dev Hub (`Wiki & Docs`, Stato: `Proposed`, 2026-12-07).

- **Decisione proposta (Opzione A):** prima di introdurre topologia AWS reale in un repo pubblico, mantenere `infra/openapi/spazicrm-api.yaml` privo di `x-amazon-apigateway-*`, spostare l'overlay AWS in repo/S3 privato (`*.apigw-overlay.yaml`), introdurre un test di contratto bloccante e aggiungere `--raw-overlay` a `spazicrm publish-catalog`. (Da superare se il repo passa a `private`.)

## Regole MUST

- **MUST** mantenere parità 1:1 tra le 14 route FastAPI di produzione e `infra/openapi/spazicrm-api.yaml` (`operationId`, `summary`, `security`), verificata da `tests/test_gateway_contracts.py`.
- **MUST** configurare `responseTransferMode: STREAM` su `POST /api/v1/ag-ui` e `BUFFERED` su tutti gli altri endpoint.
- **MUST** mantenere parità 1:1 tra i 10 tool MCP di `AgentCoreGatewayClient.list_tools_manifest()` e `infra/agentcore/gateway-targets.yaml`.
- **MUST** derivare `TenantContext` esclusivamente server-side (JWT / header firmati / AgentCore Identity), mai dagli argomenti dei tool LLM.
- **MUST** non esporre mai `owner_tax_code` o `owner_private_email` nei DTO `PropertyRecord` né nelle risposte agente.
- **MUST** fallire closed in `APP_MODE=aws` su segreti deboli/default, guardrail `DRAFT`, JWT assente, gateway URL non HTTPS/non allowlisted e route dev-only.
- **MUST** aggiornare i file canonici `/doc` a ogni modifica funzionale (gate bloccante in `doc-gate.yml` e `publish-openapi-catalog.yml`).
