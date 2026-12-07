from __future__ import annotations

from typing import Any

from spazicrm.agent.graph import SpaziCRMAgentService
from spazicrm.config import get_settings
from spazicrm.crm.models import TenantContext
from spazicrm.crm.repository import TenantAuthorizationError

try:
    from bedrock_agentcore import BedrockAgentCoreApp
except ImportError:
    class BedrockAgentCoreApp:
        def __init__(self) -> None:
            self._handler = None

        def entrypoint(self, fn):
            self._handler = fn
            return fn

        def invoke_local(self, payload: dict[str, Any], context: Any = None) -> dict[str, Any]:
            if not self._handler:
                raise RuntimeError("Nessun entrypoint registrato su BedrockAgentCoreApp.")
            return self._handler(payload, context)

        def run(self) -> None:
            raise RuntimeError(
                "Pacchetto opzionale 'bedrock-agentcore' non installato. Usa 'uv sync --extra aws-agentcore' oppure avvia FastAPI/CLI."
            )


app = BedrockAgentCoreApp()
_service: SpaziCRMAgentService | None = None


def _get_service() -> SpaziCRMAgentService:
    global _service
    if _service is None:
        _service = SpaziCRMAgentService(get_settings())
    return _service


def _extract_identity_context(payload: dict[str, Any], context: Any) -> TenantContext:
    settings = get_settings()
    claims = None
    if isinstance(context, dict):
        claims = context.get("identity_claims") or context.get("claims")
    elif context is not None:
        claims = getattr(context, "identity_claims", None) or getattr(context, "claims", None)

    if isinstance(claims, dict):
        return TenantContext(
            tenant_id=str(claims["tenant_id"]),
            project_id=str(claims["project_id"]),
            actor_id=str(claims.get("sub") or claims["actor_id"]),
            role=claims.get("role", "client_readonly"),
        )

    if settings.app_mode == "aws":
        raise TenantAuthorizationError(
            "Accesso negato: claim identità verificati da AgentCore Identity obbligatori in modalità aws."
        )

    return TenantContext(
        tenant_id=str(payload.get("tenant_id", "agenzia-milano")),
        project_id=str(payload.get("project_id", "proj-milano-uffici")),
        actor_id=str(payload.get("actor_id", "consultant-luca")),
        role=payload.get("role", "consultant"),
    )


@app.entrypoint
def invoke(payload: dict[str, Any], context: Any = None) -> dict[str, Any]:
    prompt = str(payload.get("prompt", "")).strip()
    if not prompt:
        return {"ok": False, "error": "Campo 'prompt' obbligatorio."}

    ctx = _extract_identity_context(payload, context)
    session_id = str(payload.get("session_id", "agentcore-session"))
    topology = payload.get("topology")

    response = _get_service().invoke(
        prompt=prompt,
        ctx=ctx,
        session_id=session_id,
        topology_override=topology,
    )
    return response.model_dump()


if __name__ == "__main__":
    app.run()
