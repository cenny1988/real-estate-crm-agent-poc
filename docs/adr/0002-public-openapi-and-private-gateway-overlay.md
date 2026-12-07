# ADR-0002: Separazione OpenAPI Pubblica da Gateway Overlay Privato (Zero `raw` nei Repo Pubblici)

- Stato: Proposed
- Data: 2026-12-07
- Decisori: Gennaro (Solution Architect / Platform Owner)
- Tag: api, gateway, security, openapi, aws, ci-cd

## Contesto

Attualmente `infra/openapi/spazicrm-api.yaml` è committato in un repository GitHub `public` e contiene sia il contratto API pubblico sia le estensioni AWS API Gateway (`x-amazon-apigateway-integration`, `x-amazon-apigateway-authorizer`, `x-amazon-apigateway-request-validators`, `responseTransferMode: STREAM`).

Oggi tali estensioni utilizzano esclusivamente placeholder sintetici (`${BackendHost}`, `PLACEHOLDER`), quindi non espongono infrastruttura reale. Tuttavia, in prospettiva di produzione, versionare specifiche `raw` AWS in un repository pubblico viola la separazione tra contratto applicativo e topologia infrastrutturale e aumenta il rischio di information disclosure (URI interni, ARN, VPC Link, shadow API). Inoltre Git/GitHub non supportano permessi per singolo file o cartella all'interno di un repository pubblico.

## Driver della decisione

- **Zero topologia AWS nei repo `public`**: nessun ARN, URI interno, VPC Link o resource policy deve mai entrare in un repository pubblico.
- **Single Source of Truth del contratto**: evitare di duplicare path, parametri, DTO e `x-roles` fra file diversi.
- **Guardrail automatizzati**: impedire tramite `.gitignore` e test CI il commit accidentale di estensioni `x-amazon-apigateway-*` nella specifica pubblica.
- **Compatibilità con deploy AWS e `api-catalog-service`**: mantenere intatti il deploy CloudFormation (`ImportRestApi`) e la governance `public vs raw` su storage privato.

## Alternative considerate

| Alternativa | Pro | Contro | Costo operativo | Reversibilità |
|---|---|---|---|---|
| **A - Contratto pubblico nel repo `public` + Overlay AWS privato + `.gitignore`/CI guard (Consigliata)** | Zero estensioni AWS nei repo pubblici; nessuna duplicazione di path/schemi; merge automatico in CI verso S3 privato e `api-catalog-service` | Richiede uno step di merge `public + overlay` nella pipeline di deploy AWS e l'opzione `--raw-overlay` in `publish-catalog` | Basso | Alta |
| **B - Git Submodule `private` per i file `raw`** | I `raw` restano visivamente montati nel repo locale | Peggiora la DX (`git submodule update`, conflitti SHA), richiede PAT/Deploy Key in CI, espone il nome del repo privato in `.gitmodules` | Medio | Media |
| **C - Cifratura nel repo `public` (`SOPS + AWS KMS` / `git-crypt`)** | Tutto in un solo repo | Rischio commit in chiaro senza pre-commit, diff illeggibili in PR, overhead gestione chiavi | Medio-Alto | Media |
| **D - Passare l'intero repo `real-estate-crm-agent-poc` a `private`** | Semplice e immediato per un prodotto aziendale | Perde la visibilità pubblica del repo come showcase/PoC | Molto basso | Alta |

## Decisione (Evolutiva Tracciata - Opzione A)

Quando si affronterà questa evolutiva (oppure prima di introdurre topologia AWS reale mantenendo il repo `public`):

1. **Contratto pubblico puro**: rimuovere tutte le estensioni `x-amazon-apigateway-*` da `infra/openapi/spazicrm-api.yaml`, mantenendo esclusivamente OpenAPI 3.0.3 pulita (paths, schemi, `operationId`, `summary`, `security`, `x-roles`).
2. **Overlay AWS separato e privato**: spostare le estensioni AWS (`x-amazon-apigateway-integration`, `responseTransferMode: STREAM`, VPC Link, Cognito authorizer, request validators) in un file overlay dedicato (es. `apigw-overlay.yaml`) ospitato in un repository IaC `private` o su S3 privato.
3. **Guardrail `.gitignore` e CI**:
   - aggiungere `**/raw/` e `*.apigw-overlay.yaml` a `.gitignore`;
   - aggiungere in `tests/test_gateway_contracts.py` un assert bloccante che fallisce se `x-amazon-apigateway` compare in `infra/openapi/spazicrm-api.yaml`.
4. **Publisher federato e build CloudFormation**:
   - `spazicrm publish-catalog` pubblica di default solo `public_openapi_yaml` (`raw_openapi_yaml=None`);
   - introdurre `--raw-overlay <path>` (o `--raw-openapi <export-apigw>`) per eseguire il merge in memoria in pipeline AWS private e inviare `raw_openapi_yaml` ad `api-catalog-service` (storage privato S3) e al bucket S3 privato di CloudFormation prima di `ImportRestApi`.

## Conseguenze

- **Positive:**
  - Il repository pubblico espone solo contratti API puliti e portabili.
  - Nessuna duplicazione di endpoint o schemi tra contratto pubblico e infrastruttura AWS.
  - Impossibile committare per errore file `raw` nel repo pubblico grazie a `.gitignore` + test CI.
- **Negative / compromessi:**
  - In locale, senza overlay privato, `api-catalog-service` mostra il contratto completo (`paths`, `usage`, `authorization`, `x-roles`) ma non il blocco `integration` (`response_transfer_mode`, VPC Link).
  - La pipeline di deploy AWS richiede uno step di merge in memoria prima del caricamento su S3 per `apigw-north-south-stack.yaml`.

## Controlli automatici (da introdurre con l'evolutiva)

- Test in `tests/test_gateway_contracts.py`: `"x-amazon-apigateway" not in OPENAPI_PUBLIC_TEXT`.
- Test unitario sul merge `public + overlay -> raw` che verifica la presenza di `responseTransferMode: STREAM` su `POST /api/v1/ag-ui` e `BUFFERED` sulle altre rotte.

## Criteri di revisione

- Attuare questa ADR prima di sostituire i placeholder AWS con ARN/VPC Link reali se il repository resta `public`.
- Se `real-estate-crm-agent-poc` viene convertito in repository `private` (Alternativa D), aggiornare lo stato di questa ADR a `Superseded`.

## Riferimenti

- [ADR-0001](0001-federated-openapi-ownership-and-aws-gateway-readiness.md)
- [infra/openapi/spazicrm-api.yaml](../../infra/openapi/spazicrm-api.yaml)
- [src/spazicrm/api/catalog_publisher.py](../../src/spazicrm/api/catalog_publisher.py)
- `api-catalog-service/docs/adr/0001-raw-spec-isolation-and-public-repo-policy.md`
