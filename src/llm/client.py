"""Dual-provider async LLM client: Gemini primary, Groq fallback on 429/errors."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from config import get_settings, load_profile
from .prompts import (
    COVER_LETTER_SYSTEM,
    FORM_ANSWER_SYSTEM,
    FORM_ANSWER_USER_TEMPLATE,
    SCORING_SYSTEM,
    SCORING_USER_TEMPLATE,
    FormAnswers,
    FormField,
    JobEvaluation,
)

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self) -> None:
        s = get_settings()
        self.timeout = s.llm_timeout_seconds
        self.providers: list[str] = []
        def _real(key: str) -> bool:
            return bool(key) and "your-" not in key and "placeholder" not in key.lower()

        self.gemini_keys = [
            k.strip() for k in s.gemini_api_key.split(",") if _real(k.strip())
        ]
        if self.gemini_keys:
            self.providers.append("gemini")
        if _real(s.groq_api_key):
            self.providers.append("groq")
        if not self.providers:
            log.warning("No LLM API keys configured; LLM features disabled.")

    async def _gemini_generate(self, system: str, user: str) -> str:
        """Try each configured Gemini key — separate projects have separate quotas."""
        s = get_settings()
        url = GEMINI_URL.format(model=s.gemini_model)
        payload = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
        }
        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for key in self.gemini_keys or [s.gemini_api_key]:
                try:
                    r = await client.post(
                        url, json=payload, headers={"x-goog-api-key": key}
                    )
                    if r.status_code == 429:
                        last_err = LLMError("gemini_rate_limited")
                        continue  # quota exhausted on this key -> next key
                    r.raise_for_status()
                    data = r.json()
                    return data["candidates"][0]["content"]["parts"][0]["text"]
                except httpx.HTTPError as e:
                    last_err = e
        raise LLMError(f"gemini_all_keys_failed: {last_err}")

    async def _groq_generate(self, system: str, user: str) -> str:
        s = get_settings()
        payload = {
            "model": s.groq_model,
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(
                GROQ_URL,
                json=payload,
                headers={"Authorization": f"Bearer {s.groq_api_key}"},
            )
            if r.status_code == 429:
                raise LLMError("groq_rate_limited")
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]

    async def generate_json(self, system: str, user: str, schema: type[T]) -> T:
        """Generate + validate structured output, trying providers with fallback."""
        last_err: Exception | None = None
        for provider in self.providers or ["none"]:
            for attempt in range(2):
                try:
                    if provider == "gemini":
                        text = await self._gemini_generate(system, user)
                    elif provider == "groq":
                        text = await self._groq_generate(system, user)
                    else:
                        raise LLMError("no_llm_provider_configured")
                    return schema.model_validate(self._extract_json(text))
                except LLMError as e:
                    last_err = e
                    log.warning("LLM provider %s attempt %d failed: %s", provider, attempt, e)
                    if "rate_limited" not in str(e):
                        break  # non-retryable provider error -> next provider
                    await asyncio.sleep(2**attempt + random.random())
                except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError) as e:
                    last_err = e
                    log.warning("LLM %s output error (attempt %d): %s", provider, attempt, e)
                    # transient 5xx -> retry once on same provider; other errors -> next provider
                    if isinstance(e, httpx.HTTPStatusError) and e.response.status_code >= 500 and attempt == 0:
                        await asyncio.sleep(2 + random.random() * 3)
                        continue
                    break
        raise LLMError(f"All LLM providers failed: {last_err}")

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        text = text.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1:
            raise json.JSONDecodeError("no JSON object", text, 0)
        return json.loads(text[start : end + 1])

    # ---------- domain helpers ----------

    async def evaluate_job(
        self,
        *,
        company: str,
        title: str,
        location: str,
        ats_provider: str,
        description: str,
        profile_text: str | None = None,
    ) -> JobEvaluation:
        user = SCORING_USER_TEMPLATE.format(
            profile=profile_text or load_profile().to_prompt_context(),
            company=company,
            title=title,
            location=location or "Remote",
            ats_provider=ats_provider,
            description=(description or "")[:12000],
        )
        return await self.generate_json(SCORING_SYSTEM, user, JobEvaluation)

    async def answer_form_fields(
        self,
        fields: list[FormField],
        *,
        job_context: str = "",
        profile_text: str | None = None,
    ) -> dict[str, str]:
        user = FORM_ANSWER_USER_TEMPLATE.format(
            profile=profile_text or load_profile().to_prompt_context(),
            fields=json.dumps([f.model_dump() for f in fields], indent=2),
            context=job_context[:2000],
        )
        result = await self.generate_json(FORM_ANSWER_SYSTEM, user, FormAnswers)
        return result.answers

    async def cover_letter(
        self,
        *,
        company: str,
        title: str,
        company_context: str = "",
        job_context: str = "",
        profile_text: str | None = None,
    ) -> str:
        """Research-informed cover letter grounded only in profile facts."""
        user = (
            f"CANDIDATE PROFILE:\n{profile_text or load_profile().to_prompt_context()}\n\n"
            f"ROLE: {title} at {company}\n\n"
            f"COMPANY RESEARCH (from their site/ATS page):\n{company_context[:3000]}\n\n"
            f"JOB POSTING CONTEXT:\n{job_context[:4000]}\n\n"
            "Write the cover letter now (max 130 words, plain text, no placeholders)."
        )
        # cover letter is free text, not strict JSON — ask model for raw text
        # by wrapping generate via a tiny schema
        class _CL(BaseModel):
            letter: str

        res = await self.generate_json(COVER_LETTER_SYSTEM, user, _CL)
        return res.letter[:1500]


_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    global _client
    if _client is None:
        _client = LLMClient()
    return _client
