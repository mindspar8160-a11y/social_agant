"""
Shared Resilient LLM Client (`llm_client.py`).

Supports automatic 429 rate-limit backoff and seamless fallback between:
  1. Groq (`GROQ_API_KEY`, primary model `openai/gpt-oss-120b` + `llama-3.1-8b-instant`)
  2. Mistral AI (`MISTRAL_API_KEY`, default `mistral-small-latest`)
  3. xAI Grok (`XAI_API_KEY`, default `grok-3-mini`)
"""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any

from dotenv import load_dotenv
import requests

BASE_DIR = Path(__file__).resolve().parent.parent
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
MISTRAL_API_URL = "https://api.mistral.ai/v1/chat/completions"
XAI_API_URL = "https://api.x.ai/v1/chat/completions"


def _provider_chain() -> list[tuple[str, str, str, str]]:
  """Build ordered list of (name, url, api_key, model) providers."""
  load_dotenv(BASE_DIR / ".env", override=False)
  chain: list[tuple[str, str, str, str]] = []

  groq_key = os.getenv("GROQ_API_KEY", "").strip()
  if groq_key:
    primary_groq = (
        os.getenv("GROQ_MODEL")
        or os.getenv("DEFAULT_MODEL")
        or "openai/gpt-oss-120b"
    ).strip()
    chain.append(("groq-primary", GROQ_API_URL, groq_key, primary_groq))

  mistral_key = os.getenv("MISTRAL_API_KEY", "").strip()
  if mistral_key:
    mistral_model = (os.getenv("MISTRAL_MODEL") or "mistral-small-latest").strip()
    chain.append(("mistral", MISTRAL_API_URL, mistral_key, mistral_model))

  xai_key = os.getenv("XAI_API_KEY", "").strip()
  if xai_key:
    xai_model = (os.getenv("GROK_MODEL") or "grok-3-mini").strip()
    chain.append(("xai", XAI_API_URL, xai_key, xai_model))

  return chain


def has_any_provider() -> bool:
  """Return True if at least one LLM provider key (Groq, Mistral, or xAI) is configured."""
  return bool(_provider_chain())


def chat_completion(
    messages: list[dict[str, str]],
    temperature: float = 0.7,
    timeout: int = 45,
    max_tokens: int | None = None,
    json_mode: bool = False,
) -> str:
  """Call LLM with automatic 429 retry and Groq -> Mistral -> xAI fallback."""
  chain = _provider_chain()
  if not chain:
    raise RuntimeError("Missing GROQ_API_KEY, MISTRAL_API_KEY, or XAI_API_KEY in environment/.env")

  last_err: Exception | None = None
  for name, url, key, model in chain:
    use_json_mode = json_mode
    for attempt in range(1, 6):
      try:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            **({"max_tokens": max_tokens} if max_tokens else {}),
            **({"reasoning_effort": "low"} if max_tokens and "gpt-oss" in model else {}),
        }
        if use_json_mode:
          payload["response_format"] = {"type": "json_object"}
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
        if resp.status_code == 429:
          wait_sec = min(65, max(float(resp.headers.get("Retry-After") or 0), 20 * attempt))
          print(f"[llm:{name}] 429 rate-limit on attempt {attempt}/5; waiting {wait_sec}s...")
          time.sleep(wait_sec)
          continue
        if resp.status_code == 400 and use_json_mode:
          print(f"[llm:{name}] HTTP 400 with json_mode; retrying without json_mode...")
          use_json_mode = False
          continue
        if resp.status_code in (400, 401, 403, 404, 500, 502, 503):
          print(f"[llm:{name}] HTTP {resp.status_code}; switching/retrying...")
          last_err = requests.HTTPError(f"{resp.status_code}: {resp.text[:200]}", response=resp)
          break
        resp.raise_for_status()
        choice = resp.json()["choices"][0]
        if choice.get("finish_reason") == "length":
          print(f"[llm:{name}] reply was cut off (token limit).")
        content = choice.get("message", {}).get("content")
        if not content:
          last_err = ValueError(f"Empty content from {name}")
          continue
        return content
      except requests.RequestException as exc:
        last_err = exc
        time.sleep(4 * attempt)
    print(f"[llm] Provider {name} exhausted, trying next fallback...")

  raise RuntimeError(f"All LLM providers failed. Last error: {last_err}")
