from __future__ import annotations

import os
import requests


def ask_farm_ai(messages: list[dict]):
    """Chat completion khusus Farm; konfigurasi tidak memakai variabel CoffeeDay."""
    api_key = os.getenv("FARM_OPENAI_API_KEY")
    model = os.getenv("FARM_OPENAI_MODEL")
    if not api_key:
        raise RuntimeError("FARM_OPENAI_API_KEY belum diatur di environment backend.")
    if not model:
        raise RuntimeError("FARM_OPENAI_MODEL belum diatur di environment backend.")

    base_url = os.getenv("FARM_OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    max_tokens = int(os.getenv("FARM_OPENAI_MAX_COMPLETION_TOKENS", "3500"))
    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max_tokens,
    }
    response = requests.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=(15, 180),
    )
    if not response.ok:
        raise RuntimeError(f"Farm AI provider {response.status_code}: {response.text[:1200]}")

    data = response.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("Model Farm AI tidak mengembalikan jawaban.")
    content = choices[0].get("message", {}).get("content")
    if not content or not str(content).strip():
        raise RuntimeError("Jawaban Farm AI kosong.")
    return str(content).strip(), data.get("usage") or {}, model
