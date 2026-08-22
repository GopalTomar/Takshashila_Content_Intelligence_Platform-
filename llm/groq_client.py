"""Groq chat client with retries, model fallback and JSON mode.

The client is deliberately thin: it never adds knowledge of its own, it only carries
prompts and returns text. Grounding is enforced by the callers in `rag/` and `planner/`.
"""
from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.logging_utils import get_logger

log = get_logger(__name__)
API_URL = "https://api.groq.com/openai/v1/chat/completions"


class LLMUnavailable(RuntimeError):
    """Raised when no API key is configured or every attempt failed."""


@dataclass
class LLMResponse:
    text: str
    model: str
    usage: Dict[str, Any]
    raw: Dict[str, Any]


def available() -> bool:
    return bool(settings.groq_api_key)


def list_models() -> List[str]:
    return list(settings.groq_models) or [settings.groq_model]


def complete(
    prompt: str,
    system: Optional[str] = None,
    model: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    json_mode: bool = False,
    max_retries: int = 4,
) -> LLMResponse:
    """Send one chat completion. Retries transient failures and rate limits."""
    if not available():
        raise LLMUnavailable("GROQ_API_KEY is not configured")

    import requests

    chosen = model or settings.groq_model
    messages: List[Dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload: Dict[str, Any] = {
        "model": chosen,
        "messages": messages,
        "temperature": settings.llm_temperature if temperature is None else temperature,
        "max_tokens": max_tokens or settings.llm_max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    headers = {"Authorization": f"Bearer {settings.groq_api_key}", "Content-Type": "application/json"}
    last_error: Optional[str] = None

    for attempt in range(1, max_retries + 1):
        try:
            response = requests.post(API_URL, headers=headers, json=payload, timeout=settings.llm_timeout)
            if response.status_code == 429:
                wait = _retry_after(response.headers) or min(60, 2 ** attempt + random.random())
                log.warning("Groq rate limit hit; sleeping %.1fs (attempt %s/%s)", wait, attempt, max_retries)
                time.sleep(wait)
                last_error = "rate_limited"
                continue
            if response.status_code >= 500:
                time.sleep(min(30, 2 ** attempt))
                last_error = f"server_error_{response.status_code}"
                continue
            if response.status_code == 404 and chosen != settings.groq_model:
                raise LLMUnavailable(f"Model {chosen} is not available on this account")
            response.raise_for_status()
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            return LLMResponse(text=content.strip(), model=chosen, usage=body.get("usage", {}), raw=body)
        except LLMUnavailable:
            raise
        except Exception as exc:  # network, decode or HTTP error
            last_error = str(exc)
            log.warning("Groq call failed (attempt %s/%s): %s", attempt, max_retries, exc)
            time.sleep(min(20, 2 ** attempt))

    raise LLMUnavailable(f"Groq request failed after {max_retries} attempts: {last_error}")


def complete_json(
    prompt: str,
    system: Optional[str] = None,
    model: Optional[str] = None,
    max_tokens: Optional[int] = None,
) -> Any:
    """Chat completion constrained to JSON, with a tolerant parser."""
    response = complete(prompt, system=system, model=model, json_mode=True, max_tokens=max_tokens)
    return parse_json(response.text)


def parse_json(text: str) -> Any:
    """Parse JSON that may arrive wrapped in prose or code fences."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    match = re.search(r"[\[{].*[\]}]", cleaned, flags=re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Model did not return valid JSON: {exc}") from exc
    raise ValueError("Model did not return valid JSON")


def _retry_after(headers: Dict[str, str]) -> Optional[float]:
    for key in ("retry-after", "Retry-After", "x-ratelimit-reset-requests"):
        value = headers.get(key)
        if not value:
            continue
        try:
            return float(re.sub(r"[^0-9.]", "", str(value)) or 0) or None
        except ValueError:
            continue
    return None


def health() -> Dict[str, Any]:
    """Cheap connectivity probe used by the Admin page."""
    if not available():
        return {"configured": False, "reachable": False, "detail": "GROQ_API_KEY not set"}
    try:
        response = complete("Reply with the single word: ok", max_tokens=8, max_retries=1)
        return {"configured": True, "reachable": True, "model": response.model, "detail": response.text[:40]}
    except Exception as exc:
        return {"configured": True, "reachable": False, "detail": str(exc)[:200]}
