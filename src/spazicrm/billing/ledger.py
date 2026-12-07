from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from spazicrm.billing.models import (
    BillingSummary,
    MarginGuardDecision,
    MeteringInput,
    ModelTier,
    UsageLedgerRecord,
)
from spazicrm.crm.database import init_and_seed_db

MODEL_PRICING_PER_1M_EUR: dict[ModelTier, dict[str, float]] = {
    "economy": {
        "input": 0.25,
        "cached_input": 0.05,
        "output": 1.00,
    },
    "premium": {
        "input": 2.80,
        "cached_input": 0.30,
        "output": 14.00,
    },
}

UNIT_RATES_EUR = {
    "kb_query": 0.0015,
    "guardrail_text_unit": 0.0007,
    "guardrail_grounding_check": 0.0010,
    "runtime_second": 0.00004,
    "gateway_tool_call": 0.0005,
    "memory_op": 0.0003,
    "aws_eur_per_ai_credit": 0.01,
}

MIN_GROSS_MARGIN_FLOOR_PCT = 60.0
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

LEDGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS usage_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    model_tier TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    cached_input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    tool_calls_count INTEGER NOT NULL,
    kb_queries INTEGER NOT NULL,
    guardrail_text_units INTEGER NOT NULL,
    memory_ops INTEGER NOT NULL,
    runtime_ms REAL NOT NULL,
    llm_cost_eur REAL NOT NULL,
    kb_cost_eur REAL NOT NULL,
    guardrail_cost_eur REAL NOT NULL,
    runtime_cost_eur REAL NOT NULL,
    gateway_cost_eur REAL NOT NULL,
    memory_cost_eur REAL NOT NULL,
    total_aws_cost_eur REAL NOT NULL,
    routing_and_cache_savings_eur REAL NOT NULL,
    ai_credits INTEGER NOT NULL,
    billable_eur REAL NOT NULL,
    margin_guard_status TEXT NOT NULL,
    action_summary TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    integrity_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_ledger_tenant_project
    ON usage_ledger(tenant_id, project_id, timestamp);
"""


def _current_month_start_iso() -> str:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()


def _sanitize_csv_cell(value: Any) -> Any:
    if isinstance(value, str) and value and value[0] in CSV_FORMULA_PREFIXES:
        return "'" + value
    return value


class BillingLedgerService:
    def __init__(self, db_path: Path, hmac_secret: str = "spazicrm-dev-ledger-hmac-secret-32b") -> None:
        self.db_path = db_path
        self.hmac_secret = hmac_secret
        init_and_seed_db(self.db_path, reset=False)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(LEDGER_SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _get_tenant_plan(self, tenant_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tenants WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchone()
        if row:
            return dict(row)
        return {
            "tenant_id": tenant_id,
            "display_name": tenant_id,
            "billing_plan": "saas_tiered_credits",
            "monthly_fee_eur": 290.0,
            "included_credits": 2000,
            "credit_overage_eur": 0.08,
            "cost_plus_margin_pct": 35.0,
        }

    def evaluate_margin_guard(self, tenant_id: str) -> MarginGuardDecision:
        plan = self._get_tenant_plan(tenant_id)
        monthly_fee = float(plan["monthly_fee_eur"])
        aws_budget_cap = round(max(15.0, monthly_fee * 0.30), 2)
        month_start = _current_month_start_iso()

        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(total_aws_cost_eur), 0.0) AS aws_spent,
                       COALESCE(SUM(ai_credits), 0) AS credits_used,
                       COALESCE(SUM(billable_eur), 0.0) AS var_billable
                FROM usage_ledger
                WHERE tenant_id = ? AND timestamp >= ?
                """,
                (tenant_id, month_start),
            ).fetchone()

        spent = float(row["aws_spent"])
        credits_used = int(row["credits_used"])
        var_billable = float(row["var_billable"])

        utilization_pct = round((spent / aws_budget_cap) * 100.0, 2) if aws_budget_cap > 0 else 0.0
        projected_revenue = monthly_fee + var_billable
        margin_pct = (
            round(((projected_revenue - spent) / projected_revenue) * 100.0, 2)
            if projected_revenue > 0
            else 100.0
        )

        if utilization_pct >= 100.0 or margin_pct < MIN_GROSS_MARGIN_FLOOR_PCT:
            if plan["billing_plan"] == "cost_plus":
                return MarginGuardDecision(
                    status="OVERAGE_ACTIVE",
                    allowed=True,
                    force_economy_tier=False,
                    budget_utilization_pct=utilization_pct,
                    monthly_aws_spent_eur=round(spent, 6),
                    monthly_aws_budget_eur=aws_budget_cap,
                    projected_gross_margin_pct=margin_pct,
                    message="Piano cost-plus attivo: il consumo AWS extra viene ribaltato con margine contrattuale.",
                )
            if margin_pct < MIN_GROSS_MARGIN_FLOOR_PCT or utilization_pct >= 150.0:
                return MarginGuardDecision(
                    status="THROTTLED",
                    allowed=False,
                    force_economy_tier=True,
                    budget_utilization_pct=utilization_pct,
                    monthly_aws_spent_eur=round(spent, 6),
                    monthly_aws_budget_eur=aws_budget_cap,
                    projected_gross_margin_pct=margin_pct,
                    message="Soglia margine minimo o budget AWS mensile superata: ricarica AI Credits richiesta.",
                )
            return MarginGuardDecision(
                status="DOWNGRADED_ECONOMY",
                allowed=True,
                force_economy_tier=True,
                budget_utilization_pct=utilization_pct,
                monthly_aws_spent_eur=round(spent, 6),
                monthly_aws_budget_eur=aws_budget_cap,
                projected_gross_margin_pct=margin_pct,
                message="Budget AWS mensile raggiunto: downgrade automatico al tier Economy per proteggere il margine.",
            )

        if utilization_pct >= 80.0:
            return MarginGuardDecision(
                status="WARNING_80",
                allowed=True,
                force_economy_tier=False,
                budget_utilization_pct=utilization_pct,
                monthly_aws_spent_eur=round(spent, 6),
                monthly_aws_budget_eur=aws_budget_cap,
                projected_gross_margin_pct=margin_pct,
                message="Attenzione: superato l'80% del budget AWS mensile allocato al tenant.",
            )

        return MarginGuardDecision(
            status="OK",
            allowed=True,
            force_economy_tier=False,
            budget_utilization_pct=utilization_pct,
            monthly_aws_spent_eur=round(spent, 6),
            monthly_aws_budget_eur=aws_budget_cap,
            projected_gross_margin_pct=margin_pct,
            message="Consumi entro soglia di sicurezza del margine.",
        )

    def _compute_hash(self, payload: dict[str, Any], prev_hash: str) -> str:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        message = f"{prev_hash}|{canonical}".encode("utf-8")
        return hmac.new(self.hmac_secret.encode("utf-8"), message, hashlib.sha256).hexdigest()

    @staticmethod
    def _hash_payload_from_fields(fields: dict[str, Any]) -> dict[str, Any]:
        return {
            "timestamp": fields["timestamp"],
            "trace_id": fields["trace_id"],
            "tenant_id": fields["tenant_id"],
            "project_id": fields["project_id"],
            "actor_id": fields["actor_id"],
            "model_id": fields["model_id"],
            "model_tier": fields["model_tier"],
            "input_tokens": int(fields["input_tokens"]),
            "cached_input_tokens": int(fields["cached_input_tokens"]),
            "output_tokens": int(fields["output_tokens"]),
            "tool_calls_count": int(fields["tool_calls_count"]),
            "kb_queries": int(fields["kb_queries"]),
            "guardrail_text_units": int(fields["guardrail_text_units"]),
            "memory_ops": int(fields["memory_ops"]),
            "runtime_ms": round(float(fields["runtime_ms"]), 2),
            "total_aws_cost_eur": round(float(fields["total_aws_cost_eur"]), 6),
            "ai_credits": int(fields["ai_credits"]),
            "billable_eur": round(float(fields["billable_eur"]), 6),
            "margin_guard_status": fields["margin_guard_status"],
            "action_summary": fields["action_summary"],
        }

    def _insert_usage_on_conn(
        self,
        conn: sqlite3.Connection,
        plan: dict[str, Any],
        item: MeteringInput,
    ) -> UsageLedgerRecord:
        tier_rates = MODEL_PRICING_PER_1M_EUR[item.model_tier]
        prem_rates = MODEL_PRICING_PER_1M_EUR["premium"]

        uncached_in = max(0, item.input_tokens - item.cached_input_tokens)
        llm_cost = (
            (uncached_in / 1_000_000) * tier_rates["input"]
            + (item.cached_input_tokens / 1_000_000) * tier_rates["cached_input"]
            + (item.output_tokens / 1_000_000) * tier_rates["output"]
        )
        baseline_premium_no_cache = (
            (item.input_tokens / 1_000_000) * prem_rates["input"]
            + (item.output_tokens / 1_000_000) * prem_rates["output"]
        )
        savings_eur = max(0.0, baseline_premium_no_cache - llm_cost)

        kb_cost = item.kb_queries * UNIT_RATES_EUR["kb_query"]
        guardrail_cost = (
            item.guardrail_text_units * UNIT_RATES_EUR["guardrail_text_unit"]
            + item.guardrail_grounding_checks * UNIT_RATES_EUR["guardrail_grounding_check"]
        )
        runtime_cost = (item.runtime_ms / 1000.0) * UNIT_RATES_EUR["runtime_second"]
        gateway_cost = item.tool_calls_count * UNIT_RATES_EUR["gateway_tool_call"]
        memory_cost = item.memory_ops * UNIT_RATES_EUR["memory_op"]

        total_aws = llm_cost + kb_cost + guardrail_cost + runtime_cost + gateway_cost + memory_cost
        ai_credits = max(1, math.ceil(total_aws / UNIT_RATES_EUR["aws_eur_per_ai_credit"]))

        timestamp = datetime.now(timezone.utc).isoformat()
        month_start = _current_month_start_iso()

        prev_row = conn.execute(
            "SELECT integrity_hash FROM usage_ledger WHERE tenant_id = ? ORDER BY id DESC LIMIT 1",
            (item.tenant_id,),
        ).fetchone()
        prev_hash = prev_row["integrity_hash"] if prev_row else "GENESIS"

        if plan["billing_plan"] == "cost_plus":
            margin_mult = 1.0 + float(plan["cost_plus_margin_pct"]) / 100.0
            billable = round(total_aws * margin_mult, 6)
        else:
            month_credits_row = conn.execute(
                """
                SELECT COALESCE(SUM(ai_credits), 0) AS used
                FROM usage_ledger
                WHERE tenant_id = ? AND timestamp >= ?
                """,
                (item.tenant_id, month_start),
            ).fetchone()
            used_before = int(month_credits_row["used"])
            included = int(plan["included_credits"])
            overage_for_row = max(0, (used_before + ai_credits) - max(used_before, included))
            billable = round(overage_for_row * float(plan["credit_overage_eur"]), 6)

        hash_fields = {
            "timestamp": timestamp,
            "trace_id": item.trace_id,
            "tenant_id": item.tenant_id,
            "project_id": item.project_id,
            "actor_id": item.actor_id,
            "model_id": item.model_id,
            "model_tier": item.model_tier,
            "input_tokens": item.input_tokens,
            "cached_input_tokens": item.cached_input_tokens,
            "output_tokens": item.output_tokens,
            "tool_calls_count": item.tool_calls_count,
            "kb_queries": item.kb_queries,
            "guardrail_text_units": item.guardrail_text_units,
            "memory_ops": item.memory_ops,
            "runtime_ms": round(item.runtime_ms, 2),
            "total_aws_cost_eur": round(total_aws, 6),
            "ai_credits": ai_credits,
            "billable_eur": billable,
            "margin_guard_status": item.margin_guard_status,
            "action_summary": item.action_summary,
        }
        integrity_hash = self._compute_hash(self._hash_payload_from_fields(hash_fields), prev_hash)

        cur = conn.execute(
            """
            INSERT INTO usage_ledger (
                timestamp, trace_id, tenant_id, project_id, actor_id, session_id,
                model_id, model_tier, input_tokens, cached_input_tokens, output_tokens,
                tool_calls_count, kb_queries, guardrail_text_units, memory_ops, runtime_ms,
                llm_cost_eur, kb_cost_eur, guardrail_cost_eur, runtime_cost_eur,
                gateway_cost_eur, memory_cost_eur, total_aws_cost_eur,
                routing_and_cache_savings_eur, ai_credits, billable_eur,
                margin_guard_status, action_summary, prev_hash, integrity_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timestamp,
                item.trace_id,
                item.tenant_id,
                item.project_id,
                item.actor_id,
                item.session_id,
                item.model_id,
                item.model_tier,
                item.input_tokens,
                item.cached_input_tokens,
                item.output_tokens,
                item.tool_calls_count,
                item.kb_queries,
                item.guardrail_text_units,
                item.memory_ops,
                round(item.runtime_ms, 2),
                round(llm_cost, 6),
                round(kb_cost, 6),
                round(guardrail_cost, 6),
                round(runtime_cost, 6),
                round(gateway_cost, 6),
                round(memory_cost, 6),
                round(total_aws, 6),
                round(savings_eur, 6),
                ai_credits,
                billable,
                item.margin_guard_status,
                item.action_summary,
                prev_hash,
                integrity_hash,
            ),
        )
        row = conn.execute("SELECT * FROM usage_ledger WHERE id = ?", (cur.lastrowid,)).fetchone()
        return UsageLedgerRecord(**dict(row))

    def record_usage(self, item: MeteringInput) -> UsageLedgerRecord:
        plan = self._get_tenant_plan(item.tenant_id)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            record = self._insert_usage_on_conn(conn, plan, item)
            conn.commit()
        finally:
            conn.close()
        return record

    def verify_chain_integrity(self, tenant_id: str) -> bool:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM usage_ledger WHERE tenant_id = ? ORDER BY id ASC",
                (tenant_id,),
            ).fetchall()
        expected_prev = "GENESIS"
        for r in rows:
            if r["prev_hash"] != expected_prev:
                return False
            payload = self._hash_payload_from_fields(dict(r))
            computed = self._compute_hash(payload, expected_prev)
            if not hmac.compare_digest(computed, r["integrity_hash"]):
                return False
            expected_prev = r["integrity_hash"]
        return True

    def list_statement_rows(
        self,
        tenant_id: str,
        project_id: str | None = None,
        limit: int = 200,
        current_month_only: bool = False,
    ) -> list[UsageLedgerRecord]:
        clauses = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if current_month_only:
            clauses.append("timestamp >= ?")
            params.append(_current_month_start_iso())
        sql = "SELECT * FROM usage_ledger WHERE " + " AND ".join(clauses) + " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [UsageLedgerRecord(**dict(r)) for r in rows]

    def export_statement_csv(self, tenant_id: str, project_id: str | None = None) -> str:
        rows = self.list_statement_rows(tenant_id, project_id=project_id, limit=5000)
        buffer = io.StringIO()
        fieldnames = [
            "id",
            "timestamp",
            "trace_id",
            "tenant_id",
            "project_id",
            "actor_id",
            "model_tier",
            "model_id",
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "tool_calls_count",
            "kb_queries",
            "total_aws_cost_eur",
            "ai_credits",
            "billable_eur",
            "margin_guard_status",
            "action_summary",
            "integrity_hash",
        ]
        writer = csv.DictWriter(buffer, fieldnames=fieldnames)
        writer.writeheader()
        for rec in reversed(rows):
            data = rec.model_dump()
            writer.writerow({k: _sanitize_csv_cell(data[k]) for k in fieldnames})
        return buffer.getvalue()

    def get_summary(
        self,
        tenant_id: str,
        project_id: str | None = None,
    ) -> BillingSummary:
        plan = self._get_tenant_plan(tenant_id)
        rows = self.list_statement_rows(
            tenant_id,
            project_id=project_id,
            limit=10000,
            current_month_only=True,
        )

        total_in = sum(r.input_tokens for r in rows)
        total_cached = sum(r.cached_input_tokens for r in rows)
        total_out = sum(r.output_tokens for r in rows)
        total_tools = sum(r.tool_calls_count for r in rows)
        total_kb = sum(r.kb_queries for r in rows)
        total_credits = sum(r.ai_credits for r in rows)
        total_savings = round(sum(r.routing_and_cache_savings_eur for r in rows), 6)

        breakdown = {
            "bedrock_fm": round(sum(r.llm_cost_eur for r in rows), 6),
            "bedrock_kb": round(sum(r.kb_cost_eur for r in rows), 6),
            "bedrock_guardrails": round(sum(r.guardrail_cost_eur for r in rows), 6),
            "agentcore_runtime": round(sum(r.runtime_cost_eur for r in rows), 6),
            "agentcore_gateway": round(sum(r.gateway_cost_eur for r in rows), 6),
            "agentcore_memory": round(sum(r.memory_cost_eur for r in rows), 6),
        }
        total_aws = round(sum(r.total_aws_cost_eur for r in rows), 6)

        monthly_fee = float(plan["monthly_fee_eur"])
        included_credits = int(plan["included_credits"])
        overage_rate = float(plan["credit_overage_eur"])
        margin_pct_cfg = float(plan["cost_plus_margin_pct"])

        variable_billable = round(sum(r.billable_eur for r in rows), 6)
        if plan["billing_plan"] == "cost_plus":
            overage_credits = 0
        elif project_id and overage_rate > 0:
            overage_credits = round(variable_billable / overage_rate)
        else:
            overage_credits = max(0, total_credits - included_credits)

        total_invoice = round(monthly_fee + variable_billable, 4)
        gross_margin_eur = round(total_invoice - total_aws, 4)
        gross_margin_pct = round((gross_margin_eur / total_invoice) * 100.0, 2) if total_invoice > 0 else 100.0

        proj_agg: dict[str, dict[str, Any]] = {}
        actor_agg: dict[str, dict[str, Any]] = {}
        for r in rows:
            p = proj_agg.setdefault(
                r.project_id,
                {"project_id": r.project_id, "requests": 0, "ai_credits": 0, "aws_cost_eur": 0.0},
            )
            p["requests"] += 1
            p["ai_credits"] += r.ai_credits
            p["aws_cost_eur"] = round(p["aws_cost_eur"] + r.total_aws_cost_eur, 6)

            a = actor_agg.setdefault(
                r.actor_id,
                {"actor_id": r.actor_id, "requests": 0, "ai_credits": 0, "aws_cost_eur": 0.0},
            )
            a["requests"] += 1
            a["ai_credits"] += r.ai_credits
            a["aws_cost_eur"] = round(a["aws_cost_eur"] + r.total_aws_cost_eur, 6)

        return BillingSummary(
            tenant_id=tenant_id,
            tenant_name=str(plan["display_name"]),
            project_id=project_id,
            billing_plan=str(plan["billing_plan"]),
            monthly_fee_eur=monthly_fee,
            included_credits=included_credits,
            credit_overage_eur=overage_rate,
            cost_plus_margin_pct=margin_pct_cfg,
            total_requests=len(rows),
            total_input_tokens=total_in,
            total_cached_input_tokens=total_cached,
            total_output_tokens=total_out,
            total_tool_calls=total_tools,
            total_kb_queries=total_kb,
            total_ai_credits_used=total_credits,
            overage_credits=overage_credits,
            aws_cost_breakdown_eur=breakdown,
            total_aws_cost_eur=total_aws,
            routing_and_cache_savings_eur=total_savings,
            variable_billable_eur=variable_billable,
            total_invoice_preview_eur=total_invoice,
            gross_margin_eur=gross_margin_eur,
            gross_margin_pct=gross_margin_pct,
            margin_guard=self.evaluate_margin_guard(tenant_id),
            by_project=list(proj_agg.values()),
            by_actor=list(actor_agg.values()),
            chain_integrity_valid=self.verify_chain_integrity(tenant_id),
        )

    def simulate_margin_guard_level(
        self,
        *,
        tenant_id: str,
        project_id: str,
        actor_id: str,
        level: str,
        allow_simulation: bool = False,
    ) -> BillingSummary:
        if not allow_simulation:
            raise PermissionError("Simulazione FinOps consentita solo in modalità simulated.")
        plan = self._get_tenant_plan(tenant_id)
        monthly_fee = float(plan["monthly_fee_eur"])
        aws_budget_cap = round(max(15.0, monthly_fee * 0.30), 2)
        month_start = _current_month_start_iso()

        if level != "reset_month" and level not in ("warning_80", "downgrade_economy", "throttle"):
            raise ValueError(f"Livello simulazione non valido: '{level}'.")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if level == "reset_month":
                conn.execute(
                    "DELETE FROM usage_ledger WHERE tenant_id = ? AND timestamp >= ?",
                    (tenant_id, month_start),
                )
                conn.commit()
            else:
                target_ratio = {
                    "warning_80": 0.85,
                    "downgrade_economy": 1.15,
                    "throttle": 1.60,
                }[level]
                spent_row = conn.execute(
                    """
                    SELECT COALESCE(SUM(total_aws_cost_eur), 0.0) AS spent
                    FROM usage_ledger
                    WHERE tenant_id = ? AND timestamp >= ?
                    """,
                    (tenant_id, month_start),
                ).fetchone()
                current_spent = float(spent_row["spent"])
                target_eur = aws_budget_cap * target_ratio
                if current_spent >= target_eur:
                    conn.execute(
                        "DELETE FROM usage_ledger WHERE tenant_id = ? AND timestamp >= ?",
                        (tenant_id, month_start),
                    )
                    current_spent = 0.0

                delta_eur = max(0.05, target_eur - current_spent)
                output_tokens = max(1000, int((delta_eur / 14.0) * 1_000_000))
                self._insert_usage_on_conn(
                    conn,
                    plan,
                    MeteringInput(
                        trace_id=f"trc_sim_{level}_{uuid.uuid4().hex[:8]}",
                        tenant_id=tenant_id,
                        project_id=project_id,
                        actor_id=actor_id,
                        session_id="finops-simulator",
                        model_id="eu.anthropic.claude-3-7-sonnet-20250219-v1:0",
                        model_tier="premium",
                        input_tokens=1000,
                        cached_input_tokens=0,
                        output_tokens=output_tokens,
                        action_summary=f"finops_simulation:{level}",
                    ),
                )
                conn.commit()
        finally:
            conn.close()
        return self.get_summary(tenant_id=tenant_id, project_id=project_id)
