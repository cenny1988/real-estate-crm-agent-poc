# ADR-0001: Ownership Federata OpenAPI, Pubblicazione verso API Catalog e Debito AWS Production Readiness

- Stato: Accepted (D1 chiuso in Fase 2; D2-D4 aperti per deploy AWS)
- Data: 2026-12-07
- Decisori: Gennaro (Solution Architect / Platform Owner)
- Tag: api, gateway, security, aws, mcp

## Contesto

`real-estate-crm-agent-poc` (`SpaziCRM AI`) espone i contratti North-South in `infra/openapi/spazicrm-api.yaml` (OpenAPI 3.0.3 con `responseTransferMode: STREAM` su `POST /api/v1/ag-ui`) e i target East-West MCP in `infra/agentcore/gateway-targets.yaml`.

In parallelo, il dominio dimostrativo `ai-agent` è stato inserito manualmente in `apigw-catalog-mcp/sample-repo/ai-agent/` per testare la governance e la discovery live. Inoltre, il backend attuale è completo e indurito per `APP_MODE=simulated`, mentre per il primo deploy reale in `APP_MODE=aws` restano alcuni item di integrazione AWS noti emersi durante la security review.

## Driver della decisione

- **Single Source of Truth per microservizio**: ogni cambio alle rotte HTTP di `SpaziCRM AI` deve aggiornare e validare il contratto OpenAPI nella stessa PR.
- **Zero accoppiamento tra prodotti**: `real-estate-crm-agent-poc` non deve dipendere a runtime dal repo `apigw-catalog-mcp`.
- **Tracciabilità esplicita del debito tecnico**: distinguere ciò che è già production-ready in locale da ciò che va chiuso prima di attivare `APP_MODE=aws` su account AWS reale.

## Alternative considerate

| Alternativa | Pro | Contro | Costo operativo | Reversibilità |
|---|---|---|---|---|
| **A - Spostare `spazicrm-api.yaml` solo nel repo del Catalogo** | Un solo file YAML in un solo repo | Richiede 2 PR sincronizzate per ogni modifica API; rompe i contract test locali nel servizio; favorisce contract drift | Medio | Media |
| **B - Mantenere `infra/openapi/spazicrm-api.yaml` come Source of Truth nel microservizio + pubblicazione automatica in CI verso il Catalogo (Scelta)** | Parità codice-contratto verificata ad ogni commit; servizio autonomo e distribuibile; il Catalogo resta una proiezione aggregata read-only | In Fase 0 (PoC) la copia verso `sample-repo` è manuale finché non si aggiunge lo step CI | Basso | Alta |

## Decisione

Scegliamo **Alternativa B**:
1. **`infra/openapi/spazicrm-api.yaml` resta la Source of Truth** del contratto North-South di `SpaziCRM AI` all'interno di questo repository.
2. Il futuro `api-catalog-service` (Fase 2, vedi ADR-0001 di `api-gateway-catalog-mcp`) riceverà la specifica tramite **pubblicazione automatica da CI/CD** al merge/release, sostituendo la copia manuale odierna in `sample-repo/ai-agent/`.
3. Il debito tecnico verso il primo deploy reale su AWS (`APP_MODE=aws`) viene tracciato esplicitamente nei follow-up sottostanti.

## Conseguenze

- **Positive:**
  - `tests/test_gateway_contracts.py` garantisce già oggi che nessuna nuova rotta di produzione venga aggiunta senza documentazione OpenAPI e integrazione AWS API Gateway.
  - Il servizio può essere pacchettizzato, venduto o deployato in autonomia presso altri clienti senza dipendere dal catalogo centrale.
- **Negative / debito accettato:**
  - **Debito D1 (Catalog Sync - CHIUSO)**: la copia manuale dimostrativa è stata rimossa da `api-catalog-mcp-server`; la pubblicazione federata avviene tramite `uv run spazicrm publish-catalog` (`src/spazicrm/api/catalog_publisher.py`) e la GitHub Action `.github/workflows/publish-openapi-catalog.yml` verso `POST /v1/publish` di `api-catalog-service`.
  - **Debito D2 (Cognito JWT RS256)**: in `src/spazicrm/api/app.py` la verifica JWT in `APP_MODE=aws` supporta attualmente `HS256`; prima del deploy con Amazon Cognito reale va aggiunto supporto `RS256` tramite JWKS (`PyJWKClient`) e mapping claim `custom:tenant_id` / Pre-Token Generation V2.
  - **Debito D3 (AWS SigV4 East-West)**: `src/spazicrm/providers/gateway.py` invia `X-AgentCore-Context-Sig` con anti-replay `X-AgentCore-Timestamp`; prima del deploy su AgentCore Gateway reale va aggiunta la firma HTTP AWS `SigV4Auth` (`botocore.auth`) in `APP_MODE=aws`.
  - **Debito D4 (Parametrizzazione Cognito ARN in OpenAPI)**: prima dell'upload S3 per `infra/cloudformation/apigw-north-south-stack.yaml`, la pipeline di deploy deve iniettare il reale `CognitoUserPoolArn` al posto del segnaposto `PLACEHOLDER` e rimuovere/allineare la risorsa `CognitoJwtAuthorizer`.
- **Rischi e mitigazioni:**
  - *Rischio*: dimenticare di chiudere D2/D3/D4 prima di un deploy `aws`. *Mitigazione*: check CI pre-deploy che fallisce se `PLACEHOLDER` è presente nella OpenAPI esportata su S3 e suite di integration test in ambiente `staging` AWS.

## Controlli automatici

- **Già attivo (CI + locale)**:
  - `tests/test_gateway_contracts.py` verifica OpenAPI 3.0.3, parità 1:1 con le rotte di produzione FastAPI, esclusione endpoint dev-only, `responseTransferMode: STREAM` su `/api/v1/ag-ui`, parità 10 tool in `gateway-targets.yaml`, stripping estensioni AWS nel publisher e test HTTP E2E reali su `create_mcp_http_app` (`stateless_http=True`, anti-replay, RBAC).
  - `.github/workflows/publish-openapi-catalog.yml` esegue i contract test su PR/push e pubblica su `api-catalog-service` al merge su `main`.
- **Da aggiungere prima del deploy AWS**:
  - step CI che blocca il deploy AWS se `PLACEHOLDER` compare nei manifest renderizzati.

## Criteri di revisione

- Chiudere **D2, D3, D4** prima del primo deploy reale in ambiente AWS (`APP_MODE=aws`).
- Chiudere **D1** appena si avvia la Fase 1/2 di `api-catalog-service`.
- Valutare passaggio del repository da `public` a `private` appena entrano policy commerciali reali di clienti o integrazioni di produzione proprietarie.

## Riferimenti

- [infra/openapi/spazicrm-api.yaml](../../infra/openapi/spazicrm-api.yaml)
- [infra/cloudformation/apigw-north-south-stack.yaml](../../infra/cloudformation/apigw-north-south-stack.yaml)
- [infra/agentcore/gateway-targets.yaml](../../infra/agentcore/gateway-targets.yaml)
- [tests/test_gateway_contracts.py](../../tests/test_gateway_contracts.py)
- `api-catalog-mcp-server/docs/adr/0001-catalog-service-mcp-split-and-federated-openapi.md`
- `.github/workflows/publish-openapi-catalog.yml`
