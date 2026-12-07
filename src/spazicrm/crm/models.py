from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

PropertyType = Literal["ufficio", "appartamento", "negozio", "coworking"]
ContractType = Literal["affitto", "vendita"]
PropertyStatus = Literal["disponibile", "in_trattativa", "locato", "venduto"]
LeadStatus = Literal["nuovo", "qualificato", "visita_fissata", "offerta", "chiuso"]
UserRole = Literal["consultant", "manager", "client_readonly", "admin"]

SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
WRITE_ALLOWED_ROLES: frozenset[str] = frozenset({"consultant", "manager", "admin"})


class TenantContext(BaseModel):
    tenant_id: str = Field(default="agenzia-milano")
    project_id: str = Field(default="proj-milano-uffici")
    actor_id: str = Field(default="consultant-luca")
    role: UserRole = Field(default="consultant")

    @field_validator("tenant_id", "project_id", "actor_id")
    @classmethod
    def validate_safe_identifier(cls, value: str) -> str:
        if not SAFE_ID_PATTERN.match(value):
            raise ValueError(f"Identificativo non valido: '{value}'.")
        return value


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
    price_eur: float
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
    security_deposit_months: int | None = None
    annual_total_cost_eur: float | None = None
    estimated_gross_yield_pct: float | None = None


class PendingApprovalRecord(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    requested_by: str
    action_type: Literal["create_discounted_deal"]
    property_id: str
    lead_id: str
    lead_name: str
    summary: str
    reason: str
    required_role: Literal["manager", "admin"] = "manager"
    payload: dict[str, object] = Field(default_factory=dict)
    status: Literal["pending", "approved", "rejected"] = "pending"
    decided_by: str | None = None
    decided_at: str | None = None
    decision_comment: str = ""
    result: dict[str, object] | None = None
    created_at: str
