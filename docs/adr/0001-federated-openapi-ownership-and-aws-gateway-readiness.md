# ADR-0001: Ownership Federata OpenAPI, Pubblicazione verso API Catalog e Debito AWS Production Readiness

- Stato: Implemented (Catalog Sync completato; restano aperti D2-D4 per deploy AWS)
- Data: 2026-12-07
- Decisori: Gennaro (Solution Architect / Platform Owner)
- Tag: api, gateway, security, aws, mcp

## Contesto

`real-estate-crm-agent-poc` (`SpaziCRM AI`) espone i contratti North-South in `infra/openapi/spazicrm-api.yaml` (OpenAPI 3.0.3) e i target East-West MCP in `infra/agentcore/gateway-targets.yaml`.

La pubblicazione verso `api-catalog-service` è stata completata in modalità federata (CLI `spazicrm publish-catalog` + GitHub Action `.github/workflows/publish-openapi-catalog.yml`), eliminando ogni copia manuale della specifica nei repository del catalogo. Il backend è completo e verificato per `APP_MODE=simulated`, mentre per il primo deploy reale in `APP_MODE=aws` restano tracciati gli item di integrazione AWS sottostanti.

## Driver della decisione

- **Single Source of Truth per microservizio**: ogni cambio alle rotte HTTP di `SpaziCRM AI` aggiorna e valida il contratto OpenAPI nella stessa PR.
- **Zero accoppiamento tra prodotti**: `real-estate-crm-agent-poc` non dipende a runtime né da `api-catalog-service` né da `api-catalog-mcp-server`.
- **Tracciabilità esplicita del debito tecnico**: distinguere ciò che è già completato in locale da ciò che va chiuso prima di attivare `APP_MODE=aws` su account AWS reale.

## Alternative considerate

| Alternativa | Pro | Contro | Costo operativo | Reversibilità |
|---|---|---|---|---|
| **A - Spostare `spazicrm-api.yaml` solo nel repo del Catalogo** | Un solo file YAML in un solo repo | Richiede 2 PR sincronizzate per ogni modifica API; rompe i contract test locali nel servizio; favorisce contract drift | Medio | Media |
| **B - Mantenere `infra/openapi/spazicrm-api.yaml` come Source of Truth nel microservizio + pubblicazione automatica in CI verso `api-catalog-service` (Scelta e Implementata)** | Parità codice-contratto verificata ad ogni commit; servizio autonomo e distribuibile; il Catalogo resta una proiezione aggregata | Richiede gestione di `CATALOG_SERVICE_URL` e `CATALOG_PUBLISH_TOKEN` nell'environment CI protetto | Basso | Alta |

## Decisione

È stata scelta e implementata l'**Alternativa B**:
1. **`infra/openapi/spazicrm-api.yaml` è la Source of Truth** del contratto North-South di `SpaziCRM AI` all'interno di questo repository.
2. `api-catalog-service` riceve la specifica tramite **pubblicazione automatica da CI/CD** (`spazicrm publish-catalog` -> `POST /v1/publish`, job `publish` su `main` con `environment: catalog-publish`).
3. Il debito tecnico verso il primo deploy reale su AWS (`APP_MODE=aws`) resta tracciato nei punti **D2-D4**.
4. L'evolutiva per separare le estensioni `x-amazon-apigateway-*` dal repo pubblico è tracciata in [ADR-0002](0002-public-openapi-and-private-gateway-overlay.md).

## Conseguenze

- **Positive:**
  - `tests/test_gateway_contracts.py` garantisce che nessuna nuova rotta di produzione venga aggiunta senza documentazione OpenAPI.
  - Il servizio può essere pacchettizzato o deployato in autonomia senza dipendere dal catalogo centrale.
- **Debito aperto (pre-deploy `APP_MODE=aws`):**
  - **Debito D2 (Cognito JWT RS256)**: in `src/spazicrm/api/app.py` la verifica JWT in `APP_MODE=aws` supporta attualmente `HS256`; prima del deploy con Amazon Cognito reale va aggiunto supporto `RS256` tramite JWKS (`PyJWKClient`) e mapping claim `custom:tenant_id` / Pre-Token Generation V2.
  - **Debito D3 (AWS SigV4 East-West)**: `src/spazicrm/providers/gateway.py` invia `X-AgentCore-Context-Sig` con anti-replay `X-AgentCore-Timestamp`; prima del deploy su AgentCore Gateway reale va aggiunta la firma HTTP AWS `SigV4Auth` (`botocore.auth`) in `APP_MODE=aws`.
  - **Debito D4 (Parametrizzazione Cognito ARN in OpenAPI)**: prima dell'upload S3 per `infra/cloudformation/apigw-north-south-stack.yaml`, la pipeline di deploy deve iniettare il reale `CognitoUserPoolArn` al posto del segnaposto `PLACEHOLDER` e allineare la risorsa `CognitoJwtAuthorizer`.
- **Rischi e mitigazioni:**
  - *Rischio*: dimenticare di chiudere D2/D3/D4 prima di un deploy `aws`. *Mitigazione*: check CI pre-deploy che fallisce se `PLACEHOLDER` è presente nei manifest esportati su S3 e suite di integration test in ambiente `staging` AWS.

## Controlli automatici

- **Attivi (CI + locale)**:
  - `tests/test_gateway_contracts.py` verifica OpenAPI 3.0.3, parità 1:1 con le rotte di produzione FastAPI, esclusione endpoint dev-only, `responseTransferMode: STREAM` su `/api/v1/ag-ui`, parità 10 tool in `gateway-targets.yaml`, publisher federato e test HTTP E2E reali su `create_mcp_http_app` (`stateless_http=True`, anti-replay, RBAC).
  - `.github/workflows/publish-openapi-catalog.yml` esegue i contract test su PR/push (`validate`) e pubblica su `api-catalog-service` al merge su `main` (`publish` con `environment: catalog-publish`).
- **Da aggiungere prima del deploy AWS**:
  - step CI che blocca il deploy AWS se `PLACEHOLDER` compare nei manifest renderizzati.

## Criteri di revisione

- Chiudere **D2, D3, D4** prima del primo deploy reale in ambiente AWS (`APP_MODE=aws`).
- Valutare l'attuazione di [ADR-0002](0002-public-openapi-and-private-gateway-overlay.md) (oppure passaggio del repo a `private`) prima di inserire topologia AWS reale o policy commerciali di clienti.

## Riferimenti

- [infra/openapi/spazicrm-api.yaml](../../infra/openapi/spazicrm-api.yaml)
- [infra/cloudformation/apigw-north-south-stack.yaml](../../infra/cloudformation/apigw-north-south-stack.yaml)
- [infra/agentcore/gateway-targets.yaml](../../infra/agentcore/gateway-targets.yaml)
- [tests/test_gateway_contracts.py](../../tests/test_gateway_contracts.py)
- [.github/workflows/publish-openapi-catalog.yml](../../.github/workflows/publish-openapi-catalog.yml)
- [ADR-0002: OpenAPI Pubblica e Gateway Overlay Privato](0002-public-openapi-and-private-gateway-overlay.md)
- `api-catalog-mcp-server/docs/adr/0001-catalog-service-mcp-split-and-federated-openapi.md`
