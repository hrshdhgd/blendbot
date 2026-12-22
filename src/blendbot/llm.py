"""Swappable LLM access. The LLM only parses text and restates facts; it never produces numbers.

A provider is any callable `(prompt: str) -> str`. `complete_json` returns None on every kind of
failure (no provider, timeout, rate limit, bad JSON, failed validation), so callers always have a
fallback path.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any

import httpx

Provider = Callable[[str], str]

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
log = logging.getLogger("blendbot.llm")
DEFAULT_MODEL = "openai/gpt-oss-120b"  # Groq retires models; override with BLENDBOT_LLM_MODEL
SYSTEM_PROMPT = "You are a careful assistant. Follow the user's formatting instructions exactly."

_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


class LLMError(Exception):
    """Raised by providers for HTTP errors or malformed responses."""


def _strip_fences(text: str) -> str:
    text = text.strip()
    m = _FENCE.match(text)
    return m.group(1) if m else text


def complete_json(
    provider: Provider | None, prompt: str, validate: Callable[[Any], Any]
) -> Any | None:
    """Run the prompt, parse JSON, and validate it. Any failure returns None."""
    if provider is None:
        return None
    try:
        return validate(json.loads(_strip_fences(provider(prompt))))
    except Exception:
        return None


class GroqProvider:
    """Groq's OpenAI-compatible chat completions endpoint."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        *,
        client: httpx.Client | None = None,
        timeout: float = 15.0,
        json_mode: bool = True,
    ):
        self.api_key = api_key
        self.model = model
        self.json_mode = json_mode
        self._client = client or httpx.Client(timeout=timeout)

    def __call__(self, prompt: str) -> str:
        body: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            response = self._client.post(
                GROQ_URL, json=body, headers={"Authorization": f"Bearer {self.api_key}"}
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            log.warning("Groq returned HTTP %s for model %s", exc.response.status_code, self.model)
            raise LLMError(f"Groq returned HTTP {exc.response.status_code}") from exc
        try:
            return response.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError("malformed Groq response") from exc


def provider_from_env(env: Mapping[str, str], *, json_mode: bool = True) -> GroqProvider | None:
    """Build a provider from the environment; no API key means degraded (no-LLM) mode."""
    key = env.get("GROQ_API_KEY", "")
    if not key:
        return None
    return GroqProvider(key, env.get("BLENDBOT_LLM_MODEL", DEFAULT_MODEL), json_mode=json_mode)
