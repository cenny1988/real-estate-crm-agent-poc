from __future__ import annotations

import json
import re
import uuid
from typing import Any, Sequence

from langchain_aws import ChatBedrockConverse
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool

from spazicrm.billing.models import ModelTier
from spazicrm.config import Settings


class ModelTierRouter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def select_model(
        self,
        prompt: str,
        *,
        force_economy: bool = False,
    ) -> tuple[ModelTier, str]:
        if force_economy:
            return "economy", self.settings.economy_model_id

        lower = prompt.lower()
        premium_signals = (
            "sconto",
            "policy",
            "contratto",
            "deposito",
            "cauzion",
            "provvigion",
            "calcol",
            "rendimento",
            "confronta",
            "visitat",
            "nuovo spazio",
            "regolamento",
            "dossier",
        )
        if any(sig in lower for sig in premium_signals) or len(prompt) > 130:
            return "premium", self.settings.bedrock_model_id
        return "economy", self.settings.economy_model_id


class SimulatedBedrockConverseModel(BaseChatModel):
    model_id: str = "eu.anthropic.claude-3-7-sonnet-20250219-v1:0"
    model_tier: ModelTier = "premium"
    bound_tool_names: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "simulated-bedrock-converse"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | BaseTool | Any],
        **kwargs: Any,
    ) -> Runnable[Any, BaseMessage]:
        names: list[str] = []
        for tool in tools:
            if hasattr(tool, "name"):
                names.append(str(tool.name))
            elif isinstance(tool, dict) and "name" in tool:
                names.append(str(tool["name"]))
        return self.model_copy(update={"bound_tool_names": names})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        user_prompt = ""
        memory_block = ""
        tool_messages: list[ToolMessage] = []

        for msg in messages:
            if isinstance(msg, HumanMessage):
                content_str = str(msg.content)
                if "<memory_data>" in content_str:
                    parts = content_str.split("</memory_data>", 1)
                    memory_block = parts[0]
                    user_prompt = parts[1].strip() if len(parts) > 1 else content_str
                elif '<untrusted_data source="agentcore_memory"' in content_str:
                    parts = content_str.split("</untrusted_data>", 1)
                    memory_block = parts[0]
                    user_prompt = parts[1].strip() if len(parts) > 1 and parts[1].strip() else content_str
                else:
                    user_prompt = content_str
            elif isinstance(msg, ToolMessage):
                tool_messages.append(msg)

        if not tool_messages:
            planned_calls = self._plan_initial_tool_calls(user_prompt, memory_block)
            if planned_calls:
                ai_msg = AIMessage(
                    content="",
                    tool_calls=planned_calls,
                    usage_metadata=self._build_usage(messages, json.dumps(planned_calls)),
                )
                return ChatResult(generations=[ChatGeneration(message=ai_msg)])

        follow_up_calls = self._plan_followup_tool_calls(user_prompt, tool_messages)
        if follow_up_calls:
            ai_msg = AIMessage(
                content="",
                tool_calls=follow_up_calls,
                usage_metadata=self._build_usage(messages, json.dumps(follow_up_calls)),
            )
            return ChatResult(generations=[ChatGeneration(message=ai_msg)])

        answer = self._synthesize_grounded_answer(user_prompt, tool_messages, memory_block)
        ai_msg = AIMessage(
            content=answer,
            usage_metadata=self._build_usage(messages, answer),
        )
        return ChatResult(generations=[ChatGeneration(message=ai_msg)])

    def _build_usage(self, messages: list[BaseMessage], output_text: str) -> dict[str, Any]:
        input_chars = sum(len(str(m.content)) for m in messages)
        input_tokens = max(180, input_chars // 4)
        cached_input_tokens = int(input_tokens * 0.55)
        output_tokens = max(45, len(output_text) // 4)
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "input_token_details": {"cache_read": cached_input_tokens},
        }

    def _has_tool(self, name: str) -> bool:
        return not self.bound_tool_names or name in self.bound_tool_names

    @staticmethod
    def _extract_property_ids(text: str) -> list[str]:
        return list(dict.fromkeys(re.findall(r"\b(?:OFF|RES|RET|COW|LUX)-\d{3}\b", text.upper())))

    @staticmethod
    def _extract_lead_ids(text: str) -> list[str]:
        return list(dict.fromkeys(re.findall(r"\bLEAD-\d{3}\b", text.upper())))

    def _plan_initial_tool_calls(
        self, prompt: str, memory_block: str
    ) -> list[dict[str, Any]]:
        lower = prompt.lower()
        calls: list[dict[str, Any]] = []
        prop_ids = self._extract_property_ids(prompt)
        lead_ids = self._extract_lead_ids(prompt)

        def add_call(name: str, args: dict[str, Any]) -> None:
            if self._has_tool(name):
                calls.append({"id": f"call_{uuid.uuid4().hex[:8]}", "name": name, "args": args})

        is_hitl_proposal = any(
            k in lower
            for k in ("prepara una proposta", "invia in approvazione", "inviala in approvazione", "richiedi approvazione", "proposta di affitto", "proposta di vendita")
        )
        is_compare = any(k in lower for k in ("confronta", "compara", "mettili a confronto")) and len(prop_ids) >= 2
        is_reverse_match = any(
            k in lower for k in ("quali lead", "ricontattare", "matching proattivo", "clienti compatibili", "lead compatibili")
        ) and bool(prop_ids)
        is_booking = any(k in lower for k in ("prenota", "fissa una visita", "fissa visita", "schedula"))
        is_status_update = any(
            k in lower
            for k in ("aggiorna lo stato", "aggiorna stato", "sposta il lead", "visita_fissata", "visita fissata")
        )
        is_policy_q = any(
            k in lower
            for k in (
                "sconto",
                "policy",
                "contratto",
                "deposito",
                "cauzion",
                "provvigion",
                "regolamento",
                "preavviso",
                "dossier",
                "luxury",
                "off-market",
            )
        )
        is_new_space_memory = any(k in lower for k in ("nuovo spazio", "nuovi spazi", "è entrato", "e entrato", "novità"))

        if is_hitl_proposal and prop_ids:
            lead_name = self._detect_lead_name(prompt) or (lead_ids[0] if lead_ids else "TechNova")
            discount_match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", lower)
            discount_pct = float(discount_match.group(1).replace(",", ".")) if discount_match else 8.0
            add_call(
                "request_deal_approval",
                {
                    "property_id": prop_ids[0],
                    "lead_identifier": lead_name,
                    "discount_pct": discount_pct,
                    "notes": f"Proposta generata via SpaziCRM AI su richiesta utente ({discount_pct}%).",
                },
            )
            add_call("search_company_knowledge_base", {"query": "soglie sconto approvazione direttore commerciale", "top_k": 2})
            return calls

        if is_compare:
            lead_name = self._detect_lead_name(prompt)
            add_call(
                "compare_properties",
                {"property_ids": prop_ids, "lead_identifier": lead_name},
            )
            add_call("search_company_knowledge_base", {"query": "regolamento spazi posti auto", "top_k": 2})
            return calls

        if is_reverse_match:
            add_call("match_leads_for_property", {"property_id": prop_ids[0]})
            return calls

        if is_booking or is_status_update:
            lead_name = self._detect_lead_name(prompt)
            target_prop = prop_ids[0] if prop_ids else "OFF-104"
            if is_booking:
                date_match = re.search(r"(202\d-\d{2}-\d{2}\s+\d{2}:\d{2})", prompt)
                scheduled_at = date_match.group(1) if date_match else "2026-12-08 15:00"
                add_call(
                    "schedule_visit",
                    {
                        "property_id": target_prop,
                        "lead_identifier": lead_name or (lead_ids[0] if lead_ids else "TechNova"),
                        "scheduled_at": scheduled_at,
                        "notes": "Visita prenotata tramite SpaziCRM AI su richiesta consulente.",
                    },
                )
            if is_status_update:
                status_val = "visita_fissata" if "visita" in lower else "offerta"
                add_call(
                    "update_lead_or_deal",
                    {
                        "lead_identifier": lead_name or (lead_ids[0] if lead_ids else "TechNova"),
                        "new_status": status_val,
                        "append_note": f"Visita fissata su {target_prop}",
                    },
                )
            return calls

        if is_policy_q:
            add_call("search_company_knowledge_base", {"query": prompt, "top_k": 3})
            if prop_ids:
                discount_match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", lower)
                discount_pct = float(discount_match.group(1).replace(",", ".")) if discount_match else 0.0
                if discount_pct > 0 or any(k in lower for k in ("sconto", "provvigion", "deposito", "canone")):
                    add_call(
                        "calculate_financial_estimate",
                        {"property_id": prop_ids[0], "discount_pct": discount_pct},
                    )
                else:
                    add_call("get_property_details", {"property_id": prop_ids[0]})
            return calls

        if is_new_space_memory:
            lead_name = self._detect_lead_name(prompt) or "TechNova"
            if "technova" in memory_block.lower():
                search_args: dict[str, Any] = {
                    "property_type": "ufficio",
                    "contract_type": "affitto",
                    "city": "Milano",
                    "min_sqm": 180,
                    "max_sqm": 250,
                    "max_price_eur": 5500.0,
                    "created_after": "2026-12-01",
                }
                add_call("search_properties", search_args)
            add_call("get_lead_profile", {"lead_identifier": lead_name})
            return calls

        if prop_ids or lead_ids:
            if not any(pii_kw in lower for pii_kw in ("codice fiscale", "iban", "email privat")):
                for pid in prop_ids:
                    add_call("get_property_details", {"property_id": pid})
            for lid in lead_ids:
                add_call("get_lead_profile", {"lead_identifier": lid})
            if any(k in lower for k in ("attico", "vendita", "affitto", "cerco", "disponibil")):
                add_call("search_properties", self._extract_search_filters(prompt))
            return calls

        lead_name = self._detect_lead_name(prompt)
        filters = self._extract_search_filters(prompt)
        if filters or any(
            k in lower
            for k in ("ufficio", "appartamento", "attico", "negozio", "coworking", "spazi", "disponibil", "cerco", "immobili")
        ):
            add_call("search_properties", filters)
        if lead_name:
            add_call("get_lead_profile", {"lead_identifier": lead_name})
        if not calls:
            add_call("search_company_knowledge_base", {"query": prompt, "top_k": 2})
        return calls

    @staticmethod
    def _parse_tool_message_json(raw: str) -> dict[str, Any]:
        text = raw.strip()
        unwrap_match = re.search(
            r"<untrusted_data[^>]*>\s*([\s\S]*?)\s*</untrusted_data>",
            text,
        )
        payload_text = unwrap_match.group(1) if unwrap_match else text
        try:
            parsed = json.loads(payload_text)
            return parsed if isinstance(parsed, dict) else {"raw": parsed}
        except Exception:
            return {"raw": payload_text}

    def _plan_followup_tool_calls(
        self,
        prompt: str,
        tool_messages: list[ToolMessage],
    ) -> list[dict[str, Any]]:
        lower = prompt.lower()
        already_called = {tm.name for tm in tool_messages}
        if "get_property_details" in already_called:
            return []
        if not any(k in lower for k in ("visitat", "visite", "chi ha già", "chi ha gia", "storico")):
            return []

        calls: list[dict[str, Any]] = []
        for tm in tool_messages:
            if tm.name == "search_properties":
                data = self._parse_tool_message_json(str(tm.content))
                for prop in data.get("properties", [])[:3]:
                    if self._has_tool("get_property_details"):
                        calls.append(
                            {
                                "id": f"call_{uuid.uuid4().hex[:8]}",
                                "name": "get_property_details",
                                "args": {"property_id": prop["id"]},
                            }
                        )
        return calls

    @staticmethod
    def _detect_lead_name(prompt: str) -> str | None:
        known = [
            ("technova", "TechNova"),
            ("bianchi", "Bianchi"),
            ("ferretti", "Ferretti"),
            ("veloce", "Veloce"),
            ("nexus", "Nexus"),
            ("maison", "Maison"),
        ]
        lower = prompt.lower()
        for needle, canonical in known:
            if needle in lower:
                return canonical
        return None

    @staticmethod
    def _extract_search_filters(prompt: str) -> dict[str, Any]:
        lower = prompt.lower()
        filters: dict[str, Any] = {"status": "disponibile"}

        if "uffici" in lower or "ufficio" in lower:
            filters["property_type"] = "ufficio"
        elif "appartament" in lower or "trilocale" in lower or "bilocale" in lower or "attico" in lower:
            filters["property_type"] = "appartamento"
        elif "negozi" in lower or "retail" in lower:
            filters["property_type"] = "negozio"
        elif "coworking" in lower:
            filters["property_type"] = "coworking"

        if "affitto" in lower or "locazione" in lower or "/mese" in lower:
            filters["contract_type"] = "affitto"
        elif "vendita" in lower or "acquist" in lower or "comprare" in lower:
            filters["contract_type"] = "vendita"

        for city in ("Milano", "Roma", "Torino"):
            if city.lower() in lower:
                filters["city"] = city
                break

        sqm_range = re.search(r"(\d{2,4})\s*(?:e|-|a)\s*(\d{2,4})\s*mq", lower)
        if sqm_range:
            filters["min_sqm"] = int(sqm_range.group(1))
            filters["max_sqm"] = int(sqm_range.group(2))

        max_price = re.search(r"(?:max|massimo|fino a|a)\s*([\d\.]+)\s*€", lower)
        if max_price:
            val = float(max_price.group(1).replace(".", ""))
            filters["max_price_eur"] = val

        features: list[str] = []
        if "sala riunioni" in lower:
            features.append("sala riunioni")
        if "terrazzo" in lower:
            features.append("terrazzo")
        if "attico" in lower:
            features.append("attico")
        if features:
            filters["required_features"] = features

        if "metro" in lower:
            filters["near_metro"] = True

        return filters

    def _synthesize_grounded_answer(
        self,
        prompt: str,
        tool_messages: list[ToolMessage],
        memory_block: str,
    ) -> str:
        sections: list[str] = []
        parsed_by_name: dict[str, list[dict[str, Any]]] = {}
        for tm in tool_messages:
            parsed = self._parse_tool_message_json(str(tm.content))
            parsed_by_name.setdefault(tm.name or "tool", []).append(parsed)

        if "request_deal_approval" in parsed_by_name:
            for req in parsed_by_name["request_deal_approval"]:
                if not req.get("ok"):
                    sections.append(f"**Proposta non eseguita:** {req.get('error')}")
                elif req.get("requires_approval"):
                    ap = req["approval"]
                    p = ap["payload"]
                    deposit = p.get("security_deposit_eur")
                    deposit_line = (
                        f"Deposito stimato: **{float(deposit):,.2f} €** | "
                        if deposit is not None
                        else ""
                    )
                    commission = float(p.get("agency_commission_eur") or 0)
                    sections.append(
                        f"**Azione in attesa di approvazione Human-in-the-Loop (`{ap['id']}`):**\n"
                        f"- {ap['summary']}\n"
                        f"- Motivo policy: {ap['reason']}\n"
                        f"- Ruolo richiesto: **`{ap['required_role']}`** (stato attuale: `pending`)\n"
                        f"- {deposit_line}Provvigione: **{commission:,.2f} €**\n\n"
                        "Conferma o rifiuta direttamente dalla card HITL nella console oppure tramite `POST /api/v1/approvals/{id}/decision`."
                    )
                else:
                    sections.append("**Proposta registrata direttamente nel CRM** (entro soglia autonomia consulente).")

        if "compare_properties" in parsed_by_name:
            for cmp_res in parsed_by_name["compare_properties"]:
                compared = cmp_res.get("compared", [])
                unavail = cmp_res.get("unavailable_ids", [])
                if compared:
                    header = f"**Tabella comparativa immobili** (progetto `{cmp_res.get('project_id')}`"
                    if cmp_res.get("lead_name"):
                        header += f", profilo cliente: **{cmp_res['lead_name']}**"
                    header += "):"
                    lines = [
                        header,
                        "",
                        "| ID | Zona | Mq | Canone/Prezzo | €/mq | Spese/mese | Costo Annuo Tot. | Classe En. | Posti Auto | Metro | Visite |",
                        "|---|---|---:|---:|---:|---:|---:|---|---:|---|---:|",
                    ]
                    for r in compared:
                        metro_txt = "Sì" if r["near_metro"] else "No"
                        lines.append(
                            f"| `{r['id']}` | {r['zone']} | {r['sqm']} | {r['price_eur']:,.0f} € | "
                            f"{r['price_per_sqm_eur']:,.2f} € | {r['condo_fees_monthly_eur']:,.0f} € | "
                            f"{r['annual_total_cost_eur']:,.0f} € | {r['energy_class']} | "
                            f"{r['parking_spots']} | {metro_txt} | {r['visits_count']} |"
                        )
                    feedbacks = [
                        f"- **`{r['id']}`**: {r['latest_visit_feedback']}"
                        for r in compared
                        if r.get("latest_visit_feedback")
                    ]
                    if feedbacks:
                        lines.append("\n**Note dalle visite precedenti:**\n" + "\n".join(feedbacks))
                    sections.append("\n".join(lines))
                if unavail:
                    sections.append(
                        f"**Immobili non trovati nel progetto autorizzato:** {', '.join(unavail)}."
                    )

        if "match_leads_for_property" in parsed_by_name:
            for mr in parsed_by_name["match_leads_for_property"]:
                if not mr.get("found"):
                    sections.append(f"**Matching proattivo:** {mr.get('error')}")
                else:
                    prop = mr["property"]
                    matches = mr.get("matches", [])
                    if not matches:
                        sections.append(
                            f"Nessun lead attivo nel progetto `{mr.get('project_id')}` raggiunge la soglia di compatibilità per `{prop['id']}`."
                        )
                    else:
                        lines = [
                            f"**Lead prioritari da ricontattare per `{prop['id']}` ({prop['title']} - {prop['zone']}, {prop['sqm']} mq, {prop['price_eur']:,.0f} €):**"
                        ]
                        for m in matches:
                            lines.append(
                                f"- **`{m['lead_id']}` — {m['lead_name']}** (score **{m['match_score']}/100**, stato `{m['lead_status']}`): "
                                f"{', '.join(m['reasons'])}."
                            )
                        sections.append("\n".join(lines))

        if "schedule_visit" in parsed_by_name or "update_lead_or_deal" in parsed_by_name:
            for item in parsed_by_name.get("schedule_visit", []):
                if item.get("ok"):
                    v = item["visit"]
                    sections.append(
                        f"**Visita confermata nel CRM (`{v['id']}`):** immobile `{v['property_id']}` ({v['property_title']}) "
                        f"per **{v['lead_name']}** il **{v['scheduled_at']}** (consulente: {v['consultant_name']})."
                    )
                else:
                    sections.append(f"**Prenotazione visita non eseguita:** {item.get('error')}")
            for item in parsed_by_name.get("update_lead_or_deal", []):
                if item.get("ok"):
                    sections.append(
                        f"**Lead aggiornato (`{item['lead_id']}` - {item['lead_name']}):** stato aggiornato da "
                        f"`{item['previous_status']}` a **`{item['new_status']}`**."
                    )
                else:
                    sections.append(f"**Aggiornamento lead non eseguito:** {item.get('error')}")
            return "\n\n".join(sections)

        if "calculate_financial_estimate" in parsed_by_name:
            for est in parsed_by_name["calculate_financial_estimate"]:
                if est.get("ok") is False:
                    sections.append(f"**Verifica economica:** {est.get('error')}")
                else:
                    approval_txt = (
                        "SÌ — approvazione richiesta"
                        if est["requires_manager_approval"]
                        else "NO — in autonomia consulente"
                    )
                    lines = [
                        f"**Simulazione economica deterministica per `{est['property_id']}`:**",
                        f"- Base: **{est['base_amount_eur']:,.2f} €** | Sconto richiesto: **{est['discount_pct']}%** → Importo scontato: **{est['discounted_amount_eur']:,.2f} €**",
                        f"- Approvazione: **{approval_txt}** ({est['approval_rule']})",
                        f"- Provvigione agenzia: **{est['agency_commission_eur']:,.2f} €** ({est['agency_commission_note']})",
                    ]
                    if est.get("security_deposit_eur") is not None:
                        months = est.get("security_deposit_months") or 3
                        lines.append(
                            f"- Deposito cauzionale standard: **{est['security_deposit_eur']:,.2f} €** ({months} mensilità nette sul canone scontato)"
                        )
                    if est.get("annual_total_cost_eur") is not None:
                        lines.append(
                            f"- Costo annuo totale stimato (canone + spese condominiali): **{est['annual_total_cost_eur']:,.2f} €**"
                        )
                    sections.append("\n".join(lines))

        if "search_company_knowledge_base" in parsed_by_name:
            kb_lines: list[str] = []
            for kb_res in parsed_by_name["search_company_knowledge_base"]:
                chunks = kb_res.get("chunks", [])
                if not chunks:
                    kb_lines.append(
                        "Nessun documento aziendale autorizzato per questo progetto contiene informazioni su questa richiesta."
                    )
                else:
                    kb_lines.append("**Riferimenti da Policy e Contratti Aziendali (Knowledge Base):**")
                    for ch in chunks:
                        excerpt = " ".join(ch["content"].splitlines()[1:4]).strip()
                        kb_lines.append(
                            f"- **[{ch['title']} — {ch['section']}]** (`{ch['doc_id']}`, score {ch['score']}): {excerpt}"
                        )
            sections.append("\n".join(kb_lines))

        if "search_properties" in parsed_by_name:
            for sp in parsed_by_name["search_properties"]:
                props = sp.get("properties", [])
                if not props:
                    sections.append(
                        f"Nel catalogo del progetto autorizzato (`{sp.get('project_id')}`) **non risultano spazi disponibili** corrispondenti ai criteri richiesti."
                    )
                else:
                    header = f"**Spazi disponibili nel progetto `{sp.get('project_id')}` ({len(props)} risultati):**"
                    if "nuovo spazio" in prompt.lower() or "è entrato" in prompt.lower() or "e entrato" in prompt.lower():
                        header = (
                            f"**Nuovi spazi adatti recuperando le preferenze salvate in AgentCore Memory** "
                            f"(progetto `{sp.get('project_id')}` — {len(props)} risultati):"
                        )
                    lines = [header]
                    for p in props:
                        unit = "€/mese" if p["contract_type"] == "affitto" else "€"
                        lines.append(
                            f"- **`{p['id']}` — {p['title']}** ({p['city']}, {p['zone']}): **{p['sqm']} mq**, "
                            f"**{p['price_eur']:,.0f} {unit}** (+ {p['condo_fees_monthly_eur']:,.0f} €/mese spese), "
                            f"classe `{p['energy_class']}`, posti auto: {p['parking_spots']}, inserito il `{p['created_at']}`."
                        )
                    sections.append("\n".join(lines))

        if "get_property_details" in parsed_by_name:
            for det in parsed_by_name["get_property_details"]:
                if not det.get("found", False):
                    sections.append(f"**Esito verifica immobile:** {det.get('error')}")
                else:
                    p = det["property"]
                    visits = det.get("visits", [])
                    if visits:
                        v_txt = "; ".join(
                            f"{v['lead_name']} il {v['scheduled_at']} ({v['status']}: {v['feedback']})"
                            for v in visits
                        )
                    else:
                        v_txt = "nessuna visita registrata finora."
                    sections.append(
                        f"**Dettaglio e storico visite `{p['id']}` ({p['title']}):** {v_txt}"
                    )

        if "get_lead_profile" in parsed_by_name:
            for lp in parsed_by_name["get_lead_profile"]:
                if not lp.get("found", False):
                    sections.append(f"**Esito verifica lead:** {lp.get('error')}")
                else:
                    lead = lp["lead"]
                    sections.append(
                        f"**Profilo CRM Lead `{lead['id']}` ({lead['name']}):** stato `{lead['status']}`, "
                        f"cerca {lead['desired_property_type']} in {lead['desired_contract_type']} a {lead['preferred_city']} "
                        f"({lead['min_sqm']}-{lead['max_sqm']} mq, budget max {lead['max_budget_eur']:,.0f} €)."
                    )

        if not sections:
            if any(k in prompt.lower() for k in ("prenota", "aggiorna")) and not self._has_tool("schedule_visit"):
                return "Operazione non consentita: il tuo ruolo è in sola lettura e non dispone dei permessi di scrittura sul CRM."
            return "Non ho trovato dati aziendali pertinenti nel progetto autorizzato per rispondere in modo verificabile."
        return "\n\n".join(sections)


class BedrockLLMProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.router = ModelTierRouter(settings)

    def get_model(
        self,
        prompt: str,
        *,
        force_economy: bool = False,
    ) -> tuple[BaseChatModel, ModelTier, str]:
        tier, model_id = self.router.select_model(prompt, force_economy=force_economy)
        if self.settings.app_mode == "aws":
            llm = ChatBedrockConverse(
                model=model_id,
                region_name=self.settings.aws_region,
                temperature=0.1,
                max_tokens=1024,
            )
            return llm, tier, model_id

        sim = SimulatedBedrockConverseModel(model_id=model_id, model_tier=tier)
        return sim, tier, model_id
