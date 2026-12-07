from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import boto3
import yaml
from pydantic import BaseModel

from spazicrm.config import Settings
from spazicrm.crm.models import TenantContext


class KBChunk(BaseModel):
    doc_id: str
    title: str
    section: str
    content: str
    score: float
    s3_uri: str
    tenant_id: str
    project_id: str
    visibility: str


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-zA-Zàèéìòù0-9]+", text.lower())
    stopwords = {
        "il", "lo", "la", "i", "gli", "le", "un", "una", "di", "del", "della",
        "dei", "delle", "da", "in", "con", "su", "per", "tra", "fra", "a", "e",
        "o", "che", "si", "non", "al", "alla", "alle", "nel", "nella", "sul",
        "sulla", "come", "cosa", "sono", "puo", "possiamo", "prevede",
    }
    return [t for t in tokens if len(t) > 1 and t not in stopwords]


class BedrockKnowledgeBaseProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.docs_dir: Path = settings.resolve_path(settings.kb_docs_dir)
        self._chunks: list[KBChunk] = self._load_local_chunks()

    def _load_local_chunks(self) -> list[KBChunk]:
        chunks: list[KBChunk] = []
        if not self.docs_dir.exists():
            return chunks

        for md_file in sorted(self.docs_dir.glob("*.md")):
            raw = md_file.read_text(encoding="utf-8")
            meta: dict[str, Any] = {}
            body = raw
            if raw.startswith("---"):
                parts = raw.split("---", 2)
                if len(parts) == 3:
                    meta = yaml.safe_load(parts[1]) or {}
                    body = parts[2].strip()

            doc_id = str(meta.get("doc_id", md_file.stem))
            title = str(meta.get("title", md_file.stem))
            tenant_id = str(meta.get("tenant_id", "*"))
            project_id = str(meta.get("project_id", "*"))
            visibility = str(meta.get("visibility", "global_standard"))
            s3_uri = str(meta.get("s3_uri", f"s3://spazicrm-kb-bucket/{md_file.name}"))

            sections = re.split(r"\n(?=##\s+)", body)
            for idx, sec in enumerate(sections):
                sec_clean = sec.strip()
                if not sec_clean or sec_clean.startswith("# ") and "\n" not in sec_clean:
                    continue
                first_line = sec_clean.splitlines()[0].lstrip("# ").strip()
                section_name = first_line if first_line else f"Sezione {idx + 1}"
                chunks.append(
                    KBChunk(
                        doc_id=doc_id,
                        title=title,
                        section=section_name,
                        content=sec_clean,
                        score=0.0,
                        s3_uri=s3_uri,
                        tenant_id=tenant_id,
                        project_id=project_id,
                        visibility=visibility,
                    )
                )
        return chunks

    @staticmethod
    def _is_authorized(chunk: KBChunk, ctx: TenantContext) -> bool:
        if chunk.visibility == "global_standard" and chunk.tenant_id == "*":
            return True
        if chunk.visibility == "shared_tenant" and chunk.tenant_id == ctx.tenant_id:
            return True
        return chunk.tenant_id == ctx.tenant_id and chunk.project_id == ctx.project_id

    @staticmethod
    def build_aws_metadata_filter(ctx: TenantContext) -> dict[str, Any]:
        return {
            "orAll": [
                {
                    "andAll": [
                        {"equals": {"key": "visibility", "value": "global_standard"}},
                        {"equals": {"key": "tenant_id", "value": "*"}},
                    ]
                },
                {
                    "andAll": [
                        {"equals": {"key": "visibility", "value": "shared_tenant"}},
                        {"equals": {"key": "tenant_id", "value": ctx.tenant_id}},
                    ]
                },
                {
                    "andAll": [
                        {"equals": {"key": "tenant_id", "value": ctx.tenant_id}},
                        {"equals": {"key": "project_id", "value": ctx.project_id}},
                    ]
                },
            ]
        }

    def retrieve(
        self,
        ctx: TenantContext,
        query: str,
        top_k: int = 3,
    ) -> list[KBChunk]:
        bounded_k = max(1, min(top_k, 10))
        if self.settings.app_mode == "aws":
            return self._retrieve_aws_bedrock_kb(ctx, query, bounded_k)
        return self._retrieve_simulated(ctx, query, bounded_k)

    def _retrieve_aws_bedrock_kb(
        self,
        ctx: TenantContext,
        query: str,
        top_k: int,
    ) -> list[KBChunk]:
        client = boto3.client("bedrock-agent-runtime", region_name=self.settings.aws_region)
        metadata_filter = self.build_aws_metadata_filter(ctx)
        response = client.retrieve(
            knowledgeBaseId=self.settings.bedrock_kb_id,
            retrievalQuery={"text": query},
            retrievalConfiguration={
                "vectorSearchConfiguration": {
                    "numberOfResults": top_k,
                    "filter": metadata_filter,
                }
            },
        )
        results: list[KBChunk] = []
        for item in response.get("retrievalResults", []):
            meta = item.get("metadata", {})
            location = item.get("location", {}).get("s3Location", {})
            chunk = KBChunk(
                doc_id=str(meta.get("doc_id", "KB-AWS")),
                title=str(meta.get("title", "Documento Aziendale")),
                section=str(meta.get("section", "Estratto")),
                content=item.get("content", {}).get("text", ""),
                score=round(float(item.get("score", 0.0)), 4),
                s3_uri=str(location.get("uri", "")),
                tenant_id=str(meta.get("tenant_id", "")),
                project_id=str(meta.get("project_id", "")),
                visibility=str(meta.get("visibility", "project_private")),
            )
            if self._is_authorized(chunk, ctx):
                results.append(chunk)
        return results

    def _retrieve_simulated(
        self,
        ctx: TenantContext,
        query: str,
        top_k: int,
    ) -> list[KBChunk]:
        authorized_chunks = [c for c in self._chunks if self._is_authorized(c, ctx)]
        query_tokens = _tokenize(query)
        if not query_tokens or not authorized_chunks:
            return []

        doc_freq: dict[str, int] = {}
        chunk_tokens_list: list[list[str]] = []
        for chunk in authorized_chunks:
            toks = _tokenize(f"{chunk.title} {chunk.section} {chunk.content}")
            chunk_tokens_list.append(toks)
            for t in set(toks):
                doc_freq[t] = doc_freq.get(t, 0) + 1

        total_docs = len(authorized_chunks)
        scored: list[KBChunk] = []
        for chunk, chunk_toks in zip(authorized_chunks, chunk_tokens_list):
            if not chunk_toks:
                continue
            token_counts: dict[str, int] = {}
            for t in chunk_toks:
                token_counts[t] = token_counts.get(t, 0) + 1

            raw_score = 0.0
            for qt in set(query_tokens):
                tf = token_counts.get(qt, 0)
                if tf == 0:
                    for ct in token_counts:
                        if len(qt) >= 4 and (ct.startswith(qt[:4]) or qt.startswith(ct[:4])):
                            tf = 0.5
                            break
                if tf > 0:
                    df = doc_freq.get(qt, 1)
                    idf = math.log(1.0 + (total_docs + 1.0) / (df + 0.5))
                    raw_score += (1.0 + math.log(1.0 + tf)) * idf

            if raw_score > 0:
                norm_score = round(min(0.99, raw_score / (len(set(query_tokens)) * 2.4 + 1.0)), 4)
                scored.append(chunk.model_copy(update={"score": norm_score}))

        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:top_k]
