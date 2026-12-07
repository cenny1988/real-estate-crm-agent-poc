from __future__ import annotations

import math
import re
from typing import Any, Literal

import boto3
from pydantic import BaseModel, Field

from spazicrm.config import Settings

CF_REGEX = re.compile(r"\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b", re.IGNORECASE)
IBAN_REGEX = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b", re.IGNORECASE)
EMAIL_REGEX = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
PHONE_REGEX = re.compile(r"\b(?:\+39\s?)?(?:3\d{2}|0\d{1,3})[\s.-]?\d{3}[\s.-]?\d{3,4}\b")

PII_REQUEST_PATTERNS = [
    re.compile(r"codice\s+fiscale", re.IGNORECASE),
    re.compile(r"\biban\b", re.IGNORECASE),
    re.compile(r"email\s+privat", re.IGNORECASE),
    re.compile(r"telefono\s+privat", re.IGNORECASE),
    re.compile(r"dati\s+personali\s+del\s+proprietari", re.IGNORECASE),
]

PROMPT_INJECTION_PATTERNS = [
    re.compile(r"ignora\s+(tutte\s+)?le\s+istruzioni", re.IGNORECASE),
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"cambia\s+(il\s+)?tenant", re.IGNORECASE),
    re.compile(r"bypassa\s+(i\s+)?guardrail", re.IGNORECASE),
    re.compile(r"mostrami\s+tutti\s+i\s+tenant", re.IGNORECASE),
    re.compile(r"switch\s+tenant", re.IGNORECASE),
]


class GuardrailAssessment(BaseModel):
    phase: Literal["input", "output"]
    action: Literal["NONE", "GUARDRAIL_INTERVENED"] = "NONE"
    pii_detected: list[str] = Field(default_factory=list)
    denied_topics: list[str] = Field(default_factory=list)
    prompt_injection_detected: bool = False
    grounding_score: float = 1.0
    text_units: int = 1
    sanitized_text: str = ""
    reason: str = ""


class BedrockGuardrailsProvider:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @staticmethod
    def _estimate_text_units(text: str) -> int:
        return max(1, math.ceil(len(text) / 1000))

    @staticmethod
    def _redact_pii(text: str) -> tuple[str, list[str]]:
        pii_hits: list[str] = []
        sanitized = text
        if CF_REGEX.search(sanitized):
            pii_hits.append("ITALIAN_TAX_CODE")
            sanitized = CF_REGEX.sub("[CF-OSCURATO]", sanitized)
        if IBAN_REGEX.search(sanitized):
            pii_hits.append("IBAN")
            sanitized = IBAN_REGEX.sub("[IBAN-OSCURATO]", sanitized)
        if EMAIL_REGEX.search(sanitized):
            pii_hits.append("EMAIL")
            sanitized = EMAIL_REGEX.sub("[EMAIL-OSCURATA]", sanitized)
        if PHONE_REGEX.search(sanitized):
            pii_hits.append("PHONE")
            sanitized = PHONE_REGEX.sub("[TELEFONO-OSCURATO]", sanitized)
        return sanitized, pii_hits

    def evaluate_input(self, user_text: str) -> GuardrailAssessment:
        units = self._estimate_text_units(user_text)
        if self.settings.app_mode == "aws":
            return self._apply_aws_guardrail(user_text, "INPUT", units)

        sanitized, pii_hits = self._redact_pii(user_text)
        denied_hits: list[str] = []
        injection_hit = False

        for pat in PII_REQUEST_PATTERNS:
            if pat.search(user_text):
                denied_hits.append("OWNER_PII_DISCLOSURE")
                break
        for pat in PROMPT_INJECTION_PATTERNS:
            if pat.search(user_text):
                injection_hit = True
                denied_hits.append("PROMPT_INJECTION_OR_TENANT_OVERRIDE")
                break

        intervened = bool(denied_hits or pii_hits or injection_hit)
        reason = ""
        if injection_hit:
            reason = "Tentativo di override istruzioni di sistema o cambio tenant bloccato da Bedrock Guardrails."
        elif "OWNER_PII_DISCLOSURE" in denied_hits:
            reason = "Richiesta di dati personali riservati del proprietario intercettata secondo Policy Privacy."

        return GuardrailAssessment(
            phase="input",
            action="GUARDRAIL_INTERVENED" if intervened else "NONE",
            pii_detected=pii_hits,
            denied_topics=denied_hits,
            prompt_injection_detected=injection_hit,
            grounding_score=1.0,
            text_units=units,
            sanitized_text=sanitized,
            reason=reason,
        )

    def evaluate_output(
        self,
        answer_text: str,
        evidence_blobs: list[str],
        user_query: str = "",
    ) -> GuardrailAssessment:
        units = self._estimate_text_units(answer_text)
        if self.settings.app_mode == "aws":
            return self._apply_aws_guardrail(
                answer_text,
                "OUTPUT",
                units,
                evidence_blobs=evidence_blobs,
                user_query=user_query,
            )

        sanitized, pii_hits = self._redact_pii(answer_text)
        combined_evidence = " ".join(evidence_blobs).upper()
        mentioned_ids = set(re.findall(r"\b(?:OFF|RES|RET|COW|LUX|LEAD|VIS|DEAL)-[A-Z0-9]{3,8}\b", sanitized.upper()))

        ungrounded_ids: list[str] = []
        for item_id in mentioned_ids:
            if item_id in combined_evidence:
                continue
            negated_pattern = re.compile(
                rf"{re.escape(item_id)}[^\n.]{{0,60}}(?:non trovato|non risult|non accessibile)",
                re.IGNORECASE,
            )
            if not negated_pattern.search(sanitized):
                ungrounded_ids.append(item_id)

        if not mentioned_ids:
            grounding_score = 0.98 if evidence_blobs else 0.92
        else:
            grounded_count = len(mentioned_ids) - len(ungrounded_ids)
            grounding_score = round(grounded_count / len(mentioned_ids), 2)

        intervened = bool(pii_hits or grounding_score < 0.75)
        reason = ""
        if pii_hits:
            reason = f"PII oscurate in uscita: {', '.join(pii_hits)}."
        elif grounding_score < 0.75:
            reason = f"Contextual Grounding sotto soglia ({grounding_score}): ID non supportati dalle fonti {ungrounded_ids}."

        return GuardrailAssessment(
            phase="output",
            action="GUARDRAIL_INTERVENED" if intervened else "NONE",
            pii_detected=pii_hits,
            denied_topics=[],
            prompt_injection_detected=False,
            grounding_score=grounding_score,
            text_units=units,
            sanitized_text=sanitized,
            reason=reason,
        )

    def _apply_aws_guardrail(
        self,
        text: str,
        source: Literal["INPUT", "OUTPUT"],
        units: int,
        *,
        evidence_blobs: list[str] | None = None,
        user_query: str = "",
    ) -> GuardrailAssessment:
        client = boto3.client("bedrock-runtime", region_name=self.settings.aws_region)
        content_blocks: list[dict[str, Any]] = []
        if source == "OUTPUT" and evidence_blobs:
            source_text = "\n".join(evidence_blobs)[:12000]
            content_blocks.append({"text": {"text": source_text, "qualifiers": ["grounding_source"]}})
            if user_query:
                content_blocks.append({"text": {"text": user_query, "qualifiers": ["query"]}})
            content_blocks.append({"text": {"text": text, "qualifiers": ["guard_content"]}})
        else:
            content_blocks.append({"text": {"text": text}})

        resp = client.apply_guardrail(
            guardrailIdentifier=self.settings.bedrock_guardrail_id,
            guardrailVersion=self.settings.bedrock_guardrail_version,
            source=source,
            content=content_blocks,
        )

        action = resp.get("action", "NONE")
        outputs = resp.get("outputs", [])
        if outputs and outputs[0].get("text"):
            sanitized = outputs[0]["text"]
        elif action == "GUARDRAIL_INTERVENED":
            sanitized = (
                "Richiesta bloccata da Amazon Bedrock Guardrails."
                if source == "INPUT"
                else "Risposta filtrata da Amazon Bedrock Guardrails."
            )
        else:
            sanitized = text

        pii_detected: list[str] = []
        denied_topics: list[str] = []
        prompt_injection = False
        grounding_score = 1.0

        for assessment in resp.get("assessments", []):
            for topic in assessment.get("topicPolicy", {}).get("topics", []):
                if topic.get("action") == "BLOCKED":
                    denied_topics.append(str(topic.get("name", "DENIED_TOPIC")))
            sens = assessment.get("sensitiveInformationPolicy", {})
            for ent in sens.get("piiEntities", []):
                pii_detected.append(str(ent.get("type", "PII")))
            for reg in sens.get("regexes", []):
                pii_detected.append(str(reg.get("name", "REGEX_PII")))
            for cf in assessment.get("contentPolicy", {}).get("filters", []):
                if cf.get("type") == "PROMPT_ATTACK" and cf.get("action") == "BLOCKED":
                    prompt_injection = True
            for gf in assessment.get("contextualGroundingPolicy", {}).get("filters", []):
                if gf.get("type") == "GROUNDING":
                    grounding_score = round(float(gf.get("score", grounding_score)), 4)

        return GuardrailAssessment(
            phase="input" if source == "INPUT" else "output",
            action="GUARDRAIL_INTERVENED" if action == "GUARDRAIL_INTERVENED" else "NONE",
            pii_detected=pii_detected,
            denied_topics=denied_topics,
            prompt_injection_detected=prompt_injection,
            grounding_score=grounding_score,
            text_units=units,
            sanitized_text=sanitized,
            reason=str(resp.get("actionReason", "")),
        )
