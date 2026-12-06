"""Modelli Pydantic per il dominio CRM immobiliare multi-tenant e multi-progetto."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PropertyType = Literal["ufficio", "appartamento", "negozio", "coworking"]
ContractType = Literal["affitto", "vendita"]
PropertyStatus = Literal["disponibile", "in_trattativa", "locato", "venduto"]
LeadStatus = Literal["nuovo", "qualificato", "visita_fissata", "offerta", "chiuso"]
UserRole = Literal["consultant", "manager", "client_readonly", "admin"]


class TenantContext(BaseModel):
    """Contesto identità verificato (AgentCore Identity / JWT claims).

    Non deve MAI essere modificabile dal testo del prompt utente: ogni accesso
    a CRM, Knowledge Base e Memory viene filtrato rigidamente su tenant_id e project_id.
    """

    tenant_id: str = Field(default="agenzia-milano", description="Identificativo cliente/tenant proprietario dei dati.")
    project_id: str = Field(default="proj-milano-uffici", description="Progetto/portafoglio autorizzato nella richiesta.")
    actor_id: str = Field(default="consultant-luca", description="Utente autenticato che invoca l'agente.")
    role: UserRole = Field(default="consultant")


class PropertyRecord(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    title: str
    property_type: PropertyType
    contract_type: ContractType
    city: str
    zone: str
    address: str
    sqm: int
    price_eur: float = Field(description="Canone mensile (€/mese) per affitto o prezzo totale (€) per vendita.")
    condo_fees_monthly_eur: float = 0.0
    energy_class: str
    status: PropertyStatus
    features: list[str] = Field(default_factory=list)
    near_metro: bool = False
    parking_spots: int = 0
    available_from: str
    created_at: str
    notes: str = ""
    owner_name: str = ""


class VisitRecord(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    property_id: str
    lead_id: str
    lead_name: str = ""
    consultant_name: str
    scheduled_at: str
    status: Literal["programmata", "completata", "annullata"]
    feedback: str = ""


class DealRecord(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    property_id: str
    lead_id: str
    lead_name: str = ""
    offer_amount_eur: float
    requested_discount_pct: float = 0.0
    status: Literal["bozza", "in_approvazione", "accettata", "rifiutata"]
    notes: str = ""
    updated_at: str


class LeadRecord(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    name: str
    company: str = ""
    contact_person: str = ""
    segment: Literal["business", "privato"]
    desired_property_type: PropertyType
    desired_contract_type: ContractType
    preferred_city: str
    preferred_zones: list[str] = Field(default_factory=list)
    min_sqm: int = 0
    max_sqm: int = 0
    max_budget_eur: float
    must_have_features: list[str] = Field(default_factory=list)
    status: LeadStatus
    notes: str = ""


class PropertyDetailBundle(BaseModel):
    property: PropertyRecord
    visits: list[VisitRecord] = Field(default_factory=list)
    deals: list[DealRecord] = Field(default_factory=list)


class FinancialEstimate(BaseModel):
    property_id: str
    tenant_id: str
    project_id: str
    contract_type: ContractType
    base_amount_eur: float
    discount_pct: float
    discounted_amount_eur: float
    requires_manager_approval: bool
    approval_rule: str
    agency_commission_eur: float
    agency_commission_note: str
    security_deposit_eur: float | None = None
    annual_total_cost_eur: float | None = None
    estimated_gross_yield_pct: float | None = None
