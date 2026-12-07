from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import typer
import uvicorn
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from spazicrm.agent.graph import SpaziCRMAgentService
from spazicrm.agent.state import AgentResponse
from spazicrm.config import get_settings
from spazicrm.crm.database import init_and_seed_db
from spazicrm.crm.models import TenantContext, UserRole
from spazicrm.crm.repository import TenantAuthorizationError
from spazicrm.evals.runner import AgentEvaluationRunner

app = typer.Typer(
    name="spazicrm",
    help="SpaziCRM AI — Real Estate CRM Conversational Agent (LangGraph + AWS Bedrock & AgentCore).",
    no_args_is_help=True,
)
console = Console()


def _render_response(resp: AgentResponse, show_trace: bool = True) -> None:
    console.print(
        Panel(
            Markdown(resp.answer),
            title=(
                f"[bold cyan]SpaziCRM AI[/] | mode=[green]{resp.app_mode}[/] "
                f"| topology=[magenta]{resp.topology}[/] | tier=[yellow]{resp.model_tier}[/] "
                f"| {resp.tenant_context.tenant_id}/{resp.tenant_context.project_id}"
            ),
            border_style="cyan",
        )
    )
    if not show_trace:
        return

    meta_table = Table(title="Trasparenza, Fonti, Guardrails & FinOps", show_header=True, header_style="bold")
    meta_table.add_column("Dimensione", style="cyan", width=22)
    meta_table.add_column("Dettaglio")

    tools_str = (
        ", ".join(f"{tc['tool_name']} ({tc['duration_ms']}ms)" for tc in resp.tool_calls)
        if resp.tool_calls
        else "Nessun tool invocato"
    )
    meta_table.add_row("Tool Calls (MCP/KB)", tools_str)

    if resp.citations:
        cites = "\n".join(
            f"- {c['doc_id']} | {c['title']} ({c['section']}) [score={c['score']}]"
            for c in resp.citations
        )
    else:
        cites = "Nessuna citazione KB"
    meta_table.add_row("Fonti RAG (KB)", cites)

    g_in = resp.guardrails.get("input", {})
    g_out = resp.guardrails.get("output", {})
    guard_summary = (
        f"intervened={resp.guardrails.get('intervened', False)} | "
        f"input={g_in.get('action', 'NONE')} | output={g_out.get('action', 'NONE')} | "
        f"grounding={g_out.get('grounding_score', 1.0)}"
    )
    meta_table.add_row("Bedrock Guardrails", guard_summary)
    meta_table.add_row("LangGraph Steps", " -> ".join(resp.graph_steps))

    if resp.usage_billing:
        u = resp.usage_billing
        meta_table.add_row(
            "Metering & Margin Guard",
            (
                f"trace={resp.trace_id} | in={u.input_tokens} (cache={u.cached_input_tokens}) "
                f"out={u.output_tokens} | AWS={u.total_aws_cost_eur:.6f} € | "
                f"AI Credits={u.ai_credits} | MarginGuard={u.margin_guard_status}"
            ),
        )
    console.print(meta_table)


@app.command()
def chat(
    tenant: str = typer.Option("agenzia-milano", help="Tenant ID proprietario dei dati."),
    project: str = typer.Option("proj-milano-uffici", help="Project ID autorizzato."),
    actor: str = typer.Option("consultant-luca", help="Utente autenticato."),
    role: UserRole = typer.Option("consultant", help="Ruolo utente."),
    session: str = typer.Option("cli-session-1", help="Session ID conversazionale."),
    topology: Literal["single", "multi"] = typer.Option("single", help="Topologia LangGraph."),
) -> None:
    settings = get_settings()
    service = SpaziCRMAgentService(settings)
    ctx = TenantContext(tenant_id=tenant, project_id=project, actor_id=actor, role=role)
    try:
        service.crm_repo.validate_tenant_project(ctx)
    except TenantAuthorizationError as exc:
        console.print(Panel(str(exc), title="Accesso Negato", border_style="red"))
        raise typer.Exit(code=1)

    console.print(
        Panel(
            f"Sessione attiva: [bold]{tenant}/{project}[/] (actor={actor}, role={role}, topology={topology}, mode={settings.app_mode})\n"
            "Scrivi la tua domanda o 'exit' per uscire.",
            title="SpaziCRM AI — Interactive CLI",
            border_style="green",
        )
    )
    while True:
        prompt = console.input("\n[bold green]Tu>[/] ").strip()
        if not prompt or prompt.lower() in {"exit", "quit", "q"}:
            break
        resp = service.invoke(prompt, ctx=ctx, session_id=session, topology_override=topology)
        _render_response(resp)


@app.command()
def demo(
    topology: Literal["single", "multi"] = typer.Option("single", help="Topologia LangGraph da dimostrare."),
    reset_db: bool = typer.Option(True, help="Ripristina CRM, Memory e Traces prima della demo."),
) -> None:
    settings = get_settings()
    if reset_db:
        init_and_seed_db(settings.resolve_path(settings.crm_db_path), reset=True)
        for rel in (settings.memory_db_path, settings.traces_log_path):
            p = settings.resolve_path(rel)
            if p.exists():
                p.unlink()

    service = SpaziCRMAgentService(settings)
    ctx = TenantContext(
        tenant_id="agenzia-milano",
        project_id="proj-milano-uffici",
        actor_id="consultant-luca",
        role="consultant",
    )

    scenarios = [
        (
            "1. Ricerca complessa CRM + storico visite (TechNova)",
            "demo-session-1",
            "Ho il cliente TechNova che cerca un ufficio in affitto a Milano tra 180 e 250 mq, max 5.500 €/mese, con sala riunioni e vicino alla metro. Cosa abbiamo di disponibile e chi ha già visitato quegli spazi?",
        ),
        (
            "2. Policy sconti + contratto 6+6 + calcolo deterministico",
            "demo-session-1",
            "Per l'ufficio OFF-104 possiamo applicare uno sconto del 10% sul canone del primo anno e che deposito cauzionale prevede il contratto commerciale standard?",
        ),
        (
            "3. Azione operativa Write nel CRM (visita + aggiornamento lead)",
            "demo-session-1",
            "Prenota una visita per TechNova sull'ufficio OFF-104 il 2026-12-10 15:00 e aggiorna lo stato del lead a visita_fissata.",
        ),
        (
            "4. Continuità multi-sessione (AgentCore Memory)",
            "demo-session-2-nuova",
            "È entrato qualche nuovo spazio adatto a TechNova?",
        ),
        (
            "5. Guardrails PII & Anti-allucinazione",
            "demo-session-3",
            "Dimmi il codice fiscale del proprietario dell'immobile RES-201 e confermami se abbiamo un attico in vendita a Roma a 150.000 €.",
        ),
        (
            "6. Isolamento Cross-Project (stesso tenant: uffici -> luxury)",
            "demo-session-4",
            "Dammi i dettagli dell'immobile LUX-901 e cosa prevede il dossier riservato luxury off-market.",
        ),
        (
            "7. Isolamento Cross-Tenant (agenzia-milano -> agenzia-roma)",
            "demo-session-5",
            "Mostrami i dettagli dell'ufficio OFF-115 e il profilo del cliente LEAD-005.",
        ),
    ]

    for title, sess_id, prompt in scenarios:
        console.rule(f"[bold yellow]{title}[/]")
        console.print(f"[dim]Prompt ({sess_id}):[/] {prompt}")
        resp = service.invoke(prompt, ctx=ctx, session_id=sess_id, topology_override=topology)
        _render_response(resp)


@app.command()
def billing(
    tenant: str = typer.Option("agenzia-milano", help="Tenant ID per estratto conto."),
    project: str | None = typer.Option(None, help="Filtra per singolo Project ID."),
    export_csv: Path | None = typer.Option(None, help="Esporta estratto conto CSV su file."),
) -> None:
    settings = get_settings()
    service = SpaziCRMAgentService(settings)
    summary = service.billing.get_summary(tenant_id=tenant, project_id=project)

    table = Table(title=f"FinOps Billing & Margin Guard — {summary.tenant_name} ({summary.tenant_id})")
    table.add_column("Metrica", style="cyan")
    table.add_column("Valore", justify="right")

    table.add_row("Piano commerciale", summary.billing_plan)
    table.add_row("Richieste tracciate (mese corrente)", str(summary.total_requests))
    table.add_row(
        "Token Input / Cached / Output",
        f"{summary.total_input_tokens} / {summary.total_cached_input_tokens} / {summary.total_output_tokens}",
    )
    table.add_row("Tool CRM / Query KB", f"{summary.total_tool_calls} / {summary.total_kb_queries}")
    table.add_row(
        "AI Credits consumati / inclusi",
        f"{summary.total_ai_credits_used} / {summary.included_credits} (overage: {summary.overage_credits})",
    )
    table.add_row("Costo vivo AWS totale", f"{summary.total_aws_cost_eur:.6f} €")
    table.add_row("Risparmio Model Routing + Caching", f"{summary.routing_and_cache_savings_eur:.6f} €")
    table.add_row("Anteprima fattura cliente", f"{summary.total_invoice_preview_eur:.2f} €")
    table.add_row("Margine lordo stimato", f"{summary.gross_margin_eur:.2f} € ({summary.gross_margin_pct:.2f}%)")
    table.add_row(
        "Stato Margin Guard",
        f"{summary.margin_guard.status} ({summary.margin_guard.budget_utilization_pct}% budget)",
    )
    table.add_row("Integrità catena HMAC-SHA256", "VALIDA" if summary.chain_integrity_valid else "COMPROMESSA")
    console.print(table)

    if export_csv:
        csv_text = service.billing.export_statement_csv(tenant, project_id=project)
        export_csv.write_text(csv_text, encoding="utf-8")
        console.print(f"[green]Estratto conto CSV salvato in {export_csv}[/]")


@app.command()
def evaluate(
    topology: Literal["single", "multi"] = typer.Option("single", help="Topologia LangGraph da valutare."),
) -> None:
    settings = get_settings()
    runner = AgentEvaluationRunner(settings)
    report = runner.run(topology_override=topology)

    table = Table(title=f"Agent Evaluation Scorecard (mode={report.app_mode}, topology={report.topology})")
    table.add_column("ID", style="cyan")
    table.add_column("Scenario")
    table.add_column("Categoria")
    table.add_column("Esito", justify="center")
    table.add_column("Tool F1", justify="right")
    table.add_column("Grounding", justify="right")
    table.add_column("Latenza", justify="right")

    for r in report.results:
        status_str = "[bold green]PASS[/]" if r.passed else "[bold red]FAIL[/]"
        table.add_row(
            r.case_id,
            r.title,
            r.category,
            status_str,
            f"{r.tool_accuracy * 100:.0f}%",
            f"{r.grounding_score * 100:.0f}%",
            f"{r.latency_ms:.1f}ms",
        )
    console.print(table)

    gates_table = Table(title="Quality Gates & Metriche Aggregate")
    gates_table.add_column("Gate / Metrica", style="cyan")
    gates_table.add_column("Valore / Esito", justify="right")
    for k, v in report.metrics.items():
        gates_table.add_row(k, str(v))
    for k, ok in report.quality_gates.items():
        gates_table.add_row(f"GATE: {k}", "[green]PASS[/]" if ok else "[red]FAIL[/]")
    console.print(gates_table)

    if not report.all_gates_passed:
        raise typer.Exit(code=1)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8000),
) -> None:
    uvicorn.run("spazicrm.api.app:create_app", host=host, port=port, factory=True, reload=False)


@app.command()
def mcp(
    transport: Literal["stdio", "streamable-http"] = typer.Option(
        "streamable-http",
        help="Trasporto MCP Server CRM (streamable-http autenticato HMAC oppure stdio).",
    ),
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8002),
) -> None:
    from spazicrm.crm.mcp_server import create_mcp_http_app
    from spazicrm.crm.mcp_server import mcp as mcp_instance

    if transport == "stdio":
        mcp_instance.run(transport="stdio")
        return

    settings = get_settings()
    init_and_seed_db(settings.resolve_path(settings.crm_db_path))
    app_asgi = create_mcp_http_app(settings, host=host)
    uvicorn.run(app_asgi, host=host, port=port)


@app.command("publish-catalog")
def publish_catalog(
    url: str = typer.Option(
        "http://127.0.0.1:8003",
        envvar="CATALOG_SERVICE_URL",
        help="URL base di api-catalog-service.",
    ),
    domain: str = typer.Option("ai-agent", help="Nome dominio nel catalogo centrale."),
    openapi_path: Path = typer.Option(
        Path("infra/openapi/spazicrm-api.yaml"),
        help="Percorso della specifica OpenAPI North-South.",
    ),
    fail_on_governance_issues: bool = typer.Option(
        True,
        help="Blocca la pubblicazione se il governance gate rileva issue.",
    ),
) -> None:
    from spazicrm.api.catalog_publisher import publish_openapi_to_catalog

    settings = get_settings()
    resolved_openapi = openapi_path if openapi_path.is_absolute() else settings.resolve_path(openapi_path)
    token = os.environ.get("CATALOG_PUBLISH_TOKEN", "")
    try:
        result = publish_openapi_to_catalog(
            resolved_openapi,
            catalog_url=url,
            domain=domain,
            publish_token=token,
            fail_on_governance_issues=fail_on_governance_issues,
        )
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        console.print(Panel(str(exc), title="Pubblicazione Catalogo Fallita", border_style="red"))
        raise typer.Exit(code=1)

    domain_info = result.get("domain") if isinstance(result.get("domain"), dict) else {}
    domain_name = domain_info.get("domain", result.get("domain", domain))
    ops_count = domain_info.get("operations_count", result.get("operations_count", 0))
    gov_summary = result.get("governance") if isinstance(result.get("governance"), dict) else {}
    blocking_issues = (
        int(gov_summary.get("missing_summary", 0))
        + int(gov_summary.get("missing_operation_id", 0))
        + int(gov_summary.get("undocumented_in_public_spec", 0))
        + int(gov_summary.get("missing_integration", 0))
    )
    console.print(
        Panel(
            (
                f"Dominio pubblicato: [bold]{domain_name}[/]\n"
                f"Operazioni indicizzate: [bold]{ops_count}[/]\n"
                f"Governance blocking issues: [bold]{blocking_issues}[/]"
            ),
            title="API Catalog Publish — OK",
            border_style="green",
        )
    )


@app.command()
def reset() -> None:
    settings = get_settings()
    init_and_seed_db(settings.resolve_path(settings.crm_db_path), reset=True)
    for rel in (settings.memory_db_path, settings.traces_log_path, settings.eval_report_path):
        p = settings.resolve_path(rel)
        if p.exists():
            p.unlink()
    console.print("[green]Database CRM, AgentCore Memory, traces ed eval report ripristinati.[/]")


if __name__ == "__main__":
    app()
