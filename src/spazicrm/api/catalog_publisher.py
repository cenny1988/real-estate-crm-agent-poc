from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml


def _parse_allowed_hosts(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    hosts = {h.strip().lower() for h in raw.split(",") if h.strip()}
    return hosts or None


def _validate_catalog_url(url: str, *, allowed_hosts: set[str] | None = None) -> str:
    clean = url.strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("catalog_url non può contenere credenziali inline.")
    if not parsed.hostname:
        raise ValueError("catalog_url deve includere un hostname valido.")
    if parsed.query or parsed.fragment:
        raise ValueError("catalog_url non può contenere query string o fragment.")
    hostname = parsed.hostname.lower()
    if parsed.scheme == "https" and parsed.netloc:
        if allowed_hosts is not None and hostname not in {h.lower() for h in allowed_hosts}:
            raise ValueError(f"Host '{hostname}' non incluso negli host consentiti.")
        return clean
    if parsed.scheme == "http" and hostname in {"127.0.0.1", "localhost"}:
        return clean
    raise ValueError(
        "catalog_url deve usare https:// (http:// ammesso solo per 127.0.0.1 o localhost)."
    )


def strip_apigw_extensions(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: strip_apigw_extensions(v)
            for k, v in node.items()
            if not (isinstance(k, str) and k.startswith("x-amazon-apigateway"))
        }
    if isinstance(node, list):
        return [strip_apigw_extensions(item) for item in node]
    return node


def build_catalog_payload(
    openapi_path: Path,
    *,
    domain: str = "ai-agent",
    fail_on_governance_issues: bool = True,
) -> dict[str, Any]:
    raw_text = openapi_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)
    if not isinstance(parsed, dict) or not parsed.get("openapi"):
        raise ValueError(f"{openapi_path} non è una specifica OpenAPI valida.")
    public_doc = strip_apigw_extensions(parsed)
    public_text = yaml.safe_dump(public_doc, sort_keys=False, allow_unicode=True)
    return {
        "domain": domain,
        "public_openapi_yaml": public_text,
        "raw_openapi_yaml": raw_text,
        "fail_on_governance_issues": fail_on_governance_issues,
    }


def publish_openapi_to_catalog(
    openapi_path: Path,
    *,
    catalog_url: str,
    domain: str = "ai-agent",
    publish_token: str | None = None,
    allowed_hosts: set[str] | None = None,
    fail_on_governance_issues: bool = True,
    timeout_seconds: float = 15.0,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    resolved_hosts = (
        allowed_hosts
        if allowed_hosts is not None
        else _parse_allowed_hosts(os.environ.get("CATALOG_ALLOWED_HOSTS"))
    )
    base_url = _validate_catalog_url(catalog_url, allowed_hosts=resolved_hosts)
    token = (
        publish_token
        if publish_token is not None
        else os.environ.get("CATALOG_PUBLISH_TOKEN", "")
    ).strip()
    if not token:
        raise ValueError("CATALOG_PUBLISH_TOKEN obbligatorio per pubblicare su api-catalog-service.")

    payload = build_catalog_payload(
        openapi_path,
        domain=domain,
        fail_on_governance_issues=fail_on_governance_issues,
    )
    url = f"{base_url}/v1/publish"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    try:
        if http_client is not None:
            resp = http_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout_seconds,
                follow_redirects=False,
            )
        else:
            resp = httpx.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout_seconds,
                follow_redirects=False,
            )
    except httpx.HTTPError as exc:
        raise RuntimeError(
            f"Errore di rete nella pubblicazione catalogo verso {base_url}: {type(exc).__name__}"
        ) from exc

    if resp.status_code >= 300:
        detail = resp.text.strip() or f"HTTP {resp.status_code}"
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("detail") or body.get("title") or detail)
        except Exception:
            pass
        raise RuntimeError(f"Pubblicazione catalogo fallita (HTTP {resp.status_code}): {detail[:500]}")

    return resp.json()
