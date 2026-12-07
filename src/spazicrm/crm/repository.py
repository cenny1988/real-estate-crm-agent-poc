from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from spazicrm.crm.database import init_and_seed_db
from spazicrm.crm.models import (
    WRITE_ALLOWED_ROLES,
    DealRecord,
    FinancialEstimate,
    LeadRecord,
    PendingApprovalRecord,
    PropertyDetailBundle,
    PropertyRecord,
    TenantContext,
    VisitRecord,
)

SCHEDULE_FORMAT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}$")


class TenantAuthorizationError(PermissionError):
    pass


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class CRMRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        init_and_seed_db(self.db_path, reset=False)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def validate_tenant_project(self, ctx: TenantContext) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT p.project_id, p.display_name AS project_name,
                       t.tenant_id, t.display_name AS tenant_name,
                       t.billing_plan, t.monthly_fee_eur, t.included_credits,
                       t.credit_overage_eur, t.cost_plus_margin_pct
                FROM projects p
                JOIN tenants t ON t.tenant_id = p.tenant_id
                WHERE p.tenant_id = ? AND p.project_id = ?
                """,
                (ctx.tenant_id, ctx.project_id),
            ).fetchone()
        if not row:
            raise TenantAuthorizationError(
                f"Accesso negato: il progetto '{ctx.project_id}' non appartiene al tenant '{ctx.tenant_id}'."
            )
        return dict(row)

    def list_tenants_and_projects(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if tenant_id:
                tenants = conn.execute(
                    "SELECT * FROM tenants WHERE tenant_id = ? ORDER BY tenant_id",
                    (tenant_id,),
                ).fetchall()
                projects = conn.execute(
                    "SELECT * FROM projects WHERE tenant_id = ? ORDER BY project_id",
                    (tenant_id,),
                ).fetchall()
            else:
                tenants = conn.execute("SELECT * FROM tenants ORDER BY tenant_id").fetchall()
                projects = conn.execute("SELECT * FROM projects ORDER BY tenant_id, project_id").fetchall()
        proj_by_tenant: dict[str, list[dict[str, Any]]] = {}
        for p in projects:
            proj_by_tenant.setdefault(p["tenant_id"], []).append(dict(p))
        return [
            {**dict(t), "projects": proj_by_tenant.get(t["tenant_id"], [])}
            for t in tenants
        ]

    @staticmethod
    def _row_to_property(row: sqlite3.Row) -> PropertyRecord:
        return PropertyRecord(
            id=row["id"],
            tenant_id=row["tenant_id"],
            project_id=row["project_id"],
            title=row["title"],
            property_type=row["property_type"],
            contract_type=row["contract_type"],
            city=row["city"],
            zone=row["zone"],
            address=row["address"],
            sqm=row["sqm"],
            price_eur=row["price_eur"],
            condo_fees_monthly_eur=row["condo_fees_monthly_eur"],
            energy_class=row["energy_class"],
            status=row["status"],
            features=json.loads(row["features_json"]),
            near_metro=bool(row["near_metro"]),
            parking_spots=row["parking_spots"],
            available_from=row["available_from"],
            created_at=row["created_at"],
            notes=row["notes"],
            owner_name=row["owner_name"],
        )

    @staticmethod
    def _row_to_lead(row: sqlite3.Row) -> LeadRecord:
        return LeadRecord(
            id=row["id"],
            tenant_id=row["tenant_id"],
            project_id=row["project_id"],
            name=row["name"],
            company=row["company"],
            contact_person=row["contact_person"],
            segment=row["segment"],
            desired_property_type=row["desired_property_type"],
            desired_contract_type=row["desired_contract_type"],
            preferred_city=row["preferred_city"],
            preferred_zones=json.loads(row["preferred_zones_json"]),
            min_sqm=row["min_sqm"],
            max_sqm=row["max_sqm"],
            max_budget_eur=row["max_budget_eur"],
            must_have_features=json.loads(row["must_have_features_json"]),
            status=row["status"],
            notes=row["notes"],
        )

    def search_properties(
        self,
        ctx: TenantContext,
        *,
        property_type: str | None = None,
        contract_type: str | None = None,
        city: str | None = None,
        zone: str | None = None,
        min_sqm: int | None = None,
        max_sqm: int | None = None,
        max_price_eur: float | None = None,
        min_price_eur: float | None = None,
        required_features: list[str] | None = None,
        near_metro: bool | None = None,
        status: str | None = "disponibile",
        created_after: str | None = None,
    ) -> list[PropertyRecord]:
        self.validate_tenant_project(ctx)
        clauses: list[str] = ["tenant_id = ?", "project_id = ?"]
        params: list[Any] = [ctx.tenant_id, ctx.project_id]

        if property_type:
            clauses.append("LOWER(property_type) = LOWER(?)")
            params.append(property_type)
        if contract_type:
            clauses.append("LOWER(contract_type) = LOWER(?)")
            params.append(contract_type)
        if city:
            clauses.append("LOWER(city) = LOWER(?)")
            params.append(city)
        if zone:
            clauses.append("LOWER(zone) LIKE LOWER(?) ESCAPE '\\'")
            params.append(f"%{_escape_like(zone)}%")
        if min_sqm is not None:
            clauses.append("sqm >= ?")
            params.append(min_sqm)
        if max_sqm is not None:
            clauses.append("sqm <= ?")
            params.append(max_sqm)
        if max_price_eur is not None:
            clauses.append("price_eur <= ?")
            params.append(max_price_eur)
        if min_price_eur is not None:
            clauses.append("price_eur >= ?")
            params.append(min_price_eur)
        if near_metro is not None:
            clauses.append("near_metro = ?")
            params.append(1 if near_metro else 0)
        if status and status != "tutti":
            clauses.append("LOWER(status) = LOWER(?)")
            params.append(status)
        if created_after:
            clauses.append("created_at >= ?")
            params.append(created_after)

        sql = "SELECT * FROM properties WHERE " + " AND ".join(clauses) + " ORDER BY created_at DESC, price_eur ASC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        results = [self._row_to_property(r) for r in rows]

        if required_features:
            normalized_req = [f.strip().lower() for f in required_features if f.strip()]
            filtered: list[PropertyRecord] = []
            for prop in results:
                haystack = " ".join(prop.features + [prop.title, prop.notes]).lower()
                if all(req in haystack for req in normalized_req):
                    filtered.append(prop)
            results = filtered

        return results

    def get_property_details(
        self, ctx: TenantContext, property_id: str
    ) -> PropertyDetailBundle | None:
        self.validate_tenant_project(ctx)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM properties
                WHERE UPPER(id) = UPPER(?) AND tenant_id = ? AND project_id = ?
                """,
                (property_id, ctx.tenant_id, ctx.project_id),
            ).fetchone()
            if not row:
                return None

            prop = self._row_to_property(row)

            visit_rows = conn.execute(
                """
                SELECT v.*, l.name AS lead_name
                FROM visits v
                LEFT JOIN leads l ON l.id = v.lead_id
                  AND l.tenant_id = v.tenant_id AND l.project_id = v.project_id
                WHERE UPPER(v.property_id) = UPPER(?)
                  AND v.tenant_id = ? AND v.project_id = ?
                ORDER BY v.scheduled_at DESC
                """,
                (prop.id, ctx.tenant_id, ctx.project_id),
            ).fetchall()
            visits = [
                VisitRecord(
                    id=v["id"],
                    tenant_id=v["tenant_id"],
                    project_id=v["project_id"],
                    property_id=v["property_id"],
                    lead_id=v["lead_id"],
                    lead_name=v["lead_name"] or v["lead_id"],
                    consultant_name=v["consultant_name"],
                    scheduled_at=v["scheduled_at"],
                    status=v["status"],
                    feedback=v["feedback"],
                )
                for v in visit_rows
            ]

            deal_rows = conn.execute(
                """
                SELECT d.*, l.name AS lead_name
                FROM deals d
                LEFT JOIN leads l ON l.id = d.lead_id
                  AND l.tenant_id = d.tenant_id AND l.project_id = d.project_id
                WHERE UPPER(d.property_id) = UPPER(?)
                  AND d.tenant_id = ? AND d.project_id = ?
                ORDER BY d.updated_at DESC
                """,
                (prop.id, ctx.tenant_id, ctx.project_id),
            ).fetchall()
            deals = [
                DealRecord(
                    id=d["id"],
                    tenant_id=d["tenant_id"],
                    project_id=d["project_id"],
                    property_id=d["property_id"],
                    lead_id=d["lead_id"],
                    lead_name=d["lead_name"] or d["lead_id"],
                    offer_amount_eur=d["offer_amount_eur"],
                    requested_discount_pct=d["requested_discount_pct"],
                    status=d["status"],
                    notes=d["notes"],
                    updated_at=d["updated_at"],
                )
                for d in deal_rows
            ]

        return PropertyDetailBundle(
            property=prop,
            visits=[] if ctx.role == "client_readonly" else visits,
            deals=[] if ctx.role == "client_readonly" else deals,
        )

    def search_leads(
        self,
        ctx: TenantContext,
        *,
        query: str | None = None,
        status: str | None = None,
        city: str | None = None,
    ) -> list[LeadRecord]:
        self.validate_tenant_project(ctx)
        if ctx.role == "client_readonly":
            raise TenantAuthorizationError("Accesso negato: il ruolo client_readonly non può consultare i lead.")
        clauses: list[str] = ["tenant_id = ?", "project_id = ?"]
        params: list[Any] = [ctx.tenant_id, ctx.project_id]
        if query:
            escaped = _escape_like(query.strip())
            clauses.append(
                "(LOWER(name) LIKE LOWER(?) ESCAPE '\\' OR LOWER(company) LIKE LOWER(?) ESCAPE '\\' OR UPPER(id) = UPPER(?))"
            )
            params.extend([f"%{escaped}%", f"%{escaped}%", query.strip()])
        if status:
            clauses.append("LOWER(status) = LOWER(?)")
            params.append(status)
        if city:
            clauses.append("LOWER(preferred_city) = LOWER(?)")
            params.append(city)

        sql = "SELECT * FROM leads WHERE " + " AND ".join(clauses) + " ORDER BY id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_lead(r) for r in rows]

    def _resolve_unique_lead(self, ctx: TenantContext, lead_identifier: str) -> tuple[LeadRecord | None, str | None]:
        cleaned = lead_identifier.strip()
        if not cleaned or len(cleaned) < 2:
            return None, "Identificativo lead troppo generico o vuoto."
        leads = self.search_leads(ctx, query=cleaned)
        if not leads:
            return None, f"Lead '{lead_identifier}' non trovato nel progetto autorizzato ({ctx.project_id})."
        exact = [l for l in leads if l.id.upper() == cleaned.upper() or l.name.lower() == cleaned.lower()]
        if len(exact) == 1:
            return exact[0], None
        if len(leads) > 1:
            return None, f"Identificativo lead '{lead_identifier}' ambiguo ({len(leads)} risultati): specifica l'ID esatto."
        return leads[0], None

    def get_lead_profile(self, ctx: TenantContext, lead_identifier: str) -> dict[str, Any] | None:
        leads = self.search_leads(ctx, query=lead_identifier)
        if not leads:
            return None
        lead = leads[0]
        with self._connect() as conn:
            visit_rows = conn.execute(
                """
                SELECT * FROM visits
                WHERE lead_id = ? AND tenant_id = ? AND project_id = ?
                ORDER BY scheduled_at DESC
                """,
                (lead.id, ctx.tenant_id, ctx.project_id),
            ).fetchall()
            deal_rows = conn.execute(
                """
                SELECT * FROM deals
                WHERE lead_id = ? AND tenant_id = ? AND project_id = ?
                ORDER BY updated_at DESC
                """,
                (lead.id, ctx.tenant_id, ctx.project_id),
            ).fetchall()

        return {
            "lead": lead.model_dump(),
            "visits": [dict(r) for r in visit_rows],
            "deals": [dict(r) for r in deal_rows],
        }

    def schedule_visit(
        self,
        ctx: TenantContext,
        *,
        property_id: str,
        lead_identifier: str,
        scheduled_at: str,
        consultant_name: str = "Luca Esposito",
        notes: str = "",
    ) -> dict[str, Any]:
        if ctx.role not in WRITE_ALLOWED_ROLES:
            return {"ok": False, "error": f"Permesso negato: il ruolo '{ctx.role}' non è autorizzato a prenotare visite."}

        if not SCHEDULE_FORMAT_RE.match(scheduled_at.strip()):
            return {"ok": False, "error": "Formato data/ora non valido. Usa 'YYYY-MM-DD HH:MM'."}
        try:
            datetime.strptime(scheduled_at.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            return {"ok": False, "error": "Data/ora calendario non valida. Usa 'YYYY-MM-DD HH:MM'."}

        bundle = self.get_property_details(ctx, property_id)
        if not bundle:
            return {
                "ok": False,
                "error": f"Immobile '{property_id}' non trovato nel progetto autorizzato ({ctx.project_id}).",
            }
        if bundle.property.status not in ("disponibile", "in_trattativa"):
            return {
                "ok": False,
                "error": f"L'immobile {bundle.property.id} è in stato '{bundle.property.status}' e non è visitabile.",
            }

        lead, lead_err = self._resolve_unique_lead(ctx, lead_identifier)
        if lead_err or not lead:
            return {"ok": False, "error": lead_err}

        visit_id = f"VIS-{uuid.uuid4().hex[:8].upper()}"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conflict = conn.execute(
                """
                SELECT id FROM visits
                WHERE tenant_id = ? AND project_id = ? AND property_id = ?
                  AND scheduled_at = ? AND status = 'programmata'
                """,
                (ctx.tenant_id, ctx.project_id, bundle.property.id, scheduled_at.strip()),
            ).fetchone()
            if conflict:
                conn.rollback()
                return {
                    "ok": False,
                    "error": f"Slot {scheduled_at} già occupato per {bundle.property.id} (visita {conflict['id']}).",
                }

            conn.execute(
                """
                INSERT INTO visits (
                    id, tenant_id, project_id, property_id, lead_id,
                    consultant_name, scheduled_at, status, feedback
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'programmata', ?)
                """,
                (
                    visit_id,
                    ctx.tenant_id,
                    ctx.project_id,
                    bundle.property.id,
                    lead.id,
                    consultant_name,
                    scheduled_at.strip(),
                    notes[:500],
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "visit": {
                "id": visit_id,
                "tenant_id": ctx.tenant_id,
                "project_id": ctx.project_id,
                "property_id": bundle.property.id,
                "property_title": bundle.property.title,
                "lead_id": lead.id,
                "lead_name": lead.name,
                "consultant_name": consultant_name,
                "scheduled_at": scheduled_at.strip(),
                "status": "programmata",
                "notes": notes[:500],
            },
        }

    def update_lead_or_deal(
        self,
        ctx: TenantContext,
        *,
        lead_identifier: str,
        new_status: str | None = None,
        append_note: str | None = None,
        create_deal_property_id: str | None = None,
        offer_amount_eur: float | None = None,
        requested_discount_pct: float = 0.0,
    ) -> dict[str, Any]:
        if ctx.role not in WRITE_ALLOWED_ROLES:
            return {"ok": False, "error": f"Permesso negato: il ruolo '{ctx.role}' è in sola lettura."}

        valid_statuses = {"nuovo", "qualificato", "visita_fissata", "offerta", "chiuso"}
        lead, lead_err = self._resolve_unique_lead(ctx, lead_identifier)
        if lead_err or not lead:
            return {"ok": False, "error": lead_err}

        if new_status and new_status not in valid_statuses:
            return {
                "ok": False,
                "error": f"Stato '{new_status}' non valido. Stati ammessi: {sorted(valid_statuses)}.",
            }

        deal_bundle: PropertyDetailBundle | None = None
        if create_deal_property_id:
            deal_bundle = self.get_property_details(ctx, create_deal_property_id)
            if not deal_bundle:
                return {
                    "ok": False,
                    "error": f"Immobile '{create_deal_property_id}' non accessibile nel progetto {ctx.project_id}.",
                }
            if deal_bundle.property.status not in ("disponibile", "in_trattativa"):
                return {
                    "ok": False,
                    "error": f"Immobile '{deal_bundle.property.id}' in stato '{deal_bundle.property.status}': non è possibile registrare offerte.",
                }
            if offer_amount_eur is None or not math.isfinite(offer_amount_eur) or offer_amount_eur <= 0:
                return {"ok": False, "error": "Importo offerta (offer_amount_eur) deve essere un numero finito positivo."}
            if not math.isfinite(requested_discount_pct) or not (0.0 <= requested_discount_pct <= 50.0):
                return {"ok": False, "error": "Sconto richiesto fuori intervallo consentito (0% - 50%)."}

        updated_status = new_status or lead.status
        updated_notes = lead.notes
        if append_note:
            stamp = datetime.now().strftime("%Y-%m-%d")
            updated_notes = f"{lead.notes} | [{stamp}] {append_note[:300]}".strip(" |")

        created_deal: dict[str, Any] | None = None
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE leads SET status = ?, notes = ?
                WHERE id = ? AND tenant_id = ? AND project_id = ?
                """,
                (updated_status, updated_notes, lead.id, ctx.tenant_id, ctx.project_id),
            )
            if deal_bundle and offer_amount_eur is not None:
                deal_id = f"DEAL-{uuid.uuid4().hex[:8].upper()}"
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                base_price = deal_bundle.property.price_eur
                implied_discount_pct = (
                    max(0.0, round(((base_price - offer_amount_eur) / base_price) * 100.0, 2))
                    if base_price > 0
                    else 0.0
                )
                effective_discount_pct = max(requested_discount_pct, implied_discount_pct)
                approval_threshold = 3.0 if deal_bundle.property.contract_type == "vendita" else 5.0
                deal_status = "in_approvazione" if effective_discount_pct > approval_threshold else "bozza"
                conn.execute(
                    """
                    INSERT INTO deals (
                        id, tenant_id, project_id, property_id, lead_id,
                        offer_amount_eur, requested_discount_pct, status, notes, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        deal_id,
                        ctx.tenant_id,
                        ctx.project_id,
                        deal_bundle.property.id,
                        lead.id,
                        offer_amount_eur,
                        effective_discount_pct,
                        deal_status,
                        (append_note or "Offerta registrata da SpaziCRM AI")[:300],
                        now_str,
                    ),
                )
                created_deal = {
                    "id": deal_id,
                    "tenant_id": ctx.tenant_id,
                    "project_id": ctx.project_id,
                    "property_id": deal_bundle.property.id,
                    "lead_id": lead.id,
                    "offer_amount_eur": offer_amount_eur,
                    "requested_discount_pct": effective_discount_pct,
                    "status": deal_status,
                }
            conn.commit()
        finally:
            conn.close()

        return {
            "ok": True,
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "lead_id": lead.id,
            "lead_name": lead.name,
            "previous_status": lead.status,
            "new_status": updated_status,
            "notes": updated_notes,
            "created_deal": created_deal,
        }

    def calculate_financial_estimate(
        self,
        ctx: TenantContext,
        *,
        property_id: str,
        discount_pct: float = 0.0,
        expected_monthly_rent_eur: float | None = None,
    ) -> FinancialEstimate | dict[str, Any]:
        bundle = self.get_property_details(ctx, property_id)
        if not bundle:
            return {
                "ok": False,
                "error": f"Immobile '{property_id}' non trovato nel progetto autorizzato ({ctx.project_id}).",
            }
        prop = bundle.property

        discount_pct = max(0.0, min(discount_pct, 50.0))
        discounted = round(prop.price_eur * (1.0 - discount_pct / 100.0), 2)

        if prop.contract_type == "affitto":
            if discount_pct <= 5.0:
                requires_approval = False
                rule = "Entro soglia di autonomia consulente (≤ 5% sul primo anno)."
            elif discount_pct <= 10.0:
                requires_approval = True
                rule = "Richiede approvazione scritta del Direttore Commerciale (sconto tra 5,1% e 10% sul primo anno)."
            else:
                requires_approval = True
                rule = "Richiede approvazione eccezionale del Comitato di Direzione (sconto > 10%)."

            annual_rent = discounted * 12.0
            if prop.property_type in ("ufficio", "negozio"):
                commission = round(annual_rent * 0.10, 2)
                commission_note = "10% del canone annuo (locazione commerciale/uffici 6+6)."
                deposit_months = 3
            elif prop.property_type == "coworking":
                commission = round(discounted * 1.0, 2)
                commission_note = "1 mensilità (formula coworking flessibile)."
                deposit_months = 2
            else:
                commission = round(annual_rent * 0.12, 2)
                commission_note = "12% del canone annuo (locazione residenziale 4+4 / 3+2)."
                deposit_months = 3

            deposit = round(discounted * deposit_months, 2)
            annual_total = round((discounted + prop.condo_fees_monthly_eur) * 12.0, 2)

            return FinancialEstimate(
                property_id=prop.id,
                tenant_id=prop.tenant_id,
                project_id=prop.project_id,
                contract_type="affitto",
                base_amount_eur=prop.price_eur,
                discount_pct=discount_pct,
                discounted_amount_eur=discounted,
                requires_manager_approval=requires_approval,
                approval_rule=rule,
                agency_commission_eur=commission,
                agency_commission_note=commission_note,
                security_deposit_eur=deposit,
                security_deposit_months=deposit_months,
                annual_total_cost_eur=annual_total,
            )

        if discount_pct <= 3.0:
            requires_approval = False
            rule = "Entro soglia trattativa standard vendita (≤ 3%)."
        elif discount_pct <= 7.0:
            requires_approval = True
            rule = "Richiede autorizzazione Direttore Commerciale e accettazione scritta proprietario (3,1% - 7%)."
        else:
            requires_approval = True
            rule = "Richiede delibera proprietario e verifica Direzione (sconto vendita > 7%)."

        commission_rate = 0.03 if discounted >= 500000 else 0.035
        commission = round(discounted * commission_rate, 2)
        commission_note = f"{commission_rate * 100:.1f}% sul prezzo finale di compravendita (IVA esclusa)."
        gross_yield = None
        if expected_monthly_rent_eur and discounted > 0:
            gross_yield = round((expected_monthly_rent_eur * 12.0 / discounted) * 100.0, 2)

        return FinancialEstimate(
            property_id=prop.id,
            tenant_id=prop.tenant_id,
            project_id=prop.project_id,
            contract_type="vendita",
            base_amount_eur=prop.price_eur,
            discount_pct=discount_pct,
            discounted_amount_eur=discounted,
            requires_manager_approval=requires_approval,
            approval_rule=rule,
            agency_commission_eur=commission,
            agency_commission_note=commission_note,
            estimated_gross_yield_pct=gross_yield,
        )

    def compare_properties(
        self,
        ctx: TenantContext,
        *,
        property_ids: list[str],
        lead_identifier: str | None = None,
    ) -> dict[str, Any]:
        self.validate_tenant_project(ctx)
        rows: list[dict[str, Any]] = []
        unavailable: list[str] = []

        lead_budget: float | None = None
        lead_name: str | None = None
        if lead_identifier and ctx.role != "client_readonly":
            lead, _ = self._resolve_unique_lead(ctx, lead_identifier)
            if lead:
                lead_budget = lead.max_budget_eur
                lead_name = lead.name

        for pid in list(dict.fromkeys(p.strip().upper() for p in property_ids if p.strip()))[:6]:
            bundle = self.get_property_details(ctx, pid)
            if not bundle:
                unavailable.append(pid)
                continue
            prop = bundle.property
            annual_total = (
                round((prop.price_eur + prop.condo_fees_monthly_eur) * 12.0, 2)
                if prop.contract_type == "affitto"
                else prop.price_eur
            )
            price_per_sqm = round(prop.price_eur / prop.sqm, 2) if prop.sqm > 0 else 0.0
            latest_feedback = bundle.visits[0].feedback if bundle.visits else ""
            rows.append(
                {
                    "id": prop.id,
                    "title": prop.title,
                    "zone": prop.zone,
                    "city": prop.city,
                    "contract_type": prop.contract_type,
                    "sqm": prop.sqm,
                    "price_eur": prop.price_eur,
                    "condo_fees_monthly_eur": prop.condo_fees_monthly_eur,
                    "annual_total_cost_eur": annual_total,
                    "price_per_sqm_eur": price_per_sqm,
                    "energy_class": prop.energy_class,
                    "parking_spots": prop.parking_spots,
                    "near_metro": prop.near_metro,
                    "status": prop.status,
                    "visits_count": len(bundle.visits),
                    "latest_visit_feedback": latest_feedback,
                    "within_lead_budget": (
                        prop.price_eur <= lead_budget if lead_budget is not None else None
                    ),
                }
            )

        return {
            "ok": True,
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "lead_name": lead_name,
            "compared": rows,
            "unavailable_ids": unavailable,
        }

    def match_leads_for_property(
        self,
        ctx: TenantContext,
        *,
        property_id: str,
        limit: int = 10,
    ) -> dict[str, Any]:
        self.validate_tenant_project(ctx)
        if ctx.role == "client_readonly":
            raise TenantAuthorizationError(
                "Accesso negato: il ruolo client_readonly non può consultare i lead."
            )
        bundle = self.get_property_details(ctx, property_id)
        if not bundle:
            return {
                "ok": False,
                "found": False,
                "error": f"Immobile '{property_id}' non trovato nel progetto autorizzato ({ctx.project_id}).",
            }
        prop = bundle.property
        leads = self.search_leads(ctx)
        prop_haystack = " ".join(prop.features + [prop.title, prop.notes, prop.zone]).lower()

        scored_matches: list[dict[str, Any]] = []
        for lead in leads:
            if lead.status == "chiuso":
                continue
            score = 0
            reasons: list[str] = []
            gaps: list[str] = []

            if lead.desired_property_type == prop.property_type:
                score += 25
                reasons.append(f"tipologia {prop.property_type}")
            else:
                gaps.append(f"cerca {lead.desired_property_type}")

            if lead.desired_contract_type == prop.contract_type:
                score += 15
                reasons.append(f"contratto {prop.contract_type}")
            else:
                gaps.append(f"cerca {lead.desired_contract_type}")

            if lead.preferred_city.lower() == prop.city.lower():
                score += 15
                reasons.append(f"città {prop.city}")
            else:
                gaps.append(f"preferisce {lead.preferred_city}")

            if any(z.lower() == prop.zone.lower() for z in lead.preferred_zones):
                score += 15
                reasons.append(f"zona target {prop.zone}")

            if (lead.min_sqm == 0 or prop.sqm >= lead.min_sqm) and (
                lead.max_sqm == 0 or prop.sqm <= lead.max_sqm
            ):
                score += 15
                reasons.append(f"metratura {prop.sqm} mq in target")
            else:
                gaps.append(f"target {lead.min_sqm}-{lead.max_sqm} mq")

            if prop.price_eur <= lead.max_budget_eur:
                score += 15
                reasons.append(f"entro budget ({lead.max_budget_eur:,.0f} €)")
            else:
                gaps.append(f"budget max {lead.max_budget_eur:,.0f} €")

            matched_features = [f for f in lead.must_have_features if f.lower() in prop_haystack or (f.lower() == "vicino metro" and prop.near_metro)]
            if matched_features:
                reasons.append(f"dotazioni: {', '.join(matched_features)}")

            if score >= 55:
                scored_matches.append(
                    {
                        "lead_id": lead.id,
                        "lead_name": lead.name,
                        "lead_status": lead.status,
                        "match_score": min(100, score),
                        "reasons": reasons,
                        "gaps": gaps,
                    }
                )

        scored_matches.sort(key=lambda m: m["match_score"], reverse=True)
        bounded_limit = max(1, min(limit, 25))
        return {
            "ok": True,
            "found": True,
            "tenant_id": ctx.tenant_id,
            "project_id": ctx.project_id,
            "property": {
                "id": prop.id,
                "title": prop.title,
                "city": prop.city,
                "zone": prop.zone,
                "sqm": prop.sqm,
                "price_eur": prop.price_eur,
                "contract_type": prop.contract_type,
            },
            "matches": scored_matches[:bounded_limit],
        }

    def request_deal_approval(
        self,
        ctx: TenantContext,
        *,
        property_id: str,
        lead_identifier: str,
        discount_pct: float,
        notes: str = "",
    ) -> dict[str, Any]:
        if ctx.role not in WRITE_ALLOWED_ROLES:
            return {"ok": False, "error": f"Permesso negato: il ruolo '{ctx.role}' non può proporre offerte."}

        if not (0.0 <= discount_pct <= 50.0):
            return {"ok": False, "error": "Sconto richiesto fuori intervallo consentito (0% - 50%)."}

        est = self.calculate_financial_estimate(ctx, property_id=property_id, discount_pct=discount_pct)
        if not isinstance(est, FinancialEstimate):
            return est

        lead, lead_err = self._resolve_unique_lead(ctx, lead_identifier)
        if lead_err or not lead:
            return {"ok": False, "error": lead_err}
        if lead.status == "chiuso":
            return {"ok": False, "error": f"Impossibile proporre offerta: il lead '{lead.id}' è già chiuso."}

        bundle = self.get_property_details(ctx, est.property_id)
        if not bundle or bundle.property.status not in ("disponibile", "in_trattativa"):
            return {
                "ok": False,
                "error": f"Immobile '{est.property_id}' non disponibile per nuove proposte.",
            }

        if not est.requires_manager_approval:
            direct = self.update_lead_or_deal(
                ctx,
                lead_identifier=lead.id,
                new_status="offerta",
                append_note=notes or f"Proposta entro soglia autonomia ({discount_pct}%)",
                create_deal_property_id=est.property_id,
                offer_amount_eur=est.discounted_amount_eur,
                requested_discount_pct=discount_pct,
            )
            return {
                "ok": direct.get("ok", False),
                "requires_approval": False,
                "direct_result": direct,
            }

        required_role: Literal["manager", "admin"] = (
            "admin"
            if (
                (bundle.property.contract_type == "affitto" and est.discount_pct > 10.0)
                or (bundle.property.contract_type == "vendita" and est.discount_pct > 7.0)
            )
            else "manager"
        )
        approval_id = f"APR-{uuid.uuid4().hex[:8].upper()}"
        now_iso = datetime.now().isoformat(timespec="seconds")
        payload = {
            "property_id": est.property_id,
            "lead_id": lead.id,
            "lead_name": lead.name,
            "base_amount_eur": est.base_amount_eur,
            "discount_pct": est.discount_pct,
            "offer_amount_eur": est.discounted_amount_eur,
            "security_deposit_eur": est.security_deposit_eur,
            "agency_commission_eur": est.agency_commission_eur,
            "notes": notes[:300],
        }
        summary = (
            f"Proposta su {est.property_id} per {lead.name}: "
            f"{est.discounted_amount_eur:,.2f} € (sconto {est.discount_pct}% su {est.base_amount_eur:,.2f} €)"
        )

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            prop_row = conn.execute(
                "SELECT status FROM properties WHERE id = ? AND tenant_id = ? AND project_id = ?",
                (est.property_id, ctx.tenant_id, ctx.project_id),
            ).fetchone()
            if not prop_row or prop_row["status"] not in ("disponibile", "in_trattativa"):
                conn.rollback()
                return {
                    "ok": False,
                    "error": f"Immobile '{est.property_id}' non disponibile per nuove proposte.",
                }
            accepted_deal = conn.execute(
                "SELECT id FROM deals WHERE property_id = ? AND tenant_id = ? AND project_id = ? AND status = 'accettata' LIMIT 1",
                (est.property_id, ctx.tenant_id, ctx.project_id),
            ).fetchone()
            if accepted_deal:
                conn.rollback()
                return {
                    "ok": False,
                    "error": f"Esiste già una proposta accettata ({accepted_deal['id']}) per l'immobile '{est.property_id}'.",
                }
            existing_pending = conn.execute(
                """
                SELECT id FROM pending_approvals
                WHERE tenant_id = ? AND project_id = ? AND property_id = ? AND lead_id = ? AND status = 'pending'
                LIMIT 1
                """,
                (ctx.tenant_id, ctx.project_id, est.property_id, lead.id),
            ).fetchone()
            if existing_pending:
                conn.rollback()
                return {
                    "ok": False,
                    "error": f"Esiste già una richiesta pendente ({existing_pending['id']}) per '{est.property_id}' e '{lead.id}'.",
                }
            conn.execute(
                """
                INSERT INTO pending_approvals (
                    id, tenant_id, project_id, requested_by, action_type,
                    property_id, lead_id, lead_name, summary, reason,
                    required_role, payload_json, status, created_at
                ) VALUES (?, ?, ?, ?, 'create_discounted_deal', ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    approval_id,
                    ctx.tenant_id,
                    ctx.project_id,
                    ctx.actor_id,
                    est.property_id,
                    lead.id,
                    lead.name,
                    summary,
                    est.approval_rule,
                    required_role,
                    json.dumps(payload, ensure_ascii=False),
                    now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        record = PendingApprovalRecord(
            id=approval_id,
            tenant_id=ctx.tenant_id,
            project_id=ctx.project_id,
            requested_by=ctx.actor_id,
            action_type="create_discounted_deal",
            property_id=est.property_id,
            lead_id=lead.id,
            lead_name=lead.name,
            summary=summary,
            reason=est.approval_rule,
            required_role=required_role,
            payload=payload,
            status="pending",
            created_at=now_iso,
        )
        return {
            "ok": True,
            "requires_approval": True,
            "approval": record.model_dump(),
        }

    def list_pending_approvals(
        self,
        ctx: TenantContext,
        *,
        limit: int = 50,
    ) -> list[PendingApprovalRecord]:
        self.validate_tenant_project(ctx)
        if ctx.role not in WRITE_ALLOWED_ROLES:
            raise TenantAuthorizationError(
                f"Accesso negato: il ruolo '{ctx.role}' non può consultare le richieste di approvazione."
            )
        bounded_limit = max(1, min(limit, 100))
        with self._connect() as conn:
            if ctx.role == "consultant":
                rows = conn.execute(
                    """
                    SELECT * FROM pending_approvals
                    WHERE tenant_id = ? AND project_id = ? AND requested_by = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (ctx.tenant_id, ctx.project_id, ctx.actor_id, bounded_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM pending_approvals
                    WHERE tenant_id = ? AND project_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (ctx.tenant_id, ctx.project_id, bounded_limit),
                ).fetchall()
        return [
            PendingApprovalRecord(
                id=r["id"],
                tenant_id=r["tenant_id"],
                project_id=r["project_id"],
                requested_by=r["requested_by"],
                action_type=r["action_type"],
                property_id=r["property_id"],
                lead_id=r["lead_id"],
                lead_name=r["lead_name"],
                summary=r["summary"],
                reason=r["reason"],
                required_role=r["required_role"],
                payload=json.loads(r["payload_json"]),
                status=r["status"],
                decided_by=r["decided_by"],
                decided_at=r["decided_at"],
                decision_comment=r["decision_comment"],
                result=json.loads(r["result_json"]) if r["result_json"] else None,
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def decide_approval(
        self,
        ctx: TenantContext,
        *,
        approval_id: str,
        decision: str,
        comment: str = "",
    ) -> dict[str, Any]:
        self.validate_tenant_project(ctx)
        if ctx.role not in {"manager", "admin"}:
            return {
                "ok": False,
                "error_code": "FORBIDDEN",
                "error": f"Permesso negato: solo 'manager' o 'admin' possono approvare o rifiutare (ruolo attuale: '{ctx.role}').",
            }
        if decision not in {"approve", "reject"}:
            return {
                "ok": False,
                "error_code": "VALIDATION_ERROR",
                "error": "Decisione non valida: usa 'approve' o 'reject'.",
            }

        now_iso = datetime.now().isoformat(timespec="seconds")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM pending_approvals
                WHERE UPPER(id) = UPPER(?) AND tenant_id = ? AND project_id = ?
                """,
                (approval_id, ctx.tenant_id, ctx.project_id),
            ).fetchone()
            if not row:
                conn.rollback()
                return {
                    "ok": False,
                    "error_code": "NOT_FOUND",
                    "error": f"Richiesta di approvazione '{approval_id}' non trovata nel progetto autorizzato.",
                }
            if row["status"] != "pending":
                conn.rollback()
                return {
                    "ok": False,
                    "error_code": "CONFLICT",
                    "error": f"La richiesta '{row['id']}' è già stata elaborata (stato: {row['status']}).",
                }
            if row["required_role"] == "admin" and ctx.role != "admin":
                conn.rollback()
                return {
                    "ok": False,
                    "error_code": "FORBIDDEN",
                    "error": f"Permesso negato: la richiesta '{row['id']}' richiede approvazione con ruolo 'admin'.",
                }
            if decision == "approve" and row["requested_by"] == ctx.actor_id:
                conn.rollback()
                return {
                    "ok": False,
                    "error_code": "FORBIDDEN",
                    "error": "Segregation of Duties: chi ha creato la richiesta non può auto-approvarla.",
                }

            payload = json.loads(row["payload_json"])
            result_data: dict[str, Any] = {}
            new_status = "approved" if decision == "approve" else "rejected"

            if decision == "approve":
                prop_row = conn.execute(
                    "SELECT status FROM properties WHERE id = ? AND tenant_id = ? AND project_id = ?",
                    (payload["property_id"], ctx.tenant_id, ctx.project_id),
                ).fetchone()
                if not prop_row or prop_row["status"] not in ("disponibile", "in_trattativa"):
                    conn.rollback()
                    return {
                        "ok": False,
                        "error_code": "CONFLICT",
                        "error": f"Immobile '{payload['property_id']}' non più disponibile per approvazione.",
                    }
                lead_row = conn.execute(
                    "SELECT status FROM leads WHERE id = ? AND tenant_id = ? AND project_id = ?",
                    (payload["lead_id"], ctx.tenant_id, ctx.project_id),
                ).fetchone()
                if not lead_row or lead_row["status"] == "chiuso":
                    conn.rollback()
                    return {
                        "ok": False,
                        "error_code": "CONFLICT",
                        "error": f"Lead '{payload['lead_id']}' non più attivo per approvazione.",
                    }
                existing_accepted = conn.execute(
                    "SELECT id FROM deals WHERE property_id = ? AND tenant_id = ? AND project_id = ? AND status = 'accettata' LIMIT 1",
                    (payload["property_id"], ctx.tenant_id, ctx.project_id),
                ).fetchone()
                if existing_accepted:
                    conn.rollback()
                    return {
                        "ok": False,
                        "error_code": "CONFLICT",
                        "error": f"Esiste già un deal accettato ({existing_accepted['id']}) per l'immobile '{payload['property_id']}'.",
                    }

                deal_id = f"DEAL-{uuid.uuid4().hex[:8].upper()}"
                conn.execute(
                    """
                    INSERT INTO deals (
                        id, tenant_id, project_id, property_id, lead_id,
                        offer_amount_eur, requested_discount_pct, status, notes, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'accettata', ?, ?)
                    """,
                    (
                        deal_id,
                        ctx.tenant_id,
                        ctx.project_id,
                        payload["property_id"],
                        payload["lead_id"],
                        float(payload["offer_amount_eur"]),
                        float(payload["discount_pct"]),
                        f"Approvata da {ctx.actor_id} ({row['id']}): {comment[:200]}".strip(),
                        now_iso,
                    ),
                )
                conn.execute(
                    """
                    UPDATE leads SET status = 'offerta'
                    WHERE id = ? AND tenant_id = ? AND project_id = ?
                    """,
                    (payload["lead_id"], ctx.tenant_id, ctx.project_id),
                )
                conn.execute(
                    """
                    UPDATE properties SET status = 'in_trattativa'
                    WHERE id = ? AND tenant_id = ? AND project_id = ? AND status = 'disponibile'
                    """,
                    (payload["property_id"], ctx.tenant_id, ctx.project_id),
                )
                result_data = {
                    "deal_id": deal_id,
                    "property_id": payload["property_id"],
                    "lead_id": payload["lead_id"],
                    "offer_amount_eur": payload["offer_amount_eur"],
                    "discount_pct": payload["discount_pct"],
                    "deal_status": "accettata",
                }

            conn.execute(
                """
                UPDATE pending_approvals
                SET status = ?, decided_by = ?, decided_at = ?, decision_comment = ?, result_json = ?
                WHERE id = ? AND tenant_id = ? AND project_id = ?
                """,
                (
                    new_status,
                    ctx.actor_id,
                    now_iso,
                    comment[:300],
                    json.dumps(result_data, ensure_ascii=False),
                    row["id"],
                    ctx.tenant_id,
                    ctx.project_id,
                ),
            )
            conn.commit()
            updated_row = conn.execute(
                "SELECT * FROM pending_approvals WHERE id = ? AND tenant_id = ? AND project_id = ?",
                (row["id"], ctx.tenant_id, ctx.project_id),
            ).fetchone()
        finally:
            conn.close()

        return {
            "ok": True,
            "approval": PendingApprovalRecord(
                id=updated_row["id"],
                tenant_id=updated_row["tenant_id"],
                project_id=updated_row["project_id"],
                requested_by=updated_row["requested_by"],
                action_type=updated_row["action_type"],
                property_id=updated_row["property_id"],
                lead_id=updated_row["lead_id"],
                lead_name=updated_row["lead_name"],
                summary=updated_row["summary"],
                reason=updated_row["reason"],
                required_role=updated_row["required_role"],
                payload=json.loads(updated_row["payload_json"]),
                status=updated_row["status"],
                decided_by=updated_row["decided_by"],
                decided_at=updated_row["decided_at"],
                decision_comment=updated_row["decision_comment"],
                result=json.loads(updated_row["result_json"]) if updated_row["result_json"] else None,
                created_at=updated_row["created_at"],
            ).model_dump(),
        }
