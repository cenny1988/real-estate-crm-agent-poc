# Domain

## Bounded Context

**Real Estate CRM & Conversational AI Operations (`SpaziCRM AI`)**, organizzato in quattro sottodomini coesi:
1. **Real Estate CRM:** inventario immobili, lead, visite, trattative/deal, stime finanziarie deterministiche, reverse matching e approvazioni HITL.
2. **Conversational Agent & RAG:** orchestrazione LangGraph (`single` / `multi`), retrieval Knowledge Base e memoria STM/LTM.
3. **Safety & Multi-Tenant Governance:** isolamento defense-in-depth per `(tenant_id, project_id, actor_id, role)` e guardrails anti-PII/prompt-injection.
4. **FinOps Metering & Evaluation:** AI Credits, Margin Guard, ledger HMAC-chained e golden evaluation suite.

## Ubiquitous Language

| Termine | Significato nel contesto |
|---|---|
| `TenantContext` | Scope identità server-side immutabile `(tenant_id, project_id, actor_id, role)` validato su `^[a-zA-Z0-9._-]{1,64}$`. |
| `UserRole` | `consultant`, `manager`, `admin`, `client_readonly`. Scrittura consentita solo a `{consultant, manager, admin}`. |
| `Property` | Immobile (`ufficio`, `appartamento`, `negozio`, `coworking`), contratto (`affitto`, `vendita`), stato (`disponibile`, `in_trattativa`, `locato`, `venduto`). |
| `Lead` | Potenziale cliente con stato `nuovo`, `qualificato`, `visita_fissata`, `offerta`, `chiuso`. |
| `Deal` | Trattativa (`bozza`, `in_approvazione`, `accettata`, `rifiutata`). |
| `PendingApproval` (HITL) | Richiesta di approvazione umana (`pending`, `approved`, `rejected`) per `action_type = create_discounted_deal`. |
| `AI Credit` | `1 credit = 0.01 EUR` costo AWS raw (minimo 1 credit/richiesta, arrotondato per eccesso). |
| `MarginGuardStatus` | `OK`, `WARNING_80`, `DOWNGRADED_ECONOMY`, `OVERAGE_ACTIVE`, `THROTTLED`. |
| `ModelTier` | `economy` (`eu.amazon.nova-lite-v1:0`) vs `premium` (`eu.anthropic.claude-3-7-sonnet-20250219-v1:0`). |
| `KB visibility` | `global_standard` (`tenant_id="*"`), `shared_tenant`, `project_private`. |

## Entità principali

- **CRM (`src/spazicrm/crm/models.py`):** `TenantContext`, `PropertyRecord` (omette intenzionalmente `owner_tax_code` e `owner_private_email` presenti in tabella `properties`), `VisitRecord`, `DealRecord`, `LeadRecord`, `PropertyDetailBundle`, `FinancialEstimate`, `PendingApprovalRecord`.
- **Billing (`src/spazicrm/billing/models.py`):** `MeteringInput`, `UsageLedgerRecord`, `MarginGuardDecision`, `BillingSummary`.
- **Agent / Eval:** `AgentState`, `AgentResponse`, `KBChunk`, `MemoryFact`, `MemoryEvent`, `ToolInvocationResult`, `GuardrailAssessment`, `ExecutionTrace`, `EvalCase`, `EvalCaseResult`, `EvalReport`, `EvalComparisonReport`.

## Invarianti e regole di dominio

- **Isolamento multi-tenant:** ogni query CRM, retrieval KB, namespace memoria (`/{tenant_id}/{project_id}/{actor_id}`) e trace è vincolato a `(tenant_id, project_id)` verificato in `projects JOIN tenants`. Campi identità passati nei tool args vengono rimossi server-side.
- **RBAC:** `client_readonly` non legge lead, storico visite/deal, trace o approvazioni né esegue tool write; `consultant` vede solo i propri trace e le proprie approvazioni; `manager` ha visibilità di progetto; `admin` può vedere tutti i progetti del tenant e il billing tenant-wide.
- **Policy sconti e commissioni:** sconto ammesso `0% - 50%`.
  - *Affitto:* `<= 5%` autonomia consultant; `5.1% - 10%` richiede `manager`; `> 10%` richiede `admin`. Provvigione: `10%` canone annuo (`ufficio`/`negozio`, deposito 3 mesi), `1` mensilità (`coworking`, deposito 2 mesi), `12%` canone annuo (residenziale, deposito 3 mesi).
  - *Vendita:* `<= 3%` autonomia consultant; `3.1% - 7%` richiede `manager`; `> 7%` richiede `admin`. Provvigione: `3.0%` se prezzo scontato `>= 500.000 EUR`, altrimenti `3.5%`.
  - Sconto effettivo = `max(requested_discount_pct, implied_discount_pct)`.
- **Approvazioni HITL (`BEGIN IMMEDIATE`):** al più una approval `pending` per `(tenant_id, project_id, property_id, lead_id)` (partial unique index); vietata se immobile non `disponibile`/`in_trattativa`, lead `chiuso` o esiste già un deal `accettata`. **Segregation of Duties:** `requested_by == actor_id` non può auto-approvare; `required_role == "admin"` non può essere decisa da `manager`. L'approvazione crea atomicamente il deal `accettata`, porta il lead a `offerta` e l'immobile `disponibile -> in_trattativa`.
- **Visite (`BEGIN IMMEDIATE`):** formato `YYYY-MM-DD HH:MM`, immobile `disponibile`/`in_trattativa`, unicità slot per `(tenant_id, project_id, property_id, scheduled_at)` con `status = 'programmata'`.
- **FinOps / Margin Guard:** cap mensile AWS = `max(15.0 EUR, monthly_fee_eur * 0.30)`, floor margine lordo `60.0%`. Piano `saas_tiered_credits`: `>= 80%` `WARNING_80`, `>= 100%` `DOWNGRADED_ECONOMY`, `>= 150%` o margine `< 60%` `THROTTLED`; piano `cost_plus`: `>= 100%` `OVERAGE_ACTIVE`. Ledger protetto da catena HMAC-SHA256 per tenant (`prev_hash` da `"GENESIS"`).
